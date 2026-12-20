package com.docqa.agentgateway.service;

import java.time.LocalDate;
import java.util.UUID;

public interface QuotaUsageStore {

    /**
     * 原子「检查 + 预占」：问答次数自增 1，token 维度同时预占 {@code reservedTokens}。
     * 任一已达上限（含在途预占与辅助成本）返回 false，且不做任何自增。
     * 上限为 null 表示该维度不设上限，仅累计。
     */
    boolean tryReserve(
            UUID userId,
            LocalDate day,
            Long questionLimit,
            Long tokenLimit,
            long reservedTokens,
            boolean auxiliaryCounted);

    /** 成功结算：预占转为真实生成 token，并记录重排等辅助 token。 */
    void settle(UUID userId, LocalDate day, long reservedTokens, long actualTokens, long rerankTokens);

    /** 释放预占；{@code refundQuestion} 为 true 时同时退还准入时的 1 次问答计数。 */
    void release(UUID userId, LocalDate day, long reservedTokens, boolean refundQuestion);
}
