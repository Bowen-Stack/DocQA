"""真实链路检索评测：真实 PG + 混合检索（向量 + 词法 + RRF）+ 真实 rerank。

与 `runner.py` 的分工是明确的，不是替代关系：

- `runner.py`：离线确定性基线（`InMemoryVectorRepository` + 特征哈希 embedding），
  进 CI 防回归，结果是逐字节可复现的，但它**不是生产检索链路**；
- 本模块：把同一批问句喂给生产实现 `RetrievalService`，向量通道走真实
  `PgVectorRepository`、词法通道走真实 `PgLexicalRepository`、融合走真实 RRF、
  重排走真实 rerank provider。它证明的是**生产链路在当前模型下的真实检索质量**。

口径不在代码里飘：阈值、指标定义、标注规范见 `docs/02-design/eval-protocol.md`，
门禁阈值见 `eval/gates_v2.json`（改阈值属口径变更，需要显式评审，不能为了让跑分通过而调）。

每次运行都落盘原始记录（`eval/runs/<run_id>/`）：commit、模型、题集版本、逐题返回与
指标、耗时、token 估算。只保留汇总数字不算评测，无法复核。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from docqa_ai.eval.metrics import ChunkRef, compute_metrics, evaluate_queries
from docqa_ai.eval.runner import _build_embedder, _build_reranker
from docqa_ai.pii.masker import mask_text
from docqa_ai.protocol.models import DocumentScope
from docqa_ai.rag.lexical_repository import PgLexicalRepository
from docqa_ai.rag.repository import PgVectorRepository
from docqa_ai.rag.service import RetrievalService

CATALOG_PATH = Path(__file__).with_name("corpus_v2.json")
GATES_PATH = Path(__file__).with_name("gates_v2.json")
RUNS_DIRNAME = "runs"
INDEX_VERSION = "v2"
KS = (1, 3, 5)
# 真实模型向量空间必须与 offline 空间分表（见 migrations/003 的说明），默认取 003 建的表。
REAL_TABLE = os.getenv("DOCQA_EVAL_PG_TABLE", "chunk_embedding_1024_text_embedding_v4")
# 检索层「该拒答」的旧代理阈值：融合分数低于它视为系统会放弃召回。它只是代理，
# 真正的拒答判定在生成层（见 eval/answers.py）。
# 首轮实测（2026-12-14）证明 0.5 严重偏低：8 条无答案题里 7 条越界。但分数本身有区分力
# （正负例 AUC=0.9974），问题是分布轻微重叠（正例最低 0.6955 / 负例最高 0.7118），
# 因此单一阈值无法同时零误召回与零误拒答。0.5 与 0.72 两个工作点都报，供观察漂移。
NEGATIVE_SCORE_THRESHOLD = 0.5
OBSERVED_OPERATING_POINT = 0.72
_SAFE_ENV_KEYS = (
    "DOCQA_EVAL_EMBEDDING",
    "DOCQA_EMBEDDING_MODEL",
    "DOCQA_EMBEDDING_BASE_URL",
    "DOCQA_EVAL_RERANK",
    "DOCQA_RERANK_MODEL",
    "DOCQA_RERANK_BASE_URL",
    "DOCQA_EVAL_PG_TABLE",
    "DOCQA_EVAL_PRICE_EMBEDDING_PER_1K",
    "DOCQA_EVAL_PRICE_RERANK_PER_1K",
)


class LiveEvalError(Exception):
    """评测前置条件不满足（题集非法、缺凭据、库不可达）。"""


# ---------------------------------------------------------------------------
# 题集加载与合法性校验
# ---------------------------------------------------------------------------


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        catalog: dict[str, Any] = json.load(handle)
    validate_catalog(catalog)
    return catalog


def validate_catalog(catalog: dict[str, Any]) -> None:
    """题集自检：题目标签必须可追溯到真实块，否则跑分没有意义。

    这些断言不是形式主义——错误的 relevant 会让 Recall 变成随机数，而报告上看不出来。
    """
    chunk_ids = [chunk["chunk_id"] for doc in catalog["documents"] for chunk in doc["chunks"]]
    if len(chunk_ids) != len(set(chunk_ids)):
        raise LiveEvalError("chunk_id 重复")
    known = set(chunk_ids)
    query_ids: set[str] = set()
    for query in catalog["queries"]:
        if query["query_id"] in query_ids:
            raise LiveEvalError(f"query_id 重复: {query['query_id']}")
        query_ids.add(query["query_id"])
        unknown = set(query["relevant"]) - known
        if unknown:
            raise LiveEvalError(f"{query['query_id']} 指向不存在的块: {sorted(unknown)}")
        if not query["relevant"]:
            raise LiveEvalError(f"{query['query_id']} 没有相关块，应放进 negative_queries")
        if not query.get("gold_answer"):
            raise LiveEvalError(f"{query['query_id']} 缺 gold_answer")
        _check_label(query)
    for negative in catalog["negative_queries"]:
        if negative["query_id"] in query_ids:
            raise LiveEvalError(f"query_id 冲突: {negative['query_id']}")
        query_ids.add(negative["query_id"])
        if negative.get("unanswerable") is not True:
            raise LiveEvalError(f"{negative['query_id']} 必须标记 unanswerable=true")
        _check_label(negative)


_LABEL_STATUS = {True: "human_verified", False: "machine_prelabeled"}


def _check_label(item: dict[str, Any]) -> None:
    """human_label 与 label_status 必须自洽：true ⇔ human_verified，false ⇔ machine_prelabeled。

    这防的是「把标签改成 true 却没填状态」和「状态写 human_verified 却仍是机器预标注」两种半改，
    也保证读报告的人一眼能分清哪些题真的通过了人工核验。
    """
    human = item.get("human_label")
    if not isinstance(human, bool):
        raise LiveEvalError(f"{item['query_id']} 的 human_label 必须是布尔值")
    expected = _LABEL_STATUS[human]
    if item.get("label_status") != expected:
        raise LiveEvalError(
            f"{item['query_id']} 的 label_status 应为 {expected}（与 human_label={human} 一致），"
            f"实际为 {item.get('label_status')!r}"
        )


def verification_summary(catalog: dict[str, Any]) -> dict[str, Any]:
    """人工核验覆盖率。核验数 < 总题数 60% 时，报告必须写「题集以机器预标注为主」。"""
    items = list(catalog["queries"]) + list(catalog["negative_queries"])
    verified = sum(1 for item in items if item.get("human_label") is True)
    total = len(items)
    ratio = verified / total if total else 0.0
    return {
        "verified": verified,
        "total": total,
        "verified_ratio": round(ratio, 4),
        "machine_prelabeled_majority": ratio < 0.6,
    }


def _document_uuid(document_id: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"docqa-eval:{document_id}")


def iter_chunks(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for document in catalog["documents"]:
        for chunk in document["chunks"]:
            rows.append(
                {
                    "chunk_id": chunk["chunk_id"],
                    "document_id": document["document_id"],
                    "document_uuid": _document_uuid(document["document_id"]),
                    "chunk_index": chunk["chunk_index"],
                    "content": chunk["text"],
                    "metadata": {
                        "index_version": INDEX_VERSION,
                        "chunk_id": chunk["chunk_id"],
                        "article": chunk.get("article"),
                        "statute": document.get("statute"),
                        "source_url": document.get("source_url") or chunk.get("source_url"),
                        "kind": chunk.get("kind", "article"),
                        "is_table": bool(chunk.get("is_table", False)),
                    },
                }
            )
    return rows


# ---------------------------------------------------------------------------
# 真实 PG：建表、清空、灌入真实 embedding
# ---------------------------------------------------------------------------

_MIGRATION_FILES = (
    "001_chunk_embedding_1024.sql",
    "002_chunk_lexical_index.sql",
    "003_chunk_embedding_1024_text_embedding_v4.sql",
    "004_add_tenant_id.sql",
    "005_drop_tenant_default.sql",
    "006_tenant_backfill_finalize.sql",
    "007_cjk_extended_lexical_index.sql",
)


def _migrations_dir() -> Path:
    override = os.getenv("DOCQA_EVAL_MIGRATIONS", "").strip()
    if override:
        return Path(override)
    # src/docqa_ai/eval/live.py → ai-python/migrations
    return Path(__file__).resolve().parents[3] / "migrations"


async def apply_migrations(dsn: str) -> int:
    """按文件名顺序执行迁移：生产代码与评测用的是同一份 DDL，不手抄。"""
    directory = _migrations_dir()
    if not directory.is_dir():
        raise LiveEvalError(f"找不到迁移目录: {directory}（可用 DOCQA_EVAL_MIGRATIONS 覆盖）")
    applied = 0
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        for name in _MIGRATION_FILES:
            path = directory / name
            if not path.is_file():
                raise LiveEvalError(f"缺少迁移文件: {path}")
            async with connection.cursor() as cursor:
                await cursor.execute(path.read_text(encoding="utf-8"))
            applied += 1
        await connection.commit()
    return applied


async def reset_table(dsn: str, table: str) -> None:
    connection = await psycopg.AsyncConnection.connect(dsn)
    async with connection:
        async with connection.cursor() as cursor:
            await cursor.execute(f"TRUNCATE {table}")
        await connection.commit()


async def seed_chunks(dsn: str, table: str, rows: Sequence[dict[str, Any]], embedder: Any) -> dict[str, int]:
    """写入块与真实向量。

    embedding 输入先过 `mask_text`：migrations/003 规定本空间承载的是「掩码后输入」的向量，
    与 offline 空间（原文输入）不可互灌。法规语料掩码前后相同，但口径必须一致，
    否则将来换成含 PII 的语料就静默错位。
    """
    batch = max(1, int(getattr(embedder, "max_batch_rows", 16)))
    vectors: list[list[float]] = []
    texts = [mask_text(row["content"]).masked for row in rows]
    for start in range(0, len(texts), batch):
        vectors.extend(await embedder.embed(texts[start : start + batch], timeout_s=60.0))
    if len(vectors) != len(rows):
        raise LiveEvalError(f"向量数量与块数量不一致: {len(vectors)} vs {len(rows)}")

    sql = (
        f"INSERT INTO {table} "
        "(vector_id, document_id, chunk_index, content, embedding, metadata, index_version, tenant_id) "
        "VALUES (%s, %s, %s, %s, %s::vector, %s::jsonb, %s, %s)"
    )
    connection = await psycopg.AsyncConnection.connect(dsn)
    async with connection:
        async with connection.cursor() as cursor:
            for row, vector in zip(rows, vectors, strict=True):
                literal = "[" + ",".join(f"{value:.7f}" for value in vector) + "]"
                await cursor.execute(
                    sql,
                    (
                        uuid.uuid5(row["document_uuid"], f"chunk:{row['chunk_index']}"),
                        row["document_uuid"],
                        row["chunk_index"],
                        row["content"],
                        literal,
                        json.dumps(row["metadata"], ensure_ascii=False),
                        INDEX_VERSION,
                        "",
                    ),
                )
        await connection.commit()
    return {"chunks": len(rows), "vectors": len(vectors)}


# ---------------------------------------------------------------------------
# 指标聚合：检索质量 + 延迟 + 成本 + 引用支持率
# ---------------------------------------------------------------------------


def _percentile(values: Sequence[float], ratio: float) -> float:
    """最近秩法百分位：样本少时不做插值，避免给出「p95 比最大值还大」这类假精度。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(ratio * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def rank_auc(positive: Sequence[float], negative: Sequence[float]) -> float:
    """AUC = P(正例分数 > 负例分数)，同分记 0.5。

    为什么需要它：写死的「0.5 分就该拒答」这种阈值对真实语义模型不成立——不相关法条
    与查询的余弦也能到 0.5~0.7。先算 AUC 才知道这个分数到底有没有区分力；
    AUC 接近 0.5 就说明该信号不能用，拒答必须交给生成层，而不是把阈值调低到能过。
    """
    if not positive or not negative:
        return 0.0
    wins = 0.0
    for pos in positive:
        for neg in negative:
            if pos > neg:
                wins += 1.0
            elif pos == neg:
                wins += 0.5
    return wins / (len(positive) * len(negative))


def _chars(text: str) -> int:
    return len(text)


def _token_estimate(chars: int) -> int:
    """中英混排的粗估：约 1.5 字符/token。标注为估算，不与账单混为一谈。"""
    return int(math.ceil(chars / 1.5))


def citation_supported(answer: str, content: str) -> bool:
    """引用支持率（确定性口径）：gold_answer 的关键片段是否出现在被引用块正文里。

    不做语义判断，只做「这段引用到底支不支持这个答案」的**下界**检查：
    答案按标点切成片段（切分必须在归一化之前做，否则标点被吃掉、整句缩成一个片段），
    要求片段在正文中的覆盖率达到 0.6。它抓得住「引用了不相关的块」，
    抓不住「引用相关但不充分」，后者归 judge 层。

    数字必须按整串比对、不能按子串：否则表格题里错误的行
    `超过300000元至420000元的部分 | 30 | 52920` 会因为 `30` 是 `300000` 的子串而被判为
    「受支持」——这类假阳性会让引用支持率虚高，且只在表格题上出现，很难靠肉眼看出来。
    """
    if not answer or not content:
        return False
    content_digits = set(_digit_tokens(content))
    content_letters = _letter_sequence(content)
    if not content_letters and not content_digits:
        return False

    spans = [span for span in _split_spans(answer) if len(span) >= 2 or span.isdigit()]
    if not spans:
        return False
    hit = sum(1 for span in spans if _span_supported(span, content_letters, content_digits))
    return hit / len(spans) >= 0.6


def _span_supported(span: str, content_letters: str, content_digits: set[str]) -> bool:
    digits = set(_digit_tokens(span))
    if not digits <= content_digits:
        return False
    letters = _letter_sequence(span)
    if not letters:
        # 纯数字片段：数字整串命中即算支持
        return bool(digits)
    return letters in content_letters


def _digit_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    for char in text:
        if char.isdigit():
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tokens


def _letter_sequence(text: str) -> str:
    """只留字母与汉字，去掉数字和标点（数字由 `_digit_tokens` 单独按整串比对）。"""
    return "".join(char for char in text if char.isalpha())


def _split_spans(text: str) -> list[str]:
    """按非字母数字字符切段（保留段内原始形态，供数字整串与汉字序列分别比对）。"""
    spans: list[str] = []
    current: list[str] = []
    for char in text:
        if char.isalnum():
            current.append(char)
        elif current:
            spans.append("".join(current))
            current = []
    if current:
        spans.append("".join(current))
    return spans


@dataclass
class _RunAccumulator:
    """单次运行的逐题记录，落盘为 per_question.jsonl 后仍可复核。"""

    rows: list[dict[str, Any]]

    def __init__(self) -> None:
        self.rows = []


async def prepare_store(
    dsn: str,
    table: str,
    catalog: dict[str, Any],
    embedder: Any,
) -> tuple[int, dict[str, int]]:
    """建表 + 清空 + 灌入真实向量。返回 (迁移数, 灌入统计)。"""
    rows = iter_chunks(catalog)
    migrated = await apply_migrations(dsn)
    await reset_table(dsn, table)
    seeded = await seed_chunks(dsn, table, rows, embedder)
    return migrated, seeded


def build_service(dsn: str, table: str, embedder: Any, reranker: Any, top_k: int) -> RetrievalService:
    """生产检索链路：真实 PG 向量通道 + 真实 PG 词法通道 + RRF + 真实 rerank。"""
    return RetrievalService(
        repository=PgVectorRepository(dsn, table=table, dimensions=1024),
        embedder=embedder,
        top_k=top_k,
        lexical_repository=PgLexicalRepository(dsn, table=table),
        lexical_enabled=True,
        reranker=reranker,
        embedding_dimensions=1024,
    )


def document_scopes(catalog: dict[str, Any]) -> list[DocumentScope]:
    return [
        DocumentScope(document_id=_document_uuid(doc["document_id"]), index_version=INDEX_VERSION)
        for doc in catalog["documents"]
    ]


async def retrieve_with_retry(
    service: RetrievalService, question: str, scopes: Sequence[DocumentScope], attempts: int = 3
):
    """检索带有限重试：真实端点偶发超时不该让一次几十题的评测作废。

    重试只针对瞬时故障（超时/连接），不吞掉语义错误——重试次数记进逐题记录，
    报告里能看到哪几题是重试后才成功的。
    """
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            result = await service.retrieve(question, scopes)
            return result, attempt - 1
        except Exception as exc:  # noqa: BLE001 - 瞬时故障类型分散（超时/连接/HTTP）
            last_error = exc
            if attempt >= attempts:
                break
            await asyncio.sleep(0.5 * attempt)
    raise LiveEvalError(f"检索连续失败 {attempts} 次: {last_error}") from last_error


async def run_live(
    *,
    dsn: str,
    top_k: int = 5,
    catalog_path: Path = CATALOG_PATH,
    table: str = REAL_TABLE,
    seed: bool = True,
    repeat: int = 1,
) -> dict[str, Any]:
    catalog = load_catalog(catalog_path)
    rows = iter_chunks(catalog)
    embedder = _build_embedder()
    reranker = _build_reranker()

    migrated = 0
    seeded: dict[str, int] = {}
    if seed:
        migrated, seeded = await prepare_store(dsn, table, catalog, embedder)

    service = build_service(dsn, table, embedder, reranker, top_k)
    scopes = [
        DocumentScope(document_id=_document_uuid(doc["document_id"]), index_version=INDEX_VERSION)
        for doc in catalog["documents"]
    ]
    # (document_uuid, chunk_index) → chunk_id，以及反向，用于把返回块对回标签
    to_chunk_id = {(str(row["document_uuid"]), row["chunk_index"]): row["chunk_id"] for row in rows}
    chunk_ref = {row["chunk_id"]: (str(row["document_uuid"]), int(row["chunk_index"])) for row in rows}
    chunk_content = {row["chunk_id"]: row["content"] for row in rows}

    accumulator = _RunAccumulator()
    results = []
    latencies: list[float] = []
    embedding_chars = 0

    for _ in range(max(1, repeat)):
        for query in catalog["queries"]:
            started = time.perf_counter()
            retrieved, retries = await retrieve_with_retry(service, query["question"], scopes)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            latencies.append(elapsed_ms)
            embedding_chars += _chars(query["question"])

            returned_refs: list[ChunkRef] = [(str(chunk.document_id), chunk.chunk_index) for chunk in retrieved.chunks]
            relevant_refs: list[ChunkRef] = [chunk_ref[chunk_id] for chunk_id in query["relevant"]]
            result = compute_metrics(query["query_id"], query["question"], returned_refs, relevant_refs, ks=KS)
            results.append(result)

            returned_ids = [to_chunk_id.get(ref) for ref in returned_refs]
            top_id = returned_ids[0] if returned_ids else None
            # citation_check=false 的题（需反向推理 + 干扰辨析）不参与引用支持率：
            # 语料里没有单块能逐字支持这类答案，强行计入会把指标变成噪声。
            citation_checked = query.get("citation_check", True) is not False
            supported = bool(
                citation_checked and top_id and citation_supported(query["gold_answer"], chunk_content.get(top_id, ""))
            )
            accumulator.rows.append(
                {
                    "query_id": query["query_id"],
                    "question_type": query["question_type"],
                    "question": query["question"],
                    "gold_answer": query["gold_answer"],
                    "relevant": query["relevant"],
                    "returned": returned_ids,
                    "recall_at_k": {str(k): round(v, 4) for k, v in result.recall_at_k.items()},
                    "mrr": round(result.mrr, 4),
                    "ndcg_at_k": {str(k): round(v, 4) for k, v in result.ndcg_at_k.items()},
                    "citation_checked": citation_checked,
                    "top1_supported": supported if citation_checked else None,
                    # top_score 是融合后的向量余弦，供分数分布与 AUC 诊断：
                    # 「负例该不该拒答」不能只看一个写死的阈值，得先证明这个分数有区分力。
                    "top_score": round(retrieved.top_score, 4) if retrieved.chunks else 0.0,
                    "retrieval_retries": retries,
                    "latency_ms": round(elapsed_ms, 2),
                }
            )

        for negative in catalog["negative_queries"]:
            started = time.perf_counter()
            retrieved, _retries = await retrieve_with_retry(service, negative["question"], scopes)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            latencies.append(elapsed_ms)
            embedding_chars += _chars(negative["question"])
            top_score = retrieved.top_score if retrieved.chunks else 0.0
            returned_ids = [to_chunk_id.get((str(chunk.document_id), chunk.chunk_index)) for chunk in retrieved.chunks]
            accumulator.rows.append(
                {
                    "query_id": negative["query_id"],
                    "question_type": "unanswerable",
                    "question": negative["question"],
                    "unanswerable": True,
                    "returned": returned_ids,
                    "top_score": round(top_score, 4),
                    # 代理判定：融合分数达到阈值 ⇒ 系统会把它当答案，属于误召回
                    "false_hit": top_score >= NEGATIVE_SCORE_THRESHOLD,
                    "latency_ms": round(elapsed_ms, 2),
                }
            )

    summary = evaluate_queries(results, ks=KS)
    by_type: dict[str, dict[str, float]] = {}
    for question_type in sorted({query["question_type"] for query in catalog["queries"]}):
        subset = [
            row for row in accumulator.rows if row.get("question_type") == question_type and not row.get("unanswerable")
        ]
        if not subset:
            continue
        by_type[question_type] = {
            "query_count": len(subset),
            "recall_at_1": round(sum(row["recall_at_k"]["1"] for row in subset) / len(subset), 4),
            "mrr": round(sum(row["mrr"] for row in subset) / len(subset), 4),
            "ndcg_at_5": round(sum(row["ndcg_at_k"]["5"] for row in subset) / len(subset), 4),
        }

    negatives = [row for row in accumulator.rows if row.get("unanswerable")]
    negative_false_hit_rate = sum(1 for row in negatives if row["false_hit"]) / len(negatives) if negatives else 0.0
    positives = [row for row in accumulator.rows if not row.get("unanswerable")]
    citation_rows = [row for row in positives if row.get("citation_checked")]
    # gold-answer grounded 确定性检索地基指标：gold answer 关键片段是否被 top1 检索块覆盖。
    # 不是「模型实际回答被引用支持」；旧键 citation_support_rate 作为兼容别名保留。
    gold_answer_citation_support = sum(1 for row in citation_rows if row["top1_supported"])
    gold_answer_citation_support_rate = gold_answer_citation_support / len(citation_rows) if citation_rows else 0.0
    positive_scores = [row["top_score"] for row in positives]
    negative_scores = [row["top_score"] for row in negatives]
    negative_score_auc = rank_auc(positive_scores, negative_scores)

    embedding_tokens = _token_estimate(embedding_chars + sum(len(row["content"]) for row in rows))
    payload: dict[str, Any] = {
        "suite": "retrieval-live",
        "store": "pg",
        "table": table,
        "index_version": INDEX_VERSION,
        "top_k": top_k,
        "catalog_version": catalog["version"],
        "catalog_verification": verification_summary(catalog),
        "query_count": summary.query_count,
        "negative_query_count": len(negatives),
        "repeat": max(1, repeat),
        "recall_at_k": {str(k): round(v, 4) for k, v in summary.recall_at_k.items()},
        "mrr": round(summary.mrr, 4),
        "ndcg_at_k": {str(k): round(v, 4) for k, v in summary.ndcg_at_k.items()},
        "by_question_type": by_type,
        "gold_answer_citation_support_rate": round(gold_answer_citation_support_rate, 4),
        # Backward-compatible alias: historical name meant gold-answer grounded support.
        "citation_support_rate": round(gold_answer_citation_support_rate, 4),
        "gold_answer_citation_checked_count": len(citation_rows),
        "citation_checked_count": len(citation_rows),
        "negative_false_hit_rate": round(negative_false_hit_rate, 4),
        "negative_false_hit_rate_at_operating_point": round(
            sum(1 for row in negatives if row["top_score"] >= OBSERVED_OPERATING_POINT) / len(negatives), 4
        )
        if negatives
        else 0.0,
        "negative_false_hits": [row["query_id"] for row in negatives if row["false_hit"]],
        "negative_score_threshold": NEGATIVE_SCORE_THRESHOLD,
        "observed_operating_point": OBSERVED_OPERATING_POINT,
        "score_separation": {
            "positive_top1_score_mean": round(sum(positive_scores) / len(positive_scores), 4)
            if positive_scores
            else 0.0,
            "negative_top_score_mean": round(sum(negative_scores) / len(negative_scores), 4)
            if negative_scores
            else 0.0,
            "negative_top_score_min": round(min(negative_scores), 4) if negative_scores else 0.0,
            "negative_top_score_max": round(max(negative_scores), 4) if negative_scores else 0.0,
            "auc": round(negative_score_auc, 4),
            "note": "AUC 才是「这个分数能不能分有/无答案」的证据；固定阈值 0.5 对真实语义模型无区分力",
        },
        "latency_ms": {
            "p50": round(_percentile(latencies, 0.5), 2),
            "p95": round(_percentile(latencies, 0.95), 2),
            "max": round(max(latencies), 2) if latencies else 0.0,
        },
        "cost": {
            "embedding_tokens_estimate": embedding_tokens,
            "note": "估算值（字符数/1.5），非账单；单价未配置时不给金额",
        },
        "seeded": seeded,
        "migrations_applied": migrated,
    }
    prices = _prices()
    if prices:
        payload["cost"].update(prices)
    payload["per_query"] = [
        {
            "query_id": result.query_id,
            "question": result.question,
            "recall_at_k": {str(k): round(v, 4) for k, v in result.recall_at_k.items()},
            "mrr": round(result.mrr, 4),
            "ndcg_at_k": {str(k): round(v, 4) for k, v in result.ndcg_at_k.items()},
        }
        for result in results
    ]
    payload["negatives"] = [
        {"query_id": row["query_id"], "top_score": row["top_score"], "false_hit": row["false_hit"]} for row in negatives
    ]
    payload["_records"] = accumulator.rows
    if hasattr(embedder, "aclose"):
        await embedder.aclose()
    if hasattr(reranker, "aclose"):
        await reranker.aclose()
    return payload


def _prices() -> dict[str, float]:
    result: dict[str, float] = {}
    embedding_price = os.getenv("DOCQA_EVAL_PRICE_EMBEDDING_PER_1K", "").strip()
    rerank_price = os.getenv("DOCQA_EVAL_PRICE_RERANK_PER_1K", "").strip()
    if embedding_price:
        result["embedding_price_per_1k_tokens"] = float(embedding_price)
    if rerank_price:
        result["rerank_price_per_1k_tokens"] = float(rerank_price)
    return result


# ---------------------------------------------------------------------------
# 原始记录与门禁
# ---------------------------------------------------------------------------


def _git_sha() -> str:
    try:
        return subprocess.run(  # noqa: S603
            ["git", "rev-parse", "--short=7", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "nogit"


def _environment() -> dict[str, str]:
    """环境快照：只记录非敏感项，密钥一律折叠为长度，绝不落盘明文。"""
    snapshot: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        value = os.getenv(key, "")
        if value:
            snapshot[key] = value
    for key in ("DOCQA_EMBEDDING_API_KEY", "DOCQA_RERANK_API_KEY", "DASHSCOPE_API_KEY"):
        value = os.getenv(key, "")
        if value:
            snapshot[key] = f"<set:len={len(value)}>"
    return snapshot


def write_run_record(payload: dict[str, Any], *, runs_dir: Path | None = None) -> Path:
    """落盘原始记录：config.json + report.json + per_question.jsonl。"""
    root = runs_dir or (Path(__file__).with_name(RUNS_DIRNAME))
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{_git_sha()}"
    directory = root / run_id
    directory.mkdir(parents=True, exist_ok=True)

    records = payload.pop("_records", [])
    config = {
        "run_id": run_id,
        "git_sha": _git_sha(),
        "started_at": datetime.now(UTC).isoformat(),
        "catalog_version": payload.get("catalog_version"),
        "store": payload.get("store"),
        "table": payload.get("table"),
        "top_k": payload.get("top_k"),
        "environment": _environment(),
        "negative_score_threshold": payload.get("negative_score_threshold"),
    }
    # 新套件（如闭环对照）把自己的非敏感运行参数放在 run_config，原样落入 config.json。
    extra_config = payload.get("run_config")
    if isinstance(extra_config, dict):
        config["run_config"] = extra_config
    (directory / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (directory / "report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (directory / "per_question.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return directory


def load_gates(path: Path = GATES_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        gates: dict[str, Any] = json.load(handle)
    return gates


def gate_violations(payload: dict[str, Any], gates: dict[str, Any]) -> list[str]:
    """按冻结口径判定门禁。低于是缺陷，不是「阈值该调」——除非评审后改 gates_v2.json。

    注意 `negative_false_hit_rate` **不是**门禁项：首轮实测表明「按固定分数阈值判有无答案」
    是两难的（正负例分布重叠：正例最低 0.6955 / 负例最高 0.7118），任何阈值都会牺牲一侧。
    检索层的硬门禁因此改用与阈值无关的 AUC；拒答的硬门禁在生成层
    （`eval/answers.py` 的拒答准确率）。
    """
    retrieval = gates["retrieval"]
    separation = payload.get("score_separation", {})
    violations: list[str] = []
    # (门禁键, 报告字段, 子键, 方向, 展示名)
    checks = (
        ("recall_at_5", "recall_at_k", "5", "min", "Recall@5"),
        ("mrr", "mrr", None, "min", "MRR"),
        ("ndcg_at_5", "ndcg_at_k", "5", "min", "nDCG@5"),
        (
            "citation_support_rate",
            "gold_answer_citation_support_rate",
            "citation_support_rate",
            "min",
            "gold answer 引用覆盖率(检索地基)",
        ),
        ("negative_score_auc", None, None, "min", "正负例分数 AUC"),
    )
    for gate_key, payload_key, legacy_key, bound, label in checks:
        if payload_key is None:
            actual = float(separation.get("auc", 0.0))
        elif gate_key == "citation_support_rate":
            actual = payload.get(payload_key, payload.get(legacy_key))
        else:
            actual = payload[payload_key] if legacy_key is None else payload[payload_key][legacy_key]
        threshold = retrieval[gate_key]["max"] if bound == "max" else retrieval[gate_key]["min"]
        failed = actual > threshold if bound == "max" else actual < threshold
        if failed:
            violations.append(f"{label} {actual} 不满足 {bound} {threshold}")
    return violations


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _run_async(coro: Any) -> Any:
    """Windows 上 psycopg 异步连接必须跑在 SelectorEventLoop（默认 Proactor 会直接拒绝）。

    与 closed_loop._run_async 同口径：Linux/WSL 行为不变，CLI 入口不再因平台差异直接崩。
    """
    if sys.platform == "win32":
        if sys.version_info >= (3, 12):
            return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    return asyncio.run(coro)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docqa_ai.eval.live", description="真实 PG 混合检索评测")
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--repeat", type=int, default=1, help="重复轮数，用于均值与波动")
    parser.add_argument("--no-seed", action="store_true", help="复用库中已有向量（不重建）")
    parser.add_argument("--runs-dir", type=Path, default=None)
    parser.add_argument("--gate", action="store_true", help="按 gates_v2.json 判定门禁，不通过则非零退出")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args(list(argv) if argv is not None else None)

    dsn = os.getenv("DOCQA_EVAL_PG_DSN", "").strip()
    if not dsn:
        print("需要 DOCQA_EVAL_PG_DSN（真实 PG 连接串）", file=sys.stderr)
        return 2

    payload = _run_async(
        run_live(
            dsn=dsn,
            top_k=args.top_k,
            catalog_path=args.catalog,
            seed=not args.no_seed,
            repeat=args.repeat,
        )
    )
    directory = write_run_record(payload, runs_dir=args.runs_dir)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"run: {directory}")
        print(
            f"queries={payload['query_count']} neg={payload['negative_query_count']} "
            f"R@1={payload['recall_at_k']['1']} R@5={payload['recall_at_k']['5']} "
            f"MRR={payload['mrr']} nDCG@5={payload['ndcg_at_k']['5']}"
        )
        print(
            f"gold_answer_citation_support={payload['gold_answer_citation_support_rate']} "
            f"neg_false_hit={payload['negative_false_hit_rate']} "
            f"latency p50={payload['latency_ms']['p50']}ms p95={payload['latency_ms']['p95']}ms"
        )
        for question_type, stats in payload["by_question_type"].items():
            print(
                f"  {question_type:<14} n={stats['query_count']:<3} "
                f"R@1={stats['recall_at_1']} MRR={stats['mrr']} nDCG@5={stats['ndcg_at_5']}"
            )

    if args.gate:
        violations = gate_violations(payload, load_gates())
        for violation in violations:
            print(f"GATE FAIL: {violation}", file=sys.stderr)
        return 1 if violations else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
