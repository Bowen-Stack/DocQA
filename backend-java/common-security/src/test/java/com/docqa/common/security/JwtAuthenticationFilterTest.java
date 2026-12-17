package com.docqa.common.security;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import jakarta.servlet.http.HttpServletRequest;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.MDC;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.http.converter.json.ProblemDetailJacksonMixin;
import org.springframework.mock.web.MockFilterChain;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;

class JwtAuthenticationFilterTest {

    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");

    private final JwtAuthenticator jwtAuthenticator = mock(JwtAuthenticator.class);
    private final ObjectMapper objectMapper = new ObjectMapper()
            .addMixIn(ProblemDetail.class, ProblemDetailJacksonMixin.class);

    private JwtAuthenticationFilter filter;

    @BeforeEach
    void setUp() {
        filter = new TestFilter(jwtAuthenticator, objectMapper, null);
    }

    @Test
    void validTokenSetsAttributesAndTenantContextDuringChainThenClears() throws Exception {
        when(jwtAuthenticator.authenticateIdentity("Bearer token"))
                .thenReturn(new AuthenticatedUser(USER_ID, TENANT_ID));
        MockHttpServletRequest request = apiRequest("POST", "/api/v1/conversations");
        request.addHeader(HttpHeaders.AUTHORIZATION, "Bearer token");
        UUID[] seen = new UUID[2];
        String[] mdcDuringChain = new String[1];
        MockFilterChain chain = new MockFilterChain() {
            @Override
            public void doFilter(jakarta.servlet.ServletRequest req, jakarta.servlet.ServletResponse res) {
                seen[0] = TenantContext.currentOrNull();
                mdcDuringChain[0] = MDC.get(TenantContext.MDC_KEY);
            }
        };

        filter.doFilter(request, new MockHttpServletResponse(), chain);

        assertThat(request.getAttribute(JwtAuthenticationFilter.USER_ID_ATTRIBUTE)).isEqualTo(USER_ID);
        assertThat(request.getAttribute(TenantContext.REQUEST_ATTRIBUTE)).isEqualTo(TENANT_ID);
        assertThat(seen[0]).isEqualTo(TENANT_ID);
        assertThat(mdcDuringChain[0]).isEqualTo(TENANT_ID.toString());
        assertThat(TenantContext.currentOrNull()).isNull();
        assertThat(MDC.get(TenantContext.MDC_KEY)).isNull();
    }

    @Test
    void missingTokenReturnsProblemWithoutCallingChain() throws Exception {
        when(jwtAuthenticator.authenticateIdentity(null))
                .thenThrow(new BusinessException(ErrorCode.USR_AUTH_001));
        MockHttpServletRequest request = apiRequest("POST", "/api/v1/conversations");
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertThat(response.getStatus()).isEqualTo(401);
        assertThat(response.getContentType()).isEqualTo(MediaType.APPLICATION_PROBLEM_JSON_VALUE);
        assertThat(response.getContentAsString()).contains("USR-AUTH-001");
        assertThat(chain.getRequest()).isNull();
        assertThat(TenantContext.currentOrNull()).isNull();
    }

    @Test
    void authorizeHookCanDenyWithForbiddenProblem() throws Exception {
        filter = new TestFilter(jwtAuthenticator, objectMapper, ErrorCode.USR_FORBIDDEN_001);
        when(jwtAuthenticator.authenticateIdentity("Bearer token"))
                .thenReturn(new AuthenticatedUser(USER_ID, TENANT_ID, java.util.Set.of("USER")));
        MockHttpServletRequest request = apiRequest("POST", "/api/v1/admin/ai/controls");
        request.addHeader(HttpHeaders.AUTHORIZATION, "Bearer token");
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertThat(response.getStatus()).isEqualTo(403);
        assertThat(response.getContentAsString()).contains("USR-FORBIDDEN-001");
        assertThat(chain.getRequest()).isNull();
        assertThat(request.getAttribute(JwtAuthenticationFilter.USER_ID_ATTRIBUTE)).isNull();
        assertThat(TenantContext.currentOrNull()).isNull();
    }

    @Test
    void optionsAndNonApiAndExemptPathsSkipAuthenticator() throws Exception {
        MockHttpServletRequest options = apiRequest("OPTIONS", "/api/v1/documents");
        MockHttpServletRequest actuator = new MockHttpServletRequest("GET", "/actuator/health");
        MockHttpServletRequest login = apiRequest("POST", "/api/v1/auth/login");

        for (MockHttpServletRequest request : new MockHttpServletRequest[] {options, actuator, login}) {
            MockFilterChain chain = new MockFilterChain();
            filter.doFilter(request, new MockHttpServletResponse(), chain);
            assertThat(chain.getRequest()).as("%s %s must pass through", request.getMethod(), request.getRequestURI())
                    .isNotNull();
        }
        verifyNoInteractions(jwtAuthenticator);
        assertThat(filter.shouldNotFilter(options)).isTrue();
        assertThat(filter.shouldNotFilter(actuator)).isTrue();
        assertThat(filter.shouldNotFilter(login)).isTrue();
        assertThat(filter.shouldNotFilter(apiRequest("GET", "/api/v1/documents"))).isFalse();
    }

    @Test
    void unmappedApiPathIsAuthenticatedBeforeMvc() throws Exception {
        when(jwtAuthenticator.authenticateIdentity("Bearer token"))
                .thenThrow(new BusinessException(ErrorCode.USR_AUTH_001));
        MockHttpServletRequest request = apiRequest("GET", "/api/v1/not-mapped");
        request.addHeader(HttpHeaders.AUTHORIZATION, "Bearer token");
        MockHttpServletResponse response = new MockHttpServletResponse();

        filter.doFilter(request, response, new MockFilterChain());

        assertThat(response.getStatus()).isEqualTo(401);
    }

    private MockHttpServletRequest apiRequest(String method, String path) {
        return new MockHttpServletRequest(method, path);
    }

    /** 测试用最小子类：授权钩子固定返回构造时给定的错误码（null 表示放行）。 */
    private static final class TestFilter extends JwtAuthenticationFilter {

        private final ErrorCode denyWith;

        TestFilter(JwtAuthenticator jwtAuthenticator, ObjectMapper objectMapper, ErrorCode denyWith) {
            super(jwtAuthenticator, objectMapper);
            this.denyWith = denyWith;
        }

        @Override
        protected ErrorCode authorize(HttpServletRequest request, AuthenticatedUser user) {
            return denyWith;
        }
    }
}
