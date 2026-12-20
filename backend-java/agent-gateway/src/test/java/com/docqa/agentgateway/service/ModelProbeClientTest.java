package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.agentgateway.config.ModelConnectionProperties;
import com.docqa.agentgateway.dto.ModelProbeData;
import com.docqa.agentgateway.dto.ModelProbeFailure;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import io.netty.resolver.AddressResolver;
import io.netty.util.concurrent.ImmediateEventExecutor;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.springframework.web.reactive.function.client.WebClient;

class ModelProbeClientTest {

    @Test
    void pinnedResolverReplacesHostnameWithTheValidatedIp() throws Exception {
        AddressResolver<InetSocketAddress> resolver =
                ModelProbeClient.pinnedResolver("93.184.216.34").getResolver(ImmediateEventExecutor.INSTANCE);

        InetSocketAddress resolved = resolver.resolve(new InetSocketAddress("api.example.com", 8443))
                .get(5, TimeUnit.SECONDS);

        assertThat(resolved.getAddress()).isNotNull();
        assertThat(resolved.getAddress().getHostAddress()).isEqualTo("93.184.216.34");
        assertThat(resolved.getPort()).isEqualTo(8443);
    }

    @Test
    void probeSendsAMinimalChatRequestAndThenListsModels() throws Exception {
        AtomicReference<String> chatBody = new AtomicReference<>();
        AtomicReference<String> chatMethod = new AtomicReference<>();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/chat/completions", exchange -> {
            chatMethod.set(exchange.getRequestMethod());
            chatBody.set(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            byte[] body = "{\"id\":\"x\",\"choices\":[{\"message\":{\"role\":\"assistant\",\"content\":\"pong\"}}]}"
                    .getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, body.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(body);
            }
        });
        server.createContext("/v1/models", exchange -> {
            byte[] body = "{\"data\":[{\"id\":\"m1\"},{\"id\":\"m2\"}]}".getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, body.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(body);
            }
        });
        server.start();
        try {
            ModelProbeClient client = client();
            String baseUrl = "http://127.0.0.1:" + server.getAddress().getPort() + "/v1";

            ModelProbeData first = client.probe(baseUrl, "sk-test", "m1");
            ModelProbeData second = client.probe(baseUrl, "sk-test", "m1");

            assertThat(first.ok()).isTrue();
            assertThat(first.models()).containsExactly("m1", "m2");
            assertThat(second.ok()).isTrue();
            assertThat(chatMethod.get()).isEqualTo("POST");
            assertThat(chatBody.get())
                    .contains("\"model\":\"m1\"")
                    .contains("\"max_tokens\":1")
                    .contains("\"content\":\"ping\"");
        } finally {
            server.stop(0);
        }
    }

    @Test
    void probeDistinguishesAuthQuotaAndRateLimitErrors() throws Exception {
        assertProbeFailure(401, "{\"error\":{\"message\":\"invalid api key\"}}", ModelProbeFailure.INVALID_CREDENTIAL);
        assertProbeFailure(403, "{\"error\":{\"message\":\"forbidden\"}}", ModelProbeFailure.INVALID_CREDENTIAL);
        assertProbeFailure(402, "{}", ModelProbeFailure.INSUFFICIENT_QUOTA);
        assertProbeFailure(429, "{}", ModelProbeFailure.INSUFFICIENT_QUOTA);
        assertProbeFailure(404, "{}", ModelProbeFailure.MODEL_NOT_FOUND);
        assertProbeFailure(500, "{}", ModelProbeFailure.HTTP_5XX);
    }

    @Test
    void probeRejectsNonChatResponseWithoutLeakingBody() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/chat/completions", exchange -> {
            byte[] body = "<html>error</html>".getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200, body.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(body);
            }
        });
        server.start();
        try {
            ModelProbeData result = client().probe(
                    "http://127.0.0.1:" + server.getAddress().getPort() + "/v1", "sk-test", "m1");
            assertThat(result.ok()).isFalse();
            assertThat(result.failureReason()).isEqualTo(ModelProbeFailure.NOT_OPENAI_COMPATIBLE);
            assertThat(result.detail()).doesNotContain("html");
        } finally {
            server.stop(0);
        }
    }

    private static void assertProbeFailure(int status, String responseBody, ModelProbeFailure expected)
            throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/chat/completions", exchange -> {
            byte[] body = responseBody.getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, body.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(body);
            }
        });
        server.start();
        try {
            ModelProbeData result = client().probe(
                    "http://127.0.0.1:" + server.getAddress().getPort() + "/v1", "sk-secret-value", "m1");
            assertThat(result.ok()).isFalse();
            assertThat(result.failureReason()).isEqualTo(expected);
            assertThat(result.detail()).doesNotContain("sk-secret-value");
        } finally {
            server.stop(0);
        }
    }

    private static ModelProbeClient client() {
        ModelConnectionProperties properties = new ModelConnectionProperties();
        properties.setAllowPrivate(true);
        properties.setProbeTimeout(Duration.ofSeconds(2));
        return new ModelProbeClient(
                new LlmEgressPolicy(properties),
                properties,
                new ObjectMapper(),
                WebClient.builder());
    }
}
