package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.docqa.agentgateway.config.ModelConnectionProperties;
import com.docqa.agentgateway.dto.ModelProbeData;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import io.netty.resolver.AddressResolver;
import io.netty.util.concurrent.ImmediateEventExecutor;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.concurrent.TimeUnit;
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
    void probeSucceedsAgainstAReachableOpenAiCompatibleEndpoint() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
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
            ModelConnectionProperties properties = new ModelConnectionProperties();
            properties.setAllowPrivate(true);
            properties.setProbeTimeout(Duration.ofSeconds(2));
            ModelProbeClient client = new ModelProbeClient(
                    new LlmEgressPolicy(properties),
                    properties,
                    new ObjectMapper(),
                    WebClient.builder());
            String baseUrl = "http://127.0.0.1:" + server.getAddress().getPort() + "/v1";

            ModelProbeData first = client.probe(baseUrl, "sk-test");
            ModelProbeData second = client.probe(baseUrl, "sk-test");

            assertThat(first.ok()).isTrue();
            assertThat(first.models()).containsExactly("m1", "m2");
            assertThat(second.ok()).isTrue();
        } finally {
            server.stop(0);
        }
    }
}