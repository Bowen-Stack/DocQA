/**
 * 契约 `openapi-java.yaml` 3.2.0 管理员批量向量重建任务 schema 的逐字段镜像。
 * 任务由数据面异步执行：源表只读，新向量写入目标表。
 */

/** 契约 `ReindexJobCreateRequest.documentIds` 与 `ReindexJobData.documentIds` 的 maxItems。 */
export const REINDEX_JOB_DOCUMENT_IDS_MAX = 500;

/** 契约 `ReindexJobListData.items` 的 maxItems 与查询参数 `limit` 的最大值。 */
export const REINDEX_JOB_LIST_LIMIT_MAX = 200;

/** 契约 `ReindexJobData.status` 的内联枚举。 */
export type ReindexJobStatus = 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'CANCELED';

export const REINDEX_JOB_STATUSES: readonly ReindexJobStatus[] = [
  'PENDING',
  'RUNNING',
  'COMPLETED',
  'FAILED',
  'CANCELED',
];

/** 契约 `ReindexJobCreateRequest`（additionalProperties: false，全部字段可选）。 */
export interface ReindexJobCreateRequest {
  documentIds?: string[];
  sourceTable?: string | null;
  targetTable?: string | null;
  embeddingModel?: string | null;
}

/** 契约 `ReindexJobData`；errorMessage/startedAt/finishedAt 可缺省且可空。 */
export interface ReindexJobData {
  jobId: string;
  tenantId: string;
  documentIds: string[];
  sourceTable: string;
  targetTable: string;
  embeddingModel: string;
  status: ReindexJobStatus;
  totalDocuments: number;
  processedDocuments: number;
  failedDocuments: number;
  totalChunks: number;
  processedChunks: number;
  attempt: number;
  cancelRequested: boolean;
  errorMessage?: string | null;
  createdAt: string;
  startedAt?: string | null;
  finishedAt?: string | null;
  updatedAt: string;
}

/** 契约 `ReindexJobListData`。 */
export interface ReindexJobListData {
  items: ReindexJobData[];
  limit: number;
}
