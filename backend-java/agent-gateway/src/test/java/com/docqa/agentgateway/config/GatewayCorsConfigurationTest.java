package com.docqa.agentgateway.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatIllegalArgumentException;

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
