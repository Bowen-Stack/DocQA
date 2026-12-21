package com.docqa.agentgateway.service;

import com.docqa.agentgateway.repository.AgentExecutionRepository;
import com.docqa.agentgateway.repository.ConversationRepository;
import com.docqa.agentgateway.repository.ToolApprovalRepository;
import com.docqa.common.trace.TraceIdContext;
import java.util.List;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

/**
 * 账号注销编排（DQ-R3-09）：先校验口令与管理员限制，再按「会话/执行记录 → 文档 →
 * 长期记忆 → 账号行」顺序清理。每一步都幂等，任一步失败时账号尚未删除，用户可重试；
 * 最后一步由 user-service 删除账号并吊销全部令牌。
 */
@Service
public class AccountDeletionService {

    private static final Logger LOGGER = LoggerFactory.getLogger(AccountDeletionService.class);

    private final JavaServiceClient javaServiceClient;
    private final UserMemoryClient memoryClient;
    private final ConversationRepository conversationRepository;
    private final AgentExecutionRepository agentExecutionRepository;
    private final ToolApprovalRepository toolApprovalRepository;
    private final TransactionRunner transactionRunner;
    private final QaCacheService qaCacheService;

    public AccountDeletionService(
            JavaServiceClient javaServiceClient,
            UserMemoryClient memoryClient,
            ConversationRepository conversationRepository,
            AgentExecutionRepository agentExecutionRepository,
            ToolApprovalRepository toolApprovalRepository,
            TransactionRunner transactionRunner,
            QaCacheService qaCacheService) {
        this.javaServiceClient = javaServiceClient;
        this.memoryClient = memoryClient;
        this.conversationRepository = conversationRepository;
        this.agentExecutionRepository = agentExecutionRepository;
        this.toolApprovalRepository = toolApprovalRepository;
        this.transactionRunner = transactionRunner;
        this.qaCacheService = qaCacheService;
    }

    public List<String> deleteAccount(
            UUID tenantId, UUID userId, String authorization, String currentPassword) {
        javaServiceClient.verifyAccountDeletion(authorization, currentPassword);
        String traceId = TraceIdContext.currentOrCreate();
        transactionRunner.execute(() -> {
            conversationRepository.deleteAllByUser(tenantId, userId);
            agentExecutionRepository.deleteAllByUser(tenantId, userId);
            // 工具审批记录含敏感问题原文与工具入参，注销时一并清理
            toolApprovalRepository.deleteAllByUser(tenantId, userId);
            return null;
        });
        javaServiceClient.purgeUserDocuments(authorization);
        int memories = memoryClient.deleteAll(tenantId, userId, traceId);
        List<String> cookies = javaServiceClient.deleteAccount(authorization, currentPassword);
        qaCacheService.evictTenant(tenantId);
        LOGGER.info("Account deletion completed: tenantId={}, userId={}, deletedMemories={}, traceId={}",
                tenantId, userId, memories, traceId);
        return cookies;
    }
}
