import { beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { nextTick } from 'vue';
import { mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { HttpResponse, http as mswHttp } from 'msw';
import AskView from './AskView.vue';
import { bindSessionToAuthStore } from '../stores/sessionBridge';
import { useAuthStore } from '../stores/auth';
import { useConversationsStore } from '../stores/conversations';
import {
  DEMO_CONVERSATION_ID,
  DEMO_TOKEN,
  DEMO_TRACE_ID,
  askData,
  askStreamFrames,
  askStreamMeta,
  callLog,
  citation,
  conversationListItem,
  documentListItem,
  envelope,
  messageHistoryItem,
  problem,
  sseFrame,
} from '../../tests/fixtures';
import { notAStreamResponse, sseOpenResponse, sseResponse, stubFetch } from '../../tests/sseStub';
import { server } from '../../tests/server';
import { CONTENT_WARNING_TEXT } from '../utils/display';

const INDEXED_ID = documentListItem(1).documentId;

function messageHistory() {
  return messageHistoryItem(1, 'assistant');
}

async function mountView(options: { keepDefaultSelection?: boolean } = {}) {
  const wrapper = mount(AskView, {
    global: {
      stubs: {
        RouterLink: {
          props: ['to'],
          template: '<a :href="`/documents?documentId=${to.query.documentId}`"><slot /></a>',
        },
      },
    },
  });
  const store = useConversationsStore();
  await vi.waitFor(() => expect(store.listLoaded && store.pickerLoaded).toBe(true));
  // 既有用例默认只勾选第一份；默认全选行为由专门用例覆盖。
  if (!options.keepDefaultSelection) {
    store.clearSelection();
  }
  return { wrapper, store };
}

async function openSession(wrapper: VueWrapper, index = 0): Promise<void> {
  const sessions = wrapper.findAll('.ask__session-open');
  await sessions[index]?.trigger('click');
  await vi.waitFor(() => expect(useConversationsStore().historyLoaded).toBe(true));
}

function askAnswers(overrides: Record<string, unknown>) {
  server.use(
    mswHttp.post('/api/v1/conversations/:conversationId/ask', () =>
      HttpResponse.json(envelope(askData(overrides)), { status: 201 }),
    ),
  );
}

function askFailures(status: number, code: string, detail: string, headers: Record<string, string> = {}) {
  server.use(
    mswHttp.post('/api/v1/conversations/:conversationId/ask', () =>
      HttpResponse.json(problem({ status, code, detail, instance: '/api/v1/conversations/ask' }), {
        status,
        headers: { 'Content-Type': 'application/problem+json', ...headers },
      }),
    ),
  );
}

function conflictThenSuccess() {
  let served = 0;
  server.use(
    mswHttp.post('/api/v1/conversations/:conversationId/ask', async ({ request }) => {
      callLog.askedKeys.push(request.headers.get('Idempotency-Key') ?? '');
      served += 1;
      if (served === 1) {
        return HttpResponse.json(
          problem({ status: 409, code: 'AGT-CONFLICT-001', detail: '该会话正在处理另一个问题，请稍后重试。', instance: '/x' }),
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        );
      }
      return HttpResponse.json(envelope(askData()), { status: 201 });
    }),
  );
}

describe('AskView', () => {
  let scrollIntoViewSpy: Mock;

  beforeEach(() => {
    setActivePinia(createPinia());
    bindSessionToAuthStore();
    useAuthStore().token = DEMO_TOKEN;
    // 问答页现在流式优先；默认伪造成「不是事件流」，让下面这些既有断言继续跑在同键回退的非流式通道上。
    stubFetch(() => notAStreamResponse());
    // jsdom 不实现这两个 API：滚动可达与 reduced-motion 判定都依赖它们。
    scrollIntoViewSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoViewSpy;
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false })));
  });

  it('lists sessions on entry and opens the one that was clicked', async () => {
    const { wrapper } = await mountView();
    const sessions = wrapper.findAll('.ask__session-open');
    const rows = wrapper.findAll('.ask__sessions li');

    expect(sessions).toHaveLength(2);
    expect(sessions[0]?.text()).toContain('会话 1');
    expect(rows[0]?.text()).toContain(
      new Date('2026-10-20T10:17:12Z').toLocaleString('zh-CN', { hour12: false }),
    );

    await openSession(wrapper, 1);

    expect(useConversationsStore().currentId).toBe(conversationListItem(2).conversationId);
    expect(wrapper.findAll('.ask__message')).toHaveLength(2);
    expect(wrapper.find('.ask__current').text()).toBe('当前');
  });

  it('marks history rows as 历史消息 and keeps only the fields the history contract returns', async () => {
    const { wrapper } = await mountView();
    await openSession(wrapper);

    const badge = wrapper.findAll('.governance')[0];
    expect(badge?.text()).toContain('历史消息');
    expect(badge?.text()).toContain('治理字段只在提问当次返回');
    expect(badge?.text()).toContain('消息 token 48');
    expect(badge?.text()).toContain(`trace ${DEMO_TRACE_ID}`);
    expect(badge?.text()).not.toContain('置信度');
  });

  it('creates a session through the server and clears the draft title afterwards', async () => {
    const { wrapper, store } = await mountView();
    await wrapper.get('[data-testid="title"]').setValue('线性代数复习');

    await wrapper.findAll('button').find((button) => button.text() === '新建会话')?.trigger('click');
    // 历史页是在 currentId 落地之后异步补取的，只等 currentId 会读到空消息列表。
    await vi.waitFor(() => {
      expect(store.currentId).toBe(DEMO_CONVERSATION_ID);
      expect(store.messages).toHaveLength(2);
    });
    await nextTick();

    expect(callLog.createdKeys).toHaveLength(1);
    expect((wrapper.get('[data-testid="title"]').element as HTMLInputElement).value).toBe('');
  });

  it('sends the question with only the checked documents and shows the governance badge', async () => {
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages).toHaveLength(4));

    expect(callLog.askedBodies[0]).toEqual({ question: '请解释梯度下降。', documentIds: [INDEXED_ID] });
    const badge = wrapper.findAll('.governance')[1]?.text();
    expect(badge).toContain('正常回答');
    expect(badge).toContain('置信度 0.87');
    expect(badge).toContain('token 1260');
    expect(badge).toContain('工具调用 1');
    expect(badge).toContain('轮次 2');
    expect(badge).toContain('重新检索');
    expect(badge).not.toContain('幂等重放');
    expect(wrapper.text()).toContain('片段 1');
    expect(wrapper.text()).toContain('note-1.pdf');
    expect(wrapper.text()).toContain('相关度 87.0%');
  });

  it('selects all ready documents by default and guides when nothing is selected', async () => {
    const { wrapper, store } = await mountView({ keepDefaultSelection: true });
    expect(store.selected.sort()).toEqual([
      documentListItem(1).documentId,
      documentListItem(2).documentId,
    ].sort());
    expect(wrapper.find('[data-testid="no-docs-guidance"]').exists()).toBe(false);

    await wrapper.get('[data-testid="clear-doc-selection"]').trigger('click');
    await nextTick();
    expect(store.selected).toEqual([]);
    expect(wrapper.get('[data-testid="no-docs-guidance"]').text()).toContain('还没有选择检索文档');

    await wrapper.get('[data-testid="select-all-docs"]').trigger('click');
    await nextTick();
    expect(store.selected).toHaveLength(2);
  });

  it('deletes a conversation after confirmation and removes it from the list', async () => {
    const target = conversationListItem(1).conversationId;
    server.use(
      mswHttp.delete('/api/v1/conversations/:conversationId', () => new HttpResponse(null, { status: 204 })),
    );
    const { wrapper, store } = await mountView();
    await wrapper.get(`[data-testid="delete-conversation-${target}"]`).trigger('click');
    expect(wrapper.text()).toContain('确认删除该会话及其全部消息');
    await wrapper.get(`[data-testid="confirm-delete-conversation-${target}"]`).trigger('click');
    await vi.waitFor(() => expect(store.items).toHaveLength(1));
    expect(store.items[0]?.conversationId).toBe(conversationListItem(2).conversationId);
  });

  it('hides conversation deletion with a notice when the backend lacks the endpoint', async () => {
    const target = conversationListItem(1).conversationId;
    server.use(
      mswHttp.delete('/api/v1/conversations/:conversationId', () =>
        HttpResponse.json(problem({ status: 404, code: 'COM-NOT_FOUND-001', detail: '路径不存在。' }), {
          status: 404,
          headers: { 'Content-Type': 'application/problem+json' },
        }),
      ),
    );
    const { wrapper, store } = await mountView();
    await wrapper.get(`[data-testid="delete-conversation-${target}"]`).trigger('click');
    await wrapper.get(`[data-testid="confirm-delete-conversation-${target}"]`).trigger('click');
    await vi.waitFor(() => expect(store.detail).toContain('暂不支持删除会话'));
    await nextTick();
    expect(wrapper.find('[data-testid="conversation-delete-unavailable"]').exists()).toBe(true);
    expect(wrapper.find(`[data-testid="delete-conversation-${target}"]`).exists()).toBe(false);
  });

  it('deletes a single persisted message after confirmation', async () => {
    const messageId = '00000000-0000-0000-0000-0000000000d1';
    server.use(
      mswHttp.get('/api/v1/conversations/:conversationId/messages', () =>
        HttpResponse.json(envelope({
          conversationId: DEMO_CONVERSATION_ID,
          items: [{ ...messageHistory(), messageId }],
          nextCursor: null,
          limit: 20,
        })),
      ),
      mswHttp.delete('/api/v1/conversations/:conversationId/messages/:messageId', () => new HttpResponse(null, { status: 204 })),
    );
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    expect(store.messages).toHaveLength(1);
    await wrapper.get(`[data-testid="delete-message-${messageId}"]`).trigger('click');
    await wrapper.get(`[data-testid="confirm-delete-message-${messageId}"]`).trigger('click');
    await vi.waitFor(() => expect(store.messages).toHaveLength(0));
  });

  it('renders untrusted answer, citation name and snippet as escaped text', async () => {
    askAnswers({
      answer: '<img src=x onerror=alert(1)>',
      citations: [{ ...citation(1), fileName: '<b>bold-name</b>', snippet: '<i>bold-snippet</i>' }],
    });
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('q');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages).toHaveLength(4));

    expect(wrapper.text()).toContain('<img src=x onerror=alert(1)>');
    expect(wrapper.text()).toContain('<b>bold-name</b>');
    expect(wrapper.find('img').exists()).toBe(false);
    expect(wrapper.find('b').exists()).toBe(false);
  });

  it('refuses locally before any request leaves when no session is open', async () => {
    const { wrapper } = await mountView();

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(wrapper.find('[role="alert"]').text()).toContain('请先新建或选择一个会话。'));

    expect(callLog.askedKeys).toHaveLength(0);
    expect(wrapper.find('[role="alert"]').text()).not.toContain('code');
  });

  it('offers the same-key retry only after a rejected question', async () => {
    conflictThenSuccess();
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.detail).toBe('该会话正在处理另一个问题，请稍后重试。'));
    await nextTick();

    expect(wrapper.get('[data-testid="submit"]').text()).toBe('重试同一问题');
    expect(wrapper.get('[data-testid="submit"]').attributes('disabled')).toBeUndefined();

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages).toHaveLength(4));
    // `submitting` 要等成功分支里的 `loadListFirst()` 返回才落回 false，
    // 只等 messages 长度会在列表刷新期间读到「提问中…」，因此等按钮真正回到空闲态。
    await vi.waitFor(() => expect(wrapper.get('[data-testid="submit"]').text()).toBe('提问'));

    expect(callLog.askedKeys[0]).toBe(callLog.askedKeys[1]);
  });

  it('holds the submit button for the server-suggested backoff', async () => {
    askFailures(429, 'COM-RATE_LIMIT-001', '请求过于频繁，请稍后重试。', { 'Retry-After': '30' });
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.retryAfterSeconds).toBe(30));
    await nextTick();

    expect(wrapper.get('[data-testid="submit"]').attributes('disabled')).toBeDefined();
    expect(wrapper.text()).toMatch(/限流等待 \d+ 秒。/);
    expect(wrapper.find('[role="alert"]').text()).toContain('code COM-RATE_LIMIT-001');
    wrapper.unmount();
  });

  it('loads older messages only while the history cursor is issued', async () => {
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    const older = wrapper.findAll('button').find((button) => button.text() === '加载更早的消息');
    expect(older).toBeDefined();

    await older?.trigger('click');
    await vi.waitFor(() => expect(store.messages).toHaveLength(3));

    expect(wrapper.findAll('button').some((button) => button.text() === '加载更早的消息')).toBe(false);
  });

  it('renders each chunk as it arrives and lets the user stop the generation', async () => {
    const calls = stubFetch((call) =>
      sseOpenResponse(
        [
          sseFrame('meta', askStreamMeta()),
          sseFrame('delta', { text: '梯度下降' }),
          sseFrame('delta', { text: '沿负梯度方向。' }),
        ],
        call.signal,
      ),
    );
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages.at(-1)?.content).toBe('梯度下降沿负梯度方向。'));
    await nextTick();

    expect(wrapper.get('[data-testid="submit"]').text()).toBe('生成中…');
    expect(wrapper.findAll('.ask__message').at(-1)?.text()).toContain('梯度下降沿负梯度方向。');
    expect(wrapper.find('[data-testid="stream-cursor"]').exists()).toBe(true);
    // 生成中的半行没有治理结论：既不出现徽章，也不能被标成「历史消息」。
    expect(wrapper.findAll('.governance')).toHaveLength(1);

    await wrapper.get('[data-testid="stop"]').trigger('click');
    await vi.waitFor(() => expect(store.streaming).toBe(false));
    await nextTick();

    expect(wrapper.findAll('.ask__message')).toHaveLength(2);
    expect(wrapper.find('[data-testid="stream-cursor"]').exists()).toBe(false);
    // 主动断开不是一种失败：没有告警，草稿与同一把幂等键都留着。
    expect(store.detail).toBeNull();
    expect(wrapper.get('[data-testid="submit"]').text()).toBe('重试同一问题');
    expect(calls[0]?.signal?.aborted).toBe(true);
    // 半行被清理，不构成「回答完成」：播报器保持为空。
    expect(wrapper.get('[data-testid="ask-notice"]').text()).toBe('');
  });

  it('replaces the streamed text with the server answer once the stream is done', async () => {
    stubFetch(() => sseResponse(askStreamFrames(['拼接中的半成品。'])));
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    // 治理字段只在 done 之后出现，以此判定「服务端定稿」确实落到了这一行。
    await vi.waitFor(() => expect(store.messages.at(-1)?.governance).not.toBeNull());
    await nextTick();

    const last = wrapper.findAll('.ask__message').at(-1);
    // done 是字段真源：定稿答案整体替换拼接结果，半成品不留残影。
    expect(last?.text()).toContain(askData().answer);
    expect(last?.text()).not.toContain('拼接中的半成品');
    expect(last?.text()).toContain('正常回答');
    expect(wrapper.find('[data-testid="stream-cursor"]').exists()).toBe(false);
    expect(store.question).toBe('');
    await vi.waitFor(() => expect(wrapper.get('[data-testid="submit"]').text()).toBe('提问'));
  });

  it('escapes streamed text and drops the connection when the view unmounts', async () => {
    const calls = stubFetch((call) =>
      sseOpenResponse(
        [sseFrame('meta', askStreamMeta()), sseFrame('delta', { text: '<img src=x onerror=alert(1)>' })],
        call.signal,
      ),
    );
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('q');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages.at(-1)?.content).toContain('<img'));

    expect(wrapper.text()).toContain('<img src=x onerror=alert(1)>');
    expect(wrapper.find('img').exists()).toBe(false);

    // 离开页面即断开：连接继续挂着既占服务端资源，也没有下一个视图来消费这半行。
    wrapper.unmount();
    expect(calls[0]?.signal?.aborted).toBe(true);
  });

  it('announces the finished answer once and scrolls it into view', async () => {
    const { wrapper } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() =>
      expect(wrapper.get('[data-testid="ask-notice"]').text()).toBe('回答完成，共 1 条引用。'),
    );
    expect(scrollIntoViewSpy).toHaveBeenCalled();
  });

  it('stays silent during deltas and announces only after the done frame', async () => {
    stubFetch(() => sseResponse(askStreamFrames(['拼接中的半成品。'])));
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages.at(-1)?.governance).not.toBeNull());
    await vi.waitFor(() =>
      expect(wrapper.get('[data-testid="ask-notice"]').text()).toBe('回答完成，共 1 条引用。'),
    );
  });

  it('gives the approval card an alert role and scrolls it into view', async () => {
    askAnswers({ pendingApproval: { tool: 'shell.exec', input: '{"cmd":"cleanup --path /tmp/x"}' } });
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.pendingApproval).not.toBeNull());
    await nextTick();

    const card = wrapper.get('[data-testid="approval-card"]');
    expect(card.attributes('aria-live')).toBe('assertive');
    expect(card.text()).toContain('shell.exec');
    expect(scrollIntoViewSpy).toHaveBeenCalled();
  });

  it('scrolls without animation when the user prefers reduced motion', async () => {
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true })));
    const { wrapper } = await mountView();

    await openSession(wrapper);

    expect(scrollIntoViewSpy).toHaveBeenCalledWith({ block: 'nearest', behavior: 'auto' });
  });

  it('renders a truncated stream as a failed row with inline retry, not a history badge', async () => {
    stubFetch(() => sseResponse([sseFrame('meta', askStreamMeta()), sseFrame('delta', { text: '半行。' })]));
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages.at(-1)?.failed).toBe(true));
    await nextTick();

    expect(wrapper.get('[data-testid="failed-row"]').text()).toContain('生成中断');
    expect(wrapper.find('[data-testid="failed-retry"]').exists()).toBe(true);
    expect(wrapper.text()).not.toContain('[连接中断，请重试]');
    expect(wrapper.findAll('.governance')).toHaveLength(1);
    await vi.waitFor(() =>
      expect(wrapper.get('[data-testid="ask-notice"]').text()).toBe('生成中断，可重试。'),
    );
  });

  it('clears a pending approval when the user switches conversation', async () => {
    askAnswers({ pendingApproval: { tool: 'shell.exec', input: '{"cmd":"cleanup"}' } });
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.pendingApproval).not.toBeNull());
    expect(store.pendingApproval?.conversationId).toBe(store.currentId);
    await vi.waitFor(() => expect(store.submitting).toBe(false));

    await openSession(wrapper, 1);

    expect(store.pendingApproval).toBeNull();
    expect(wrapper.find('[data-testid="approval-card"]').exists()).toBe(false);
  });

  it('switches to a waiting-for-approval hint when self-approval is rejected by distinct approver mode', async () => {
    let approved = false;
    server.use(
      mswHttp.post('/api/v1/conversations/:conversationId/ask', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        if (body.resumeApproved === true) {
          if (!approved) {
            return HttpResponse.json(
              problem({ status: 403, code: 'AGT-APPROVAL-001', detail: '高风险工具需要由管理员或被授权的审批人批准。', instance: '/x' }),
              { status: 403, headers: { 'Content-Type': 'application/problem+json' } },
            );
          }
          return HttpResponse.json(envelope(askData()), { status: 201 });
        }
        return HttpResponse.json(
          envelope(askData({ budgetStatus: 'PENDING_APPROVAL', pendingApproval: { tool: 'shell.exec', input: '{"cmd":"ls"}' } })),
          { status: 201 },
        );
      }),
    );
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请执行清理');
    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.pendingApproval).not.toBeNull());
    await nextTick();
    expect(wrapper.find('[data-testid="approval-approve"]').exists()).toBe(true);

    await wrapper.get('[data-testid="approval-approve"]').trigger('click');
    await vi.waitFor(() => expect(store.approvalRequiresDistinctApprover).toBe(true));
    await nextTick();
    expect(wrapper.find('[data-testid="approval-waiting"]').text()).toContain('等待审批');
    expect(wrapper.find('[data-testid="approval-approve"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="approval-continue"]').exists()).toBe(true);

    // 审批人批准后，发起人点「继续执行」即可用同一问题续跑。
    approved = true;
    await wrapper.get('[data-testid="approval-continue"]').trigger('click');
    await vi.waitFor(() => expect(store.pendingApproval).toBeNull());
  });

  it('hides the self-approval buttons on first pending approval when the gateway flags distinct approver mode', async () => {
    askAnswers({
      budgetStatus: 'PENDING_APPROVAL',
      pendingApproval: { tool: 'shell.exec', input: '{"cmd":"ls"}', requiresDistinctApprover: true },
    });
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请执行清理');
    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.pendingApproval).not.toBeNull());
    await nextTick();

    expect(store.approvalRequiresDistinctApprover).toBe(true);
    expect(wrapper.find('[data-testid="approval-waiting"]').text()).toContain('等待审批');
    expect(wrapper.find('[data-testid="approval-approve"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="approval-deny"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="approval-continue"]').exists()).toBe(true);
  });

  it('shows the content warning bar, highlights the cited frame and locates it on click', async () => {
    askAnswers({
      citations: [citation(1), citation(2)],
      contentWarnings: [
        {
          level: 'WARN',
          citationIndexes: [1],
          categories: ['rule_override'],
          message: '占位说明文字',
        },
      ],
    });
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages).toHaveLength(4));
    await nextTick();

    const bar = wrapper.get('[data-testid="content-warning"]');
    expect(bar.text()).toContain(CONTENT_WARNING_TEXT);
    expect(bar.text()).toContain('FRAME 01');
    const flagged = wrapper.find('.citations__frame--flagged');
    expect(flagged.exists()).toBe(true);
    const lastKey = store.messages.at(-1)?.key;
    expect(flagged.attributes('id')).toBe(`${lastKey}-citation-1`);
    expect(wrapper.get('[data-testid="citation-warning"]').text()).toContain('占位说明文字');

    scrollIntoViewSpy.mockClear();
    await wrapper.get('[data-testid="warning-citation-1"]').trigger('click');
    expect(scrollIntoViewSpy).toHaveBeenCalledWith({ block: 'nearest', behavior: 'smooth' });
  });

  it('renders no warning bar when the answer carries no content warnings', async () => {
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages).toHaveLength(4));
    await nextTick();

    expect(wrapper.find('[data-testid="content-warning"]').exists()).toBe(false);
  });

  it('shows content warnings delivered in the streaming done frame', async () => {
    stubFetch(() =>
      sseResponse(
        askStreamFrames(['片段'], {
          contentWarnings: [
            {
              level: 'STRONG',
              citationIndexes: [1],
              categories: ['fixed_output'],
              message: '占位说明文字',
            },
          ],
        }),
      ),
    );
    const { wrapper, store } = await mountView();
    await openSession(wrapper);
    await wrapper.findAll('.ask__docs input[type="checkbox"]')[0]?.setValue(true);
    await wrapper.get('[data-testid="question"]').setValue('请解释梯度下降。');

    await wrapper.get('[data-testid="submit"]').trigger('click');
    await vi.waitFor(() => expect(store.messages.at(-1)?.governance).not.toBeNull());
    await nextTick();

    const bar = wrapper.get('[data-testid="content-warning"]');
    expect(bar.classes()).toContain('content-warning--strong');
    expect(wrapper.find('.citations__frame--strong').exists()).toBe(true);
  });
});
