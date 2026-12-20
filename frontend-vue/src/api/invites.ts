import type {
  CreateInviteCodeRequest,
  InviteCodeCreatedData,
  InviteCodeData,
  InviteCodeListData,
} from '../types/users';
import { get, post } from './http';

/**
 * 邀请码管理面的唯一出口（契约 3.1.0 的 Users tag，ADMIN 专用）。
 *
 * 与其余管理面写入一致，契约不声明幂等头：生成每次都要产生新码，
 * 不能把一次性明文写入幂等结果；吊销按值幂等。共享拦截器仍会给非 GET 补随机键，
 * 服务端不消费它。
 */
export interface InviteCodeListQuery {
  cursor?: string;
  limit?: number;
}

export function listInviteCodes(query: InviteCodeListQuery): Promise<InviteCodeListData> {
  return get<InviteCodeListData>('/admin/invite-codes', {
    cursor: query.cursor,
    limit: query.limit,
  });
}

/** 返回的一次性明文 `code` 只存在本响应里；调用方必须立即展示并提醒用户复制。 */
export function createInviteCode(request: CreateInviteCodeRequest): Promise<InviteCodeCreatedData> {
  return post<InviteCodeCreatedData>('/admin/invite-codes', request);
}

export function revokeInviteCode(inviteCodeId: string): Promise<InviteCodeData> {
  return post<InviteCodeData>(`/admin/invite-codes/${encodeURIComponent(inviteCodeId)}/revoke`);
}