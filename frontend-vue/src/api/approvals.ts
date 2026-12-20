import type {
  ToolApprovalData,
  ToolApprovalDecisionRequest,
  ToolApprovalListData,
  ToolApprovalStatus,
} from '../types/approvals';
import { get, post } from './http';

/** 契约 3.2.0 高风险工具独立审批接口。 */
export interface ToolApprovalQuery {
  status?: ToolApprovalStatus;
  limit?: number;
}

export function listToolApprovals(query: ToolApprovalQuery = {}): Promise<ToolApprovalListData> {
  return get<ToolApprovalListData>('/approvals', { status: query.status, limit: query.limit });
}

export function decideToolApproval(approvalId: string, approved: boolean): Promise<ToolApprovalData> {
  const body: ToolApprovalDecisionRequest = { approved };
  return post<ToolApprovalData>(`/approvals/${encodeURIComponent(approvalId)}/decision`, body);
}
