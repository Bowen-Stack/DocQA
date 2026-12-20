import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { HttpResponse, http as mswHttp } from 'msw';

import AdminReindexView from './AdminReindexView.vue';
import { bindSessionToAuthStore } from '../../stores/sessionBridge';
import { useAuthStore } from '../../stores/auth';
import { DEMO_TOKEN, DEMO_USER_ID, envelope, problem } from '../../../tests/fixtures';
import { server } from '../../../tests/server';

const JOB_ID = 'bbbbbbbb-0000-0000-0000-000000000001';
const DOC_ID = '00000000-0000-0000-0000-0000000000a1';

function job(overrides: Record<string, unknown> = {}) {
  return {
    jobId: JOB_ID,
    tenantId: DEMO_USER_ID,
    documentIds: [DOC_ID],
    sourceTable: 'old_table',
    targetTable: 'new_table',
    embeddingModel: 'text-embedding-v3',
    status: 'RUNNING',
    totalDocuments: 4,
    processedDocuments: 2,
    failedDocuments: 0,
    totalChunks: 10,
    processedChunks: 5,
    attempt: 1,
    cancelRequested: false,
    errorMessage: null,
    createdAt: '2026-12-20T10:00:00Z',
    startedAt: '2026-12-20T10:00:01Z',
    finishedAt: null,
    updatedAt: '2026-12-20T10:00:02Z',
    ...overrides,
  };
}

let wrapper: VueWrapper | null = null;

async function mountView() {
  wrapper = mount(AdminReindexView);
  await vi.waitFor(() => expect(wrapper?.find('[data-testid="reindex-submit"]').exists()).toBe(true));
  await vi.waitFor(() => expect(wrapper?.text()).toContain('每次最多读取'));
  await vi.waitFor(() => expect(wrapper?.text()).not.toContain('读取中…'));
  return wrapper;
}

describe('AdminReindexView', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    bindSessionToAuthStore();
    useAuthStore().token = DEMO_TOKEN;
    useAuthStore().roles = ['ADMIN'];
  });

  afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
  });

  it('submits only the fields the contract accepts and shows progress', async () => {
    const bodies: unknown[] = [];
    let current = job({ status: 'PENDING', processedDocuments: 0, processedChunks: 0 });
    server.use(
      mswHttp.get('/api/v1/admin/ai/reindex/jobs', () => HttpResponse.json(envelope({ items: [current], limit: 50 }))),
      mswHttp.post('/api/v1/admin/ai/reindex/jobs', async ({ request }) => {
        bodies.push(await request.json());
        current = job();
        return HttpResponse.json(envelope(current), { status: 201 });
      }),
    );
    const view = await mountView();
    await vi.waitFor(() => expect(view.text()).toContain('old_table'));
    await view.get('[data-testid="reindex-document-ids"]').setValue(DOC_ID);
    await view.get('[data-testid="reindex-source-table"]').setValue('old_table');
    await view.get('[data-testid="reindex-target-table"]').setValue('new_table');
    await view.findAll('form')[0]?.trigger('submit');

    await vi.waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toEqual({
      documentIds: [DOC_ID],
      sourceTable: 'old_table',
      targetTable: 'new_table',
    });
    await vi.waitFor(() => expect(view.text()).toContain('50%'));
    expect(view.text()).toContain('文档 2/4');
    expect(view.text()).toContain('分块 5/10');
  });

  it('rejects an invalid document id or table name before any request leaves', async () => {
    const writes: unknown[] = [];
    server.use(
      mswHttp.get('/api/v1/admin/ai/reindex/jobs', () => HttpResponse.json(envelope({ items: [], limit: 50 }))),
      mswHttp.post('/api/v1/admin/ai/reindex/jobs', async ({ request }) => {
        writes.push(await request.json());
        return HttpResponse.json(envelope(job()), { status: 201 });
      }),
    );
    const view = await mountView();
    await view.get('[data-testid="reindex-document-ids"]').setValue('not-a-uuid');
    await view.findAll('form')[0]?.trigger('submit');
    expect(view.get('[data-testid="reindex-form-error"]').text()).toContain('文档 ID 必须是 UUID');

    await view.get('[data-testid="reindex-document-ids"]').setValue('');
    await view.get('[data-testid="reindex-target-table"]').setValue('Bad-Table');
    await view.findAll('form')[0]?.trigger('submit');
    expect(view.get('[data-testid="reindex-form-error"]').text()).toContain('目标向量表名');
    expect(writes).toEqual([]);
  });

  it('supports cancel and retry actions and surfaces server failures', async () => {
    const paths: string[] = [];
    let current = job();
    server.use(
      mswHttp.get('/api/v1/admin/ai/reindex/jobs', () => HttpResponse.json(envelope({ items: [current], limit: 50 }))),
      mswHttp.post('/api/v1/admin/ai/reindex/jobs/:jobId/cancel', ({ request }) => {
        paths.push(new URL(request.url).pathname);
        current = job({ status: 'CANCELED', cancelRequested: true });
        return HttpResponse.json(envelope(current));
      }),
      mswHttp.post('/api/v1/admin/ai/reindex/jobs/:jobId/retry', ({ request }) => {
        paths.push(new URL(request.url).pathname);
        current = job({ status: 'PENDING', attempt: 2, cancelRequested: false });
        return HttpResponse.json(envelope(current));
      }),
    );
    const view = await mountView();
    await view.get(`[data-testid="reindex-cancel-${JOB_ID}"]`).trigger('click');
    await vi.waitFor(() => expect(view.text()).toContain('已取消'));
    await view.get(`[data-testid="reindex-retry-${JOB_ID}"]`).trigger('click');
    await vi.waitFor(() => expect(view.text()).toContain('第 2 次尝试'));
    expect(paths).toEqual([
      `/api/v1/admin/ai/reindex/jobs/${JOB_ID}/cancel`,
      `/api/v1/admin/ai/reindex/jobs/${JOB_ID}/retry`,
    ]);

    server.use(
      mswHttp.get('/api/v1/admin/ai/reindex/jobs', () =>
        HttpResponse.json(
          problem({ status: 503, code: 'AGT-UPSTREAM-001', detail: '数据面暂不可用。', instance: '/api/v1/admin/ai/reindex/jobs' }),
          { status: 503, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    await view.findAll('button').find((button) => button.text() === '刷新进度')?.trigger('click');
    await vi.waitFor(() => expect(view.find('[role="alert"]').text()).toContain('数据面暂不可用'));
  });
});
