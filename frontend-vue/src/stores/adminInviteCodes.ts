import { defineStore } from 'pinia';
import { createInviteCode, listInviteCodes, revokeInviteCode } from '../api/invites';
import type { CreateInviteCodeRequest, InviteCodeCreatedData, InviteCodeData } from '../types/users';
import {
  clearFailureFields,
  isStaleCursor,
  makeApplyFailure,
  PAGE_LIMIT,
  type FailureFields,
} from './failureFields';

const applyFailure = makeApplyFailure('邀请码列表加载失败，请稍后重试。');

export interface AdminInviteCodesState extends FailureFields {
  items: InviteCodeData[];
  nextCursor: string | null;
  loading: boolean;
  loaded: boolean;
  submitting: boolean;
  /** 最近一次生成的明文邀请码；只保留在内存中，刷新页面即消失。 */
  lastCreated: InviteCodeCreatedData | null;
}

function itemFromCreated(created: InviteCodeCreatedData): InviteCodeData {
  return {
    inviteCodeId: created.inviteCodeId,
    maskedCode: created.maskedCode,
    role: created.role,
    maxUses: created.maxUses,
    usedCount: created.usedCount,
    status: created.status,
    expiresAt: created.expiresAt,
    createdBy: created.createdBy,
    createdAt: created.createdAt,
    revokedAt: created.revokedAt,
  };
}

export const useAdminInviteCodesStore = defineStore('adminInviteCodes', {
  state: (): AdminInviteCodesState => ({
    items: [],
    nextCursor: null,
    loading: false,
    loaded: false,
    submitting: false,
    lastCreated: null,
    detail: null,
    code: null,
    traceId: null,
  }),

  getters: {
    canLoadMore: (state): boolean => !state.loading && state.nextCursor !== null,
  },

  actions: {
    clearFailure(): void {
      clearFailureFields(this);
    },

    async loadFirst(): Promise<void> {
      if (this.loading) {
        return;
      }
      await this.fetchFirstPage();
    },

    async fetchFirstPage(): Promise<void> {
      this.loading = true;
      try {
        const data = await listInviteCodes({ limit: PAGE_LIMIT });
        this.items = data.items;
        this.nextCursor = data.nextCursor;
        this.clearFailure();
      } catch (error) {
        applyFailure(this, error);
      } finally {
        this.loading = false;
        this.loaded = true;
      }
    },

    async loadMore(): Promise<void> {
      const cursor = this.nextCursor;
      if (!this.canLoadMore || cursor === null) {
        return;
      }
      this.loading = true;
      try {
        const data = await listInviteCodes({ limit: PAGE_LIMIT, cursor });
        this.items = [...this.items, ...data.items];
        this.nextCursor = data.nextCursor;
        this.clearFailure();
      } catch (error) {
        if (isStaleCursor(error)) {
          this.nextCursor = null;
          this.loading = false;
          await this.fetchFirstPage();
          this.detail = '邀请码翻页游标已失效，列表已回到第一页。';
          return;
        }
        applyFailure(this, error);
      } finally {
        this.loading = false;
      }
    },

    async create(request: CreateInviteCodeRequest): Promise<boolean> {
      if (this.submitting) {
        return false;
      }
      this.submitting = true;
      this.clearFailure();
      try {
        const created = await createInviteCode(request);
        this.lastCreated = created;
        // 新行按 created_at DESC 必在最前；若此前尚未加载列表，只保留本次明文，列表由页面加载补齐。
        if (this.loaded) {
          this.items = [itemFromCreated(created), ...this.items];
        }
        this.clearFailure();
        return true;
      } catch (error) {
        applyFailure(this, error);
        return false;
      } finally {
        this.submitting = false;
      }
    },

    async revoke(inviteCodeId: string): Promise<boolean> {
      if (this.submitting) {
        return false;
      }
      this.submitting = true;
      this.clearFailure();
      try {
        const updated = await revokeInviteCode(inviteCodeId);
        this.items = this.items.map((item) => (item.inviteCodeId === updated.inviteCodeId ? updated : item));
        if (this.lastCreated !== null && this.lastCreated.inviteCodeId === updated.inviteCodeId) {
          this.lastCreated = {
            ...this.lastCreated,
            status: updated.status,
            usedCount: updated.usedCount,
            revokedAt: updated.revokedAt,
          };
        }
        this.clearFailure();
        return true;
      } catch (error) {
        applyFailure(this, error);
        return false;
      } finally {
        this.submitting = false;
      }
    },

  },
});