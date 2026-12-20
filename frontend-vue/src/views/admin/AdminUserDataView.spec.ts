import { beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { HttpResponse, http as mswHttp } from 'msw';

import AdminUserDataView from './AdminUserDataView.vue';
import { bindSessionToAuthStore } from '../../stores/sessionBridge';
import { useAuthStore } from '../../stores/auth';
import { DEMO_TOKEN, DEMO_USER_ID, envelope, problem } from '../../../tests/fixtures';
import { server } from '../../../tests/server';

const TARGET = '00000000-0000-0000-0000-0000000000b1';

function usage() {
  return {
    userId: TARGET,
    username: 'zhang.wei',
    from: '2026-12-14T00:00:00Z',
    to: '2026-12-20T00:00:00Z',
    bucket: 'day',
    totals: {
      questions: 12,
      success: 10,
      budgetExhausted: 1,
      failed: 1,
      tokens: 3456,
      toolCalls: 3,
      rounds: 20,
      cacheHits: 2,
      avgLatencyMs: 512,
    },
    byDay: [{ date: '2026-12-20', questions: 4, tokens: 1200, failed: 0 }],
    byStatus: [{ status: 'SUCCESS', count: 10 }],
  };
}

function exportData() {
  return {
    exportedAt: '2026-12-20T10:00:00Z',
    tenantId: DEMO_USER_ID,
    userId: TARGET,
    username: 'zhang.wei',
    status: 'ACTIVE',
    roles: ['USER'],
    createdAt: '2026-12-01T00:00:00Z',
    lastLoginAt: null,
    quota: null,
    usage: usage().totals,
    documents: [{ documentId: 'd1' }],
    conversations: [{ conversationId: 'c1' }],
    memories: [],
    warnings: ['长期记忆服务不可用，已跳过记忆导出。'],
  };
}

describe('AdminUserDataView', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    bindSessionToAuthStore();
    useAuthStore().token = DEMO_TOKEN;
    useAuthStore().roles = ['ADMIN'];
  });

  it('queries per-user usage and renders totals, days and statuses', async () => {
    const searches: string[] = [];
    server.use(
      mswHttp.get('/api/v1/admin/users/:userId/usage', ({ request }) => {
        searches.push(new URL(request.url).search);
        return HttpResponse.json(envelope(usage()));
      }),
    );
    const view = mount(AdminUserDataView);
    await view.get('[data-testid="user-data-user-id"]').setValue(TARGET);
    await view.get('[data-testid="user-usage-load"]').trigger('click');
    await vi.waitFor(() => expect(view.find('[data-testid="user-usage-result"]').exists()).toBe(true));
    expect(searches[0]).toBe('?bucket=day');
    const text = view.get('[data-testid="user-usage-result"]').text();
    expect(text).toContain('zhang.wei');
    expect(text).toContain('12');
    expect(text).toContain('3,456');
    expect(text).toContain('2026-12-20');
    expect(text).toContain('成功 10 次');
  });

  it('exports user data and shows warning and download entry', async () => {
    server.use(
      mswHttp.get('/api/v1/admin/users/:userId/export', () => HttpResponse.json(envelope(exportData()))),
    );
    const view = mount(AdminUserDataView);
    await view.get('[data-testid="user-data-user-id"]').setValue(TARGET);
    await view.get('[data-testid="user-export-load"]').trigger('click');
    await vi.waitFor(() => expect(view.find('[data-testid="user-export-result"]').exists()).toBe(true));
    const text = view.get('[data-testid="user-export-result"]').text();
    expect(text).toContain('文档 1 份');
    expect(text).toContain('会话 1 个');
    expect(text).toContain('长期记忆服务不可用');
    expect(view.find('[data-testid="user-export-download"]').exists()).toBe(true);
  });

  it('validates the user id locally and reports server errors', async () => {
    const view = mount(AdminUserDataView);
    await view.get('[data-testid="user-data-user-id"]').setValue('not-a-uuid');
    await view.get('[data-testid="user-usage-load"]').trigger('click');
    expect(view.text()).toContain('用户 ID 必须是 UUID');

    server.use(
      mswHttp.get('/api/v1/admin/users/:userId/usage', () =>
        HttpResponse.json(
          problem({ status: 404, code: 'USR-NOT_FOUND-001', detail: '用户不存在。', instance: '/api/v1/admin/users/x/usage' }),
          { status: 404, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    await view.get('[data-testid="user-data-user-id"]').setValue(TARGET);
    await view.get('[data-testid="user-usage-load"]').trigger('click');
    await vi.waitFor(() => expect(view.find('[role="alert"]').text()).toContain('用户不存在。'));
  });
});
