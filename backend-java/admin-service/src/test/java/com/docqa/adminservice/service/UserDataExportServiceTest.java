package com.docqa.adminservice.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.when;

import com.docqa.adminservice.dto.MemoryItem;
import com.docqa.adminservice.dto.MemoryListData;
import com.docqa.adminservice.dto.UsageTotals;
import com.docqa.adminservice.dto.UserDataExportData;
import com.docqa.adminservice.dto.UserUsageSummary;
import com.docqa.adminservice.repository.AdminAuditWriter;
import com.docqa.adminservice.repository.AiUsageRepository;
import com.docqa.adminservice.repository.UserDataExportRepository;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class UserDataExportServiceTest {

    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final UUID ACTOR_ID = UUID.fromString("22222222-2222-2222-2222-222222222222");
    private static final Instant NOW = Instant.parse("2026-12-20T10:00:00Z");

    @Mock
    private UserDataExportRepository exportRepository;
    @Mock
    private AiUsageRepository usageRepository;
    @Mock
    private AdminAiUsageService usageService;
    @Mock
    private PythonMemoryClient memoryClient;

    @org.mockito.Mock
    private AdminAuditWriter auditWriter;

    private UserDataExportService service;

    @BeforeEach
    void setUp() {
        service = new UserDataExportService(
                exportRepository, usageRepository, usageService, memoryClient, auditWriter,
                Clock.fixed(NOW, ZoneOffset.UTC));
        when(exportRepository.findUser(TENANT_ID, USER_ID)).thenReturn(Optional.of(new UserDataExportRepository.UserProfile(
                USER_ID, "alice", "ACTIVE", NOW.minusSeconds(3600), NOW.minusSeconds(60))));
    }

    @Test
    void exportIncludesProfileDocumentsConversationsMemoriesAndUsage() {
        UUID docId = UUID.randomUUID();
        when(exportRepository.findRoles(TENANT_ID, USER_ID)).thenReturn(List.of("ADMIN", "USER"));
        when(exportRepository.findQuota(TENANT_ID, USER_ID)).thenReturn(Optional.empty());
        when(exportRepository.findDocuments(TENANT_ID, USER_ID)).thenReturn(List.of(
                new UserDataExportData.DocumentSnapshot(docId, "a.pdf", null, "application/pdf", 10, "INDEXED",
                        List.of("数学"), NOW, null)));
        when(exportRepository.findConversations(TENANT_ID, USER_ID)).thenReturn(List.of(
                new UserDataExportData.ConversationSnapshot(UUID.randomUUID(), "会话", NOW, NOW, null,
                        List.of(new UserDataExportData.MessageSnapshot(UUID.randomUUID(), "USER", "问题", 2, NOW)))));
        when(memoryClient.list(any(), any(), anyString())).thenReturn(new MemoryListData(List.of(
                new MemoryItem(UUID.randomUUID(), "记住的内容", NOW))));
        when(usageRepository.totalsForUser(TENANT_ID, USER_ID, Instant.EPOCH, NOW))
                .thenReturn(new UsageTotals(2, 1, 0, 1, 100, 0, 1, 0, 12.0));

        UserDataExportData data = service.export(TENANT_ID, USER_ID, ACTOR_ID);

        assertThat(data.username()).isEqualTo("alice");
        assertThat(data.roles()).containsExactly("ADMIN", "USER");
        assertThat(data.documents()).hasSize(1);
        assertThat(data.conversations().get(0).messages()).hasSize(1);
        assertThat(data.memories()).hasSize(1);
        assertThat(data.usage().questions()).isEqualTo(2);
        assertThat(data.warnings()).isEmpty();
    }

    @Test
    void exportStillSucceedsWithWarningWhenMemoriesAreUnavailable() {
        when(exportRepository.findRoles(TENANT_ID, USER_ID)).thenReturn(List.of("USER"));
        when(exportRepository.findQuota(TENANT_ID, USER_ID)).thenReturn(Optional.empty());
        when(exportRepository.findDocuments(TENANT_ID, USER_ID)).thenReturn(List.of());
        when(exportRepository.findConversations(TENANT_ID, USER_ID)).thenReturn(List.of());
        when(memoryClient.list(any(), any(), anyString()))
                .thenThrow(new BusinessException(ErrorCode.AGT_UPSTREAM_001));
        when(usageRepository.totalsForUser(TENANT_ID, USER_ID, Instant.EPOCH, NOW))
                .thenReturn(new UsageTotals(0, 0, 0, 0, 0, 0, 0, 0, null));

        UserDataExportData data = service.export(TENANT_ID, USER_ID, ACTOR_ID);

        assertThat(data.memories()).isEmpty();
        assertThat(data.warnings()).hasSize(1);
    }

    @Test
    void unknownUserReturnsNotFound() {
        when(exportRepository.findUser(TENANT_ID, USER_ID)).thenReturn(Optional.empty());

        assertThatThrownBy(() -> service.export(TENANT_ID, USER_ID, ACTOR_ID))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_NOT_FOUND_001));
    }

    @Test
    void usageDelegatesToUserUsageSummary() {
        UserUsageSummary expected = new UserUsageSummary(
                USER_ID, "alice", NOW.minusSeconds(60), NOW, "day",
                new UsageTotals(1, 1, 0, 0, 10, 0, 1, 0, 5.0), List.of(), List.of());
        when(usageService.summarizeUser(TENANT_ID, USER_ID, "alice", null, null, "day")).thenReturn(expected);

        assertThat(service.usage(TENANT_ID, USER_ID, null, null, "day")).isSameAs(expected);
    }
}
