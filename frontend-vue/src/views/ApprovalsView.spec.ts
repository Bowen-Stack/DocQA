import { beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { HttpResponse, http as mswHttp } from 'msw';

import ApprovalsView from './ApprovalsView.vue';
import { bindSessionToAuthStore } from '../stores/sessionBridge';
import { useAuthStore } from '../stores/auth';
import { DEMO_CONVERSATION_ID, DEMO_TOKEN, DEMO_TRACE_ID, DEMO_USER_ID, envelope, problem } from '../../tests/fixtures';
import { server } from '../../tests/server';

const APPROVAL_ID = 'aaaaaaaa-0000-0000-0000-000000000001';
const REQUESTER_ID = '00000000-0000-0000-0000-000000000009';

function approval(overrides: Record<string, unknown> = {}) {
  return {
    approvalId: APPROVAL_ID,
    conversationId: DEMO_CONVERSATION_ID,
    requesterId: REQUESTER_ID,
    traceId: DEMO_TRACE_ID,
    question: '删除这份文档',
    documentIds: [],
    toolName: 'mcp__files__delete',
    toolInput: '{"id":"doc-1"}',
    status: 'PENDING',
    approverId: null,
    decidedAt: null,
    createdAt: '2026-12-20T10:00:00Z',
    ...overrides,
  };
}

async function mountView() {
  const wrapper = mount(ApprovalsView);
  await vi.waitFor(() => expect(wrapper.text()).toContain('mcp__files__delete'));
  return wrapper;
}

describe('ApprovalsView', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    bindSessionToAuthStore();
    useAuthStore().token = DEMO_TOKEN;
    useAuthStore().roles = ['ADMIN'];
  });

  it('lists pending approvals and sends an explicit approve decision', async () => {
    const decisions: unknown[] = [];
    const searches: string[] = [];
    server.use(
      mswHttp.get('/api/v1/approvals', ({ request }) => {
        searches.push(new URL(request.url).search);
        return HttpResponse.json(envelope({ items: [approval()], limit: 50 }));
      }),
      mswHttp.post('/api/v1/approvals/:approvalId/decision', async ({ request, params }) => {
        const body = (await request.json()) as { approved: boolean };
        decisions.push({ id: params.approvalId, body });
        return HttpResponse.json(
          envelope(approval({ status: body.approved ? 'APPROVED' : 'DENIED', approverId: DEMO_USER_ID, decidedAt: '2026-12-20T10:05:00Z' })),
        );
      }),
    );
    const wrapper = await mountView();
    expect(searches[0]).toBe('?status=PENDING&limit=50');
    expect(wrapper.text()).toContain('删除这份文档');
    expect(wrapper.text()).toContain('待审批');

    await wrapper.get(`[data-testid="approve-${APPROVAL_ID}"]`).trigger('click');
    await vi.waitFor(() => expect(wrapper.get('[data-testid="approval-notice"]').text()).toContain('已批准'));
    expect(decisions).toEqual([{ id: APPROVAL_ID, body: { approved: true } }]);
  });

  it('sends a deny decision', async () => {
    const decisions: unknown[] = [];
    server.use(
      mswHttp.get('/api/v1/approvals', () => HttpResponse.json(envelope({ items: [approval()], limit: 50 }))),
      mswHttp.post('/api/v1/approvals/:approvalId/decision', async ({ request }) => {
        decisions.push(await request.json());
        return HttpResponse.json(envelope(approval({ status: 'DENIED', approverId: DEMO_USER_ID })));
      }),
    );
    const wrapper = await mountView();
    await wrapper.get(`[data-testid="deny-${APPROVAL_ID}"]`).trigger('click');
    await vi.waitFor(() => expect(wrapper.get('[data-testid="approval-notice"]').text()).toContain('已拒绝'));
    expect(decisions).toEqual([{ approved: false }]);
  });

  it('shows the server permission detail when the caller is not an approver', async () => {
    server.use(
      mswHttp.get('/api/v1/approvals', () =>
        HttpResponse.json(
          problem({ status: 403, code: 'USR-FORBIDDEN-001', detail: '需要管理员或被授权审批人权限。', instance: '/api/v1/approvals' }),
          { status: 403, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    const wrapper = mount(ApprovalsView);
    await vi.waitFor(() => expect(wrapper.find('[role="alert"]').text()).toContain('需要管理员或被授权审批人权限'));
    expect(wrapper.text()).toContain('当前状态下没有审批记录');
  });
});
