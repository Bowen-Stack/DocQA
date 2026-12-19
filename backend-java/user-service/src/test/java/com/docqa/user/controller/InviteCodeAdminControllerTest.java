package com.docqa.user.controller;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.trace.TraceIdContext;
import com.docqa.common.web.GlobalExceptionHandler;
import com.docqa.common.web.TraceIdFilter;
import com.docqa.user.config.JwtProperties;
import com.docqa.user.domain.InviteCodeStatus;
import com.docqa.user.domain.UserRole;
import com.docqa.user.dto.InviteCodeCreatedData;
import com.docqa.user.dto.InviteCodeData;
import com.docqa.user.dto.InviteCodeListData;
import com.docqa.user.service.AccessTokenAuthenticator;
import com.docqa.user.service.InviteCodeService;
import com.docqa.user.service.JwtService;
import com.docqa.user.service.MutableClock;
import com.docqa.user.support.RecordingRevocationStore;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.http.converter.json.ProblemDetailJacksonMixin;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

class InviteCodeAdminControllerTest {

    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");
    private static final UUID TENANT_ID = UUID.fromString("00000000-0000-0000-0000-0000000000d4");
    private static final UUID ADMIN_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-0000000000b2");
    private static final UUID INVITE_ID = UUID.fromString("00000000-0000-0000-0000-0000000000f1");
    private static final String BASE = "/api/v1/admin/invite-codes";

    private final ObjectMapper objectMapper = new ObjectMapper()
            .findAndRegisterModules()
            .enable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS);

    private JwtService jwtService;
    private InviteCodeService inviteCodeService;
    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        MutableClock clock = new MutableClock(NOW);
        JwtProperties jwtProperties = new JwtProperties();
        jwtProperties.setIssuer("test-issuer");
        jwtProperties.setAudience("test-audience");
        jwtProperties.setTtl(Duration.ofMinutes(15));
        jwtProperties.setSecret("test-jwt-secret-with-at-least-32-bytes-1234567890");
        jwtService = new JwtService(jwtProperties, clock);
        inviteCodeService = mock(InviteCodeService.class);
        objectMapper.addMixIn(ProblemDetail.class, ProblemDetailJacksonMixin.class);
        MappingJackson2HttpMessageConverter converter = new MappingJackson2HttpMessageConverter(objectMapper);
        converter.setSupportedMediaTypes(List.of(MediaType.APPLICATION_JSON, MediaType.APPLICATION_PROBLEM_JSON));
        mockMvc = MockMvcBuilders
                .standaloneSetup(new InviteCodeAdminController(
                        inviteCodeService,
                        new AccessTokenAuthenticator(jwtService, new RecordingRevocationStore())))
                .setControllerAdvice(new GlobalExceptionHandler())
                .addFilters(new TraceIdFilter())
                .setMessageConverters(converter)
                .build();
    }

    @AfterEach
    void tearDown() {
        TraceIdContext.clear();
    }

    @Test
    void adminCanCreateInviteCodeAndReceivesPlaintextOnce() throws Exception {
        Instant expiresAt = NOW.plus(Duration.ofDays(7));
        when(inviteCodeService.create(TENANT_ID, ADMIN_ID, UserRole.USER, 3, expiresAt))
                .thenReturn(created(expiresAt));

        mockMvc.perform(post(BASE)
                        .header(HttpHeaders.AUTHORIZATION, bearer(ADMIN_ID, "ADMIN"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"role\":\"USER\",\"maxUses\":3,\"expiresAt\":\"" + expiresAt + "\"}"))
                .andExpect(status().isCreated())
                .andExpect(content().contentTypeCompatibleWith(MediaType.APPLICATION_JSON))
                .andExpect(jsonPath("$.code").value("OK"))
                .andExpect(jsonPath("$.data.inviteCodeId").value(INVITE_ID.toString()))
                .andExpect(jsonPath("$.data.code").value("INV-abcdefghijklmnopqrstuvwxyz012345"))
                .andExpect(jsonPath("$.data.maskedCode").value("INV-abcdefgh********"))
                .andExpect(jsonPath("$.data.role").value("USER"))
                .andExpect(jsonPath("$.data.status").value("ACTIVE"));

        verify(inviteCodeService).create(TENANT_ID, ADMIN_ID, UserRole.USER, 3, expiresAt);
    }

    @Test
    void nonAdminCannotCreateInviteCode() throws Exception {
        mockMvc.perform(post(BASE)
                        .header(HttpHeaders.AUTHORIZATION, bearer(USER_ID, "USER"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"role\":\"ADMIN\",\"maxUses\":1,\"expiresAt\":\"2030-01-01T00:00:00Z\"}"))
                .andExpect(status().isForbidden())
                .andExpect(content().contentTypeCompatibleWith(MediaType.APPLICATION_PROBLEM_JSON))
                .andExpect(jsonPath("$.code").value("USR-FORBIDDEN-001"));

        verify(inviteCodeService, never()).create(any(), any(), any(), anyInt(), any());
    }

    @Test
    void unauthenticatedRequestIsRejected() throws Exception {
        mockMvc.perform(get(BASE))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.code").value("USR-AUTH-001"));

        verify(inviteCodeService, never()).list(any(), any(), anyInt());
    }

    @Test
    void adminCanListInviteCodesWithCursorAndLimit() throws Exception {
        when(inviteCodeService.list(TENANT_ID, "PAGE2", 50))
                .thenReturn(new InviteCodeListData(List.of(data(NOW.plus(Duration.ofDays(1)))), "NEXT", 50));

        mockMvc.perform(get(BASE)
                        .header(HttpHeaders.AUTHORIZATION, bearer(ADMIN_ID, "ADMIN"))
                        .param("cursor", "PAGE2")
                        .param("limit", "50"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.items[0].inviteCodeId").value(INVITE_ID.toString()))
                .andExpect(jsonPath("$.data.items[0].maskedCode").value("INV-abcdefgh********"))
                .andExpect(jsonPath("$.data.items[0].usedCount").value(1))
                .andExpect(jsonPath("$.data.items[0].maxUses").value(3))
                .andExpect(jsonPath("$.data.nextCursor").value("NEXT"))
                .andExpect(jsonPath("$.data.limit").value(50));
    }

    @Test
    void adminCanRevokeInviteCode() throws Exception {
        when(inviteCodeService.revoke(TENANT_ID, ADMIN_ID, INVITE_ID))
                .thenReturn(new InviteCodeData(
                        INVITE_ID, "INV-abcdefgh********", UserRole.USER, 3, 0, InviteCodeStatus.REVOKED,
                        NOW.plus(Duration.ofDays(1)), ADMIN_ID, NOW.minusSeconds(60), NOW));

        mockMvc.perform(post(BASE + "/" + INVITE_ID + "/revoke")
                        .header(HttpHeaders.AUTHORIZATION, bearer(ADMIN_ID, "ADMIN")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.status").value("REVOKED"))
                .andExpect(jsonPath("$.data.revokedAt").value("2026-01-01T00:00:00Z"));
    }

    @Test
    void missingInviteCodeMapsToNotFound() throws Exception {
        when(inviteCodeService.revoke(TENANT_ID, ADMIN_ID, INVITE_ID))
                .thenThrow(new BusinessException(ErrorCode.COM_NOT_FOUND_001, "邀请码不存在。"));

        mockMvc.perform(post(BASE + "/" + INVITE_ID + "/revoke")
                        .header(HttpHeaders.AUTHORIZATION, bearer(ADMIN_ID, "ADMIN")))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.code").value("COM-NOT_FOUND-001"))
                .andExpect(jsonPath("$.detail").value("邀请码不存在。"));
    }

    @Test
    void invalidCreateBodyIsRejectedBeforeServiceCall() throws Exception {
        mockMvc.perform(post(BASE)
                        .header(HttpHeaders.AUTHORIZATION, bearer(ADMIN_ID, "ADMIN"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"role\":\"USER\",\"maxUses\":0,\"expiresAt\":\"2030-01-01T00:00:00Z\"}"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value("COM-VALIDATION-001"))
                .andExpect(jsonPath("$.errors[0].field").value("maxUses"));

        verify(inviteCodeService, never()).create(any(), any(), any(), anyInt(), any());
    }

    @Test
    void malformedInviteCodeIdIsRejected() throws Exception {
        mockMvc.perform(post(BASE + "/not-a-uuid/revoke")
                        .header(HttpHeaders.AUTHORIZATION, bearer(ADMIN_ID, "ADMIN")))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value("COM-VALIDATION-001"));
    }

    private String bearer(UUID userId, String role) {
        String token = jwtService.issue(userId, TENANT_ID, List.of(UserRole.valueOf(role)));
        return "Bearer " + token;
    }

    private static InviteCodeCreatedData created(Instant expiresAt) {
        return new InviteCodeCreatedData(
                INVITE_ID,
                "INV-abcdefghijklmnopqrstuvwxyz012345",
                "INV-abcdefgh********",
                UserRole.USER,
                3,
                0,
                InviteCodeStatus.ACTIVE,
                expiresAt,
                ADMIN_ID,
                NOW,
                null);
    }

    private static InviteCodeData data(Instant expiresAt) {
        return new InviteCodeData(
                INVITE_ID,
                "INV-abcdefgh********",
                UserRole.USER,
                3,
                1,
                InviteCodeStatus.ACTIVE,
                expiresAt,
                ADMIN_ID,
                NOW,
                null);
    }
}