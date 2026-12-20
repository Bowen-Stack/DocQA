<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';

import {
  cancelReindexJob,
  createReindexJob,
  listReindexJobs,
  retryReindexJob,
} from '../../api/adminReindex';
import { ApiError } from '../../api/errors';
import AppAlert from '../../components/ui/AppAlert.vue';
import BaseButton from '../../components/ui/BaseButton.vue';
import BaseCard from '../../components/ui/BaseCard.vue';
import BaseField from '../../components/ui/BaseField.vue';
import {
  REINDEX_JOB_DOCUMENT_IDS_MAX,
  REINDEX_JOB_LIST_LIMIT_MAX,
  type ReindexJobCreateRequest,
  type ReindexJobData,
} from '../../types/reindex';
import { REINDEX_STATUS_LABELS, formatDateTime } from '../../utils/display';

const TABLE_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;
const UUID_PATTERN = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
const POLL_INTERVAL_MS = 5000;

const documentIdsText = ref('');
const sourceTable = ref('');
const targetTable = ref('');
const embeddingModel = ref('');
const formError = ref<string | null>(null);
const submitting = ref(false);

const jobs = ref<ReindexJobData[]>([]);
const loading = ref(false);
const loaded = ref(false);
const busyId = ref<string | null>(null);
const notice = ref<string | null>(null);
const detail = ref<string | null>(null);
const code = ref<string | null>(null);
const traceId = ref<string | null>(null);

let pollTimer: ReturnType<typeof setTimeout> | null = null;
let unmounted = false;

const limit = REINDEX_JOB_LIST_LIMIT_MAX;

/** 最近 10 条足够在首屏看清进度；契约上限 200，后台仍接受完整列表。 */
const PAGE_LIMIT = 50;

const hasActiveJob = computed(() =>
  jobs.value.some((job) => job.status === 'PENDING' || job.status === 'RUNNING'),
);

function parseDocumentIds(): string[] {
  const tokens = documentIdsText.value
    .split(/[\s,，]+/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
  const unique = [...new Set(tokens)];
  if (unique.length > REINDEX_JOB_DOCUMENT_IDS_MAX) {
    throw new Error(`一次最多指定 ${REINDEX_JOB_DOCUMENT_IDS_MAX} 份文档。`);
  }
  const invalid = unique.find((item) => !UUID_PATTERN.test(item));
  if (invalid !== undefined) {
    throw new Error('文档 ID 必须是 UUID（多个用逗号或换行分隔）；留空表示重建本租户全部文档。');
  }
  return unique;
}

function buildRequest(): ReindexJobCreateRequest {
  const documentIds = parseDocumentIds();
  const source = sourceTable.value.trim();
  const target = targetTable.value.trim();
  const model = embeddingModel.value.trim();
  if (source.length > 0 && !TABLE_PATTERN.test(source)) {
    throw new Error('源向量表名只能包含小写字母、数字和下划线，且以字母开头。');
  }
  if (target.length > 0 && !TABLE_PATTERN.test(target)) {
    throw new Error('目标向量表名只能包含小写字母、数字和下划线，且以字母开头。');
  }
  if (model.length > 128) {
    throw new Error('模型名不能超过 128 字。');
  }
  const request: ReindexJobCreateRequest = {};
  if (documentIds.length > 0) request.documentIds = documentIds;
  if (source.length > 0) request.sourceTable = source;
  if (target.length > 0) request.targetTable = target;
  if (model.length > 0) request.embeddingModel = model;
  return request;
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

function clearFailure(): void {
  detail.value = null;
  code.value = null;
  traceId.value = null;
}

function schedulePoll(): void {
  if (unmounted || pollTimer !== null || !hasActiveJob.value) {
    return;
  }
  pollTimer = setTimeout(() => {
    pollTimer = null;
    void loadJobs(true);
  }, POLL_INTERVAL_MS);
}

async function loadJobs(silent = false): Promise<void> {
  if (!silent) {
    loading.value = true;
  }
  try {
    const data = await listReindexJobs(PAGE_LIMIT);
    jobs.value = data.items;
    if (!silent) {
      clearFailure();
    }
  } catch (error) {
    if (!silent) {
      applyFailure(error, '重建任务读取失败，请稍后重试。');
    }
  } finally {
    if (!silent) {
      loading.value = false;
      loaded.value = true;
    }
    schedulePoll();
  }
}

async function submit(): Promise<void> {
  if (submitting.value) {
    return;
  }
  formError.value = null;
  notice.value = null;
  let request: ReindexJobCreateRequest;
  try {
    request = buildRequest();
  } catch (error) {
    formError.value = error instanceof Error ? error.message : '表单内容不合法。';
    return;
  }
  submitting.value = true;
  try {
    const job = await createReindexJob(request);
    notice.value = `已创建重建任务 ${job.jobId}（${REINDEX_STATUS_LABELS[job.status]}）。`;
    await loadJobs();
  } catch (error) {
    applyFailure(error, '发起重建任务失败，请稍后重试。');
  } finally {
    submitting.value = false;
  }
}

async function act(job: ReindexJobData, action: 'cancel' | 'retry'): Promise<void> {
  if (busyId.value !== null) {
    return;
  }
  busyId.value = job.jobId;
  notice.value = null;
  try {
    const updated = action === 'cancel'
      ? await cancelReindexJob(job.jobId)
      : await retryReindexJob(job.jobId);
    notice.value = action === 'cancel'
      ? `任务 ${updated.jobId} 当前状态：${REINDEX_STATUS_LABELS[updated.status]}。`
      : `任务 ${updated.jobId} 已重新排队（第 ${updated.attempt} 次尝试）。`;
    await loadJobs();
  } catch (error) {
    applyFailure(error, action === 'cancel' ? '取消任务失败，请稍后重试。' : '重试任务失败，请稍后重试。');
  } finally {
    busyId.value = null;
  }
}

function progressPercent(job: ReindexJobData): number {
  if (job.totalDocuments <= 0) {
    return 0;
  }
  const done = job.processedDocuments + job.failedDocuments;
  return Math.min(100, Math.round((done / job.totalDocuments) * 100));
}

onMounted(() => {
  void loadJobs();
});

onBeforeUnmount(() => {
  unmounted = true;
  if (pollTimer !== null) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
});
</script>

<template>
  <BaseCard
    title="批量重建索引"
    :level="1"
  >
    <details class="page-note">
      <summary>任务会做什么、不会做什么</summary>
      <p>
        重建把源向量表里的分块内容用当前向量化模型重新嵌入，写入目标向量表；源表只读不改，
        重建完成前旧表仍可被检索。更换向量化模型时应把目标表指向新表，并同步把数据面配置切到新表。
      </p>
      <p>
        文档 ID 留空表示重建本租户全部文档；表名留空时由数据面使用其当前配置。
        任务可取消（在文档或批次边界生效），失败或取消后可重试。
      </p>
    </details>

    <form @submit.prevent="submit">
      <BaseField
        label="文档范围（可选，UUID 列表）"
        :error="formError !== null && formError.includes('文档') ? formError : null"
      >
        <textarea
          v-model="documentIdsText"
          rows="3"
          placeholder="留空 = 本租户全部文档；多个 UUID 用逗号或换行分隔"
          data-testid="reindex-document-ids"
        />
      </BaseField>
      <BaseField label="源向量表（可选）">
        <input
          v-model="sourceTable"
          type="text"
          placeholder="例如 chunk_embedding_1024"
          data-testid="reindex-source-table"
        >
      </BaseField>
      <BaseField label="目标向量表（可选）">
        <input
          v-model="targetTable"
          type="text"
          placeholder="留空使用数据面当前配置"
          data-testid="reindex-target-table"
        >
      </BaseField>
      <BaseField label="向量化模型（可选）">
        <input
          v-model="embeddingModel"
          type="text"
          maxlength="128"
          placeholder="提供时必须与数据面当前配置一致"
          data-testid="reindex-model"
        >
      </BaseField>
      <BaseButton
        submit
        :disabled="submitting"
        data-testid="reindex-submit"
      >
        {{ submitting ? '提交中…' : '发起重建任务' }}
      </BaseButton>
    </form>

    <p
      v-if="formError !== null"
      class="error-text"
      data-testid="reindex-form-error"
    >
      {{ formError }}
    </p>
    <AppAlert
      :detail="detail"
      :code="code"
      :trace-id="traceId"
    />
    <p
      v-if="notice !== null"
      class="muted"
      aria-live="polite"
      data-testid="reindex-notice"
    >
      {{ notice }}
    </p>

    <div class="admin__toolbar">
      <BaseButton
        :disabled="loading"
        @click="loadJobs()"
      >
        {{ loading ? '读取中…' : '刷新进度' }}
      </BaseButton>
      <span class="muted">每次最多读取 {{ PAGE_LIMIT }} 条（契约上限 {{ limit }} 条）；运行中的任务每 5 秒自动刷新。</span>
    </div>

    <p
      v-if="loading && !loaded"
      class="muted"
      aria-live="polite"
    >
      重建任务加载中…
    </p>
    <p
      v-else-if="loaded && jobs.length === 0"
      class="muted"
    >
      还没有批量重建任务。
    </p>
    <ul
      v-else
      class="reindex-jobs"
    >
      <li
        v-for="job in jobs"
        :key="job.jobId"
        class="reindex-job"
        :data-job-id="job.jobId"
      >
        <p class="reindex-job__head">
          <strong class="mono">{{ job.jobId.slice(0, 8) }}</strong>
          <span class="governance__chip">{{ REINDEX_STATUS_LABELS[job.status] }}</span>
          <span class="muted">第 {{ job.attempt }} 次尝试</span>
          <span
            v-if="job.cancelRequested && job.status === 'RUNNING'"
            class="muted"
          >已请求取消，等待当前文档收口</span>
        </p>
        <p class="muted">
          源表 {{ job.sourceTable }} → 目标表 {{ job.targetTable }} · 模型 {{ job.embeddingModel }}
        </p>
        <progress
          :value="progressPercent(job)"
          max="100"
          data-testid="reindex-progress"
        />
        <p>
          文档 {{ job.processedDocuments + job.failedDocuments }}/{{ job.totalDocuments }}
          <span v-if="job.failedDocuments > 0">（失败 {{ job.failedDocuments }}）</span>
          · 分块 {{ job.processedChunks }}/{{ job.totalChunks }}
          · {{ progressPercent(job) }}%
        </p>
        <p class="muted">
          创建 {{ formatDateTime(job.createdAt) }}
          <span v-if="job.startedAt"> · 开始 {{ formatDateTime(job.startedAt) }}</span>
          <span v-if="job.finishedAt"> · 结束 {{ formatDateTime(job.finishedAt) }}</span>
        </p>
        <p
          v-if="job.errorMessage"
          class="error-text"
        >
          {{ job.errorMessage }}
        </p>
        <div class="admin__toolbar">
          <BaseButton
            v-if="(job.status === 'PENDING' || job.status === 'RUNNING') && !job.cancelRequested"
            variant="danger"
            :disabled="busyId !== null"
            :data-testid="`reindex-cancel-${job.jobId}`"
            @click="act(job, 'cancel')"
          >
            {{ busyId === job.jobId ? '提交中…' : '取消任务' }}
          </BaseButton>
          <BaseButton
            v-if="job.status === 'FAILED' || job.status === 'CANCELED'"
            :disabled="busyId !== null"
            :data-testid="`reindex-retry-${job.jobId}`"
            @click="act(job, 'retry')"
          >
            重试
          </BaseButton>
        </div>
      </li>
    </ul>
  </BaseCard>
</template>
