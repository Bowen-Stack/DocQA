<script setup lang="ts">
import { ref } from 'vue';

import { exportUserData, getUserUsage } from '../../api/admin';
import { ApiError } from '../../api/errors';
import AppAlert from '../../components/ui/AppAlert.vue';
import BaseButton from '../../components/ui/BaseButton.vue';
import BaseCard from '../../components/ui/BaseCard.vue';
import BaseField from '../../components/ui/BaseField.vue';
import type { UserDataExportData, UserUsageSummary } from '../../types/admin';
import { USAGE_STATUS_LABELS, formatDateTime } from '../../utils/display';

const UUID_PATTERN = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

const userId = ref('');
const formError = ref<string | null>(null);
const usage = ref<UserUsageSummary | null>(null);
const exportData = ref<UserDataExportData | null>(null);
const usageLoading = ref(false);
const exportLoading = ref(false);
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

function validUserId(): string | null {
  const value = userId.value.trim();
  if (!UUID_PATTERN.test(value)) {
    formError.value = '用户 ID 必须是 UUID 形态（与用户管理页的账号 ID 一致）。';
    return null;
  }
  formError.value = null;
  return value;
}

async function loadUsage(): Promise<void> {
  const target = validUserId();
  if (target === null || usageLoading.value) {
    return;
  }
  usageLoading.value = true;
  exportData.value = null;
  try {
    usage.value = await getUserUsage(target, { bucket: 'day' });
    clearFailure();
  } catch (error) {
    usage.value = null;
    applyFailure(error, '用户用量读取失败，请稍后重试。');
  } finally {
    usageLoading.value = false;
  }
}

async function loadExport(): Promise<void> {
  const target = validUserId();
  if (target === null || exportLoading.value) {
    return;
  }
  exportLoading.value = true;
  usage.value = null;
  try {
    exportData.value = await exportUserData(target);
    clearFailure();
  } catch (error) {
    exportData.value = null;
    applyFailure(error, '用户数据导出失败，请稍后重试。');
  } finally {
    exportLoading.value = false;
  }
}

function downloadJson(): void {
  const data = exportData.value;
  if (data === null) {
    return;
  }
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
  if (typeof URL.createObjectURL !== 'function') {
    return;
  }
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = `docqa-user-${data.userId}.json`;
  anchor.click();
  URL.revokeObjectURL(url);
}
</script>

<template>
  <BaseCard
    title="用户用量与数据导出"
    :level="1"
  >
    <details class="page-note">
      <summary>这两个操作读什么、不读什么</summary>
      <p>
        用量只统计本租户内该用户的 <code>agent_execution</code> 终态快照（近 24 小时窗口由服务端默认值决定，
        按天聚合）。导出包含账号资料、角色、配额、用量、文档元数据与标签、会话与消息、长期记忆；
        不包含口令哈希与刷新令牌摘要。长期记忆服务不可用时仍会导出其余数据并在 warnings 中说明。
      </p>
    </details>

    <div class="admin__toolbar">
      <BaseField
        label="用户 ID"
        :error="formError"
      >
        <input
          v-model="userId"
          type="text"
          placeholder="UUID"
          data-testid="user-data-user-id"
          @keyup.enter="loadUsage"
        >
      </BaseField>
      <BaseButton
        :disabled="usageLoading"
        data-testid="user-usage-load"
        @click="loadUsage"
      >
        {{ usageLoading ? '读取中…' : '查询用量' }}
      </BaseButton>
      <BaseButton
        :disabled="exportLoading"
        data-testid="user-export-load"
        @click="loadExport"
      >
        {{ exportLoading ? '导出中…' : '导出数据' }}
      </BaseButton>
    </div>

    <AppAlert
      :detail="detail"
      :code="code"
      :trace-id="traceId"
    />

    <section
      v-if="usage !== null"
      class="user-usage"
      data-testid="user-usage-result"
    >
      <h3>用量 · {{ usage.username }}</h3>
      <p class="muted">
        统计窗口 {{ formatDateTime(usage.from) }} — {{ formatDateTime(usage.to) }}（按天）
      </p>
      <dl class="admin-state">
        <div>
          <dt>问答次数</dt>
          <dd>{{ usage.totals.questions }}</dd>
        </div>
        <div>
          <dt>成功 / 失败 / 预算耗尽</dt>
          <dd>{{ usage.totals.success }} / {{ usage.totals.failed }} / {{ usage.totals.budgetExhausted }}</dd>
        </div>
        <div>
          <dt>消耗 token</dt>
          <dd>{{ usage.totals.tokens.toLocaleString('en-US') }}</dd>
        </div>
        <div>
          <dt>平均延迟</dt>
          <dd>{{ usage.totals.avgLatencyMs === null ? '—' : `${Math.round(usage.totals.avgLatencyMs)} ms` }}</dd>
        </div>
        <div>
          <dt>缓存命中</dt>
          <dd>{{ usage.totals.cacheHits }}</dd>
        </div>
      </dl>
      <p
        v-if="usage.byDay.length === 0"
        class="muted"
      >
        所选窗口内没有执行记录。
      </p>
      <ul v-else>
        <li
          v-for="day in usage.byDay"
          :key="day.date"
        >
          {{ day.date }}：问答 {{ day.questions }} 次，token {{ day.tokens }}，失败 {{ day.failed }}
        </li>
      </ul>
      <p class="muted">
        状态分布：<span
          v-for="entry in usage.byStatus"
          :key="entry.status"
        >{{ USAGE_STATUS_LABELS[entry.status] }} {{ entry.count }} 次；</span>
      </p>
    </section>

    <section
      v-if="exportData !== null"
      class="user-export"
      data-testid="user-export-result"
    >
      <h3>数据导出 · {{ exportData.username }}</h3>
      <p class="muted">
        导出时间 {{ formatDateTime(exportData.exportedAt) }} · 租户 {{ exportData.tenantId }} · 用户 {{ exportData.userId }}
      </p>
      <p>
        文档 {{ exportData.documents.length }} 份 · 会话 {{ exportData.conversations.length }} 个 ·
        长期记忆 {{ exportData.memories.length }} 条 · 角色 {{ exportData.roles.join('、') || '无' }}
      </p>
      <p
        v-for="warning in exportData.warnings"
        :key="warning"
        class="error-text"
      >
        {{ warning }}
      </p>
      <BaseButton
        data-testid="user-export-download"
        @click="downloadJson"
      >
        下载 JSON
      </BaseButton>
      <details class="page-note">
        <summary>查看导出内容</summary>
        <pre class="mono">{{ JSON.stringify(exportData, null, 2) }}</pre>
      </details>
    </section>
  </BaseCard>
</template>
