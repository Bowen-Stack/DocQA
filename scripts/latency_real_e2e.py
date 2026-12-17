"""真实模型端到端问答延迟测量（检索 → rerank → 生成），非质量评测.

用法（仓库根目录）：
    DOCQA_EVAL_EMBEDDING=openai DOCQA_EMBEDDING_BASE_URL=... DOCQA_EMBEDDING_API_KEY=... \\
    DOCQA_EMBEDDING_MODEL=text-embedding-v3 DOCQA_EVAL_RERANK=openai DOCQA_RERANK_BASE_URL=... \\
    DOCQA_RERANK_API_KEY=... DOCQA_RERANK_MODEL=gte-rerank-v2 DOCQA_EVAL_PG_DSN=postgresql://... \\
    .venv/Scripts/python.exe scripts/latency_real_e2e.py --samples 10 --json

口径：用小体量真实语料（3 个 chunk，真实 text-embedding-v3 向量）灌入专用 PG 表，
每条采样走「真实向量 + 词法 + RRF + 真实 gte-rerank-v2 + 真实 qwen-plus 生成」完整链路，
分别记录检索段与生成段的 P50/P95/P99。只测延迟，不判对错，不落评测成绩。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import sys
import time
import uuid
from typing import Any

import httpx
import psycopg
from docqa_ai.agent.rag_llm import DashScopeChat, LLMAnswerer
from docqa_ai.eval.live import build_service
from docqa_ai.eval.runner import _build_embedder, _build_reranker
from docqa_ai.protocol.models import DocumentScope

TABLE = "chunk_embedding_latency_probe"
DIM = 1024
CHUNKS = [
    "DocQA 支持 PDF、Word、PPTX 与纯文本上传，解析后切块写入向量库，并保留 chunkIndex 供引用追溯。",
    "DocQA 文档问答系统采用混合检索：向量检索与词法检索并行召回，再经 RRF 融合与重排生成带引用回答。",
    "DocQA 回答中的引用包含 documentId、chunkIndex、score 与原文片段，低置信度时按拒答策略返回。",
]
QUESTIONS = [
    "DocQA 支持哪些文档格式上传？",
    "DocQA 的混合检索是怎么工作的？",
    "DocQA 的回答引用包含哪些字段？",
]
ANSWER_BASE_URL = os.getenv("DOCQA_ANSWER_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
ANSWER_MODEL = os.getenv("DOCQA_ANSWER_MODEL", "qwen-plus")


def _pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = max(1, math.ceil(p / 100.0 * len(ordered)))
    return round(ordered[min(rank, len(ordered)) - 1], 1)


def _summary(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"samples": 0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "mean": 0.0}
    return {
        "samples": len(values),
        "p50": _pct(values, 0.5),
        "p95": _pct(values, 0.95),
        "p99": _pct(values, 0.99),
        "mean": round(statistics.mean(values), 1),
    }


async def _seed(dsn: str, embedder: Any, doc_uuid: uuid.UUID, tenant_id: str) -> None:
    vectors = await embedder.embed(CHUNKS, timeout_s=30.0)
    async with await psycopg.AsyncConnection.connect(dsn) as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {TABLE} (
                    vector_id uuid PRIMARY KEY,
                    document_id uuid NOT NULL,
                    chunk_index int NOT NULL,
                    content text NOT NULL,
                    embedding vector({DIM}) NOT NULL,
                    metadata jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                    index_version text NOT NULL,
                    tenant_id uuid NOT NULL
                )
                """
            )
            await cur.execute(f"DELETE FROM {TABLE} WHERE tenant_id = %s", (tenant_id,))
            for index, (text, vector) in enumerate(zip(CHUNKS, vectors, strict=True)):
                vector_id = uuid.uuid5(uuid.NAMESPACE_URL, f"latency-probe:{doc_uuid}:chunk:{index}")
                await cur.execute(
                    f"""
                    INSERT INTO {TABLE}
                        (vector_id, document_id, chunk_index, content, embedding, metadata, index_version, tenant_id)
                    VALUES (%s, %s, %s, %s, %s::vector, %s::jsonb, %s, %s)
                    """,
                    (
                        vector_id,
                        str(doc_uuid),
                        index,
                        text,
                        "[" + ",".join(f"{v:.8f}" for v in vector) + "]",
                        json.dumps(
                            {
                                "index_version": "v1",
                                "embedding_model": "text-embedding-v3",
                                "file_name": "latency-probe.txt",
                            }
                        ),
                        "v1",
                        tenant_id,
                    ),
                )
        await conn.commit()


async def _run(args: argparse.Namespace, dsn: str, api_key: str) -> dict[str, Any]:
    embedder = _build_embedder()
    reranker = _build_reranker()
    doc_uuid = uuid.uuid5(uuid.NAMESPACE_URL, "latency-probe-doc")
    tenant_id = "11111111-1111-1111-1111-111111111111"
    await _seed(dsn, embedder, doc_uuid, tenant_id)

    service = build_service(dsn, TABLE, embedder, reranker, top_k=3)
    scope = DocumentScope(document_id=doc_uuid, index_version="v1")
    scopes = [scope]
    client = httpx.AsyncClient(timeout=120.0)
    try:
        chat = DashScopeChat(client, api_key=api_key, base_url=ANSWER_BASE_URL, model=ANSWER_MODEL)
        answerer = LLMAnswerer(chat)

        retrieval_ms: list[float] = []
        answer_ms: list[float] = []
        total_ms: list[float] = []
        for i in range(args.samples):
            question = QUESTIONS[i % len(QUESTIONS)]
            t0 = time.perf_counter()
            result = await service.retrieve(question, scopes, tenant_id=tenant_id)
            t1 = time.perf_counter()
            chunks_text = [chunk.content for chunk in result.chunks]
            await answerer.answer(question, chunks_text)
            t2 = time.perf_counter()
            retrieval_ms.append((t1 - t0) * 1000.0)
            answer_ms.append((t2 - t1) * 1000.0)
            total_ms.append((t2 - t0) * 1000.0)

        return {
            "samples": args.samples,
            "chunks_seeded": len(CHUNKS),
            "retrieval_ms": _summary(retrieval_ms),
            "generation_ms": _summary(answer_ms),
            "e2e_ms": _summary(total_ms),
        }
    finally:
        await client.aclose()
        if hasattr(reranker, "aclose"):
            await reranker.aclose()
        if hasattr(embedder, "aclose"):
            await embedder.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    dsn = os.getenv("DOCQA_EVAL_PG_DSN", "").strip()
    if not dsn:
        print("需要 DOCQA_EVAL_PG_DSN（真实 PG 连接串）", file=sys.stderr)
        return 2
    api_key = os.getenv("DOCQA_ANSWER_API_KEY") or os.getenv("DASHSCOPE_API_KEY")
    if not api_key:
        print("需要 DOCQA_ANSWER_API_KEY 或 DASHSCOPE_API_KEY", file=sys.stderr)
        return 2

    if sys.platform == "win32":
        # psycopg 异步连接不能跑在 Windows ProactorEventLoop 上（与 api/main.py 同口径）。
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    payload = asyncio.run(_run(args, dsn, api_key))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
