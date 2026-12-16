"""黄金集检索评测的口径测试：recall@k / MRR / 负例误召回。

为什么要单测指标口径：recall@k 与 MRR 是 S3 评测重建后写进报告的数字。
口径漂移（例如把「relevant 为空」算成命中、或 MRR 用 top_k 而不是真实排名）
不会让任何链路报错，只会让结论静默变好看。这里用固定排名的假索引把定义钉死，
再用真实语料跑一次结构断言（不断言具体分数，避免把数字写死成新的「调参基准」）。
"""

from __future__ import annotations

from typing import Any

from docqa_ai.eval.golden import (
    GOLDEN_PATH,
    GoldenIndex,
    evaluate,
    load_golden_set,
)


class _StubIndex:
    """按 question 返回预先写死的 (chunk_index, score) 列表。"""

    def __init__(self, ranking: dict[str, list[tuple[int, float]]]) -> None:
        self._ranking = ranking
        self.calls: list[tuple[str, int]] = []

    def search(self, question: str, top_k: int = 5) -> list[tuple[int, float]]:
        self.calls.append((question, top_k))
        return self._ranking.get(question, [])[:top_k]


def _golden() -> dict[str, Any]:
    return {
        "queries": [
            # relevant 排第 1
            {
                "query_id": "q1",
                "variant": "direct",
                "source": "s1",
                "question": "命中第一",
                "relevant": [7],
            },
            # relevant 排第 3：recall@1=0、recall@3=1、MRR=1/3
            {
                "query_id": "q2",
                "variant": "paraphrase",
                "source": "s1",
                "question": "命中第三",
                "relevant": [42],
            },
            # 完全未命中
            {
                "query_id": "q3",
                "variant": "direct",
                "source": "s2",
                "question": "未命中",
                "relevant": [99],
            },
        ],
        "negative_queries": [
            {"query_id": "n1", "question": "负例低分", "relevant": []},
            {"query_id": "n2", "question": "负例边界", "relevant": []},
            {"query_id": "n3", "question": "负例无返回", "relevant": []},
        ],
    }


def _stub() -> _StubIndex:
    return _StubIndex(
        {
            "命中第一": [(7, 0.9), (1, 0.5), (2, 0.4)],
            "命中第三": [(1, 0.8), (2, 0.7), (42, 0.6)],
            "未命中": [(1, 0.6), (2, 0.5)],
            "负例低分": [(1, 0.1)],
            "负例边界": [(1, 0.35)],  # 恰好等于阈值
            "负例无返回": [],
        }
    )


def test_recall_and_mrr_are_computed_from_real_ranks() -> None:
    payload = evaluate(_stub(), _golden(), negative_threshold=0.35)

    assert payload["query_count"] == 3
    assert payload["negative_query_count"] == 3
    # recall@1: 只有 q1 命中；recall@3: q1+q2；recall@5 与 @3 相同（只有 3 个候选）
    assert payload["recall_at_k"] == {"1": 0.3333, "3": 0.6667, "5": 0.6667}
    # MRR = (1/1 + 1/3 + 0) / 3
    assert payload["mrr"] == 0.4444
    assert payload["by_variant"] == {"direct": 0.5, "paraphrase": 0.0}

    per_query = {item["query_id"]: item for item in payload["per_query"]}
    assert per_query["q1"]["hit_at_1"] is True
    assert per_query["q2"]["hit_at_1"] is False
    assert per_query["q2"]["top1"] == 1
    assert per_query["q2"]["top_score"] == 0.8
    assert per_query["q3"]["top1"] == 1
    assert per_query["q3"]["hit_at_1"] is False


def test_negative_false_hit_uses_inclusive_threshold() -> None:
    payload = evaluate(_stub(), _golden(), negative_threshold=0.35)
    negatives = {item["query_id"]: item for item in payload["negatives"]}

    assert negatives["n1"]["false_hit"] is False
    # 边界值必须算误召回：>= 而不是 >，否则阈值形同虚设
    assert negatives["n2"]["false_hit"] is True
    # 检索无返回时分数按 0 计，不得因为「没结果」被当作通过而掩盖故障
    assert negatives["n3"]["top_score"] == 0.0
    assert negatives["n3"]["false_hit"] is False
    assert payload["negative_threshold"] == 0.35
    assert payload["negative_false_hit_rate"] == 0.3333


def test_search_is_requested_with_top5_and_negatives_with_top1() -> None:
    index = _stub()
    evaluate(index, _golden())
    top_ks = {question: top_k for question, top_k in index.calls}
    assert top_ks["命中第一"] == 5
    assert top_ks["负例低分"] == 1


def test_empty_returned_list_does_not_crash_or_count_as_hit() -> None:
    golden = {
        "queries": [{"query_id": "z", "variant": "direct", "source": "s", "question": "空", "relevant": [1]}],
        "negative_queries": [{"query_id": "nz", "question": "空", "relevant": []}],
    }
    payload = evaluate(_StubIndex({}), golden)
    assert payload["recall_at_k"]["1"] == 0.0
    assert payload["mrr"] == 0.0
    assert payload["per_query"][0]["top1"] is None
    assert payload["per_query"][0]["top_score"] == 0.0


def test_shipped_golden_set_shape_and_real_index_are_consistent() -> None:
    """真实黄金集必须能被加载，且真实索引返回有序、可复现的 top-k。"""
    golden = load_golden_set(GOLDEN_PATH)
    assert golden["queries"] and golden["negative_queries"]
    assert all({"query_id", "variant", "question", "relevant"} <= set(q) for q in golden["queries"])

    index = GoldenIndex()
    first = index.search(golden["queries"][0]["question"], top_k=5)
    second = index.search(golden["queries"][0]["question"], top_k=5)
    assert first == second  # 离线特征哈希：同问句必须同结果
    assert len(first) <= 5
    assert [score for _, score in first] == sorted((score for _, score in first), reverse=True)
