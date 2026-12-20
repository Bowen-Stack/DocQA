package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.agentgateway.config.AgentProperties;
import com.docqa.agentgateway.dto.AuthorizedDocument;
import com.docqa.agentgateway.dto.PythonPendingApproval;
import com.docqa.agentgateway.dto.ToolApprovalData;
import com.docqa.agentgateway.repository.ToolApprovalRepository;
import com.docqa.agentgateway.repository.ToolApprovalRow;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class ToolApprovalServiceTest {

    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID CONVERSATION_ID = UUID.fromString("00000000-0000-0000-0000-000000000002");
    private static final UUID REQUESTER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final UUID APPROVER_ID = UUID.fromString("00000000-0000-0000-0000-0000000000a1");
    private static final UUID APPROVAL_ID = UUID.fromString("aaaaaaaa-0000-0000-0000-000000000001");
    private static final UUID DOCUMENT_ID = UUID.fromString("00000000-0000-0000-0000-000000000003");
    private static final Instant NOW = Instant.parse("2026-12-20T10:00:00Z");
    private static final String QUESTION = "把这份文档删除";

    @Mock
    private ToolApprovalRepository repository;

    private final AgentProperties properties = new AgentProperties();
    private ToolApprovalService service;

    @BeforeEach
    void setUp() {
        service = new ToolApprovalService(repository, properties, Clock.fixed(NOW, ZoneOffset.UTC));
    }

    @Test
    void defaultModeKeepsExistingResumeApprovedBehaviour() {
        assertThat(service.resolveResumeApproved(
                TENANT_ID, CONVERSATION_ID, REQUESTER_ID, QUESTION, true)).isTrue();
        verify(repository, never()).findApproved(any(), any(), any(), any());
    }

    @Test
    void distinctModeRejectsSelfApprovalWithoutAnApprovedRecord() {
        properties.setApprovalRequiresDistinctApprover(true);
        when(repository.findApproved(TENANT_ID, CONVERSATION_ID, Hashing.sha256(QUESTION), REQUESTER_ID))
                .thenReturn(Optional.empty());

        assertThatThrownBy(() -> service.resolveResumeApproved(
                TENANT_ID, CONVERSATION_ID, REQUESTER_ID, QUESTION, true))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.AGT_APPROVAL_001));
    }

    @Test
    void distinctModeConsumesAnApprovedRecordWhoseApproverIsNotTheRequester() {
        properties.setApprovalRequiresDistinctApprover(true);
        ToolApprovalRow approved = row("APPROVED", APPROVER_ID);
        when(repository.findApproved(TENANT_ID, CONVERSATION_ID, Hashing.sha256(QUESTION), REQUESTER_ID))
                .thenReturn(Optional.of(approved));

        assertThat(service.resolveResumeApproved(
                TENANT_ID, CONVERSATION_ID, REQUESTER_ID, QUESTION, true)).isTrue();
        verify(repository).markConsumed(TENANT_ID, APPROVAL_ID, NOW);
    }

    @Test
    void recordPendingPersistsOncePerQuestion() {
        properties.setApprovalRequiresDistinctApprover(true);
        when(repository.findLatestPending(TENANT_ID, CONVERSATION_ID, Hashing.sha256(QUESTION), REQUESTER_ID))
                .thenReturn(Optional.empty());
        PreparedAsk prepared = prepared();

        service.recordPending(prepared, new PythonPendingApproval("delete_document", "{\"id\":\"1\"}"));

        ArgumentCaptor<ToolApprovalRow> captor = ArgumentCaptor.forClass(ToolApprovalRow.class);
        verify(repository).insert(captor.capture());
        ToolApprovalRow row = captor.getValue();
        assertThat(row.status()).isEqualTo("PENDING");
        assertThat(row.requesterId()).isEqualTo(REQUESTER_ID);
        assertThat(row.toolName()).isEqualTo("delete_document");
        assertThat(row.documentIds()).containsExactly(DOCUMENT_ID);
        assertThat(row.questionHash()).isEqualTo(Hashing.sha256(QUESTION));
    }

    @Test
    void recordPendingSkipsDuplicatePendingRequests() {
        properties.setApprovalRequiresDistinctApprover(true);
        when(repository.findLatestPending(TENANT_ID, CONVERSATION_ID, Hashing.sha256(QUESTION), REQUESTER_ID))
                .thenReturn(Optional.of(row("PENDING", null)));

        service.recordPending(prepared(), new PythonPendingApproval("delete_document", "{}"));

        verify(repository, never()).insert(any());
    }

    @Test
    void onlyAdminsOrConfiguredApproversCanListAndDecide() {
        assertThatThrownBy(() -> service.list(TENANT_ID, REQUESTER_ID, Set.of("USER"), "PENDING", 20))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_FORBIDDEN_001));

        properties.setApproverUserIds(Set.of(APPROVER_ID));
        when(repository.findPage(TENANT_ID, "PENDING", 20))
                .thenReturn(List.of(row("PENDING", null)));
        assertThat(service.list(TENANT_ID, APPROVER_ID, Set.of("USER"), "pending", 20)).hasSize(1);
        assertThat(service.list(TENANT_ID, APPROVER_ID, Set.of("ADMIN"), "pending", 20)).hasSize(1);
    }

    @Test
    void approverMustDifferFromTheRequesterEvenIfAdmin() {
        when(repository.findById(TENANT_ID, APPROVAL_ID)).thenReturn(Optional.of(row("PENDING", null)));

        assertThatThrownBy(() -> service.decide(
                TENANT_ID, REQUESTER_ID, Set.of("ADMIN"), APPROVAL_ID, true))
                .isInstanceOfSatisfying(BusinessException.class, ex -> {
                    assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_FORBIDDEN_001);
                    assertThat(ex.getDetail()).contains("发起人");
                });
    }

    @Test
    void decisionRecordsApproverAndStatus() {
        ToolApprovalRow pending = row("PENDING", null);
        ToolApprovalRow approved = row("APPROVED", APPROVER_ID);
        when(repository.findById(TENANT_ID, APPROVAL_ID))
                .thenReturn(Optional.of(pending), Optional.of(approved));
        when(repository.decide(TENANT_ID, APPROVAL_ID, APPROVER_ID, "APPROVED", NOW)).thenReturn(1);

        ToolApprovalData data = service.decide(TENANT_ID, APPROVER_ID, Set.of("ADMIN"), APPROVAL_ID, true);

        assertThat(data.status()).isEqualTo("APPROVED");
        assertThat(data.approverId()).isEqualTo(APPROVER_ID);
        assertThat(data.decidedAt()).isEqualTo(NOW);
        verify(repository).decide(TENANT_ID, APPROVAL_ID, APPROVER_ID, "APPROVED", NOW);
    }

    @Test
    void repeatedIdenticalDecisionIsIdempotentButDifferentDecisionConflicts() {
        when(repository.findById(TENANT_ID, APPROVAL_ID)).thenReturn(Optional.of(row("APPROVED", APPROVER_ID)));

        assertThat(service.decide(TENANT_ID, APPROVER_ID, Set.of("ADMIN"), APPROVAL_ID, true).status())
                .isEqualTo("APPROVED");
        assertThatThrownBy(() -> service.decide(
                TENANT_ID, APPROVER_ID, Set.of("ADMIN"), APPROVAL_ID, false))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.AGT_CONFLICT_001));
    }

    @Test
    void decideReturnsNotFoundForUnknownApproval() {
        when(repository.findById(TENANT_ID, APPROVAL_ID)).thenReturn(Optional.empty());

        assertThatThrownBy(() -> service.decide(TENANT_ID, APPROVER_ID, Set.of("ADMIN"), APPROVAL_ID, true))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.COM_NOT_FOUND_001));
    }

    private static PreparedAsk prepared() {
        return new PreparedAsk(
                REQUESTER_ID, TENANT_ID, CONVERSATION_ID, "key-12345678", "fingerprint", QUESTION,
                List.of(DOCUMENT_ID), List.of(new AuthorizedDocument(DOCUMENT_ID, "v1")), List.of(),
                new PiiMaskingResult(QUESTION, List.of(), 0), "0123456789abcdef0123456789abcdef", NOW,
                true, false, Optional.empty(), Optional.empty(), null, QuotaCharge.none());
    }

    private static ToolApprovalRow row(String status, UUID approverId) {
        Instant decidedAt = "PENDING".equals(status) || "EXPIRED".equals(status) ? null : NOW;
        return new ToolApprovalRow(
                APPROVAL_ID, TENANT_ID, CONVERSATION_ID, REQUESTER_ID, "0123456789abcdef0123456789abcdef",
                Hashing.sha256(QUESTION), QUESTION, List.of(DOCUMENT_ID), "delete_document", "{}",
                status, approverId, decidedAt, NOW, NOW);
    }
}
