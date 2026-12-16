package com.docqa.agentgateway.service;

import com.docqa.agentgateway.dto.PythonAskRequest;
import com.docqa.agentgateway.dto.PythonAskResponse;
import org.springframework.http.codec.ServerSentEvent;
import reactor.core.publisher.Flux;

public interface PythonAgentClient {

    PythonAskResponse ask(PythonAskRequest request, String traceId);

    /**
     * 打开流式问答：阻塞到 Python 响应头返回（2xx 即承诺事件流），失败按首字节前语义抛
     * {@link PythonCallException}；返回的 Flux 需由调用方订阅，done 帧载荷经
     * {@link #parseStreamPayload(String)} 还原为 {@link PythonAskResponse}。
     *
     * <p>重试边界核对（P0-3 ④）：本层只有 Resilience4j 熔断
     * （见 {@code WebClientConfiguration#pythonCircuitBreakerRegistry}），**没有** Retry
     * 注册表、也没有 Reactor {@code retryWhen}；唯一的外呼重试在 Python
     * {@code OpenAIPlanner.astream} 内，且限定于「尚未发出第一个 delta」的
     * 429/5xx/超时与最多 3 次尝试。因此两侧重试不会叠乘，网关的 meta 帧先发语义与
     * 首字节前 JSON 错误协议都不受影响。流式开始后的失败只走 error 帧，不重放整段。
     */
    Flux<ServerSentEvent<String>> openStream(PythonAskRequest request, String traceId);

    /** 解析流式 done 帧（或 error 帧之外的事件载荷）为完整响应，载荷缺字段按协议违例处理。 */
    PythonAskResponse parseStreamPayload(String data);
}
