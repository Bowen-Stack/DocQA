package com.docqa.agentgateway.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.docqa.agentgateway.config.AgentProperties;
import com.docqa.agentgateway.config.PythonProperties;
import com.docqa.agentgateway.domain.AgentExecution;
import com.docqa.agentgateway.dto.AskData;
import com.docqa.agentgateway.dto.AskRequest;
import com.docqa.agentgateway.dto.AuthorizedDocument;
import com.docqa.agentgateway.dto.Citation;
import com.docqa.agentgateway.dto.ContentWarningData;
import com.docqa.agentgateway.dto.MessageHistoryRow;
import com.docqa.agentgateway.dto.PendingApprovalData;
import com.docqa.agentgateway.dto.PythonAskRequest;
import com.docqa.agentgateway.dto.PythonAskResponse;
import com.docqa.agentgateway.dto.PythonHistoryMessage;
import com.docqa.agentgateway.dto.PythonPendingApproval;
import com.docqa.agentgateway.dto.StoredMessage;
import com.docqa.agentgateway.repository.AgentExecutionRepository;
import com.docqa.agentgateway.repository.ConversationRepository;
import com.docqa.agentgateway.repository.MessageRepository;
import com.docqa.common.metrics.BusinessMetrics;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.tenant.TenantContext;
import com.docqa.common.trace.TraceIdContext;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.Collectors;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.mockito.InOrder;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.junit.jupiter.MockitoSettings;
import org.mockito.quality.Strictness;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.scheduling.concurrent.ThreadPoolTaskScheduler;

@ExtendWith(MockitoExtension.class)
@MockitoSettings(strictness = Strictness.LENIENT)
class AskServiceTest {

    private static final UUID TENANT_ID = TenantContext.DEFAULT_TENANT_ID;
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final UUID CONVERSATION_ID = UUID.fromString("00000000-0000-0000-0000-000000000002");
    private static final UUID DOCUMENT_ID = UUID.fromString("00000000-0000-0000-0000-000000000003");
    private static final UUID MESSAGE_ID = UUID.fromString("00000000-0000-0000-0000-000000000004");
    private static final String KEY = "ask-key-000001";
    private static final String QUESTION = "请解释梯度下降";
    private static final String TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736";
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");
    private static final Citation CITATION = new Citation(DOCUMENT_ID, 3, 0.9, "片段");

    @Mock
    private ConversationRepository conversationRepository;
    @Mock
    private ConversationService conversationService;
    @Mock
    private MessageRepository messageRepository;
    @Mock
    private AgentExecutionRepository agentExecutionRepository;
    @Mock
    private DocumentScopeService documentScopeService;
    @Mock
    private RateLimiter rateLimiter;
    @Mock
    private QuotaGuard quotaGuard;
    @Mock
    private ConversationLock conversationLock;
    @Mock
    private IdempotencyStore idempotencyStore;
    @Mock
    private QaCacheService qaCacheService;
    @Mock
    private BudgetStore budgetStore;
    @Mock
    private AgentStateStore agentStateStore;
    @Mock
    private KillSwitch killSwitch;
    @Mock
    private PiiMasker piiMasker;
    @Mock
    private PythonAgentClient pythonAgentClient;
    @Mock
    private PythonResponseValidator responseValidator;
    @Mock
    private AuditEventValidator auditEventValidator;
    @Mock
    private TransactionRunner transactionRunner;
    @Mock
    private ToolApprovalService toolApprovalService;
    @Mock
    private ModelDisplayResolver modelDisplayResolver;

    private final ObjectMapper objectMapper = new ObjectMapper().findAndRegisterModules();
    private final AgentProperties agentProperties = new AgentProperties();
    private final PythonProperties pythonProperties = new PythonProperties();
    private AuditEventFactory auditEventFactory;
    private ThreadPoolTaskScheduler sseKeepAliveScheduler;
    private AskService service;

    @BeforeEach
    void setUp() {
        TenantContext.set(TENANT_ID);
        auditEventFactory = new AuditEventFactory(Clock.fixed(NOW, ZoneOffset.UTC));
        sseKeepAliveScheduler = new ThreadPoolTaskScheduler();
        sseKeepAliveScheduler.setPoolSize(1);
        sseKeepAliveScheduler.setDaemon(true);
        sseKeepAliveScheduler.initialize();
        service = new AskService(
                Clock.fixed(NOW, ZoneOffset.UTC),
                conversationRepository,
                conversationService,
                messageRepository,
                agentExecutionRepository,
                documentScopeService,
                rateLimiter,
                quotaGuard,
                conversationLock,
                idempotencyStore,
                qaCacheService,
                budgetStore,
                agentStateStore,
                killSwitch,
                piiMasker,
                pythonAgentClient,
                responseValidator,
                auditEventFactory,
                auditEventValidator,
                transactionRunner,
                objectMapper,
                agentProperties,
                pythonProperties,
                sseKeepAliveScheduler,
                new BusinessMetrics(new SimpleMeterRegistry()),
                toolApprovalService,
                modelDisplayResolver);

        lenient().when(modelDisplayResolver.resolve(any()))
                .thenReturn(new ModelDisplayResolver.ModelDisplay("test-model", "real"));
        lenient().when(piiMasker.mask(anyString()))
                .thenAnswer(invocation -> new PiiMaskingResult(invocation.getArgument(0), List.of(), 0));
        doAnswer(invocation -> {
            invocation.getArgument(0, Runnable.class).run();
            return null;
        }).when(transactionRunner).execute(any(Runnable.class));
        lenient().when(auditEventValidator.validateError(any(), anyString(), any(), any()))
                .thenReturn(new AuditValidation(List.of(), false));
        lenient().when(messageRepository.findRecent(any(), any(), anyInt())).thenReturn(List.of());
        lenient().when(killSwitch.isActive()).thenReturn(false);
        lenient().when(documentScopeService.resolve(eq(USER_ID), anyList()))
                .thenReturn(List.of(new AuthorizedDocument(DOCUMENT_ID, "v1")));
    }

    @AfterEach
    void tearDown() {
        TraceIdContext.clear();
        TenantContext.clear();
    }

    @Test
    void executesFreshAnswerAndPersistsEverything() {
        stubHappyPath();

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.answer()).isEqualTo("答案");
        assertThat(result.budgetStatus()).isEqualTo("OK");
        assertThat(result.cacheHit()).isFalse();
        assertThat(result.idempotentReplay()).isFalse();
        verify(messageRepository, org.mockito.Mockito.times(2)).insert(
                any(), any(), eq(CONVERSATION_ID), anyString(), anyString(), anyInt(),
                any(), any(), any(), any());
        verify(agentExecutionRepository).insert(any(), any(AgentExecution.class));
        verify(idempotencyStore).complete(eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(), any(AskData.class), any());
        verify(qaCacheService).put(eq(TENANT_ID), eq(USER_ID), anyList(), anyList(), eq(QUESTION), any(CachedAnswer.class));
    }

    @Test
    void returnsValidatedContentWarningsOnFreshAnswer() {
        stubUntilPython();
        ContentWarningData warning =
                new ContentWarningData("WARN", List.of(1), List.of("rule_override"), "提示");
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(response());
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(
                        List.of(CITATION), List.of(), "OK", false, List.of(warning)));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.contentWarnings()).containsExactly(warning);
    }

    @Test
    void autoCreatesConversationOnlyAfterDocumentScopeResolves() {
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        InOrder order = inOrder(documentScopeService, conversationService);
        order.verify(documentScopeService).resolve(USER_ID, List.of(DOCUMENT_ID));
        order.verify(conversationService)
                .ensureOwned(CONVERSATION_ID, USER_ID, List.of(DOCUMENT_ID));
    }

    @Test
    void buildsGovernedPythonRequest() {
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        ArgumentCaptor<PythonAskRequest> captor = ArgumentCaptor.forClass(PythonAskRequest.class);
        verify(pythonAgentClient).ask(captor.capture(), anyString());
        PythonAskRequest request = captor.getValue();
        assertThat(request.protocolVersion()).isEqualTo("1.0");
        assertThat(request.tenantId()).isEqualTo(TENANT_ID);
        assertThat(request.question()).isEqualTo(QUESTION);
        assertThat(request.piiMaskedQuestion()).isEqualTo(QUESTION);
        assertThat(request.piiMaskingVersion()).isEqualTo("pii-v2");
        assertThat(request.tokenBudget()).isEqualTo(8000);
        assertThat(request.maxToolCalls()).isEqualTo(3);
        assertThat(request.maxRounds()).isEqualTo(3);
        assertThat(request.allowedTools())
                .containsExactly(
                        "document_search",
                        "calculator",
                        "current_time",
                        "web_fetch",
                        "web_search",
                        "academic_search",
                        "wikipedia_lookup");
        assertThat(request.deadlineMs()).isBetween(100, 15000);
        assertThat(request.documentScopes())
                .containsExactly(new com.docqa.agentgateway.dto.PythonDocumentScope(DOCUMENT_ID, "v1"));
    }

    @Test
    void neverSendsOriginalPiiToPython() {
        when(piiMasker.mask(QUESTION))
                .thenReturn(new PiiMaskingResult("[PHONE]", List.of("PHONE"), 1));
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        ArgumentCaptor<PythonAskRequest> captor = ArgumentCaptor.forClass(PythonAskRequest.class);
        verify(pythonAgentClient).ask(captor.capture(), anyString());
        assertThat(captor.getValue().piiMaskedQuestion()).isEqualTo("[PHONE]");
    }

    @Test
    void masksHistoryBeforeSendingToPython() {
        when(messageRepository.findRecent(TENANT_ID, CONVERSATION_ID, agentProperties.getHistoryLimit()))
                .thenReturn(List.of(
                        new StoredMessage(UUID.randomUUID(), "USER", "邮箱 a@b.com", NOW),
                        new StoredMessage(UUID.randomUUID(), "ASSISTANT", "旧回答", NOW)));
        when(piiMasker.mask("邮箱 a@b.com"))
                .thenReturn(new PiiMaskingResult("邮箱 [EMAIL]", List.of("EMAIL"), 1));
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        ArgumentCaptor<PythonAskRequest> captor = ArgumentCaptor.forClass(PythonAskRequest.class);
        verify(pythonAgentClient).ask(captor.capture(), anyString());
        assertThat(captor.getValue().history()).containsExactly(
                new PythonHistoryMessage("USER", "邮箱 [EMAIL]"),
                new PythonHistoryMessage("ASSISTANT", "旧回答"));
    }

    @Test
    void resumeApprovedRequestDropsSuspendedApprovalTurnFromHistory() {
        UUID earlierUser = UUID.fromString("00000000-0000-0000-0000-000000000011");
        UUID earlierAssistant = UUID.fromString("00000000-0000-0000-0000-000000000012");
        UUID suspendedUser = UUID.fromString("00000000-0000-0000-0000-000000000013");
        UUID suspendedAssistant = UUID.fromString("00000000-0000-0000-0000-000000000014");
        when(messageRepository.findRecent(TENANT_ID, CONVERSATION_ID, agentProperties.getHistoryLimit()))
                .thenReturn(List.of(
                        new StoredMessage(earlierUser, "USER", "上一轮问题", NOW),
                        new StoredMessage(earlierAssistant, "ASSISTANT", "上一轮回答", NOW),
                        new StoredMessage(suspendedUser, "USER", QUESTION, NOW),
                        new StoredMessage(
                                suspendedAssistant,
                                "ASSISTANT",
                                "等待人工审批：工具调用已挂起",
                                NOW,
                                "{\"askData\":{\"pendingApproval\":{\"tool\":\"calculator\",\"input\":\"1+1\"}}}")));
        when(toolApprovalService.resolveResumeApproved(
                        TENANT_ID, CONVERSATION_ID, USER_ID, QUESTION, Boolean.TRUE))
                .thenReturn(true);
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), true));

        ArgumentCaptor<PythonAskRequest> captor = ArgumentCaptor.forClass(PythonAskRequest.class);
        verify(pythonAgentClient).ask(captor.capture(), anyString());
        assertThat(captor.getValue().resumeApproved()).isTrue();
        assertThat(captor.getValue().history()).containsExactly(
                new PythonHistoryMessage("USER", "上一轮问题"),
                new PythonHistoryMessage("ASSISTANT", "上一轮回答"));
    }

    @Test
    void ordinaryQuestionWithSameTextKeepsSuspendedApprovalTurnInHistory() {
        UUID suspendedUser = UUID.fromString("00000000-0000-0000-0000-000000000013");
        UUID suspendedAssistant = UUID.fromString("00000000-0000-0000-0000-000000000014");
        when(messageRepository.findRecent(TENANT_ID, CONVERSATION_ID, agentProperties.getHistoryLimit()))
                .thenReturn(List.of(
                        new StoredMessage(suspendedUser, "USER", QUESTION, NOW),
                        new StoredMessage(
                                suspendedAssistant,
                                "ASSISTANT",
                                "等待人工审批：工具调用已挂起",
                                NOW,
                                "{\"askData\":{\"pendingApproval\":{\"tool\":\"calculator\",\"input\":\"1+1\"}}}")));
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        ArgumentCaptor<PythonAskRequest> captor = ArgumentCaptor.forClass(PythonAskRequest.class);
        verify(pythonAgentClient).ask(captor.capture(), anyString());
        assertThat(captor.getValue().history()).containsExactly(
                new PythonHistoryMessage("USER", QUESTION),
                new PythonHistoryMessage("ASSISTANT", "等待人工审批：工具调用已挂起"));
    }

    @Test
    void replaysCompletedIdempotentRequestWithoutLocking() {
        AskData original = new AskData(
                CONVERSATION_ID, MESSAGE_ID, "答案", List.of(), 0.9, "OK",
                120, 1, 2, false, false, NOW, null, false);
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new IdempotencyRecord(
                        IdempotencyStatus.COMPLETED,
                        fingerprint(QUESTION, List.of(DOCUMENT_ID)),
                        original,
                        null,
                        NOW)));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.idempotentReplay()).isTrue();
        assertThat(result.messageId()).isEqualTo(MESSAGE_ID);
        verify(conversationLock, never()).tryLock(any(), anyString());
        verify(pythonAgentClient, never()).ask(any(), anyString());
    }

    @ParameterizedTest
    @ValueSource(strings = {"OK", "LOW_CONFIDENCE", "BUDGET_EXHAUSTED", "PENDING_APPROVAL"})
    void replaysEveryTerminalStatusWithoutRewritingResponseFields(String budgetStatus) {
        boolean refused = "LOW_CONFIDENCE".equals(budgetStatus);
        PendingApprovalData pendingApproval = "PENDING_APPROVAL".equals(budgetStatus)
                ? new PendingApprovalData("document_search", "{\"query\":\"梯度下降\"}")
                : null;
        AskData original = new AskData(
                CONVERSATION_ID,
                MESSAGE_ID,
                "原终态答案",
                refused ? List.of() : List.of(CITATION),
                refused ? 0.2 : 0.9,
                budgetStatus,
                321,
                2,
                3,
                false,
                false,
                NOW.plusSeconds(2),
                pendingApproval,
                refused);
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new IdempotencyRecord(
                        IdempotencyStatus.COMPLETED,
                        fingerprint(QUESTION, List.of(DOCUMENT_ID)),
                        original,
                        null,
                        NOW)));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result).isEqualTo(new AskData(
                original.conversationId(), original.messageId(), original.answer(), original.citations(),
                original.confidence(), original.budgetStatus(), original.tokenUsed(), original.toolCallsMade(),
                original.roundsUsed(), original.cacheHit(), true, original.createdAt(),
                original.pendingApproval(), original.refused()));
        verify(pythonAgentClient, never()).ask(any(), anyString());
    }

    @Test
    void failedIdempotencyRecordWithSameFingerprintIsClearedAndRetried() {
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(true);
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new IdempotencyRecord(
                        IdempotencyStatus.FAILED,
                        fingerprint(QUESTION, List.of(DOCUMENT_ID)),
                        null,
                        "AGT-UPSTREAM-001",
                        NOW)));
        when(idempotencyStore.tryStart(eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(), any()))
                .thenReturn(true);
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(response());
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(List.of(CITATION), List.of(), "OK", false));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.answer()).isEqualTo("答案");
        verify(idempotencyStore).clear(USER_ID, CONVERSATION_ID, KEY);
        verify(pythonAgentClient).ask(any(), anyString());
        verify(idempotencyStore).complete(eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(),
                any(AskData.class), any());
    }

    @Test
    void failedIdempotencyRecordWithDifferentFingerprintStillConflicts() {
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new IdempotencyRecord(
                        IdempotencyStatus.FAILED,
                        "different-fingerprint",
                        null,
                        "AGT-UPSTREAM-001",
                        NOW)));

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_CONFLICT_001);
        verify(idempotencyStore, never()).clear(any(), any(), any());
        verify(pythonAgentClient, never()).ask(any(), anyString());
    }

    @Test
    void retryReusesTheExistingUserMessageWhenThePreviousAttemptFailedBeforeAnswering() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(response());
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(List.of(CITATION), List.of(), "OK", false));
        UUID existingUserMessageId = UUID.fromString("00000000-0000-0000-0000-0000000000e1");
        doAnswer(invocation -> {
            if ("USER".equals(invocation.getArgument(3))) {
                throw new DuplicateKeyException("uk_message_tenant_client_request");
            }
            return null;
        }).when(messageRepository).insert(
                any(), any(), any(), anyString(), anyString(), anyInt(), any(), any(), any(), any());
        when(messageRepository.findAssistantByClientRequestId(TENANT_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.empty());
        when(messageRepository.findUserByClientRequestId(TENANT_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new StoredMessage(
                        existingUserMessageId, "USER", QUESTION, NOW)));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.answer()).isEqualTo("答案");
        verify(pythonAgentClient).ask(any(), anyString());
        verify(messageRepository).findUserByClientRequestId(TENANT_ID, CONVERSATION_ID, KEY);
        ArgumentCaptor<AgentExecution> execution = ArgumentCaptor.forClass(AgentExecution.class);
        verify(agentExecutionRepository).insert(any(), execution.capture());
        assertThat(execution.getValue().requestMessageId()).isEqualTo(existingUserMessageId);
    }

    @Test
    void failedPythonCallRefundsThePreReservedQuota() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString()))
                .thenThrow(new PythonCallException(ErrorCode.AGT_UPSTREAM_001, "unavailable", List.of(), false));

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_UPSTREAM_001);

        verify(quotaGuard).refund(USER_ID);
    }

    @Test
    void afterPythonProducedAnAnswerTheQuotaIsNotRefundedEvenIfValidationFails() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(response());
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenThrow(new BusinessException(ErrorCode.AGT_UPSTREAM_004, "bad protocol"));

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class);

        verify(quotaGuard, never()).refund(any());
    }

    @Test
    void rejectsSameKeyWithDifferentRequest() {
        AskData original = new AskData(
                CONVERSATION_ID, MESSAGE_ID, "答案", List.of(), 0.9, "OK",
                120, 1, 2, false, false, NOW, null, false);
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new IdempotencyRecord(
                        IdempotencyStatus.COMPLETED, "different-fingerprint", original, null, NOW)));

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_CONFLICT_001);
    }

    @Test
    void rejectsBusyConversation() {
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(false);

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_CONFLICT_001);
        verify(documentScopeService, never()).resolve(any(), any());
    }

    @Test
    void rejectsForeignConversationBeforeLocking() {
        doThrow(new BusinessException(ErrorCode.AGT_NOT_FOUND_001))
                .when(conversationService).requireAccessible(CONVERSATION_ID, USER_ID);

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_NOT_FOUND_001);
        verify(conversationLock, never()).tryLock(any(), anyString());
    }

    @Test
    void rejectsInvalidIdempotencyKeyBeforeRateLimit() {
        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, "short",
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_VALIDATION_001);
        verify(rateLimiter, never()).check(any());
    }

    @Test
    void returnsCachedAnswerWithoutCallingPython() {
        when(qaCacheService.find(eq(TENANT_ID), eq(USER_ID), anyList(), anyList(), eq(QUESTION)))
                .thenReturn(Optional.of(new CachedAnswer("旧答案", List.of(CITATION), 0.9)));
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(true);
        when(idempotencyStore.tryStart(eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(), any()))
                .thenReturn(true);

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.answer()).isEqualTo("旧答案");
        assertThat(result.cacheHit()).isTrue();
        assertThat(result.tokenUsed()).isZero();
        verify(pythonAgentClient, never()).ask(any(), anyString());
        verify(messageRepository, org.mockito.Mockito.times(2)).insert(
                any(), any(), eq(CONVERSATION_ID), anyString(), anyString(), anyInt(),
                any(), any(), any(), any());
        verify(agentExecutionRepository).insert(any(), any(AgentExecution.class));
    }

    @Test
    void killSwitchBlocksBeforePythonAndPersistsFailure() {
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(true);
        when(killSwitch.isActive()).thenReturn(true);

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_UPSTREAM_003);

        verify(pythonAgentClient, never()).ask(any(), anyString());
        ArgumentCaptor<AgentExecution> execution = ArgumentCaptor.forClass(AgentExecution.class);
        verify(agentExecutionRepository).insert(any(), execution.capture());
        assertThat(execution.getValue().status()).isEqualTo("FAILED");
        assertThat(execution.getValue().errorCode()).isEqualTo("AGT-UPSTREAM-003");
    }

    @Test
    void mapsPythonTimeoutTo504AndWritesFailureSnapshot() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString()))
                .thenThrow(new PythonCallException(ErrorCode.AGT_UPSTREAM_002, "timeout", List.of(), false));

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_UPSTREAM_002);

        ArgumentCaptor<AgentExecution> execution = ArgumentCaptor.forClass(AgentExecution.class);
        verify(agentExecutionRepository).insert(any(), execution.capture());
        assertThat(execution.getValue().status()).isEqualTo("FAILED");
        assertThat(execution.getValue().errorCode()).isEqualTo("AGT-UPSTREAM-002");
        verify(agentStateStore).clear(anyString());
    }

    @Test
    void mapsProtocolViolationTo502() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(response());
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenThrow(new BusinessException(ErrorCode.AGT_UPSTREAM_004, "bad protocol"));

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_UPSTREAM_004);
        verify(qaCacheService, never()).put(any(), any(), anyList(), anyList(), anyString(), any());
    }

    @Test
    void lowConfidenceAnswerIsNotCached() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(response());
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(List.of(), List.of(), "LOW_CONFIDENCE", true));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.budgetStatus()).isEqualTo("LOW_CONFIDENCE");
        verify(qaCacheService, never()).put(any(), any(), anyList(), anyList(), anyString(), any());
    }

    @Test
    void mapsPersistenceFailureToInternalErrorWithoutCaching() {
        stubHappyPath();
        doThrow(new org.springframework.dao.DataIntegrityViolationException("audit outbox rejected"))
                .when(agentExecutionRepository).insert(any(), any(AgentExecution.class));

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_INTERNAL_001);

        verify(qaCacheService, never()).put(any(), any(), anyList(), anyList(), anyString(), any());
        verify(idempotencyStore).fail(
                eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(),
                eq(ErrorCode.AGT_INTERNAL_001.code()), any());
    }

    @Test
    void mapsDuplicateUserMessageToConflictWhenIdempotencyRecordIsLost() {
        stubUntilPython();
        doThrow(new DuplicateKeyException("uk_message_client_request"))
                .when(messageRepository).insert(
                        any(), any(), any(), anyString(), anyString(), anyInt(), any(), any(), any(), any());

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_CONFLICT_001);

        verify(pythonAgentClient, never()).ask(any(), anyString());
        verify(idempotencyStore).fail(
                eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(),
                eq(ErrorCode.AGT_CONFLICT_001.code()), any());
    }

    @ParameterizedTest
    @ValueSource(strings = {"OK", "LOW_CONFIDENCE", "BUDGET_EXHAUSTED", "PENDING_APPROVAL"})
    void dbSnapshotReplayPreservesEveryTerminalState(String budgetStatus) throws Exception {
        stubUntilPython();
        Instant assistantAt = NOW.plusSeconds(2);
        PendingApprovalData pendingApproval = "PENDING_APPROVAL".equals(budgetStatus)
                ? new PendingApprovalData("document_search", "{\"query\":\"梯度下降\"}") : null;
        AskData original = new AskData(
                CONVERSATION_ID, MESSAGE_ID, "数据库原答案", List.of(CITATION), 0.73, budgetStatus,
                321, 2, 3, false, false, assistantAt, pendingApproval, "LOW_CONFIDENCE".equals(budgetStatus));
        StoredMessage assistant = new StoredMessage(
                MESSAGE_ID, "ASSISTANT", "数据库原答案", assistantAt,
                objectMapper.writeValueAsString(Map.of("askData", original)));
        doThrow(new DuplicateKeyException("uk_message_client_request"))
                .when(messageRepository).insert(
                        any(), any(), any(), anyString(), anyString(), anyInt(), any(), any(), any(), any());
        when(messageRepository.findAssistantByClientRequestId(TENANT_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(assistant));
        // complete 后 replayOrConflict 再读 Redis；用引用保存同事务恢复出的快照。
        AtomicReference<AskData> recovered = new AtomicReference<>();
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY)).thenAnswer(invocation ->
                Optional.ofNullable(recovered.get()).map(response -> new IdempotencyRecord(
                        IdempotencyStatus.COMPLETED, fingerprint(QUESTION, List.of(DOCUMENT_ID)),
                        response, null, NOW)));
        doAnswer(invocation -> {
            recovered.set(invocation.getArgument(4, AskData.class));
            return null;
        }).when(idempotencyStore).complete(
                eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(), any(AskData.class), any());

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result).usingRecursiveComparison().ignoringFields("idempotentReplay").isEqualTo(original);
        assertThat(result.idempotentReplay()).isTrue();
        assertThat(recovered.get().idempotentReplay()).isFalse();
        verify(pythonAgentClient, never()).ask(any(), anyString());
    }

    @Test
    void recoversRealMessageFieldsWithoutForgingSuccessfulTerminalState() {
        stubUntilPython();
        Instant assistantAt = NOW.plusSeconds(2);
        StoredMessage assistant = new StoredMessage(MESSAGE_ID, "ASSISTANT", "数据库原答案", assistantAt);
        doThrow(new DuplicateKeyException("uk_message_client_request"))
                .when(messageRepository).insert(
                        any(), any(), any(), anyString(), anyString(), anyInt(), any(), any(), any(), any());
        when(messageRepository.findAssistantByClientRequestId(TENANT_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(assistant));
        when(messageRepository.findPage(
                eq(TENANT_ID), eq(CONVERSATION_ID), any(), any(), eq(agentProperties.getHistoryLimit())))
                .thenReturn(List.of(new MessageHistoryRow(
                        MESSAGE_ID, "ASSISTANT", "数据库原答案", 321, TRACE_ID, assistantAt)));
        AtomicReference<AskData> recovered = new AtomicReference<>();
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY)).thenAnswer(invocation -> {
            AskData response = recovered.get();
            if (response == null) {
                return Optional.empty();
            }
            return Optional.of(new IdempotencyRecord(
                    IdempotencyStatus.COMPLETED, fingerprint(QUESTION, List.of(DOCUMENT_ID)),
                    response, null, NOW));
        });
        doAnswer(invocation -> {
            recovered.set(invocation.getArgument(4, AskData.class));
            return null;
        }).when(idempotencyStore).complete(
                eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(), any(AskData.class), any());

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.messageId()).isEqualTo(MESSAGE_ID);
        assertThat(result.answer()).isEqualTo("数据库原答案");
        assertThat(result.createdAt()).isEqualTo(assistantAt);
        assertThat(result.tokenUsed()).isEqualTo(321);
        assertThat(result.budgetStatus()).isEqualTo("LOW_CONFIDENCE");
        assertThat(result.confidence()).isZero();
        assertThat(result.citations()).isEmpty();
        assertThat(result.refused()).isTrue();
        assertThat(result.idempotentReplay()).isTrue();
        assertThat(recovered.get().idempotentReplay()).isFalse();
        verify(pythonAgentClient, never()).ask(any(), anyString());
    }

    @Test
    void dbRecoveryWithoutPersistedUsageDoesNotCompleteTokenZeroReplay() {
        stubUntilPython();
        doThrow(new DuplicateKeyException("uk_message_client_request"))
                .when(messageRepository).insert(
                        any(), any(), any(), anyString(), anyString(), anyInt(), any(), any(), any(), any());
        when(messageRepository.findAssistantByClientRequestId(TENANT_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new StoredMessage(MESSAGE_ID, "ASSISTANT", "数据库原答案", NOW)));
        when(messageRepository.findPage(
                eq(TENANT_ID), eq(CONVERSATION_ID), any(), any(), eq(agentProperties.getHistoryLimit())))
                .thenReturn(List.of());

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.AGT_CONFLICT_001);

        verify(idempotencyStore).fail(
                eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(),
                eq(ErrorCode.AGT_CONFLICT_001.code()), any());
        verify(idempotencyStore, never()).complete(any(), any(), any(), anyString(), any(), any());
    }

    @Test
    void budgetInitializationFailurePersistsFailureAndClearsState() {
        stubUntilPython();
        doThrow(new IllegalStateException("budget store unavailable"))
                .when(budgetStore).initialize(anyString(), anyInt(), anyInt(), anyInt(), any());

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.COM_INTERNAL_001);

        ArgumentCaptor<AgentExecution> execution = ArgumentCaptor.forClass(AgentExecution.class);
        verify(agentExecutionRepository).insert(any(), execution.capture());
        assertThat(execution.getValue().status()).isEqualTo("FAILED");
        assertThat(execution.getValue().requestMessageId()).isNotNull();
        assertThat(execution.getValue().errorCode()).isEqualTo(ErrorCode.COM_INTERNAL_001.code());
        verify(idempotencyStore).fail(
                eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(),
                eq(ErrorCode.COM_INTERNAL_001.code()), any());
        verify(agentStateStore).clear(anyString());
        verify(pythonAgentClient, never()).ask(any(), anyString());
        verify(quotaGuard).refund(USER_ID);
    }

    @Test
    void agentStateInitializationFailurePersistsFailureAndClearsState() {
        stubUntilPython();
        doThrow(new IllegalStateException("agent state store unavailable"))
                .when(agentStateStore).initialize(anyString());

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class)
                .extracting(ex -> ((BusinessException) ex).getErrorCode())
                .isEqualTo(ErrorCode.COM_INTERNAL_001);

        ArgumentCaptor<AgentExecution> execution = ArgumentCaptor.forClass(AgentExecution.class);
        verify(agentExecutionRepository).insert(any(), execution.capture());
        assertThat(execution.getValue().status()).isEqualTo("FAILED");
        assertThat(execution.getValue().requestMessageId()).isNotNull();
        assertThat(execution.getValue().errorCode()).isEqualTo(ErrorCode.COM_INTERNAL_001.code());
        verify(idempotencyStore).fail(
                eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(),
                eq(ErrorCode.COM_INTERNAL_001.code()), any());
        verify(agentStateStore).clear(anyString());
        verify(pythonAgentClient, never()).ask(any(), anyString());
    }

    @Test
    void initializesBudgetBeforeCallingPython() {
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        InOrder order = inOrder(budgetStore, pythonAgentClient);
        order.verify(budgetStore).initialize(anyString(), eq(8000), eq(3), eq(3), any(Instant.class));
        order.verify(pythonAgentClient).ask(any(), anyString());
    }

    @Test
    void reservesQuotaAfterKillSwitchAndBeforeTheCacheLookup() {
        stubHappyPath();

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        InOrder order = inOrder(killSwitch, quotaGuard, qaCacheService);
        order.verify(killSwitch).isActive();
        order.verify(quotaGuard).reserve(USER_ID);
        order.verify(qaCacheService).find(eq(TENANT_ID), eq(USER_ID), anyList(), anyList(), eq(QUESTION));
    }

    @Test
    void replaysIdempotentRequestsWithoutConsumingQuota() {
        AskData original = new AskData(
                CONVERSATION_ID, MESSAGE_ID, "答案", List.of(), 0.9, "OK",
                120, 1, 2, false, false, NOW, null, false);
        when(idempotencyStore.find(USER_ID, CONVERSATION_ID, KEY))
                .thenReturn(Optional.of(new IdempotencyRecord(
                        IdempotencyStatus.COMPLETED,
                        fingerprint(QUESTION, List.of(DOCUMENT_ID)),
                        original,
                        null,
                        NOW)));

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        verify(quotaGuard, never()).reserve(any());
    }

    @Test
    void killSwitchRejectionsDoNotConsumeQuota() {
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(true);
        when(killSwitch.isActive()).thenReturn(true);

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(BusinessException.class);

        verify(quotaGuard, never()).reserve(any());
    }

    @Test
    void cacheHitsConsumeOneQuestionButNoTokens() {
        when(qaCacheService.find(eq(TENANT_ID), eq(USER_ID), anyList(), anyList(), eq(QUESTION)))
                .thenReturn(Optional.of(new CachedAnswer("旧答案", List.of(CITATION), 0.9)));
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(true);
        when(idempotencyStore.tryStart(eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(), any()))
                .thenReturn(true);

        service.ask(USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        verify(quotaGuard).reserve(USER_ID);
        verify(quotaGuard).settle(USER_ID, 0L, 0L);
    }

    @Test
    void freshAnswersRecordTheActualTokenUsage() {
        stubHappyPath();

        AskData result = service.ask(
                USER_ID, CONVERSATION_ID, KEY, new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.model()).isEqualTo("test-model");
        assertThat(result.modelMode()).isEqualTo("real");
        verify(quotaGuard).settle(USER_ID, 120L, 0L);
    }

    @Test
    void quotaRejectionsStopTheRequestBeforeTheCacheAndPython() {
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(true);
        doThrow(new QuotaExceededException(3600)).when(quotaGuard).reserve(USER_ID);

        assertThatThrownBy(() -> service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null)))
                .isInstanceOf(QuotaExceededException.class)
                .satisfies(ex -> assertThat(((QuotaExceededException) ex).getRetryAfterSeconds())
                        .isEqualTo(3600));

        verify(qaCacheService, never()).find(any(), any(), anyList(), anyList(), anyString());
        verify(pythonAgentClient, never()).ask(any(), anyString());
    }

    @Test
    void propagatesRerankTokensFromPythonResponse() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(new PythonAskResponse(
                "1.0", TRACE_ID, "答案", List.of(), 0.9, "OK", 120, 1, 2,
                List.of(), NOW, null, false, List.of(), 57));
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(List.of(CITATION), List.of(), "OK", false));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.rerankTokens()).isEqualTo(57);
        verify(quotaGuard).settle(USER_ID, 120L, 57L);
    }

    @Test
    void marksPendingApprovalWhenDistinctApproverModeIsEnabled() {
        stubUntilPython();
        agentProperties.setApprovalRequiresDistinctApprover(true);
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(new PythonAskResponse(
                "1.0", TRACE_ID, "等待审批", List.of(), 0.9, "PENDING_APPROVAL", 10, 0, 1,
                List.of(), NOW, new PythonPendingApproval("shell.exec", "{\"cmd\":\"ls\"}"), false));
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(List.of(), List.of(), "PENDING_APPROVAL", false));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.pendingApproval()).isNotNull();
        assertThat(result.pendingApproval().requiresDistinctApprover()).isTrue();
        verify(toolApprovalService).recordPending(any(), any(PythonPendingApproval.class));
    }

    @Test
    void omitsDistinctApproverFlagWhenModeIsDisabled() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(new PythonAskResponse(
                "1.0", TRACE_ID, "等待审批", List.of(), 0.9, "PENDING_APPROVAL", 10, 0, 1,
                List.of(), NOW, new PythonPendingApproval("shell.exec", "{\"cmd\":\"ls\"}"), false));
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(List.of(), List.of(), "PENDING_APPROVAL", false));

        AskData result = service.ask(USER_ID, CONVERSATION_ID, KEY,
                new AskRequest(QUESTION, List.of(DOCUMENT_ID), null));

        assertThat(result.pendingApproval()).isNotNull();
        assertThat(result.pendingApproval().requiresDistinctApprover()).isNull();
        verify(toolApprovalService, never()).recordPending(any(), any());
    }

    private void stubHappyPath() {
        stubUntilPython();
        when(pythonAgentClient.ask(any(), anyString())).thenReturn(response());
        when(budgetStore.snapshot(anyString())).thenReturn(Optional.of(budget()));
        when(responseValidator.validate(any(), anyString(), any(), any(), anyList(), any()))
                .thenReturn(new ValidatedAnswer(List.of(CITATION), List.of(), "OK", false));
    }

    private void stubUntilPython() {
        when(conversationLock.tryLock(eq(CONVERSATION_ID), anyString())).thenReturn(true);
        when(idempotencyStore.tryStart(eq(USER_ID), eq(CONVERSATION_ID), eq(KEY), anyString(), any()))
                .thenReturn(true);
    }

    private PythonAskResponse response() {
        return new PythonAskResponse(
                "1.0", TRACE_ID, "答案", List.of(), 0.9, "OK", 120, 1, 2, List.of(), NOW, null, false);
    }

    private BudgetSnapshot budget() {
        return new BudgetSnapshot(120, 1, 2, 8000, 3, 3, NOW.plusSeconds(15));
    }

    private String fingerprint(String question, List<UUID> documentIds) {
        String scope = documentIds.stream().map(UUID::toString).sorted().collect(Collectors.joining(","));
        return Hashing.sha256(USER_ID + "|" + CONVERSATION_ID + "|" + question + "|" + scope);
    }
}
