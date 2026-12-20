<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import CitationList from '../components/CitationList.vue';
import ContentWarningBar from '../components/ContentWarningBar.vue';
import GovernanceBadge from '../components/GovernanceBadge.vue';
import AppAlert from '../components/ui/AppAlert.vue';
import BaseButton from '../components/ui/BaseButton.vue';
import BaseCard from '../components/ui/BaseCard.vue';
import BaseField from '../components/ui/BaseField.vue';
import EmptyState from '../components/ui/EmptyState.vue';
import SkeletonBlock from '../components/ui/SkeletonBlock.vue';
import { useRetryWindow } from '../composables/useRetryWindow';
import { useConversationsStore } from '../stores/conversations';
import { DOCUMENT_IDS_MAX, QUESTION_MAX_LENGTH, TITLE_MAX_LENGTH } from '../types/conversations';
import { EMPTY_STATE_TEXT, ROLE_LABELS, askDoneNotice, formatDateTime } from '../utils/display';

const conversations = useConversationsStore();

/** 限流等待秒数只活在视图层：store 保存的是服务端的 `Retry-After`，本地时钟不进 store。 */
const { secondsLeft, waiting } = useRetryWindow(() => conversations.retryAfterSeconds);

const messagesRef = ref<HTMLOListElement | null>(null);
const approvalRef = ref<HTMLDivElement | null>(null);
/** 删除会话/单条消息的二次确认（就地展开，不引入浏览器原生对话框）。 */
const pendingDeleteSessionId = ref<string | null>(null);
const pendingDeleteMessageKey = ref<string | null>(null);
/** 只在 done 后更新的一次性播报；流式 delta 不进这里，读屏不会被半行刷屏。 */
const notice = ref('');
let lastNoticedKey: string | null = null;

function scrollIntoView(element: Element | null | undefined): void {
  const behavior = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
  element?.scrollIntoView({ block: 'nearest', behavior });
}

/** 告警条里的引用序号点击后定位到当前消息引用区里的对应片段。 */
function locateCitation(rowKey: string, citationIndex: number): void {
  const anchorId = `${rowKey}-citation-${citationIndex}`;
  const target =
    document.getElementById(anchorId) ?? messagesRef.value?.querySelector(`[id="${anchorId}"]`) ?? null;
  scrollIntoView(target);
  if (target instanceof HTMLElement) {
    target.focus();
  }
}

// 新行落在列表尾部才滚动（提问落地 / 流式 meta）；「加载更早的消息」是头部 prepend，尾行键不变，不打断阅读。
watch(
  () => [conversations.messages.length, conversations.messages.at(-1)?.key] as const,
  async ([length, tailKey], [prevLength, prevTailKey]) => {
    if (length > prevLength && tailKey !== prevTailKey) {
      await nextTick();
      scrollIntoView(messagesRef.value?.lastElementChild);
    }
  },
);

// 生成/提问结束且定稿行落地：一次性播报结论与引用数，并把定稿行带进视口。
// 主动断开与失败不播报：断开时半行已被清理，失败行没有治理结论，两者都不构成「回答完成」。
watch(
  () => conversations.streaming || conversations.submitting,
  async (busy, wasBusy) => {
    if (!wasBusy || busy) {
      return;
    }
    await nextTick();
    const last = conversations.messages.at(-1);
    if (last?.role !== 'assistant' || last.key === lastNoticedKey) {
      return;
    }
    if (last.failed) {
      lastNoticedKey = last.key;
      notice.value = '生成中断，可重试。';
      scrollIntoView(messagesRef.value?.lastElementChild);
      return;
    }
    if (last.governance !== null) {
      lastNoticedKey = last.key;
      notice.value = askDoneNotice(last.governance.citations.length);
      scrollIntoView(messagesRef.value?.lastElementChild);
    }
  },
);

// 审批是高风险人在回路：挂起即滚动到卡并把焦点移到批准按钮；aria-live="assertive" 负责读屏宣告。
watch(
  () => conversations.pendingApproval,
  async (pending) => {
    if (pending !== null) {
      await nextTick();
      scrollIntoView(approvalRef.value);
      approvalRef.value?.querySelector<HTMLElement>('button')?.focus();
    }
  },
);

async function confirmDeleteSession(conversationId: string): Promise<void> {
  if (await conversations.deleteConversation(conversationId)) {
    pendingDeleteSessionId.value = null;
  }
}

async function confirmDeleteMessage(messageId: string): Promise<void> {
  if (await conversations.deleteMessage(messageId)) {
    pendingDeleteMessageKey.value = null;
  }
}

const submitLabel = computed(() => {
  if (conversations.streaming) {
    return '生成中…';
  }
  if (conversations.submitting) {
    return '提问中…';
  }
  return conversations.pendingKey === null ? '提问' : '重试同一问题';
});

function onTitle(event: Event): void {
  conversations.updateTitle((event.target as HTMLInputElement).value);
}

function onQuestion(event: Event): void {
  conversations.updateQuestion((event.target as HTMLTextAreaElement).value);
}

onMounted(() => {
  void conversations.loadListFirst();
  void conversations.loadPickerFirst();
});

// 离开页面即断开在途请求：abortStream 现在同时取消事件流与非流式回退，并让在途回答
// 的归属代号失效——否则同步答案会在返回时追加进已经不属于它的全局 messages。
onBeforeUnmount(() => {
  conversations.abortStream();
});
</script>

<template>
  <div class="ask-sheet">
    <header class="ask-sheet__head">
      <h2>阅读室</h2>
      <p class="ask-sheet__note">
        一问一答都留出处；生成中的行不写成已落库的记录。
      </p>
    </header>

    <BaseCard
      title="问答"
      :level="1"
    >
      <div class="ask__new">
        <BaseField label="新会话标题（可留空）">
          <input
            data-testid="title"
            :value="conversations.newTitle"
            :maxlength="TITLE_MAX_LENGTH"
            :disabled="conversations.creating"
            @input="onTitle"
          >
        </BaseField>
        <BaseButton
          :disabled="conversations.creating"
          @click="conversations.provisionConversation()"
        >
          {{ conversations.creating ? '创建中…' : '新建会话' }}
        </BaseButton>
      </div>

      <SkeletonBlock
        v-if="conversations.listLoading && !conversations.listLoaded"
        label="会话列表加载中"
      />
      <ul class="ask__sessions">
        <li
          v-for="item in conversations.items"
          :key="item.conversationId"
        >
          <BaseButton
            class="ask__session-open"
            variant="link"
            :disabled="!conversations.canSwitchConversation"
            @click="conversations.openConversation(item.conversationId)"
          >
            {{ item.title }}
          </BaseButton>
          <span
            v-if="item.conversationId === conversations.currentId"
            class="ask__current"
          >当前</span>
          <span class="muted">{{ item.lastMessageAt === null ? '尚未发言' : formatDateTime(item.lastMessageAt) }}</span>
          <span
            v-if="conversations.conversationDeleteSupported !== false"
            class="ask__session-actions"
          >
            <BaseButton
              v-if="pendingDeleteSessionId !== item.conversationId"
              variant="link"
              :data-testid="`delete-conversation-${item.conversationId}`"
              :disabled="conversations.streaming || conversations.submitting || conversations.deletingConversationId !== null"
              @click="pendingDeleteSessionId = item.conversationId"
            >
              删除会话
            </BaseButton>
            <template v-else>
              <span class="error-text">确认删除该会话及其全部消息？</span>
              <BaseButton
                variant="danger"
                :data-testid="`confirm-delete-conversation-${item.conversationId}`"
                :disabled="conversations.deletingConversationId !== null"
                @click="confirmDeleteSession(item.conversationId)"
              >
                {{ conversations.deletingConversationId === item.conversationId ? '删除中…' : '确认删除' }}
              </BaseButton>
              <BaseButton
                variant="link"
                @click="pendingDeleteSessionId = null"
              >
                取消
              </BaseButton>
            </template>
          </span>
        </li>
      </ul>
      <p
        v-if="conversations.conversationDeleteSupported === false"
        class="muted"
        data-testid="conversation-delete-unavailable"
      >
        当前服务端版本暂不支持删除会话。
      </p>
      <EmptyState
        v-if="conversations.listLoaded && conversations.items.length === 0"
        :text="EMPTY_STATE_TEXT.askNoSessions"
      />
      <BaseButton
        v-if="conversations.canLoadListMore"
        @click="conversations.loadListMore()"
      >
        加载更多会话
      </BaseButton>
    </BaseCard>

    <div class="ask__stream">
      <BaseCard title="对话记录">
        <BaseButton
          v-if="conversations.canLoadHistoryMore"
          @click="conversations.loadHistoryMore()"
        >
          加载更早的消息
        </BaseButton>

        <SkeletonBlock
          v-if="conversations.historyLoading && !conversations.historyLoaded"
          label="历史消息加载中"
        />
        <ol
          ref="messagesRef"
          class="ask__messages"
        >
          <li
            v-for="row in conversations.messages"
            :key="row.key"
            class="ask__message"
          >
            <p class="ask__message-head">
              <span class="ask__role">{{ ROLE_LABELS[row.role] }}</span>
              <span class="muted">{{ formatDateTime(row.createdAt) }}</span>
              <template v-if="conversations.messageDeleteSupported !== false">
                <template v-if="!row.key.startsWith('local:') && row.key !== conversations.streamKey && !row.failed">
                  <BaseButton
                    v-if="pendingDeleteMessageKey !== row.key"
                    variant="link"
                    :data-testid="`delete-message-${row.key}`"
                    :disabled="conversations.streaming || conversations.submitting || conversations.deletingMessageId !== null"
                    @click="pendingDeleteMessageKey = row.key"
                  >
                    删除这条
                  </BaseButton>
                  <template v-else>
                    <span class="error-text">确认删除这条记录？</span>
                    <BaseButton
                      variant="danger"
                      :data-testid="`confirm-delete-message-${row.key}`"
                      :disabled="conversations.deletingMessageId !== null"
                      @click="confirmDeleteMessage(row.key)"
                    >
                      {{ conversations.deletingMessageId === row.key ? '删除中…' : '确认删除' }}
                    </BaseButton>
                    <BaseButton
                      variant="link"
                      @click="pendingDeleteMessageKey = null"
                    >
                      取消
                    </BaseButton>
                  </template>
                </template>
              </template>
            </p>
            <!-- 消息正文按 pii-v2 脱敏后仍是不可信文本，只做文本插值。 -->
            <p class="ask__content">
              {{ row.content }}<span
                v-if="row.key === conversations.streamKey"
                class="ask__cursor"
                data-testid="stream-cursor"
                aria-hidden="true"
              />
            </p>
            <ContentWarningBar
              v-if="row.role === 'assistant' && (row.governance?.contentWarnings?.length ?? 0) > 0"
              :warnings="row.governance?.contentWarnings ?? []"
              @locate="(index) => locateCitation(row.key, index)"
            />
            <!-- 中断行是失败态，不是历史消息：danger chip + 行内重试，复用保留的幂等键。 -->
            <div
              v-if="row.failed"
              class="ask__failed"
              data-testid="failed-row"
            >
              <span class="ask__failed-chip">生成中断</span>
              <BaseButton
                data-testid="failed-retry"
                @click="conversations.submitQuestion()"
              >
                重试
              </BaseButton>
            </div>
            <!-- 生成中的行还没有治理结论：此时按「历史消息」渲染会把尚未定稿的半行说成已落库的记录。 -->
            <GovernanceBadge
              v-else-if="row.role === 'assistant' && row.key !== conversations.streamKey"
              :governance="row.governance"
              :token-count="row.tokenCount"
              :trace-id="row.traceId"
            />
            <CitationList
              v-if="row.governance !== null"
              :citations="row.governance.citations"
              :known-file-names="conversations.fileNames"
              :warnings="row.governance.contentWarnings ?? []"
              :id-prefix="row.key"
            />
          </li>
        </ol>
        <p
          v-if="conversations.messageDeleteSupported === false"
          class="muted"
          data-testid="message-delete-unavailable"
        >
          当前服务端版本暂不支持删除单条消息。
        </p>
        <p
          class="visually-hidden"
          role="status"
          data-testid="ask-notice"
        >
          {{ notice }}
        </p>
        <!-- 宣告用 aria-live=assertive 而非 role=alert：后者由 AppAlert 原语独占（primitives 守卫）。 -->
        <div
          v-if="conversations.pendingApproval"
          ref="approvalRef"
          class="ask__approval"
          aria-live="assertive"
          aria-atomic="true"
          data-testid="approval-card"
        >
          <p>
            高风险工具调用等待审批：
            <span class="mono">{{ conversations.pendingApproval.approval.tool }}</span>
          </p>
          <p class="muted mono">
            {{ conversations.pendingApproval.approval.input }}
          </p>
          <template v-if="conversations.approvalRequiresDistinctApprover">
            <p
              class="muted"
              data-testid="approval-waiting"
            >
              等待审批：本次高风险工具调用需要管理员或被授权审批人处理，发起人不能自行批准。
              审批通过后，点击下方按钮以同一问题继续执行；审批人可在「审批」页处理。
            </p>
            <div class="ask__approval-actions">
              <BaseButton
                class="ask__approval-approve"
                data-testid="approval-continue"
                :disabled="conversations.submitting"
                @click="conversations.resumeApproval(true)"
              >
                {{ conversations.submitting ? '提交中…' : '继续执行（审批通过后）' }}
              </BaseButton>
            </div>
          </template>
          <template v-else>
            <p class="ask__approval-risk">
              批准将按以上参数执行该工具调用；拒绝会终止本轮执行。
            </p>
            <div class="ask__approval-actions">
              <BaseButton
                class="ask__approval-approve"
                data-testid="approval-approve"
                :disabled="conversations.submitting"
                @click="conversations.resumeApproval(true)"
              >
                批准并继续
              </BaseButton>
              <BaseButton
                class="ask__approval-deny"
                data-testid="approval-deny"
                :disabled="conversations.submitting"
                @click="conversations.resumeApproval(false)"
              >
                拒绝
              </BaseButton>
            </div>
          </template>
        </div>
        <EmptyState
          v-if="conversations.currentId === null"
          :text="EMPTY_STATE_TEXT.askNoCurrent"
        />
        <EmptyState
          v-else-if="conversations.historyLoaded && conversations.messages.length === 0"
          :text="EMPTY_STATE_TEXT.askNoMessages"
        />
      </BaseCard>

      <BaseCard title="提问">
        <BaseField label="问题">
          <textarea
            data-testid="question"
            :value="conversations.question"
            :maxlength="QUESTION_MAX_LENGTH"
            rows="4"
            :disabled="conversations.submitting"
            @input="onQuestion"
          />
        </BaseField>

        <div class="ask__docs">
          <p class="muted">
            已选 {{ conversations.selected.length }}/{{ DOCUMENT_IDS_MAX }}，检索范围只来自已可检索的文档。
          </p>
          <div class="ask__docs-toolbar">
            <BaseButton
              variant="link"
              data-testid="select-all-docs"
              :disabled="conversations.submitting || conversations.pickerItems.length === 0"
              @click="conversations.selectAllIndexed()"
            >
              全选已就绪
            </BaseButton>
            <BaseButton
              variant="link"
              data-testid="clear-doc-selection"
              :disabled="conversations.submitting || conversations.selected.length === 0"
              @click="conversations.clearSelection()"
            >
              清空选择
            </BaseButton>
          </div>
          <p
            v-if="conversations.pickerLoaded && conversations.indexedSelection.length === 0"
            class="muted"
            data-testid="no-docs-guidance"
          >
            还没有选择检索文档：请在下方勾选至少一份已可检索的文档，或点击「全选已就绪」。
          </p>
          <SkeletonBlock
            v-if="conversations.pickerLoading && !conversations.pickerLoaded"
            label="文档列表加载中"
          />
          <ul>
            <li
              v-for="doc in conversations.pickerItems"
              :key="doc.documentId"
            >
              <label>
                <input
                  type="checkbox"
                  :checked="conversations.selected.includes(doc.documentId)"
                  :disabled="conversations.submitting"
                  @change="conversations.toggleDocument(doc.documentId)"
                >
                {{ doc.fileName }}
              </label>
            </li>
          </ul>
          <EmptyState
            v-if="conversations.pickerLoaded && conversations.pickerItems.length === 0"
            :text="EMPTY_STATE_TEXT.askNoIndexedDocs"
          />
          <BaseButton
            v-if="conversations.canLoadPickerMore"
            @click="conversations.loadPickerMore()"
          >
            加载更多文档
          </BaseButton>
        </div>

        <BaseButton
          class="ask__submit"
          data-testid="submit"
          :disabled="conversations.submitting || waiting"
          @click="conversations.submitQuestion()"
        >
          {{ submitLabel }}
        </BaseButton>
        <!-- 提问按钮在生成期间禁用，断开只能由这个入口发起；切换会话同样会断开。 -->
        <BaseButton
          v-if="conversations.streaming"
          data-testid="stop"
          @click="conversations.abortStream()"
        >
          停止生成
        </BaseButton>
        <p
          v-if="waiting"
          class="muted"
        >
          限流等待 {{ secondsLeft }} 秒。
        </p>

        <AppAlert
          :detail="conversations.detail"
          :code="conversations.code"
          :trace-id="conversations.traceId"
        />
      </BaseCard>
    </div>
  </div>
</template>
