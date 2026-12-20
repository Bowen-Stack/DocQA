package com.docqa.agentgateway.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatIllegalArgumentException;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;
import org.springframework.mock.web.MockFilterChain;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.web.filter.CorsFilter;

class GatewayCorsConfigurationTest {

    @Test
    void explicitOriginAllowsCredentialedPreflight() throws Exception {
        CorsFilter filter = new GatewayCorsConfiguration("https://console.example.com").corsFilter();
        MockHttpServletRequest request = new MockHttpServletRequest("OPTIONS", "/api/v1/agent/ask");
        request.addHeader(HttpHeaders.ORIGIN, "https://console.example.com");
        request.addHeader(HttpHeaders.ACCESS_CONTROL_REQUEST_METHOD, "POST");
        MockHttpServletResponse response = new MockHttpServletResponse();

        filter.doFilter(request, response, new MockFilterChain());

        assertThat(response.getStatus()).isEqualTo(200);
        assertThat(response.getHeader(HttpHeaders.ACCESS_CONTROL_ALLOW_ORIGIN))
                .isEqualTo("https://console.example.com");
        assertThat(response.getHeader(HttpHeaders.ACCESS_CONTROL_ALLOW_CREDENTIALS)).isEqualTo("true");
    }

    @Test
    void unknownOriginIsRejected() throws Exception {
        CorsFilter filter = new GatewayCorsConfiguration("https://console.example.com").corsFilter();
        MockHttpServletRequest request = new MockHttpServletRequest("OPTIONS", "/api/v1/agent/ask");
        request.addHeader(HttpHeaders.ORIGIN, "https://attacker.example.com");
        request.addHeader(HttpHeaders.ACCESS_CONTROL_REQUEST_METHOD, "POST");
        MockHttpServletResponse response = new MockHttpServletResponse();

        filter.doFilter(request, response, new MockFilterChain());

        assertThat(response.getStatus()).isEqualTo(403);
        assertThat(response.getHeader(HttpHeaders.ACCESS_CONTROL_ALLOW_ORIGIN)).isNull();
        assertThat(response.getContentType()).startsWith("application/problem+json");
        JsonNode body = new ObjectMapper().readTree(response.getContentAsByteArray());
        assertThat(body.get("status").asInt()).isEqualTo(403);
        assertThat(body.get("code").asText()).isEqualTo("COM-CORS-001");
        assertThat(body.get("detail").asText()).contains("跨域允许列表");
        assertThat(body.get("traceId").asText()).matches("^[0-9a-f]{32}$");
    }

    @Test
    void emptyWhitelistKeepsSameOriginDefault() throws Exception {
        CorsFilter filter = new GatewayCorsConfiguration("").corsFilter();
        MockHttpServletRequest request = new MockHttpServletRequest("GET", "/api/v1/agent/ask");
        request.addHeader(HttpHeaders.ORIGIN, "https://console.example.com");
        MockHttpServletResponse response = new MockHttpServletResponse();

        filter.doFilter(request, response, new MockFilterChain());

        assertThat(response.getHeader(HttpHeaders.ACCESS_CONTROL_ALLOW_ORIGIN)).isNull();
    }

    @Test
    void wildcardIsRejectedInsteadOfCombinedWithCredentials() {
        assertThatIllegalArgumentException()
                .isThrownBy(() -> new GatewayCorsConfiguration("*").corsFilter())
                .withMessageContaining("exact origins");
    }
}
