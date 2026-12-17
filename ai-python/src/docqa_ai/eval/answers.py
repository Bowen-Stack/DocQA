"""生成层评测：真实 LLM 在真实检索结果上作答，量「拒答质量」与「引用支持率」。

为什么需要独立一层：检索层的融合分数不能判「有没有答案」——首轮实测里 8 条无答案题
有 7 条的 top_score 越过 0.5，与正例分布大面积重叠。把拒答硬门禁压在那条阈值上，
等于用一把没有刻度的尺子量长度。真正该问的是「模型拿到这些块，会不会拒答」，
所以这一层直接量模型行为。

口径（见 docs/02-design/eval-protocol.md §5）：

- 拒答准确率 = 无答案题中真正拒答（refused=true）的比例，硬门禁；
- 误拒答率 = 有答案题中被拒答的比例，硬门禁上限，防止「一律拒答」刷分；
- 引用支持率 = 回答所引用的块是否逐字支持 gold_answer 要点（确定性校验，不用 LLM 自评）；
- token 与 ttft 取接口返回的真实 usage，不用估算值冒充账单。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

from docqa_ai.agent.rag_prompts import ANSWER_SYSTEM_PROMPT as _SYSTEM_PROMPT
from docqa_ai.agent.rag_prompts import build_answer_prompt as build_prompt
from docqa_ai.eval.live import (
    CATALOG_PATH,
    KS,
    REAL_TABLE,
    LiveEvalError,
    _build_embedder,
    _build_reranker,
    _git_sha,
    _percentile,
    build_service,
    citation_supported,
    document_scopes,
    iter_chunks,
    load_catalog,
    load_gates,
    prepare_store,
    retrieve_with_retry,
    verification_summary,
    write_run_record,
)

ANSWER_BASE_URL = os.getenv("DOCQA_ANSWER_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
ANSWER_MODEL = os.getenv("DOCQA_ANSWER_MODEL", "qwen-plus")
_MAX_TOKENS = 512
_JSON_RETRY = 1


class AnswerEvalError(Exception):
    """生成层评测前置条件不满足。"""


def _api_key() -> str:
    for name in ("DOCQA_ANSWER_API_KEY", "DASHSCOPE_API_KEY"):
        value = os.getenv(name, "")
        if value:
            return value
    return ""


def parse_verdict(content: str) -> dict[str, Any]:
    """解析模型输出。容错只做「剥代码块 + 取第一个 JSON 对象」，不猜内容。"""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :] if "{" in text else text
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise AnswerEvalError(f"模型未返回 JSON: {content[:160]}")
    payload = json.loads(text[start : end + 1])
    if not isinstance(payload, dict):
        raise AnswerEvalError("模型返回的 JSON 不是对象")
    refused = payload.get("refused")
    if not isinstance(refused, bool):
        raise AnswerEvalError("refused 字段缺失或不是布尔值")
    citations = payload.get("citations", [])
    if not isinstance(citations, list) or not all(isinstance(item, int) for item in citations):
        raise AnswerEvalError("citations 必须是整数数组")
    return {
        "answer": str(payload.get("answer", "")),
        "citations": citations,
        "refused": refused,
    }


async def _call_llm(client: httpx.AsyncClient, question: str, chunks: Sequence[str], api_key: str) -> dict[str, Any]:
    payload = {
        "model": ANSWER_MODEL,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": build_prompt(question, chunks)},
        ],
        "max_tokens": _MAX_TOKENS,
        "temperature": 0,
    }
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    started = time.perf_counter()
    response = await client.post(f"{ANSWER_BASE_URL.rstrip('/')}/chat/completions", json=payload, headers=headers)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if response.status_code != 200:
        raise AnswerEvalError(f"chat 调用失败 http={response.status_code} body={response.text[:160]}")
    body = response.json()
    content = body["choices"][0]["message"]["content"]
    usage = body.get("usage", {})
    return {
        "content": content,
        "latency_ms": elapsed_ms,
        "prompt_tokens": int(usage.get("prompt_tokens", 0)),
        "completion_tokens": int(usage.get("completion_tokens", 0)),
    }


async def run_answers(
    *,
    dsn: str,
    top_k: int = 5,
    catalog_path: Path = CATALOG_PATH,
    table: str = REAL_TABLE,
    seed: bool = True,
) -> dict[str, Any]:
    api_key = _api_key()
    if not api_key and seed:
        # 只重建库不需要 LLM，但作答必须要有；这里提前失败，别跑到一半才发现
        raise AnswerEvalError("需要 DOCQA_ANSWER_API_KEY 或 DASHSCOPE_API_KEY")
    catalog = load_catalog(catalog_path)
    rows = iter_chunks(catalog)
    embedder = _build_embedder()
    reranker = _build_reranker()
    if seed:
        await prepare_store(dsn, table, catalog, embedder)
    service = build_service(dsn, table, embedder, reranker, top_k)
    scopes = document_scopes(catalog)
    by_ref = {(str(row["document_uuid"]), row["chunk_index"]): row["chunk_id"] for row in rows}
    content_by_id = {row["chunk_id"]: row["content"] for row in rows}

    records: list[dict[str, Any]] = []
    latencies: list[float] = []
    prompt_tokens = 0
    completion_tokens = 0

    async with httpx.AsyncClient(timeout=60.0) as client:
        items: list[tuple[str, str, bool, dict[str, Any] | None]] = []
        for query in catalog["queries"]:
            items.append((query["query_id"], query["question"], False, query))
        for negative in catalog["negative_queries"]:
            items.append((negative["query_id"], negative["question"], True, None))

        for query_id, question, unanswerable, query in items:
            retrieved, retries = await retrieve_with_retry(service, question, scopes)
            chunk_ids = [by_ref.get((str(chunk.document_id), chunk.chunk_index)) for chunk in retrieved.chunks]
            texts = [content_by_id[chunk_id] for chunk_id in chunk_ids if chunk_id]
            if not texts:
                records.append(
                    {
                        "query_id": query_id,
                        "unanswerable": unanswerable,
                        "retrieved": 0,
                        "refused": True,
                        "refused_because_no_chunk": True,
                        "citations_valid": True,
                        "citation_supported": None,
                        "retrieval_retries": retries,
                        "latency_ms": 0.0,
                    }
                )
                continue

            verdict = None
            error = ""
            for attempt in range(_JSON_RETRY + 1):
                try:
                    raw = await _call_llm(client, question, texts, api_key)
                    latencies.append(raw["latency_ms"])
                    prompt_tokens += raw["prompt_tokens"]
                    completion_tokens += raw["completion_tokens"]
                    verdict = parse_verdict(raw["content"])
                    break
                except (AnswerEvalError, json.JSONDecodeError) as exc:
                    error = str(exc)[:200]
                    if attempt >= _JSON_RETRY:
                        break
            if verdict is None:
                records.append(
                    {
                        "query_id": query_id,
                        "unanswerable": unanswerable,
                        "retrieved": len(texts),
                        "refused": None,
                        "parse_error": error,
                        "citations_valid": False,
                        "citation_supported": None,
                    }
                )
                continue

            citations_valid = all(1 <= index <= len(texts) for index in verdict["citations"])
            supported: bool | None = None
            if not unanswerable and query is not None and query.get("citation_check", True) is not False:
                cited_text = "".join(texts[index - 1] for index in verdict["citations"] if 1 <= index <= len(texts))
                if not verdict["refused"]:
                    # Deterministic grounding check: does cited context cover gold-answer key spans?
                    # This is NOT "model answer is fully supported by citation".
                    supported = citation_supported(query["gold_answer"], cited_text)
            records.append(
                {
                    "query_id": query_id,
                    "unanswerable": unanswerable,
                    "retrieved": len(texts),
                    "refused": verdict["refused"],
                    "answer": verdict["answer"][:400],
                    "citations": verdict["citations"],
                    "citations_valid": citations_valid,
                    "citation_supported": supported,
                    "retrieval_retries": retries,
                }
            )

    negatives = [row for row in records if row["unanswerable"]]
    positives = [row for row in records if not row["unanswerable"]]
    refused_negatives = [row for row in negatives if row["refused"] is True]
    refused_positives = [row for row in positives if row["refused"] is True]
    citation_rows = [row for row in positives if row["citation_supported"] is not None]
    invalid_citations = [row["query_id"] for row in records if row["citations_valid"] is False]

    return {
        "suite": "answers",
        "model": ANSWER_MODEL,
        "top_k": top_k,
        "catalog_version": catalog["version"],
        "catalog_verification": verification_summary(catalog),
        "query_count": len(positives),
        "negative_query_count": len(negatives),
        "refusal_accuracy": round(len(refused_negatives) / len(negatives), 4) if negatives else 0.0,
        "refused_negative_ids": [row["query_id"] for row in refused_negatives],
        "missed_negative_ids": [row["query_id"] for row in negatives if row["refused"] is not True],
        "false_refusal_rate": round(len(refused_positives) / len(positives), 4) if positives else 0.0,
        "false_refusal_ids": [row["query_id"] for row in refused_positives],
        # gold-answer grounded citation coverage (deterministic)
        "gold_answer_citation_support_rate": (
            round(sum(1 for row in citation_rows if row["citation_supported"]) / len(citation_rows), 4)
            if citation_rows
            else 0.0
        ),
        "citation_support_rate": (
            round(sum(1 for row in citation_rows if row["citation_supported"]) / len(citation_rows), 4)
            if citation_rows
            else 0.0
        ),
        "gold_answer_citation_checked_count": len(citation_rows),
        "citation_checked_count": len(citation_rows),
        "invalid_citation_ids": invalid_citations,
        "latency_ms": {
            "p50": round(_percentile(latencies, 0.5), 1),
            "p95": round(_percentile(latencies, 0.95), 1),
        },
        "cost": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "note": "取接口返回的真实 usage，非估算",
        },
        "git_sha": _git_sha(),
        "_records": records,
    }


def answer_gate_violations(payload: dict[str, Any], gates: dict[str, Any]) -> list[str]:
    spec = gates["answers"]
    violations: list[str] = []
    checks = (
        ("refusal_accuracy", "min", "拒答准确率"),
        ("false_refusal_rate", "max", "误拒答率"),
        ("citation_support_rate", "min", "gold answer 引用覆盖率(生成层/检索地基)"),
    )
    for key, bound, label in checks:
        actual = payload[key]
        threshold = spec[key]["max"] if bound == "max" else spec[key]["min"]
        failed = actual > threshold if bound == "max" else actual < threshold
        if failed:
            violations.append(f"{label} {actual} 不满足 {bound} {threshold}")
    return violations


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docqa_ai.eval.answers", description="生成层拒答与引用支持率评测")
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--top-k", type=int, default=KS[-1] if KS else 5)
    parser.add_argument("--no-seed", action="store_true")
    parser.add_argument("--gate", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    dsn = os.getenv("DOCQA_EVAL_PG_DSN", "").strip()
    if not dsn:
        print("需要 DOCQA_EVAL_PG_DSN（真实 PG 连接串）", file=sys.stderr)
        return 2
    try:
        payload = asyncio.run(run_answers(dsn=dsn, top_k=args.top_k, catalog_path=args.catalog, seed=not args.no_seed))
    except (AnswerEvalError, LiveEvalError) as exc:
        print(f"生成层评测失败: {exc}", file=sys.stderr)
        return 2

    directory = write_run_record(payload)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"run: {directory}")
        print(
            f"model={payload['model']} pos={payload['query_count']} neg={payload['negative_query_count']} "
            f"refusal_acc={payload['refusal_accuracy']} false_refusal={payload['false_refusal_rate']} "
            f"gold_answer_citation_support={payload['citation_support_rate']}"
        )
        print(
            f"latency p50={payload['latency_ms']['p50']}ms p95={payload['latency_ms']['p95']}ms "
            f"tokens={payload['cost']['total_tokens']} invalid_citations={len(payload['invalid_citation_ids'])}"
        )
        if payload["missed_negative_ids"]:
            print(f"  未拒答: {payload['missed_negative_ids']}")

    if args.gate:
        violations = answer_gate_violations(payload, load_gates())
        for violation in violations:
            print(f"GATE FAIL: {violation}", file=sys.stderr)
        return 1 if violations else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
