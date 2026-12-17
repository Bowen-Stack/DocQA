"""Chunk 策略对比实验（fixed / semantic / parent-child / contextual）。

目标不是再写一套 chunker，而是用同一批问题与同一个向量模型量化「切块方式」对
检索质量与上下文成本的影响，避免拍脑袋选 800 字符。

实验设计（可复现、无外网依赖）：
- 语料：corpus_v3 中 4 篇文档（员工手册 / 网关手册 / 年度财报 / 安全基线）按段落拼接；
- 查询：从每篇文档选取 gold_answer 在原文中逐字出现的题（去掉标点空白后作为「针」），
  检索命中判定为「Top-K 返回上下文中包含该针」，避免人工再标注；
- 向量模型：OfflineEmbeddingProvider（特征哈希，确定性）；
- 四组策略：
  1. fixed：800 字符 + 100 重叠，按句读边界回退；
  2. semantic：句子级 embedding 相邻相似度 ≥ 阈值且不超 800 字符时合并；
  3. parent-child：父块 ≤1200 字符，子块 300/50；用子块检索、返回父块（去重）；
  4. contextual：固定切分，但为每块前置「文档标题｜段落主题」后再向量化与返回
     （contextual retrieval 的无 LLM 轻量版）。
- 指标：Hits@5、MRR、平均上下文总字符数、索引块数、平均块字符数，以及相对 fixed 的
  命中率变化。

用法（ai-python 目录）：
    python -m docqa_ai.eval.chunk_compare --report ../docs/eval-runs/chunk-strategies.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from docqa_ai.eval.ragas_eval import CATALOG_V3
from docqa_ai.providers.embeddings import OfflineEmbeddingProvider

STRATEGIES = ("fixed", "semantic", "parent_child", "contextual")
DEFAULT_DOCS = ("employee-handbook", "gateway-manual", "annual-report-2025", "security-baseline")
TOP_K = 5

_BREAKS = ("\n\n", "\n", "。", "！", "？", ". ", "! ", "? ", "；", "; ", " ")
_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")
_PUNCT = re.compile(r"[\s，。、；：！？,.;:!?\"'“”‘’（）()《》【】\[\]—\-_/]+")


@dataclass
class Unit:
    embed_text: str
    context_text: str
    key: str
    label: str = ""


@dataclass
class StrategyIndex:
    strategy: str
    units: list[Unit]
    vectors: list[list[float]] = field(default_factory=list)


def normalize(text: str) -> str:
    return _PUNCT.sub("", text).lower()


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


@dataclass
class Section:
    label: str
    text: str
    start: int
    end: int


def flatten_sections(chunks: Sequence[dict[str, Any]]) -> tuple[str, list[Section]]:
    """把文档 chunks 拼成连续文本，同时记录每个字符区间所属段落标签。"""
    parts: list[str] = []
    sections: list[Section] = []
    cursor = 0
    for idx, chunk in enumerate(chunks):
        text = str(chunk["text"]).strip()
        if not text:
            continue
        label = str(chunk.get("article") or f"第{idx + 1}节")
        if parts:
            parts.append("\n\n")
            cursor += 2
        sections.append(Section(label=label, text=text, start=cursor, end=cursor + len(text)))
        parts.append(text)
        cursor += len(text)
    return "".join(parts), sections


def label_at(sections: Sequence[Section], offset: int) -> str:
    for section in sections:
        if section.start <= offset < section.end:
            return section.label
    return sections[-1].label if sections else "正文"


def split_fixed(
    text: str, *, size: int = 800, overlap: int = 100
) -> list[tuple[int, str]]:
    """按 size 字符切分并在句读边界回退，返回 (start_offset, content)。"""
    if size <= 0:
        raise ValueError("size must be positive")
    if overlap < 0 or overlap >= size:
        raise ValueError("overlap must be in [0, size)")
    out: list[tuple[int, str]] = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            search_from = start + max(1, (end - start) // 2)
            best = start
            for sep in _BREAKS:
                pos = text.rfind(sep, search_from, end)
                if pos < 0:
                    continue
                candidate = pos + len(sep)
                if candidate > best:
                    best = candidate
            end = best if best > start else end
        piece = text[start:end].strip()
        if piece:
            out.append((start, piece))
        if end >= len(text):
            break
        start = max(end - overlap, start + (end - start) // 2, start + 1)
    return out


def _sentences(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for match in _SENTENCE.finditer(text):
        raw = match.group(0)
        stripped = raw.strip()
        if stripped:
            lead = len(raw) - len(raw.lstrip())
            out.append((match.start() + lead, stripped))
    return out


def build_fixed(
    strategy: str, text: str, sections: Sequence[Section], title: str
) -> list[Unit]:
    units: list[Unit] = []
    for idx, (offset, piece) in enumerate(split_fixed(text)):
        label = label_at(sections, offset)
        if strategy == "contextual":
            header = f"《{title}》｜{label}｜"
            units.append(Unit(embed_text=header + piece, context_text=header + piece, key=f"c{idx}", label=label))
        else:
            units.append(Unit(embed_text=piece, context_text=piece, key=f"f{idx}", label=label))
    return units


async def build_semantic(
    text: str,
    sections: Sequence[Section],
    *,
    embedder: Any,
    threshold: float = 0.3,
    max_chars: int = 800,
    batch_size: int = 128,
) -> list[Unit]:
    sents = _sentences(text)
    if not sents:
        return []
    vectors: list[list[float]] = []
    for start in range(0, len(sents), batch_size):
        batch = [s[1] for s in sents[start : start + batch_size]]
        vectors.extend(await embedder.embed(batch, 30.0))
    units: list[Unit] = []
    group: list[tuple[int, str]] = [sents[0]]
    group_len = len(sents[0][1])

    def flush() -> None:
        offset = group[0][0]
        content = " ".join(s for _, s in group)
        if content:
            units.append(
                Unit(
                    embed_text=content,
                    context_text=content,
                    key=f"s{len(units)}",
                    label=label_at(sections, offset),
                )
            )

    for i in range(1, len(sents)):
        offset, sentence = sents[i]
        added = len(sentence) + (1 if group else 0)
        similar = cosine(vectors[i - 1], vectors[i]) >= threshold
        if similar and group_len + added <= max_chars:
            group.append((offset, sentence))
            group_len += added
        else:
            flush()
            group = [(offset, sentence)]
            group_len = len(sentence)
    flush()
    return units


def build_parent_child(
    text: str,
    sections: Sequence[Section],
    *,
    parent_max: int = 1200,
    child_size: int = 300,
    overlap: int = 50,
) -> list[Unit]:
    parents: list[tuple[int, str]] = []
    for offset, piece in split_fixed(text, size=parent_max, overlap=0):
        parents.append((offset, piece))
    units: list[Unit] = []
    for p_idx, (offset, parent_text) in enumerate(parents):
        label = label_at(sections, offset)
        for c_idx, (_, child_text) in enumerate(split_fixed(parent_text, size=child_size, overlap=overlap)):
            units.append(
                Unit(
                    embed_text=child_text,
                    context_text=parent_text,
                    key=f"p{p_idx}",
                    label=label,
                )
            )
            _ = c_idx
    return units


async def build_index(
    strategy: str,
    text: str,
    sections: Sequence[Section],
    title: str,
    embedder: Any,
) -> StrategyIndex:
    if strategy in ("fixed", "contextual"):
        units = build_fixed(strategy, text, sections, title)
    elif strategy == "semantic":
        units = await build_semantic(text, sections, embedder=embedder)
    elif strategy == "parent_child":
        units = build_parent_child(text, sections)
    else:
        raise ValueError(f"unknown strategy {strategy}")
    vectors: list[list[float]] = []
    for start in range(0, len(units), 128):
        batch = [u.embed_text for u in units[start : start + 128]]
        vectors.extend(await embedder.embed(batch, 30.0))
    return StrategyIndex(strategy=strategy, units=units, vectors=vectors)


def retrieve(index: StrategyIndex, query_vector: Sequence[float], *, top_k: int = TOP_K) -> list[str]:
    scored = sorted(
        zip(index.vectors, index.units, strict=True),
        key=lambda item: cosine(query_vector, item[0]),
        reverse=True,
    )
    contexts: list[str] = []
    seen: set[str] = set()
    for _, unit in scored:
        if unit.key in seen:
            continue
        seen.add(unit.key)
        contexts.append(unit.context_text)
        if len(contexts) >= top_k:
            break
    return contexts


def select_queries(catalog: dict[str, Any], doc_ids: Sequence[str], per_doc: int = 10) -> list[dict[str, Any]]:
    docs = {d["document_id"]: d for d in catalog["documents"]}
    chunk_text = {
        c["chunk_id"]: normalize(str(c["text"]))
        for d in catalog["documents"]
        for c in d["chunks"]
    }
    selected: list[dict[str, Any]] = []
    for doc_id in doc_ids:
        doc = docs.get(doc_id)
        if doc is None:
            continue
        picked = 0
        for query in catalog["queries"]:
            relevant = query.get("relevant") or []
            if not relevant or relevant[0] not in chunk_text:
                continue
            # 只取属于该文档的查询：relevant chunk 必须属于该 doc
            if relevant[0] not in {c["chunk_id"] for c in doc["chunks"]}:
                continue
            needle = normalize(str(query.get("gold_answer") or ""))
            if len(needle) < 2:
                continue
            source = chunk_text[relevant[0]]
            if needle not in source:
                continue
            selected.append(
                {
                    "query_id": query["query_id"],
                    "question": query["question"],
                    "document_id": doc_id,
                    "needle": needle,
                }
            )
            picked += 1
            if picked >= per_doc:
                break
    return selected


async def run_compare(
    catalog: dict[str, Any],
    *,
    doc_ids: Sequence[str] = DEFAULT_DOCS,
    per_doc: int = 10,
    top_k: int = TOP_K,
    dimensions: int = 1024,
) -> dict[str, Any]:
    embedder = OfflineEmbeddingProvider(dimensions=dimensions)
    docs = {d["document_id"]: d for d in catalog["documents"]}
    queries = select_queries(catalog, doc_ids, per_doc=per_doc)
    if not queries:
        raise ValueError("no eligible queries selected")

    # 每篇文档构建四套索引
    indexes: dict[str, dict[str, StrategyIndex]] = {}
    for doc_id in doc_ids:
        doc = docs.get(doc_id)
        if doc is None:
            continue
        text, sections = flatten_sections(doc["chunks"])
        indexes[doc_id] = {}
        for strategy in STRATEGIES:
            indexes[doc_id][strategy] = await build_index(
                strategy, text, sections, str(doc.get("title") or doc_id), embedder
            )

    query_vectors: dict[str, list[float]] = {}
    for start in range(0, len(queries), 64):
        batch = queries[start : start + 64]
        vectors = await embedder.embed([q["question"] for q in batch], 30.0)
        for q, vec in zip(batch, vectors, strict=True):
            query_vectors[q["query_id"]] = vec

    per_strategy: dict[str, dict[str, Any]] = {}
    for strategy in STRATEGIES:
        hits = 0
        rr_sum = 0.0
        context_chars: list[int] = []
        unit_count = 0
        unit_chars: list[int] = []
        for doc_id in indexes:
            idx = indexes[doc_id][strategy]
            unit_count += len(idx.units)
            unit_chars.extend(len(u.embed_text) for u in idx.units)
        for query in queries:
            idx = indexes[query["document_id"]][strategy]
            contexts = retrieve(idx, query_vectors[query["query_id"]], top_k=top_k)
            context_chars.append(sum(len(c) for c in contexts))
            rank = next(
                (i + 1 for i, ctx in enumerate(contexts) if query["needle"] in normalize(ctx)),
                None,
            )
            if rank is not None:
                hits += 1
                rr_sum += 1.0 / rank
        n = len(queries)
        per_strategy[strategy] = {
            "hitsAtK": hits,
            "hitRate": round(hits / n, 4),
            "mrr": round(rr_sum / n, 4),
            "avgContextChars": round(sum(context_chars) / n, 1),
            "indexedUnits": unit_count,
            "avgUnitChars": round(sum(unit_chars) / unit_count, 1) if unit_count else 0.0,
        }
    baseline = per_strategy["fixed"]
    for stats in per_strategy.values():
        stats["hitRateDeltaVsFixed"] = round(stats["hitRate"] - baseline["hitRate"], 4)
    return {
        "suite": "chunk-strategies",
        "generatedAt": datetime.now(UTC).isoformat(),
        "documents": list(indexes),
        "queries": len(queries),
        "topK": top_k,
        "embedding": {"model": embedder.model, "dimensions": dimensions},
        "note": "gold_answer 去掉标点空白后作为命中针，检索上下文包含该针即命中；"
        "parent_child 返回去重后的父块。",
        "strategies": per_strategy,
        "perQuery": [
            {"query_id": q["query_id"], "document_id": q["document_id"], "needle": q["needle"]}
            for q in queries
        ],
    }


def render_table(report: dict[str, Any]) -> str:
    lines = [
        f"chunk 策略对比（{report['queries']} 题 / {len(report['documents'])} 篇文档 / Top-{report['topK']}）",
        f"{'strategy':<14}{'Hit@K':>8}{'MRR':>8}{'ΔHit':>8}{'ctxChars':>10}{'units':>8}{'unitChars':>10}",
    ]
    for name, s in report["strategies"].items():
        lines.append(
            f"{name:<14}{s['hitRate']:>8.3f}{s['mrr']:>8.3f}{s['hitRateDeltaVsFixed']:>+8.3f}"
            f"{s['avgContextChars']:>10.0f}{s['indexedUnits']:>8}{s['avgUnitChars']:>10.0f}"
        )
    return "\n".join(lines)


async def _cli(args: argparse.Namespace) -> int:
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    doc_ids = tuple(args.docs.split(",")) if args.docs else DEFAULT_DOCS
    report = await run_compare(
        catalog, doc_ids=doc_ids, per_doc=args.per_doc, top_k=args.top_k
    )
    print(render_table(report))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"report written: {args.report}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docqa_ai.eval.chunk_compare")
    parser.add_argument("--catalog", type=Path, default=CATALOG_V3)
    parser.add_argument("--docs", default="", help="逗号分隔的 document_id，默认 4 篇代表文档")
    parser.add_argument("--per-doc", type=int, default=10)
    parser.add_argument("--top-k", type=int, default=TOP_K)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)
    return asyncio.run(_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
