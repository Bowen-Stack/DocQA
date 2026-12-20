package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.ModelConnectionProperties;
import com.docqa.agentgateway.dto.ModelProbeData;
import com.docqa.agentgateway.dto.ModelProbeFailure;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.netty.channel.ChannelOption;
import io.netty.resolver.AddressResolver;
import io.netty.resolver.AddressResolverGroup;
import io.netty.resolver.AbstractAddressResolver;
import io.netty.util.concurrent.EventExecutor;
import io.netty.util.concurrent.Promise;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeoutException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.io.buffer.DataBufferLimitException;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.client.reactive.ReactorClientHttpConnector;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.reactive.function.client.WebClientRequestException;
import reactor.netty.http.client.HttpClient;

/**
 * 模型连接的连通性探测：服务端解密凭据后真实出网 GET {@code {base}/models}。
 *
 * <p>三条边界：
 * <ul>
 *   <li>出网前过 {@link LlmEgressPolicy}，界面填进来的地址在这里仍是不受信输入；</li>
 *   <li>响应体有字节上限，模型清单有条数与长度上限，避免对端把网关撑爆；</li>
 *   <li>不跟随重定向（Reactor Netty 默认行为），否则白名单校验会被一次 302 绕过。</li>
 * </ul>
 *
 * <p>任何失败都只回 {@link ModelProbeFailure} 与可读原因，**不回显密钥**，
 * 也不把对端响应体原样透传（里面可能带账号信息）。
 */
@Component
public class ModelProbeClient {

    private static final Logger LOGGER = LoggerFactory.getLogger(ModelProbeClient.class);
    private static final int MAX_MODELS = 200;
    private static final int MAX_MODEL_ID_CHARS = 128;
    private static final Duration CONNECT_TIMEOUT = Duration.ofSeconds(3);

    private final LlmEgressPolicy egressPolicy;
    private final ModelConnectionProperties properties;
    private final ObjectMapper objectMapper;
    private final WebClient client;
    private final WebClient.Builder pinnedClientTemplate;

    public ModelProbeClient(
            LlmEgressPolicy egressPolicy,
            ModelConnectionProperties properties,
            ObjectMapper objectMapper,
            WebClient.Builder builder) {
        this.egressPolicy = egressPolicy;
        this.properties = properties;
        this.objectMapper = objectMapper;
        // 克隆后固定为不可变模板：每次 pinned 探测再克隆，绝不修改共享 Builder（DQ-R3-19）。
        this.pinnedClientTemplate = builder.clone().codecs(configurer ->
                configurer.defaultCodecs().maxInMemorySize(properties.getProbeMaxBytes()));
        this.client = pinnedClientTemplate.clone()
                .clientConnector(new ReactorClientHttpConnector(defaultHttpClient()))
                .build();
    }

    private HttpClient defaultHttpClient() {
        return HttpClient.create()
                .option(ChannelOption.CONNECT_TIMEOUT_MILLIS, Math.toIntExact(CONNECT_TIMEOUT.toMillis()))
                .responseTimeout(properties.getProbeTimeout());
    }

    /**
     * DNS rebinding 防护：用校验期固定的 IP 建连，而不是让 Reactor Netty 在连接时
     * 重新解析域名（那样校验后域名可改指内网）。resolver 把该 host 永远解析到 pinnedIp。
     */
    private WebClient pinnedClient(String pinnedIp) {
        HttpClient httpClient = defaultHttpClient().resolver(pinnedResolver(pinnedIp));
        return pinnedClientTemplate.clone()
                .clientConnector(new ReactorClientHttpConnector(httpClient))
                .build();
    }

    /**
     * 固定 IP 解析器：doIsResolved 必须返回 false，让 Netty 真正调用 doResolve 把主机名
     * 替换成校验期固定的 IP。返回 true 会让 Netty 把带原始主机名的地址当成已解析结果直接
     * 建连，最终以 UnresolvedAddressException / 「端点连接不上」失败（DQ-N2 的根因）。
     */
    static AddressResolverGroup<InetSocketAddress> pinnedResolver(String pinnedIp) {
        // pinnedIp 来自 InetAddress.getHostAddress()，一定是字面量 IP。
        // 用 getByAddress(字节数组) 构造，避免任何再次触发 DNS 的调用。
        byte[] raw = io.netty.util.NetUtil.createByteArrayFromIpAddressString(pinnedIp);
        if (raw == null) {
            throw new IllegalStateException("invalid pinned IP: " + pinnedIp);
        }
        final InetAddress address;
        try {
            address = InetAddress.getByAddress(raw);
        } catch (java.net.UnknownHostException ex) {
            throw new IllegalStateException("invalid pinned IP: " + pinnedIp, ex);
        }
        return new AddressResolverGroup<>() {
            @Override
            protected AddressResolver<InetSocketAddress> newResolver(EventExecutor executor) {
                return new AbstractAddressResolver<InetSocketAddress>(executor) {
                    @Override
                    protected boolean doIsResolved(InetSocketAddress target) {
                        return false;
                    }

                    @Override
                    protected void doResolve(InetSocketAddress target, Promise<InetSocketAddress> promise) {
                        promise.setSuccess(new InetSocketAddress(address, target.getPort()));
                    }

                    @Override
                    protected void doResolveAll(InetSocketAddress target,
                                                Promise<List<InetSocketAddress>> promise) {
                        promise.setSuccess(Collections.singletonList(
                                new InetSocketAddress(address, target.getPort())));
                    }
                };
            }
        };
    }

    /** apiKey 为 null 或空表示这条连接还没录入凭据；本地无 Key 端点由调用方决定是否允许跳过探测。 */
    public ModelProbeData probe(String baseUrl, String apiKey, String model) {
        LlmEgressPolicy.ValidatedEndpoint endpoint;
        try {
            endpoint = egressPolicy.validate(baseUrl);
        } catch (LlmEgressPolicy.EgressRejected ex) {
            return ModelProbeData.failure(ModelProbeFailure.EGRESS_BLOCKED, ex.getMessage());
        }
        if (apiKey == null || apiKey.isBlank()) {
            return ModelProbeData.failure(ModelProbeFailure.CREDENTIAL_MISSING, "这条连接还没有保存 API Key");
        }
        WebClient probeClient = endpoint.pinnedIp() == null || endpoint.pinnedIp().isBlank()
                ? client : pinnedClient(endpoint.pinnedIp());
        try {
            ModelProbeData chatResult = probeChat(probeClient, endpoint.baseUrl(), apiKey, model);
            if (!chatResult.ok()) {
                return chatResult;
            }
            List<String> models = fetchModels(probeClient, endpoint.baseUrl(), apiKey);
            if (!models.isEmpty() && model != null && !model.isBlank() && !models.contains(model)) {
                return ModelProbeData.failure(
                        ModelProbeFailure.MODEL_NOT_FOUND,
                        "模型不存在：端点可达但模型列表中没有该模型，请检查模型名称。");
            }
            return ModelProbeData.success(models);
        } catch (RuntimeException ex) {
            ModelProbeFailure reason = classify(ex);
            LOGGER.warn("Model connection probe failed: host={}, reason={}", endpoint.host(), reason);
            return ModelProbeData.failure(reason, describe(reason));
        }
    }

    /**
     * 最小对话探测：POST /chat/completions，max_tokens=1。只验证「能用这个 Key 和模型完成一次对话」，
     * 不把对端响应体透传出去（可能含账号信息）。
     */
    private ModelProbeData probeChat(WebClient probeClient, String baseUrl, String apiKey, String model) {
        Map<String, Object> body = Map.of(
                "model", model,
                "messages", List.of(Map.of("role", "user", "content", "ping")),
                "max_tokens", 1,
                "temperature", 0,
                "stream", false);
        ModelProbeData spec = probeClient.post()
                .uri(baseUrl + "/chat/completions")
                .header("Authorization", "Bearer " + apiKey)
                .header("Accept", "application/json")
                .contentType(org.springframework.http.MediaType.APPLICATION_JSON)
                .bodyValue(body)
                .exchangeToMono(response -> {
                    HttpStatusCode status = response.statusCode();
                    if (status.isError()) {
                        int statusCode = status.value();
                        return response.bodyToMono(String.class)
                                .defaultIfEmpty("")
                                .onErrorReturn("")
                                .map(errorBody -> ModelProbeData.failure(
                                        classifyHttpStatus(statusCode, errorBody),
                                        describeHttpStatus(statusCode, errorBody)));
                    }
                    return response.bodyToMono(String.class)
                            .defaultIfEmpty("")
                            .map(this::validateChatBody);
                })
                .timeout(properties.getProbeTimeout())
                .block();
        return spec == null
                ? ModelProbeData.failure(ModelProbeFailure.NOT_OPENAI_COMPATIBLE, "端点没有返回响应体")
                : spec;
    }

    private ModelProbeData validateChatBody(String body) {
        if (body == null || body.isBlank()) {
            return ModelProbeData.success(List.of());
        }
        try {
            JsonNode root = objectMapper.readTree(body);
            if (root == null || !root.isObject()) {
                return ModelProbeData.failure(ModelProbeFailure.NOT_OPENAI_COMPATIBLE, "端点响应不是合法 JSON 对象");
            }
            JsonNode choices = root.get("choices");
            if (choices == null || !choices.isArray()) {
                return ModelProbeData.failure(ModelProbeFailure.NOT_OPENAI_COMPATIBLE, "端点没有返回对话结果 choices");
            }
            return ModelProbeData.success(List.of());
        } catch (Exception ex) {
            return ModelProbeData.failure(ModelProbeFailure.NOT_OPENAI_COMPATIBLE, "端点响应不是合法 JSON");
        }
    }

    /** 模型清单是附加信息：对话探测成功后再取，取不到不影响「连接可用」的结论。 */
    private List<String> fetchModels(WebClient probeClient, String baseUrl, String apiKey) {
        try {
            String body = probeClient.get()
                    .uri(baseUrl + "/models")
                    .header("Authorization", "Bearer " + apiKey)
                    .header("Accept", "application/json")
                    .retrieve()
                    .bodyToMono(String.class)
                    .defaultIfEmpty("")
                    .timeout(properties.getProbeTimeout())
                    .block();
            ModelProbeData parsed = parseModels(body == null ? "" : body);
            return parsed.ok() ? parsed.models() : List.of();
        } catch (RuntimeException ex) {
            LOGGER.info("Model list fetch after successful chat probe failed: {}", ex.getClass().getSimpleName());
            return List.of();
        }
    }

    static ModelProbeFailure classifyHttpStatus(int status, String errorBody) {
        String normalized = errorBody == null ? "" : errorBody.toLowerCase(java.util.Locale.ROOT);
        if (status == 401 || status == 403) {
            return ModelProbeFailure.INVALID_CREDENTIAL;
        }
        if (status == 402 || status == 429
                || normalized.contains("insufficient_quota") || normalized.contains("insufficient quota")
                || normalized.contains("balance") || normalized.contains("arrears")) {
            return ModelProbeFailure.INSUFFICIENT_QUOTA;
        }
        if (status == 404 || normalized.contains("model_not_found") || normalized.contains("does not exist")
                || normalized.contains("model not found")) {
            return ModelProbeFailure.MODEL_NOT_FOUND;
        }
        return status >= 500 ? ModelProbeFailure.HTTP_5XX : ModelProbeFailure.HTTP_4XX;
    }

    static String describeHttpStatus(int status, String errorBody) {
        ModelProbeFailure reason = classifyHttpStatus(status, errorBody);
        return switch (reason) {
            case INVALID_CREDENTIAL -> "密钥无效：端点拒绝了该 API Key，请检查 Key 是否正确、过期或被吊销。";
            case INSUFFICIENT_QUOTA -> "余额或额度不足：请检查服务商账户余额与配额。";
            case MODEL_NOT_FOUND -> "端点或模型不存在（404）：请检查 Base URL 与模型名称。";
            case HTTP_5XX -> "模型服务暂不可用（HTTP " + status + "）：请稍后重试。";
            default -> "模型服务拒绝了请求（HTTP " + status + "）：请检查模型名称与请求参数。";
        };
    }

    private ModelProbeData parseModels(String body) {
        JsonNode root;
        try {
            root = objectMapper.readTree(body);
        } catch (Exception ex) {
            return ModelProbeData.failure(ModelProbeFailure.NOT_OPENAI_COMPATIBLE, "端点响应不是合法 JSON");
        }
        JsonNode data = root == null ? null : root.get("data");
        if (data == null || !data.isArray()) {
            return ModelProbeData.failure(ModelProbeFailure.NOT_OPENAI_COMPATIBLE, "端点没有返回 data 模型数组");
        }
        List<String> models = new ArrayList<>();
        for (JsonNode item : data) {
            JsonNode id = item.get("id");
            if (id == null || !id.isTextual()) {
                continue;
            }
            String value = id.asText().strip();
            if (!value.isEmpty() && value.length() <= MAX_MODEL_ID_CHARS && !models.contains(value)) {
                models.add(value);
            }
            if (models.size() >= MAX_MODELS) {
                break;
            }
        }
        if (models.isEmpty()) {
            return ModelProbeData.failure(ModelProbeFailure.NOT_OPENAI_COMPATIBLE, "端点的模型列表为空");
        }
        return ModelProbeData.success(List.copyOf(models));
    }

    private static ModelProbeFailure classify(RuntimeException ex) {
        for (Throwable current = ex; current != null; current = current.getCause()) {
            if (current instanceof TimeoutException
                    || current instanceof io.netty.handler.timeout.ReadTimeoutException) {
                return ModelProbeFailure.TIMEOUT;
            }
            if (current instanceof DataBufferLimitException) {
                return ModelProbeFailure.NOT_OPENAI_COMPATIBLE;
            }
            if (current instanceof WebClientRequestException) {
                return ModelProbeFailure.UNREACHABLE;
            }
        }
        return ModelProbeFailure.UNREACHABLE;
    }

    private static String describe(ModelProbeFailure reason) {
        return switch (reason) {
            case TIMEOUT -> "探测超时，检查网络或换一个端点";
            case NOT_OPENAI_COMPATIBLE -> "端点响应超过大小上限或不像 OpenAI 兼容服务";
            case INVALID_CREDENTIAL -> "密钥无效：端点拒绝了该 API Key，请检查 Key 是否正确、过期或被吊销。";
            case INSUFFICIENT_QUOTA -> "余额或额度不足：请检查服务商账户余额与配额。";
            case MODEL_NOT_FOUND -> "端点或模型不存在（404）：请检查 Base URL 与模型名称。";
            default -> "端点连接不上，检查 Base URL 与出网环境";
        };
    }
}
