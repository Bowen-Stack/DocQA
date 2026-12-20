<script setup lang="ts">
import { onMounted, ref } from 'vue';

import { decideToolApproval, listToolApprovals } from '../api/approvals';
import { ApiError } from '../api/errors';
import AppAlert from '../components/ui/AppAlert.vue';
import BaseButton from '../components/ui/BaseButton.vue';
import BaseCard from '../components/ui/BaseCard.vue';
import BaseField from '../components/ui/BaseField.vue';
import {
  TOOL_APPROVAL_LIST_LIMIT_MAX,
  TOOL_APPROVAL_STATUSES,
  type ToolApprovalData,
  type ToolApprovalStatus,
} from '../types/approvals';
import { APPROVAL_STATUS_LABELS, formatDateTime } from '../utils/display';

const status = ref<ToolApprovalStatus>('PENDING');
const limit = ref(50);
const items = ref<ToolApprovalData[]>([]);
const loaded = ref(false);
const loading = ref(false);
const busyId = ref<string | null>(null);
const notice = ref<string | null>(null);
const detail = ref<string | null>(null);
const code = ref<string | null>(null);
const traceId = ref<string | null>(null);

function clearFailure(): void {
  detail.value = null;
  code.value = null;
  traceId.value = null;
}

function applyFailure(error: unknown, fallback: string): void {
  if (error instanceof ApiError) {
    detail.value = error.detail;
    code.value = error.code;
    traceId.value = error.traceId;
    return;
  }
  detail.value = fallback;
  code.value = null;
  traceId.value = null;
}

async function load(): Promise<void> {
  loading.value = true;
  notice.value = null;
  try {
    const data = await listToolApprovals({ status: status.value, limit: limit.value });
    items.value = data.items;
    clearFailure();
  } catch (error) {
    applyFailure(error, '审批记录读取失败，请稍后重试。');
  } finally {
    loading.value = false;
    loaded.value = true;
  }
}

async function decide(row: ToolApprovalData, approved: boolean): Promise<void> {
  if (busyId.value !== null) {
    return;
  }
  busyId.value = row.approvalId;
  notice.value = null;
  try {
    const updated = await decideToolApproval(row.approvalId, approved);
    await load();
    notice.value = approved
      ? `已批准 ${updated.toolName}；发起人可用同一问题继续提问以执行续跑。`
      : `已拒绝 ${updated.toolName}；发起人续跑时该工具不会执行。`;
  } catch (error) {
    applyFailure(error, '审批提交失败，请稍后重试。');
  } finally {
    busyId.value = null;
  }
}

function onStatusChange(): void {
  void load();
}

onMounted(() => {
  void load();
});
</script>

<template>
  <div class="approvals-page">
    <header class="ink-section-head">
      <h2>高风险工具审批</h2>
      <p class="ink-section-head__aside">
        只有管理员或被授权的审批人可以查看与裁决；审批人不能是提问发起人。
      </p>
    </header>

    <BaseCard
      title="审批记录"
      :level="1"
    >
      <p class="muted">
        审批通过后，发起人需在同一会话用同一问题重新提交（界面显示「继续执行」）以续跑被挂起的工具调用。
      </p>

      <div class="admin__toolbar">
        <BaseField label="审批状态">
          <select
            v-model="status"
            :disabled="loading"
            data-testid="approval-status"
            @change="onStatusChange"
          >
            <option
              v-for="entry in TOOL_APPROVAL_STATUSES"
              :key="entry"
              :value="entry"
            >
              {{ APPROVAL_STATUS_LABELS[entry] }}
            </option>
          </select>
        </BaseField>
        <BaseField label="条数上限">
          <input
            v-model.number="limit"
            type="number"
            :min="1"
            :max="TOOL_APPROVAL_LIST_LIMIT_MAX"
            :disabled="loading"
            @change="onStatusChange"
          >
        </BaseField>
        <BaseButton
          :disabled="loading"
          @click="load"
        >
          {{ loading ? '读取中…' : '刷新' }}
        </BaseButton>
      </div>

      <AppAlert
        :detail="detail"
        :code="code"
        :trace-id="traceId"
      />
      <p
        v-if="notice !== null"
        class="muted"
        aria-live="polite"
        data-testid="approval-notice"
      >
        {{ notice }}
      </p>

      <p
        v-if="loading && !loaded"
        class="muted"
        aria-live="polite"
      >
        审批记录加载中…
      </p>
      <p
        v-else-if="loaded && items.length === 0"
        class="muted"
      >
        当前状态下没有审批记录。
      </p>
      <ul
        v-else
        class="approval-list"
      >
        <li
          v-for="row in items"
          :key="row.approvalId"
          class="approval-item"
          :data-approval-id="row.approvalId"
        >
          <p class="approval-item__head">
            <strong class="mono">{{ row.toolName }}</strong>
            <span class="governance__chip">{{ APPROVAL_STATUS_LABELS[row.status] }}</span>
            <span class="muted">发起人 {{ row.requesterId }}</span>
          </p>
          <p>问题：{{ row.question }}</p>
          <p
            v-if="row.toolInput !== null"
            class="muted mono"
          >
            参数：{{ row.toolInput }}
          </p>
          <p class="muted">
            会话 {{ row.conversationId }} · trace {{ row.traceId }} · 创建 {{ formatDateTime(row.createdAt) }}
            <span v-if="row.approverId !== null"> · 审批人 {{ row.approverId }}</span>
            <span v-if="row.decidedAt !== null"> · 裁决 {{ formatDateTime(row.decidedAt) }}</span>
          </p>
          <div
            v-if="row.status === 'PENDING'"
            class="admin__toolbar"
          >
            <BaseButton
              variant="danger"
              :disabled="busyId !== null"
              :data-testid="`approve-${row.approvalId}`"
              @click="decide(row, true)"
            >
              {{ busyId === row.approvalId ? '提交中…' : '批准' }}
            </BaseButton>
            <BaseButton
              :disabled="busyId !== null"
              :data-testid="`deny-${row.approvalId}`"
              @click="decide(row, false)"
            >
              拒绝
            </BaseButton>
          </div>
        </li>
      </ul>
    </BaseCard>
  </div>
</template>
