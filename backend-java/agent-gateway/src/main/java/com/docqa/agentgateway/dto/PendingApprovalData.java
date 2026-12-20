package com.docqa.agentgateway.dto;

/**
 * 问答响应里挂起的高风险工具调用。
 *
 * <p>{@code requiresDistinctApprover} 是向后兼容的可选字段：为 {@code true} 时表示当前处于
 * 独立审批人模式，发起人不能自行批准，必须由其他管理员或被授权审批人在「审批」页处理；
 * 关闭该模式或旧版本响应时为 {@code null}（前端按 false 处理）。
 */
public record PendingApprovalData(String tool, String input, Boolean requiresDistinctApprover) {

    /** 兼容旧调用：不携带独立审批人标记。 */
    public PendingApprovalData(String tool, String input) {
        this(tool, input, null);
    }
}