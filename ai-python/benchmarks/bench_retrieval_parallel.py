"""本地微基准：向量 / 词法两路检索「串行 vs 并行」的真实等待时间。

不访问真实 PostgreSQL 或模型服务：用两个带固定延迟的桩仓库模拟两路检索耗时，
用来量化「两路并行发出」本身省下的延迟。真实端到端 P50/P95 需在带 PG/Redis 的
环境用压测工具测，本脚本不冒充端到端数字。

用法（在 ai-python 目录下）：
    python benchmarks/bench_retrieval_parallel.py --latency-ms 20 --iterations 30
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time
import uuid

from docqa_ai.protocol.models import DocumentScope
from docqa_ai.providers.embeddings import OfflineEmbeddingProvider
from docqa_ai.rag.lexical_repository import LexicalHit
from docqa_ai.rag.repository import VectorHit
from docqa_ai.rag.service import RetrievalService


class SlowVectorRepository:
    def __init__(self, delay_s: float) -> None:
        self._delay_s = delay_s
        self._hits = [
            VectorHit(
                document_id=DOC_ID,
                chunk_index=0,
                content="向量通道命中的文档片段",
                score=0.91,
                metadata={"index_version": "v1"},
            )
        ]

    async def search(self, embedding, scopes, top_k):
        await asyncio.sleep(self._delay_s)
        return list(self._hits)


class SlowLexicalRepository:
    def __init__(self, delay_s: float) -> None:
        self._delay_s = delay_s
        self._hits = [
            LexicalHit(
                document_id=DOC_ID, chunk_index=1, content="词法通道命中的文档片段", metadata={"index_version": "v1"}
            )
        ]

    async def search(self, lexical_query, scopes, limit):
        await asyncio.sleep(self._delay_s)
        return list(self._hits)


DOC_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")


async def _serial_channel_wait(vector: SlowVectorRepository, lexical: SlowLexicalRepository) -> float:
    started = time.perf_counter()
    await vector.search(None, [], 1)
    await lexical.search("q", [], 1)
    return (time.perf_counter() - started) * 1000


async def _parallel_channel_wait(vector: SlowVectorRepository, lexical: SlowLexicalRepository) -> float:
    started = time.perf_counter()
    await asyncio.gather(vector.search(None, [], 1), lexical.search("q", [], 1))
    return (time.perf_counter() - started) * 1000


async def _service_retrieve(vector, lexical) -> float:
    service = RetrievalService(
        vector,
        OfflineEmbeddingProvider(),
        lexical_repository=lexical,
        top_k=6,
        min_score=0.0,
    )
    scope = DocumentScope(document_id=DOC_ID, index_version="v1")
    started = time.perf_counter()
    await service.retrieve("向量并行检索延迟基准", [scope])
    return (time.perf_counter() - started) * 1000


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(len(ordered) * 0.95) - 1))
    return ordered[index]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--latency-ms", type=float, default=20.0, help="单通道桩延迟（毫秒）")
    parser.add_argument("--iterations", type=int, default=30)
    parser.add_argument("--warmup", type=int, default=3)
    args = parser.parse_args()

    delay_s = args.latency_ms / 1000.0
    vector = SlowVectorRepository(delay_s)
    lexical = SlowLexicalRepository(delay_s)
    for _ in range(args.warmup):
        await _serial_channel_wait(vector, lexical)
        await _parallel_channel_wait(vector, lexical)
        await _service_retrieve(vector, lexical)

    serial: list[float] = []
    parallel: list[float] = []
    service: list[float] = []
    for _ in range(args.iterations):
        serial.append(await _serial_channel_wait(vector, lexical))
        parallel.append(await _parallel_channel_wait(vector, lexical))
        service.append(await _service_retrieve(vector, lexical))

    for name, values in (
        ("串行等待两通道 (vector -> lexical)", serial),
        ("并行等待两通道 (asyncio.gather)", parallel),
        ("RetrievalService.retrieve 全流程（并行通道）", service),
    ):
        print(
            f"{name}: median={statistics.median(values):.2f} ms, "
            f"p95={_p95(values):.2f} ms, min={min(values):.2f} ms, n={len(values)}"
        )


if __name__ == "__main__":
    asyncio.run(main())
