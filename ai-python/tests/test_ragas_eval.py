"""RAGAS 口径评测：语料规模、指标定义、独立 judge 判定与报告聚合。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from docqa_ai.eval.live import validate_catalog
from docqa_ai.eval.ragas_eval import (
    CATALOG_V3,
    RagasEvalError,
    _parse_json_object,
    average_precision,
    bootstrap_ci,
    build_report,
    context_recall,
    judge_independence,
    model_family,
    reciprocal_rank,
    run_ragas_eval,
    validate_verdict,
)


def _load_v3() -> dict[str, Any]:
    return json.loads(CATALOG_V3.read_text(encoding="utf-8"))


def test_corpus_v3_has_200_plus_questions_and_multi_doc_types() -> None:
    catalog = _load_v3()
    validate_catalog(catalog)
    positives = catalog["queries"]
    negatives = catalog["negative_queries"]
    assert len(positives) >= 200
    assert len(positives) + len(negatives) >= 220
    doc_types = {str(d.get("doc_type") or "legal_statute") for d in catalog["documents"]}
    assert len(doc_types) >= 8
    assert {"hr_policy", "technical_manual", "financial_report", "legal_statute"} <= doc_types
    # 表格块存在且被至少一条查询引用
    table_ids = {
        c["chunk_id"]
        for d in catalog["documents"]
        for c in d["chunks"]
        if c.get("kind") == "table" or c.get("is_table")
    }
    assert table_ids
    referenced = {ref for q in positives for ref in q["relevant"] if ref in table_ids}
    assert referenced
    # 每条题都标注了 gold_answer 与 question_type，且至少 12 条负例
    assert all(q.get("gold_answer") for q in positives)
    assert all(q.get("question_type") for q in positives)
    assert len(negatives) >= 12


def test_v2_legal_labels_stay_human_verified_and_new_labels_are_machine_prelabeled() -> None:
    catalog = _load_v3()
    by_id = {q["query_id"]: q for q in catalog["queries"]}
    legacy = [q for q in by_id.values() if q["query_id"].startswith(("q-", "q-")) and q["human_label"]]
    assert len(legacy) >= 40
    new = [
        q for q in by_id.values() if q["query_id"].startswith(("emp-", "tx-", "gw-", "pi-", "ar-", "sb-", "pc-", "ob-"))
    ]
    assert new and all(q["human_label"] is False and q["label_status"] == "machine_prelabeled" for q in new)


def test_context_metric_definitions() -> None:
    assert average_precision(["a", "b", "c"], ["a", "c"], 3) == pytest.approx(5 / 6)
    assert average_precision(["x", "y"], ["a"], 2) == 0.0
    assert average_precision(["a"], [], 3) == 0.0
    assert average_precision(["a", "b"], ["a", "b"], 1) == pytest.approx(1.0)
    assert context_recall(["a", "x"], ["a", "b"], 2) == pytest.approx(0.5)
    assert context_recall(["a", "b"], ["a", "b"], 1) == pytest.approx(0.5)
    assert reciprocal_rank(["x", "a"], ["a"]) == pytest.approx(0.5)
    assert reciprocal_rank(["x"], ["a"]) == 0.0


def test_bootstrap_ci_is_deterministic_and_bounded() -> None:
    values = [0.2, 0.4, 0.6, 0.8, 1.0]
    ci1 = bootstrap_ci(values, seed=7)
    ci2 = bootstrap_ci(values, seed=7)
    assert ci1 == ci2
    assert 0.2 <= ci1[0] <= ci1[1] <= 1.0
    assert bootstrap_ci([]) == [0.0, 0.0]


def test_parse_and_validate_verdict() -> None:
    parsed = _parse_json_object(
        '```json\n{"faithfulness": 0.8, "answer_relevancy": 0.9, "answer_correctness": 0.7, "reason": "ok"}\n```'
    )
    verdict = validate_verdict(parsed)
    assert verdict == {
        "faithfulness": 0.8,
        "answer_relevancy": 0.9,
        "answer_correctness": 0.7,
        "reason": "ok",
    }
    with pytest.raises(RagasEvalError):
        validate_verdict({"faithfulness": True, "answer_relevancy": 0.5, "answer_correctness": 0.5})
    with pytest.raises(RagasEvalError):
        validate_verdict({"faithfulness": 1.2, "answer_relevancy": 0.5, "answer_correctness": 0.5})
    with pytest.raises(RagasEvalError):
        _parse_json_object("no json here")


def test_judge_independence_flags_same_family_or_host() -> None:
    assert model_family("qwen-plus-2025") == "qwen"
    independent = judge_independence(
        "qwen-plus",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "deepseek-chat",
        "https://api.deepseek.com/v1",
    )
    assert independent["independent"] is True and independent["warnings"] == []
    same_family = judge_independence(
        "qwen-plus",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "qwen-max",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    assert same_family["independent"] is False
    assert same_family["sameFamily"] and same_family["sameHost"]
    same_model = judge_independence("m", "https://a", "m", "https://b")
    assert same_model["sameModel"] and not same_model["independent"]


def _mini_catalog() -> dict[str, Any]:
    return {
        "version": "test",
        "name": "mini",
        "documents": [
            {
                "document_id": "doc-a",
                "title": "A",
                "doc_type": "hr_policy",
                "chunks": [
                    {"chunk_id": "a-1", "chunk_index": 0, "text": "年假规定：入职满一年享受五天年假。"},
                    {"chunk_id": "a-2", "chunk_index": 1, "text": "病假规定：连续三天以上需提供医院证明。"},
                ],
            },
            {
                "document_id": "doc-b",
                "title": "B",
                "doc_type": "technical_manual",
                "chunks": [
                    {"chunk_id": "b-1", "chunk_index": 0, "text": "网关默认端口为 8080，管理端口 9090。"},
                ],
            },
        ],
        "queries": [
            {
                "query_id": "q-a1",
                "question": "年假规定 入职满一年享受几天年假",
                "question_type": "single_hop",
                "relevant": ["a-1"],
                "gold_answer": "五天",
                "human_label": False,
                "label_status": "machine_prelabeled",
            },
            {
                "query_id": "q-b1",
                "question": "网关默认端口 8080 管理端口 9090",
                "question_type": "single_hop",
                "relevant": ["b-1"],
                "gold_answer": "默认端口 8080",
                "human_label": False,
                "label_status": "machine_prelabeled",
            },
        ],
        "negative_queries": [
            {
                "query_id": "n-1",
                "question": "火星基地的氧气供应方案",
                "question_type": "unanswerable",
                "unanswerable": True,
                "reason": "语料未涉及",
                "human_label": False,
                "label_status": "machine_prelabeled",
            }
        ],
    }


@pytest.mark.asyncio
async def test_run_ragas_eval_offline_computes_context_metrics_and_negatives() -> None:
    catalog = _mini_catalog()
    report = await run_ragas_eval(catalog, top_k=2, negative_threshold=0.99)
    assert report["mode"] == "offline-retrieval"
    assert set(report["metrics"]) == {"context_precision", "context_recall", "mrr"}
    assert report["metrics"]["context_precision"]["n"] == 2
    assert report["metrics"]["context_precision"]["mean"] == pytest.approx(1.0)
    assert len(report["metrics"]["context_precision"]["ci95"]) == 2
    assert report["byDocType"]["hr_policy"]["n"] == 1
    assert report["byDocType"]["technical_manual"]["n"] == 1
    assert report["negative"]["count"] == 1
    assert report["judge"] is None and report["generator"] is None


@pytest.mark.asyncio
async def test_run_ragas_eval_with_stub_answerer_and_judge_adds_answer_metrics() -> None:
    class _Judge:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        async def score(self, question: str, contexts: list[str], answer: str, gold: str) -> dict[str, Any]:
            self.calls.append((question, gold))
            return {
                "faithfulness": 1.0,
                "answer_relevancy": 0.8,
                "answer_correctness": 0.9,
                "reason": "grounded",
            }

    async def _answerer(question: str, contexts: list[str]) -> str:
        return f"答案：{contexts[0][:10]}"

    judge = _Judge()
    report = await run_ragas_eval(
        _mini_catalog(),
        top_k=2,
        answerer=_answerer,
        judge=judge,
        judge_info={"model": "stub-judge", "independent": True, "warnings": []},
        generator_model="stub-gen",
    )
    assert report["mode"] == "live-answer+judge"
    assert set(report["metrics"]) == {
        "context_precision",
        "context_recall",
        "mrr",
        "faithfulness",
        "answer_relevancy",
        "answer_correctness",
    }
    assert report["metrics"]["faithfulness"]["mean"] == pytest.approx(1.0)
    assert report["metrics"]["answer_relevancy"]["mean"] == pytest.approx(0.8)
    assert len(judge.calls) == 2
    assert all("answer" in row and "judgeReason" in row for row in report["perQuery"])
    assert report["judge"]["model"] == "stub-judge"


def test_build_report_marks_negative_false_positive_by_threshold() -> None:
    rows = [
        {
            "query_id": "q1",
            "question": "q",
            "question_type": "single_hop",
            "doc_type": "d1",
            "retrieved": ["c1"],
            "relevant": ["c1"],
            "topScore": 0.9,
            "context_precision": 1.0,
            "context_recall": 1.0,
            "mrr": 1.0,
        }
    ]
    report = build_report(
        _mini_catalog(),
        rows,
        [{"query_id": "n1", "question": "x", "topScore": 0.7, "falsePositive": True}],
        answerer_enabled=False,
        judge_info=None,
        generator_model="",
        top_k=1,
        negative_threshold=0.5,
    )
    assert report["negative"]["falsePositiveRate"] == 1.0
    assert report["negative"]["meanTopScore"] == 0.7
