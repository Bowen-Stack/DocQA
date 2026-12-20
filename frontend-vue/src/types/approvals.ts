/**
 * 契约 `openapi-java.yaml` 3.2.0 高风险工具独立审批接口的逐字段镜像。
 * 审批记录不含任何凭据材料；审批人通过独立接口裁决，发起人无权批准自己的请求。
 */

/** 契约 `ToolApprovalData.status` 的内联枚举。 */
export type ToolApprovalStatus = 'PENDING' | 'APPROVED' | 'DENIED' | 'CONSUMED' | 'EXPIRED';

export const TOOL_APPROVAL_STATUSES: readonly ToolApprovalStatus[] = [
  'PENDING',
  'APPROVED',
  'DENIED',
  'CONSUMED',
  'EXPIRED',
];

/** 契约 `ToolApprovalListData.items.maxItems` 与查询参数 `limit.maximum`。 */
export const TOOL_APPROVAL_LIST_LIMIT_MAX = 100;

/** 契约 `ToolApprovalData`。 */
export interface ToolApprovalData {
  approvalId: string;
  conversationId: string;
  requesterId: string;
  traceId: string;
  question: string;
  documentIds: string[];
  toolName: string;
  toolInput: string | null;
  status: ToolApprovalStatus;
  approverId: string | null;
  decidedAt: string | null;
  createdAt: string;
}

/** 契约 `ToolApprovalListData`；审批记录按 pending 默认过滤，不分页。 */
export interface ToolApprovalListData {
  items: ToolApprovalData[];
  limit: number;
}

/** 契约 `ToolApprovalDecisionRequest`。 */
export interface ToolApprovalDecisionRequest {
  approved: boolean;
}
