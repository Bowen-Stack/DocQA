import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { HttpResponse, http as mswHttp } from 'msw';

import AdminInviteCodesView from './AdminInviteCodesView.vue';
import { bindSessionToAuthStore } from '../../stores/sessionBridge';
import { useAdminInviteCodesStore } from '../../stores/adminInviteCodes';
import { useAuthStore } from '../../stores/auth';
import {
  DEMO_TOKEN,
  callLog,
  inviteCodeRow,
  inviteStubState,
  problem,
} from '../../../tests/fixtures';
import { server } from '../../../tests/server';
import { EMPTY_STATE_TEXT } from '../../utils/display';

type ViewWrapper = ReturnType<typeof mount>;

let mounted: ViewWrapper | null = null;

async function mountView() {
  const wrapper = mount(AdminInviteCodesView);
  mounted = wrapper;
  await vi.waitFor(() => expect(useAdminInviteCodesStore().loaded).toBe(true));
  return wrapper;
}

function dataRows(view: ViewWrapper) {
  return view
    .findAll('tbody tr')
    .filter((row) => !row.classes().includes('invite-table__expanded'));
}

function cells(view: ViewWrapper, index: number) {
  return dataRows(view)[index]?.findAll('td') ?? [];
}

function buttonInRow(view: ViewWrapper, index: number, label: string) {
  return cells(view, index)[7]
    ?.findAll('button')
    .find((button) => button.text() === label);
}

function byLabel(view: ViewWrapper, label: string) {
  return view.findAll('button').find((button) => button.text() === label);
}

describe('AdminInviteCodesView', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    bindSessionToAuthStore();
    useAuthStore().token = DEMO_TOKEN;
  });

  afterEach(() => {
    mounted?.unmount();
    mounted = null;
  });

  it('lists masked invite codes with role, usage, status and creator', async () => {
    const view = await mountView();

    expect(view.find('table caption').text()).toContain('明文不在这里出现');
    expect(dataRows(view)).toHaveLength(2);
    expect(cells(view, 0)[0]?.text()).toBe('INV-abcdef01********');
    expect(cells(view, 0)[1]?.text()).toBe('普通用户');
    expect(cells(view, 0)[2]?.text()).toBe('1 / 3');
    expect(cells(view, 0)[3]?.text()).toBe('可用');
    expect(cells(view, 1)[3]?.text()).toBe('已吊销');
    expect(cells(view, 0)[5]?.text()).toContain('00000000-0000-0000-0000-000000000001');
    expect(view.text()).not.toMatch(/INV-[A-Za-z0-9]{24,}/);
  });

  it('shows the registered empty state when there are no invite codes', async () => {
    inviteStubState.rows = [];
    const view = await mountView();

    expect(view.text()).toContain(EMPTY_STATE_TEXT.inviteCodesNone);
    expect(view.find('table').exists()).toBe(false);
  });

  it('generates an invite code with the chosen role, uses and validity, then copies it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    const view = await mountView();

    await view.find('select[name="role"]').setValue('ADMIN');
    await view.find('input[name="maxUses"]').setValue('5');
    await view.find('select[name="validDays"]').setValue('30');
    const before = Date.now();
    await byLabel(view, '生成邀请码')!.trigger('click');
    await vi.waitFor(() => expect(view.find('[data-testid="new-invite-code"]').exists()).toBe(true));

    const write = callLog.inviteOps.find((entry) => entry.method === 'POST');
    expect(write?.path).toBe('/api/v1/admin/invite-codes');
    expect(write?.body).toMatchObject({ role: 'ADMIN', maxUses: 5 });
    const expiresAt = Date.parse((write?.body as { expiresAt: string }).expiresAt);
    expect(expiresAt).toBeGreaterThanOrEqual(before + 30 * 24 * 60 * 60 * 1000 - 1000);

    const created = view.get('[data-testid="new-invite-code"]');
    const plaintext = created.find('code').text();
    expect(plaintext).toMatch(/^INV-testcode/);
    // 列表行只显示打码前缀，不重复回显新生成的明文。
    expect(dataRows(view)[0]?.findAll('td')[0]?.text()).not.toBe(plaintext);
    expect(dataRows(view)[0]?.findAll('td')[0]?.text()).toContain('********');

    await byLabel(view, '复制邀请码')!.trigger('click');
    await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith(plaintext));
    expect(view.find('[role="status"]').text()).toContain('已复制');
  });

  it('rejects an out-of-range maxUses before sending the request', async () => {
    const view = await mountView();

    await view.find('input[name="maxUses"]').setValue('0');
    expect(view.find('.field-error').text()).toContain('1–1000');
    const button = byLabel(view, '生成邀请码');
    expect(button?.attributes('disabled')).toBeDefined();
    await button?.trigger('click');
    await flushPromises();

    expect(callLog.inviteOps.filter((entry) => entry.method === 'POST')).toEqual([]);
  });

  it('revokes through a two-step confirm and replaces the row with the server response', async () => {
    const view = await mountView();

    await buttonInRow(view, 0, '吊销')!.trigger('click');
    expect(view.find('.admin-confirm').text()).toContain('确认吊销邀请码 INV-abcdef01********');
    const confirm = view.findAll('.admin-confirm button').find((button) => button.text() === '确认吊销');
    await confirm!.trigger('click');
    await vi.waitFor(() => expect(callLog.inviteOps.find((entry) => entry.path.endsWith('/revoke'))).toBeDefined());

    const revokeCall = callLog.inviteOps.find((entry) => entry.path.endsWith('/revoke'));
    expect(revokeCall?.method).toBe('POST');
    expect(revokeCall?.path).toBe(`/api/v1/admin/invite-codes/${inviteCodeRow(1).inviteCodeId}/revoke`);
    await vi.waitFor(() => expect(cells(view, 0)[3]?.text()).toBe('已吊销'));
    expect(view.find('[role="status"]').text()).toContain('已吊销邀请码');
  });

  it('surfaces backend creation errors instead of inventing a code', async () => {
    server.use(
      mswHttp.post('/api/v1/admin/invite-codes', () =>
        HttpResponse.json(
          problem({
            status: 400,
            code: 'COM-VALIDATION-001',
            detail: '过期时刻必须晚于当前时间。',
            instance: '/api/v1/admin/invite-codes',
          }),
          { status: 400, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    const view = await mountView();

    await byLabel(view, '生成邀请码')!.trigger('click');
    await vi.waitFor(() => expect(view.find('[role="alert"]').exists()).toBe(true));
    expect(view.find('[role="alert"]').text()).toContain('过期时刻必须晚于当前时间。');
    expect(view.find('[data-testid="new-invite-code"]').exists()).toBe(false);
  });

  it('keeps list failures visible and does not render an empty table', async () => {
    inviteStubState.failList = true;
    const view = await mountView();

    await vi.waitFor(() => expect(view.find('[role="alert"]').exists()).toBe(true));
    expect(view.find('[role="alert"]').text()).toContain('服务暂不可用');
    expect(view.find('table').exists()).toBe(false);
  });
});