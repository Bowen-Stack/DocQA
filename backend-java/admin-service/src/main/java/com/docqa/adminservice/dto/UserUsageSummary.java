package com.docqa.adminservice.dto;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

/** 单个用户在时间窗内的 AI 用量汇总（管理面按用户查看）。 */
public record UserUsageSummary(
        UUID userId,
        String username,
        Instant from,
        Instant to,
        String bucket,
        UsageTotals totals,
        List<UsageDayPoint> byDay,
        List<UsageStatusCount> byStatus) {

    public UserUsageSummary {
        byDay = byDay == null ? List.of() : List.copyOf(byDay);
        byStatus = byStatus == null ? List.of() : List.copyOf(byStatus);
    }
}
