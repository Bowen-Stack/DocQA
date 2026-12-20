package com.docqa.agentgateway.controller;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.docqa.agentgateway.service.AccountDeletionService;
import com.docqa.agentgateway.web.JwtAuthenticationFilter;
import com.docqa.common.tenant.TenantContext;
import com.docqa.common.web.GlobalExceptionHandler;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

@ExtendWith(MockitoExtension.class)
class AccountControllerTest {

    private static final UUID TENANT_ID = UUID.randomUUID();
    private static final UUID USER_ID = UUID.randomUUID();

    @Mock
    private AccountDeletionService accountDeletionService;

    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        mockMvc = MockMvcBuilders.standaloneSetup(new AccountController(accountDeletionService))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
    }

    @Test
    void deleteAccountRequiresIdempotencyKeyAndForwardsClearedCookie() throws Exception {
        when(accountDeletionService.deleteAccount(eq(TENANT_ID), eq(USER_ID), eq("Bearer token"), eq("secret-pass")))
                .thenReturn(List.of("docqa_refresh=; Path=/api/v1/auth; Max-Age=0"));

        mockMvc.perform(delete("/api/v1/auth/account")
                        .requestAttr(TenantContext.REQUEST_ATTRIBUTE, TENANT_ID)
                        .requestAttr(JwtAuthenticationFilter.USER_ID_ATTRIBUTE, USER_ID)
                        .header(HttpHeaders.AUTHORIZATION, "Bearer token")
                        .header("Idempotency-Key", "delete-account-key-01")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"currentPassword\":\"secret-pass\"}"))
                .andExpect(status().isNoContent())
                .andExpect(header().string(HttpHeaders.SET_COOKIE,
                        org.hamcrest.Matchers.containsString("docqa_refresh=; Path=/api/v1/auth; Max-Age=0")));
    }

    @Test
    void deleteAccountRejectsMissingIdempotencyKey() throws Exception {
        mockMvc.perform(delete("/api/v1/auth/account")
                        .requestAttr(TenantContext.REQUEST_ATTRIBUTE, TENANT_ID)
                        .requestAttr(JwtAuthenticationFilter.USER_ID_ATTRIBUTE, USER_ID)
                        .header(HttpHeaders.AUTHORIZATION, "Bearer token")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"currentPassword\":\"secret-pass\"}"))
                .andExpect(status().isBadRequest());
    }

    @Test
    void deleteAccountRejectsOverlongPassword() throws Exception {
        String body = "{\"currentPassword\":\"" + "a".repeat(73) + "\"}";
        mockMvc.perform(delete("/api/v1/auth/account")
                        .requestAttr(TenantContext.REQUEST_ATTRIBUTE, TENANT_ID)
                        .requestAttr(JwtAuthenticationFilter.USER_ID_ATTRIBUTE, USER_ID)
                        .header(HttpHeaders.AUTHORIZATION, "Bearer token")
                        .header("Idempotency-Key", "delete-account-key-01")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isBadRequest());
    }
}
