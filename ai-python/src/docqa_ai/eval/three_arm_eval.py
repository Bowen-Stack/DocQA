"""S5 三臂 RAG 对照运行器（baseline / agentic / langchain）.

复用 `closed_loop.py` 的全部内部 helper（检索装配、逐题运行、汇总、比较），
只在装配阶段多构造一个 langchain 臂的 `AgenticRagGraph`（LC 三组件），
在逐题循环里多跑一次 `_run_loop`。口径与 S4 完全一致，不改终点/阈值/题集。

预注册协议：docs/02-design/rag-three-arm-protocol.md
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from docqa_ai.agent.checkpoint import build_checkpointer, close_checkpointer, setup_checkpointer
from docqa_ai.agent.langchain_graph import LCAnswerer, LCQueryAnalyzer, LCQueryRewriter, build_langchain_rag_graph
from docqa_ai.agent.rag_graph import EVIDENCE_TOP_K, MAX_ROUNDS, SUPPORT_THRESHOLD, AgenticRagGraph
from docqa_ai.agent.rag_llm import DashScopeChat, LLMAnswerer, LLMQueryAnalyzer, LLMQueryRewriter
from docqa_ai.config import Settings
from docqa_ai.eval import closed_loop as cl
from docqa_ai.eval import live as live_eval

ANSWER_BASE_URL = cl.ANSWER_BASE_URL
ANSWER_MODEL = cl.ANSWER_MODEL

PROTOCOL_DOC = "docs/02-design/rag-three-arm-protocol.md"


async def run_three_arm_eval(
    *,
    dsn: str,
    catalog_path: Path = cl.CATALOG_PATH,
    top_k: int = EVIDENCE_TOP_K,
    seed: bool = True,
    support_threshold: float = SUPPORT_THRESHOLD,
    max_rounds: int = MAX_ROUNDS,
) -> dict[str, Any]:
    api_key = cl._api_key()
    if not api_key:
        raise cl.ClosedLoopEvalError("需要 DOCQA_ANSWER_API_KEY 或 DASHSCOPE_API_KEY")
    catalog = live_eval.load_catalog(catalog_path)
    rows = live_eval.iter_chunks(catalog)
    embedder = cl._build_embedder()
    reranker = cl._build_reranker()
    if seed:
        await live_eval.prepare_store(dsn, live_eval.REAL_TABLE, catalog, embedder)
    service = live_eval.build_service(dsn, live_eval.REAL_TABLE, embedder, reranker, top_k)
    scopes = live_eval.document_scopes(catalog)
    by_ref = {(str(r["document_uuid"]), int(r["chunk_index"])): str(r["chunk_id"]) for r in rows}
    content_by_id = {str(r["chunk_id"]): str(r["content"]) for r in rows}
    ref_by_id = {str(r["chunk_id"]): (str(r["document_uuid"]), int(r["chunk_index"])) for r in rows}
    items = cl._items(catalog)

    settings = Settings(_env_file=None, pg_dsn=dsn)
    checkpointer = build_checkpointer(settings)
    await setup_checkpointer(checkpointer)
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")

    records: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            chat = DashScopeChat(client, api_key=api_key, base_url=ANSWER_BASE_URL, model=ANSWER_MODEL)
            base_answerer = LLMAnswerer(chat, tag="baseline_answer")
            retriever = cl._ServiceRetriever(service, scopes, by_ref, content_by_id)

            agentic_graph = AgenticRagGraph(
                retriever=retriever,
                analyzer=LLMQueryAnalyzer(chat),
                rewriter=LLMQueryRewriter(chat),
                answerer=LLMAnswerer(chat, tag="loop_answer"),
                max_rounds=max_rounds,
                support_threshold=support_threshold,
                top_k=top_k,
                on_insufficient="answer",
                checkpointer=checkpointer,
            )
            langchain_graph = build_langchain_rag_graph(
                retriever=retriever,
                analyzer=LCQueryAnalyzer(chat),
                rewriter=LCQueryRewriter(chat),
                answerer=LCAnswerer(chat, tag="langchain_answer"),
                max_rounds=max_rounds,
                support_threshold=support_threshold,
                top_k=top_k,
                on_insufficient="answer",
                checkpointer=checkpointer,
            )

            for item in items:
                base_arm, _ = await cl._run_baseline(
                    item,
                    service=service,
                    scopes=scopes,
                    by_ref=by_ref,
                    content_by_id=content_by_id,
                    ref_by_id=ref_by_id,
                    answerer=base_answerer,
                )
                loop_arm, _ = await cl._run_loop(
                    item,
                    graph=agentic_graph,
                    retriever=retriever,
                    checkpointer=checkpointer,
                    thread_prefix=f"three-arm:agentic:{run_id}",
                    ref_by_id=ref_by_id,
                )
                lc_arm, _ = await cl._run_loop(
                    item,
                    graph=langchain_graph,
                    retriever=retriever,
                    checkpointer=checkpointer,
                    thread_prefix=f"three-arm:langchain:{run_id}",
                    ref_by_id=ref_by_id,
                )
                records.append(
                    {
                        "query_id": item.query_id,
                        "question": item.question,
                        "question_type": item.question_type,
                        "unanswerable": item.unanswerable,
                        "baseline": base_arm,
                        "closed_loop": loop_arm,
                        "langchain": lc_arm,
                    }
                )
            usage = cl._usage_snapshot(chat)
    finally:
        await close_checkpointer(checkpointer)

    baseline = cl._summarize(records, "baseline")
    agentic = cl._summarize(records, "closed_loop")
    langchain = cl._summarize(records, "langchain")
    cmp_ba = cl._compare(baseline, agentic)
    cmp_la = cl._compare(agentic, langchain)

    # 按预注册 §6 判定 langchain 臂（与 baseline 的 S4 判定独立）
    mh_l = langchain["by_question_type"].get("multi_hop", {})
    mh_a = agentic["by_question_type"].get("multi_hop", {})
    regressions: list[str] = []
    if mh_l.get("full_evidence_at_5_count", 0) < mh_a.get("full_evidence_at_5_count", 0):
        regressions.append(
            f"multi_hop full-evidence@5 {mh_a.get('full_evidence_at_5_count')}->{mh_l.get('full_evidence_at_5_count')}"
        )
    if langchain["recall_at_k"]["5"] < agentic["recall_at_k"]["5"]:
        regressions.append(f"overall R@5 {agentic['recall_at_k']['5']}->{langchain['recall_at_k']['5']}")
    if langchain["false_refusal_rate"] > 0.10:
        regressions.append(f"false_refusal_rate={langchain['false_refusal_rate']}")
    keep = not regressions

    return {
        "suite": "three_arm",
        "protocol": PROTOCOL_DOC,
        "model": ANSWER_MODEL,
        "top_k": top_k,
        "store": "pg",
        "table": live_eval.REAL_TABLE,
        "catalog_version": catalog["version"],
        "catalog_verification": live_eval.verification_summary(catalog),
        "params": {
            "support_threshold": support_threshold,
            "max_rounds": max_rounds,
            "top_k": top_k,
            "on_insufficient": "answer",
            "answer_model": ANSWER_MODEL,
            "answer_temperature": 0,
        },
        "baseline": baseline,
        "agentic": agentic,
        "langchain": langchain,
        "comparison_baseline_vs_agentic": cmp_ba,
        "comparison_agentic_vs_langchain": cmp_la,
        "decision": {
            "keep_langchain": keep,
            "rule": "预注册 §6：langchain 主终点不低于 agentic、R@5 不回归、误拒≤0.10",
            "regressions": regressions,
        },
        "cost": usage,
        "git_sha": live_eval._git_sha(),
        "_records": records,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docqa_ai.eval.three_arm", description="S5 三臂 RAG 对照")
    parser.add_argument("--catalog", type=Path, default=cl.CATALOG_PATH)
    parser.add_argument("--top-k", type=int, default=EVIDENCE_TOP_K)
    parser.add_argument("--no-seed", action="store_true")
    parser.add_argument("--runs-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    dsn = __import__("os").getenv("DOCQA_EVAL_PG_DSN", "").strip()
    if not dsn:
        print("需要 DOCQA_EVAL_PG_DSN（真实 PG 连接串）", file=sys.stderr)
        return 2
    payload = cl._run_async(
        run_three_arm_eval(dsn=dsn, catalog_path=args.catalog, top_k=args.top_k, seed=not args.no_seed)
    )
    directory = live_eval.write_run_record(payload, runs_dir=args.runs_dir)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"run: {directory}")
        for name in ("baseline", "agentic", "langchain"):
            s = payload[name]
            mh = s["by_question_type"].get("multi_hop", {})
            print(
                f"[{name}] R@5={s['recall_at_k']['5']} nDCG@5={s['ndcg_at_k']['5']} "
                f"full@5={s['full_evidence_at_5_count']}/{s['query_count']} "
                f"multi_hop_full@5={mh.get('full_evidence_at_5_count')} "
                f"false_refusal={s['false_refusal_count']} gold_answer_cite_support={s['citation_support_rate']}"
            )
        d = payload["decision"]
        print(f"decision: keep_langchain={d['keep_langchain']} regressions={d['regressions']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
