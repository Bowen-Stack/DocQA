import type { ReindexJobCreateRequest, ReindexJobData, ReindexJobListData } from '../types/reindex';
import { get, post } from './http';

/** 管理员批量向量重建任务接口（契约 3.2.0，ADMIN 专用）。 */
const BASE = '/admin/ai/reindex/jobs';

export function createReindexJob(request: ReindexJobCreateRequest): Promise<ReindexJobData> {
  return post<ReindexJobData>(BASE, request);
}

export function listReindexJobs(limit?: number): Promise<ReindexJobListData> {
  return get<ReindexJobListData>(BASE, { limit });
}

export function getReindexJob(jobId: string): Promise<ReindexJobData> {
  return get<ReindexJobData>(`${BASE}/${encodeURIComponent(jobId)}`);
}

export function cancelReindexJob(jobId: string): Promise<ReindexJobData> {
  return post<ReindexJobData>(`${BASE}/${encodeURIComponent(jobId)}/cancel`);
}

export function retryReindexJob(jobId: string): Promise<ReindexJobData> {
  return post<ReindexJobData>(`${BASE}/${encodeURIComponent(jobId)}/retry`);
}
