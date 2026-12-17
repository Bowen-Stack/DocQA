"""DocQA RAGAS 口径评测：检索上下文指标 + 独立 LLM judge 三项答案指标 + 置信区间。

设计取舍：
- 不把 ragas 包拖进 --require-hashes 依赖锁（它会拉入 langchain-community / datasets 等
  大量传递依赖）。这里用 ~300 行实现与 RAGAS 同名的五项指标，口径写清楚、可审计：
    · context_precision：AP@k（相关块在返回序列中的平均精度）
    · context_recall：前 k 个结果覆盖全部金标相关块的比例
    · faithfulness / answer_relevancy / answer_correctness：独立 judge 模型打 0~1 分
- judge 独立性强校验：默认 judge 模型为 deepseek-chat（与 qwen-plus 不同家族），
  也可通过 DOCQA_JUDGE_MODEL / DOCQA_JUDGE_BASE_URL / DOCQA_JUDGE_API_KEY 指定；
  报告里显式记录 sameModel / sameFamily / sameHost，同源时标 warning。
- 置信区间用固定种子的 bootstrap（默认 1000 次重采样，95% 区间），同数据重复运行结果一致。
- 无任何密钥时可跑 --offline：只算检索侧 context precision/recall/MRR（离线哈希 embedding），
  用于 CI 与回归；接真实模型时用 --live 产出完整五项指标。

用法（ai-python 目录）：
    python -m docqa_ai.eval.ragas_eval --offline --report ragas-offline.json
    python -m docqa_ai.eval.ragas_eval --live --sample 50 --report ragas-live.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from docqa_ai.eval.live import LiveEvalError, validate_catalog
from docqa_ai.protocol.models import DocumentScope
from docqa_ai.providers.embeddings import OfflineEmbeddingProvider
from docqa_ai.providers.planner import ContextBlock, OpenAIPlanner, PlanContext
from docqa_ai.providers.rerank import NoopRerank
from docqa_ai.rag.repository import ChunkRecord, InMemoryVectorRepository
from docqa_ai.rag.service import RetrievalService

CATALOG_V3 = Path(__file__).with_name("corpus_v3.json")
INDEX_VERSION = "v3"
DEFAULT_DIMENSIONS = 1024
ANSWER_METRICS = ("faithfulness", "answer_relevancy", "answer_correctness")
CONTEXT_METRICS = ("context_precision", "context_recall", "mrr")


class RagasEvalError(Exception):
    """评测输入或 judge 输出不合法。"""


# ---------------------------------------------------------------------------
# 指标
# ---------------------------------------------------------------------------


def average_precision(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    """RAGAS context_precision 的 AP@k 口径：只统计命中位置的精确率均值。"""
    rel = set(relevant)
    if not rel:
        return 0.0
    hits = 0
    total = 0.0
    for rank, chunk_id in enumerate(retrieved[:k], start=1):
        if chunk_id in rel:
            hits += 1
            total += hits / rank
    denominator = min(len(rel), k)
    return total / denominator if denominator else 0.0


def context_recall(retrieved: Sequence[str], relevant: Sequence[str], k: int) -> float:
    rel = set(relevant)
    if not rel:
        return 0.0
    return len(set(retrieved[:k]) & rel) / len(rel)


def reciprocal_rank(retrieved: Sequence[str], relevant: Sequence[str]) -> float:
    rel = set(relevant)
    for rank, chunk_id in enumerate(retrieved, start=1):
        if chunk_id in rel:
            return 1.0 / rank
    return 0.0


def bootstrap_ci(
    values: Sequence[float], *, samples: int = 1000, seed: int = 42, alpha: float = 0.05
) -> list[float]:
    """固定种子的 percentile bootstrap 置信区间；空样本返回 [0, 0]。"""
    if not values:
        return [0.0, 0.0]
    rng = random.Random(seed)
    n = len(values)
    means: list[float] = []
    for _ in range(samples):
        means.append(sum(values[rng.randrange(n)] for _ in range(n)) / n)
    means.sort()
    lo = max(0, int((alpha / 2) * (samples - 1)))
    hi = min(samples - 1, int((1 - alpha / 2) * (samples - 1)))
    return [round(means[lo], 4), round(means[hi], 4)]


def metric_block(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        return {"mean": 0.0, "ci95": [0.0, 0.0], "n": 0}
    return {
        "mean": round(sum(values) / len(values), 4),
        "ci95": bootstrap_ci(values),
        "n": len(values),
    }


# ---------------------------------------------------------------------------
# 文档与 chunk 映射
# ---------------------------------------------------------------------------


def build_chunk_map(catalog: dict[str, Any]) -> tuple[dict[tuple[str, int], str], dict[str, str]]:
    """返回 (str(doc_uuid), chunk_index) -> chunk_id 与 chunk_id -> doc_type。"""
    by_position: dict[tuple[str, int], str] = {}
    doc_type_by_chunk: dict[str, str] = {}
    for doc in catalog["documents"]:
        doc_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"docqa-eval:{doc['document_id']}")
        doc_type = str(doc.get("doc_type") or "legal_statute")
        for chunk in doc["chunks"]:
            by_position[(str(doc_uuid), int(chunk["chunk_index"]))] = chunk["chunk_id"]
            doc_type_by_chunk[chunk["chunk_id"]] = doc_type
    return by_position, doc_type_by_chunk


async def _build_index(
    catalog: dict[str, Any], *, dimensions: int
) -> tuple[InMemoryVectorRepository, Any, list[DocumentScope], dict[tuple[str, int], str]]:
    embedder = OfflineEmbeddingProvider(dimensions=dimensions)
    repository = InMemoryVectorRepository()
    scopes: list[DocumentScope] = []
    for doc in catalog["documents"]:
        doc_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"docqa-eval:{doc['document_id']}")
        scopes.append(DocumentScope(document_id=doc_uuid, index_version=INDEX_VERSION))
        texts = [chunk["text"] for chunk in doc["chunks"]]
        vectors = await embedder.embed(texts, 30.0)
        for chunk, vector in zip(doc["chunks"], vectors, strict=True):
            repository.add(
                ChunkRecord(
                    vector_id=uuid.uuid5(doc_uuid, f"chunk:{chunk['chunk_index']}"),
                    document_id=doc_uuid,
                    chunk_index=int(chunk["chunk_index"]),
                    content=chunk["text"],
                    embedding=tuple(vector),
                    metadata={"index_version": INDEX_VERSION},
                    tenant_id="",
                )
            )
    chunk_map, _ = build_chunk_map(catalog)
    return repository, embedder, scopes, chunk_map


# ---------------------------------------------------------------------------
# 独立 judge
# ---------------------------------------------------------------------------

_JUDGE_PROMPT = """你是 RAG 评测员。给定问题、检索上下文、模型回答与标准答案，按以下口径打分（0 到 1）：
- faithfulness：回答中的事实性陈述是否都能从上下文中得到支持；编造或与上下文矛盾扣分。
- answer_relevancy：回答是否直接、完整地回应了问题；答非所问或回避扣分。
- answer_correctness：回答与标准答案在事实层面是否一致（语义等价即可，不要求字面相同）。
只输出一个 JSON 对象，不要 Markdown 代码块或多余文字：
{"faithfulness": 0.0, "answer_relevancy": 0.0, "answer_correctness": 0.0, "reason": "简短中文说明"}"""


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise RagasEvalError("judge response does not contain a JSON object")
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except ValueError as exc:
        raise RagasEvalError(f"judge response is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RagasEvalError("judge response JSON is not an object")
    return parsed


class RagasJudge:
    """OpenAI 兼容 judge 客户端；返回三项 0~1 分与理由。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        self.model = model
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._client = client if client is not None else httpx.AsyncClient()
        self._owns_client = client is None
        self._timeout_s = timeout_s

    async def score(
        self,
        question: str,
        contexts: Sequence[str],
        answer: str,
        ground_truth: str,
    ) -> dict[str, Any]:
        joined = "\n---\n".join(contexts)
        user_prompt = (
            f"<question>\n{question}\n</question>\n\n"
            f"<contexts>\n{joined}\n</contexts>\n\n"
            f"<answer>\n{answer}\n</answer>\n\n"
            f"<ground_truth>\n{ground_truth}\n</ground_truth>"
        )
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": _JUDGE_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0,
            "max_tokens": 300,
        }
        try:
            response = await self._client.post(
                f"{self._base_url}/chat/completions",
                json=payload,
                headers=headers,
                timeout=httpx.Timeout(self._timeout_s, connect=min(3.0, self._timeout_s)),
            )
        except httpx.HTTPError as exc:
            raise RagasEvalError(f"judge request failed: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise RagasEvalError(f"judge provider returned {response.status_code}")
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise RagasEvalError("judge response is malformed") from exc
        return validate_verdict(_parse_json_object(content))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def validate_verdict(parsed: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ANSWER_METRICS:
        value = parsed.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.0:
            raise RagasEvalError(f"judge verdict {key} must be a number in [0, 1]")
        out[key] = float(value)
    out["reason"] = str(parsed.get("reason", ""))[:500]
    return out


def model_family(model: str) -> str:
    return re.split(r"[-_/.:]", model.strip().lower())[0] if model.strip() else ""


def judge_independence(
    planner_model: str, planner_base_url: str, judge_model: str, judge_base_url: str
) -> dict[str, Any]:
    same_model = planner_model.strip().lower() == judge_model.strip().lower()
    same_family = model_family(planner_model) == model_family(judge_model)
    same_host = (
        urlparse(planner_base_url).netloc.lower() == urlparse(judge_base_url).netloc.lower()
    )
    independent = not (same_model or same_family or same_host)
    warnings: list[str] = []
    if same_model:
        warnings.append("judge 与生成模型完全相同，存在自评宽容偏差")
    elif same_family:
        warnings.append("judge 与生成模型同厂商/同家族，建议换用不同家族模型")
    if same_host:
        warnings.append("judge 与生成模型使用同一端点主机，独立性存疑")
    return {
        "sameModel": same_model,
        "sameFamily": same_family,
        "sameHost": same_host,
        "independent": independent,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 评测主流程
# ---------------------------------------------------------------------------


async def run_ragas_eval(
    catalog: dict[str, Any],
    *,
    top_k: int = 5,
    max_contexts: int = 3,
    sample: int | None = None,
    negative_threshold: float = 0.5,
    answerer: Callable[[str, list[str]], Awaitable[str]] | None = None,
    judge: Any | None = None,
    judge_info: dict[str, Any] | None = None,
    generator_model: str = "",
    dimensions: int = DEFAULT_DIMENSIONS,
) -> dict[str, Any]:
    validate_catalog(catalog)
    repository, embedder, scopes, chunk_map = await _build_index(catalog, dimensions=dimensions)
    service = RetrievalService(
        repository,
        embedder,
        top_k=max(top_k, max_contexts),
        min_score=0.0,
        lexical_enabled=False,
        reranker=NoopRerank(),
        embedding_dimensions=dimensions,
    )
    _, doc_type_by_chunk = build_chunk_map(catalog)

    queries = list(catalog["queries"])
    if sample is not None and sample < len(queries):
        rng = random.Random(20261217)
        queries = rng.sample(queries, sample)
        order = {q["query_id"]: i for i, q in enumerate(catalog["queries"])}
        queries.sort(key=lambda q: order[q["query_id"]])

    per_query: list[dict[str, Any]] = []
    try:
        for query in queries:
            retrieved = await service.retrieve(query["question"], scopes)
            retrieved_ids = [
                chunk_map[(str(chunk.document_id), int(chunk.chunk_index))]
                for chunk in retrieved.chunks
                if (str(chunk.document_id), int(chunk.chunk_index)) in chunk_map
            ]
            useful = retrieved_ids[:top_k]
            relevant = list(query.get("relevant") or [])
            entry: dict[str, Any] = {
                "query_id": query["query_id"],
                "question": query["question"],
                "question_type": query.get("question_type", ""),
                "doc_type": doc_type_by_chunk.get(relevant[0], "unknown") if relevant else "unknown",
                "retrieved": useful,
                "relevant": relevant,
                "topScore": round(float(retrieved.top_score), 4),
                "context_precision": round(average_precision(useful, relevant, top_k), 4),
                "context_recall": round(context_recall(useful, relevant, top_k), 4),
                "mrr": round(reciprocal_rank(useful, relevant), 4),
            }
            if answerer is not None and judge is not None:
                context_texts = [
                    chunk.content for chunk in retrieved.chunks[:max_contexts]
                ]
                answer = await answerer(query["question"], context_texts)
                verdict = await judge.score(
                    query["question"], context_texts, answer, str(query["gold_answer"])
                )
                entry.update(
                    {
                        "answer": answer[:1000],
                        "faithfulness": round(verdict["faithfulness"], 4),
                        "answer_relevancy": round(verdict["answer_relevancy"], 4),
                        "answer_correctness": round(verdict["answer_correctness"], 4),
                        "judgeReason": verdict.get("reason", ""),
                    }
                )
            per_query.append(entry)

        negative_rows: list[dict[str, Any]] = []
        for negative in catalog.get("negative_queries") or []:
            retrieved = await service.retrieve(negative["question"], scopes)
            top_score = round(float(retrieved.top_score), 4)
            negative_rows.append(
                {
                    "query_id": negative["query_id"],
                    "question": negative["question"],
                    "topScore": top_score,
                    "falsePositive": top_score >= negative_threshold,
                }
            )
    finally:
        closer = getattr(service, "aclose", None)
        if closer is not None:
            await closer()

    return build_report(
        catalog,
        per_query,
        negative_rows,
        answerer_enabled=answerer is not None and judge is not None,
        judge_info=judge_info,
        generator_model=generator_model,
        top_k=top_k,
        negative_threshold=negative_threshold,
    )


def build_report(
    catalog: dict[str, Any],
    per_query: list[dict[str, Any]],
    negatives: list[dict[str, Any]],
    *,
    answerer_enabled: bool,
    judge_info: dict[str, Any] | None,
    generator_model: str,
    top_k: int,
    negative_threshold: float,
) -> dict[str, Any]:
    metric_names = list(CONTEXT_METRICS) + (list(ANSWER_METRICS) if answerer_enabled else [])
    metrics = {
        name: metric_block([float(row[name]) for row in per_query if name in row])
        for name in metric_names
    }
    by_doc_type: dict[str, dict[str, Any]] = {}
    for row in per_query:
        bucket = by_doc_type.setdefault(row["doc_type"], {"n": 0, "_rows": []})
        bucket["n"] += 1
        bucket["_rows"].append(row)
    for bucket in by_doc_type.values():
        rows = bucket.pop("_rows")
        for name in metric_names:
            values = [float(r[name]) for r in rows if name in r]
            if values:
                bucket[name] = round(sum(values) / len(values), 4)
    false_positives = sum(1 for row in negatives if row["falsePositive"])
    return {
        "suite": "ragas",
        "mode": "live-answer+judge" if answerer_enabled else "offline-retrieval",
        "dataset": {
            "name": catalog.get("name"),
            "version": catalog.get("version"),
            "documents": len(catalog["documents"]),
            "queries": len(per_query),
            "negativeQueries": len(negatives),
            "docTypes": sorted(
                {str(d.get("doc_type") or "legal_statute") for d in catalog["documents"]}
            ),
        },
        "generatedAt": datetime.now(UTC).isoformat(),
        "topK": top_k,
        "metrics": metrics,
        "byDocType": dict(sorted(by_doc_type.items())),
        "negative": {
            "count": len(negatives),
            "threshold": negative_threshold,
            "falsePositiveRate": round(false_positives / len(negatives), 4) if negatives else 0.0,
            "meanTopScore": (
                round(sum(r["topScore"] for r in negatives) / len(negatives), 4)
                if negatives
                else 0.0
            ),
        },
        "generator": {"model": generator_model} if generator_model else None,
        "judge": judge_info,
        "perQuery": per_query,
        "negativeQueries": negatives,
    }


# ---------------------------------------------------------------------------
# live 装配与 CLI
# ---------------------------------------------------------------------------


def _build_live_components(
    catalog: dict[str, Any],
) -> tuple[Callable[[str, list[str]], Awaitable[str]], Any, dict[str, Any], Any]:
    planner_base = os.getenv("DOCQA_LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    planner_key = os.getenv("DOCQA_LLM_API_KEY") or os.getenv("DASHSCOPE_API_KEY", "")
    planner_model = os.getenv("DOCQA_EVAL_PLANNER_MODEL", "qwen-plus")
    judge_base = os.getenv("DOCQA_JUDGE_BASE_URL", "")
    judge_key = os.getenv("DOCQA_JUDGE_API_KEY", "")
    judge_model = os.getenv("DOCQA_JUDGE_MODEL", "deepseek-chat")
    if not planner_key:
        raise RagasEvalError("live 模式需要 DOCQA_LLM_API_KEY 或 DASHSCOPE_API_KEY")
    if not judge_base or not judge_key:
        raise RagasEvalError(
            "live 模式需要独立的 judge 配置：DOCQA_JUDGE_BASE_URL / DOCQA_JUDGE_API_KEY / "
            "DOCQA_JUDGE_MODEL（默认 deepseek-chat，建议与生成模型不同家族）"
        )
    planner = OpenAIPlanner(planner_base, planner_key, planner_model)
    judge = RagasJudge(judge_base, judge_key, judge_model)
    info = {
        "model": judge_model,
        "baseHost": urlparse(judge_base).netloc,
        "generatorModel": planner_model,
        "generatorBaseHost": urlparse(planner_base).netloc,
        **judge_independence(planner_model, planner_base, judge_model, judge_base),
    }

    async def answerer(question: str, contexts: list[str]) -> str:
        blocks = tuple(
            ContextBlock(
                index=i,
                document_id=uuid.uuid5(uuid.NAMESPACE_URL, f"docqa-ragas-ctx:{i}"),
                chunk_index=i,
                content=text,
                score=0.0,
            )
            for i, text in enumerate(contexts)
        )
        output = await planner.plan(
            PlanContext(
                question=question,
                history=(),
                context_blocks=blocks,
                observations=(),
                allowed_tools=(),
                round_number=1,
                max_rounds=1,
                max_output_tokens=512,
                model=planner_model,
            ),
            60.0,
        )
        return output.answer

    return answerer, judge, info, planner


def _print_summary(report: dict[str, Any]) -> None:
    ds = report["dataset"]
    print(
        f"RAGAS report [{report['mode']}] dataset={ds['version']} docs={ds['documents']} "
        f"queries={ds['queries']} negatives={ds['negativeQueries']}"
    )
    for name, block in report["metrics"].items():
        print(f"  {name:<20} {block['mean']:.4f}  CI95={block['ci95']}  n={block['n']}")
    neg = report["negative"]
    print(f"  negatives: falsePositiveRate={neg['falsePositiveRate']:.3f} meanTopScore={neg['meanTopScore']}")
    judge = report.get("judge")
    if judge and not judge.get("independent", True):
        print(f"  WARNING judge independence: {judge.get('warnings')}")
    for doc_type, bucket in report["byDocType"].items():
        parts = " ".join(f"{k}={v}" for k, v in bucket.items() if k != "n")
        print(f"  [{doc_type}] n={bucket['n']} {parts}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="docqa_ai.eval.ragas_eval", description="DocQA RAGAS 口径评测"
    )
    parser.add_argument("--catalog", type=Path, default=CATALOG_V3)
    parser.add_argument("--live", action="store_true", help="调真实生成模型 + 独立 judge")
    parser.add_argument("--sample", type=int, default=None, help="只评测固定抽样的 N 条正例")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--max-contexts", type=int, default=3)
    parser.add_argument("--negative-threshold", type=float, default=0.5)
    parser.add_argument("--report", type=Path, default=None, help="写入 JSON 报告")
    args = parser.parse_args(argv)

    try:
        catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"无法读取题集: {exc}", file=sys.stderr)
        return 2

    async def _run() -> int:
        answerer = judge = None
        judge_info = None
        generator_model = ""
        planner = None
        judge_client = None
        if args.live:
            answerer, judge, judge_info, planner = _build_live_components(catalog)
            generator_model = str(judge_info.get("generatorModel", ""))
            judge_client = judge
        try:
            report = await run_ragas_eval(
                catalog,
                top_k=args.top_k,
                max_contexts=args.max_contexts,
                sample=args.sample,
                negative_threshold=args.negative_threshold,
                answerer=answerer,
                judge=judge,
                judge_info=judge_info,
                generator_model=generator_model,
            )
        finally:
            if judge_client is not None:
                await judge_client.aclose()
            if planner is not None:
                await planner.aclose()
        _print_summary(report)
        if args.report:
            args.report.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(f"report written: {args.report}")
        return 0

    try:
        return asyncio.run(_run())
    except (RagasEvalError, LiveEvalError) as exc:
        print(f"ragas eval 失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
