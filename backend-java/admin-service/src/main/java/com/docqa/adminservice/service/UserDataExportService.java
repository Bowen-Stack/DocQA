package com.docqa.adminservice.service;

import com.docqa.adminservice.dto.MemoryItem;
import com.docqa.adminservice.dto.MemoryListData;
import com.docqa.adminservice.dto.UserDataExportData;
import com.docqa.adminservice.dto.UserUsageSummary;
import com.docqa.adminservice.repository.AdminAuditWriter;
import com.docqa.adminservice.repository.AiUsageRepository;
import com.docqa.adminservice.repository.UserDataExportRepository;
import com.docqa.common.error.BusinessException;
import com.docqa.common.error.ErrorCode;
import com.docqa.common.trace.TraceIdContext;
import java.time.Clock;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

/** 管理面按用户查看用量与导出用户数据（用于用户数据导出请求）。 */
@Service
public class UserDataExportService {

    private static final Logger LOGGER = LoggerFactory.getLogger(UserDataExportService.class);

    private final UserDataExportRepository exportRepository;
    private final AiUsageRepository usageRepository;
    private final AdminAiUsageService usageService;
    private final PythonMemoryClient memoryClient;
    private final AdminAuditWriter auditWriter;
    private final Clock clock;

    public UserDataExportService(
            UserDataExportRepository exportRepository,
            AiUsageRepository usageRepository,
            AdminAiUsageService usageService,
            PythonMemoryClient memoryClient,
            AdminAuditWriter auditWriter,
            Clock clock) {
        this.exportRepository = exportRepository;
        this.usageRepository = usageRepository;
        this.usageService = usageService;
        this.memoryClient = memoryClient;
        this.auditWriter = auditWriter;
        this.clock = clock;
    }

    public UserUsageSummary usage(
            UUID tenantId, UUID userId, String from, String to, String bucket) {
        UserDataExportRepository.UserProfile user = requireUser(tenantId, userId);
        return usageService.summarizeUser(tenantId, userId, user.username(), from, to, bucket);
    }

    public UserDataExportData export(UUID tenantId, UUID userId, UUID actorId) {
        UserDataExportRepository.UserProfile user = requireUser(tenantId, userId);
        Instant now = clock.instant();
        List<String> warnings = new ArrayList<>();
        List<UserDataExportData.MemorySnapshot> memories = new ArrayList<>();
        try {
            MemoryListData listed = memoryClient.list(tenantId, userId, TraceIdContext.currentOrCreate());
            for (MemoryItem item : listed.items()) {
                memories.add(new UserDataExportData.MemorySnapshot(item.key(), item.text(), item.createdAt()));
            }
        } catch (BusinessException ex) {
            LOGGER.warn("User export omitted memories: tenantId={}, userId={}, code={}",
                    tenantId, userId, ex.getErrorCode().code());
            warnings.add("长期记忆数据暂不可用或未启用，本次导出未包含记忆。");
        }
        UserDataExportData data = new UserDataExportData(
                now,
                tenantId,
                userId,
                user.username(),
                user.status(),
                exportRepository.findRoles(tenantId, userId),
                user.createdAt(),
                user.lastLoginAt(),
                exportRepository.findQuota(tenantId, userId).orElse(null),
                usageRepository.totalsForUser(tenantId, userId, Instant.EPOCH, now),
                exportRepository.findDocuments(tenantId, userId),
                exportRepository.findConversations(tenantId, userId),
                memories,
                warnings);
        LOGGER.info("User data exported: tenantId={}, actorId={}, userId={}, documents={}, conversations={}, memories={}, "
                        + "warnings={}",
                tenantId, actorId, userId, data.documents().size(), data.conversations().size(),
                data.memories().size(), data.warnings().size());
        // 写审计（操作人、目标用户、导出时间、条目数），替代此前仅应用日志的做法。
        try {
            auditWriter.record(
                    tenantId,
                    actorId,
                    TraceIdContext.currentOrCreate(),
                    "USER_DATA_EXPORTED",
                    "INFO",
                    java.util.Map.of(
                            "targetUserId", userId.toString(),
                            "documents", data.documents().size(),
                            "conversations", data.conversations().size(),
                            "memories", data.memories().size(),
                            "warnings", data.warnings().size(),
                            "exportedAt", now.toString()),
                    now);
        } catch (RuntimeException ex) {
            LOGGER.warn("Unable to write USER_DATA_EXPORTED audit: tenantId={}, actorId={}, userId={}",
                    tenantId, actorId, userId, ex);
        }
        return data;
    }

    private UserDataExportRepository.UserProfile requireUser(UUID tenantId, UUID userId) {
        return exportRepository.findUser(tenantId, userId)
                .orElseThrow(() -> new BusinessException(ErrorCode.USR_NOT_FOUND_001));
    }
}
