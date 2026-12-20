package com.docqa.adminservice.repository;

import com.docqa.adminservice.dto.UsageDayPoint;
import com.docqa.adminservice.dto.UsageStatusCount;
import com.docqa.adminservice.dto.UsageTopUser;
import com.docqa.adminservice.dto.UsageTotals;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

/** 管理面用量聚合的只读仓库，数据源是 `agent_execution` 的终态快照。 */
public interface AiUsageRepository {

    UsageTotals totals(UUID tenantId, Instant from, Instant to);

    List<UsageDayPoint> byDay(UUID tenantId, Instant from, Instant to);

    List<UsageStatusCount> byStatus(UUID tenantId, Instant from, Instant to);

    List<UsageTopUser> topUsers(UUID tenantId, Instant from, Instant to, int limit);

    UsageTotals totalsForUser(UUID tenantId, UUID userId, Instant from, Instant to);

    List<UsageDayPoint> byDayForUser(UUID tenantId, UUID userId, Instant from, Instant to);

    List<UsageStatusCount> byStatusForUser(UUID tenantId, UUID userId, Instant from, Instant to);
}
