package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.agentgateway.repository.AgentExecutionRepository;
import com.docqa.agentgateway.repository.ConversationRepository;
import com.docqa.agentgateway.repository.ToolApprovalRepository;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import java.util.List;
import java.util.UUID;
import java.util.function.Supplier;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.InOrder;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class AccountDeletionServiceTest {

    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final String AUTH = "Bearer test-token";

    @Mock
    private JavaServiceClient javaServiceClient;
    @Mock
    private UserMemoryClient memoryClient;
    @Mock
    private ConversationRepository conversationRepository;
    @Mock
    private AgentExecutionRepository agentExecutionRepository;
    @Mock
    private ToolApprovalRepository toolApprovalRepository;
    @Mock
    private TransactionRunner transactionRunner;
    @Mock
    private QaCacheService qaCacheService;

    private AccountDeletionService service;

    @BeforeEach
    void setUp() {
        service = new AccountDeletionService(
                javaServiceClient, memoryClient, conversationRepository, agentExecutionRepository,
                toolApprovalRepository, transactionRunner, qaCacheService);
        org.mockito.Mockito.lenient().doAnswer(invocation -> ((Supplier<?>) invocation.getArgument(0)).get())
                .when(transactionRunner).execute(any(java.util.function.Supplier.class));
    }

    @Test
    void deletesPersonalDataInSafeOrderBeforeDeletingTheAccount() {
        when(memoryClient.deleteAll(eq(TENANT_ID), eq(USER_ID), anyString())).thenReturn(2);
        when(javaServiceClient.deleteAccount(AUTH, "secret-pass")).thenReturn(List.of("docqa_refresh=; Max-Age=0"));

        List<String> cookies = service.deleteAccount(TENANT_ID, USER_ID, AUTH, "secret-pass");

        assertThat(cookies).containsExactly("docqa_refresh=; Max-Age=0");
        InOrder order = inOrder(javaServiceClient, conversationRepository, agentExecutionRepository,
                toolApprovalRepository, memoryClient, qaCacheService);
        order.verify(javaServiceClient).verifyAccountDeletion(AUTH, "secret-pass");
        order.verify(conversationRepository).deleteAllByUser(TENANT_ID, USER_ID);
        order.verify(agentExecutionRepository).deleteAllByUser(TENANT_ID, USER_ID);
        order.verify(toolApprovalRepository).deleteAllByUser(TENANT_ID, USER_ID);
        order.verify(javaServiceClient).purgeUserDocuments(AUTH);
        order.verify(memoryClient).deleteAll(eq(TENANT_ID), eq(USER_ID), anyString());
        order.verify(javaServiceClient).deleteAccount(AUTH, "secret-pass");
        order.verify(qaCacheService).evictTenant(TENANT_ID);
    }

    @Test
    void invalidPasswordStopsBeforeAnyDataIsDeleted() {
        doThrow(new BusinessException(ErrorCode.USR_AUTH_001))
                .when(javaServiceClient).verifyAccountDeletion(AUTH, "wrong");

        assertThatThrownBy(() -> service.deleteAccount(TENANT_ID, USER_ID, AUTH, "wrong"))
                .isInstanceOfSatisfying(BusinessException.class, ex ->
                        assertThat(ex.getErrorCode()).isEqualTo(ErrorCode.USR_AUTH_001));

        verify(conversationRepository, never()).deleteAllByUser(any(), any());
        verify(javaServiceClient, never()).deleteAccount(any(), any());
    }

    @Test
    void failureWhileDeletingDocumentsKeepsTheAccountForRetry() {
        doThrow(new BusinessException(ErrorCode.COM_INTERNAL_001, "文档服务暂不可用"))
                .when(javaServiceClient).purgeUserDocuments(AUTH);

        assertThatThrownBy(() -> service.deleteAccount(TENANT_ID, USER_ID, AUTH, "secret-pass"))
                .isInstanceOf(BusinessException.class);

        verify(javaServiceClient, never()).deleteAccount(any(), any());
        verify(memoryClient, never()).deleteAll(any(), any(), any());
    }
}
