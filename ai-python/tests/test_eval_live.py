"""评测口径的回归测试：指标、引用支持判定、题集合法性、门禁。

这些用例的作用不是「提高覆盖率」，而是把三条容易被悄悄改坏的规则钉死：

1. `citation_supported` 的切分必须在归一化之前做——顺序写反会让整句缩成一个片段，
   于是「转述式答案」也会被判成受支持，引用支持率变成虚高；
2. `rank_auc` 只反映分数可分性，与具体阈值无关，防止有人把它偷偷改成「按阈值算准确率」；
3. 题集里 `human_label` 与 `label_status` 必须自洽——机器预标注不许冒充人工核验，
   标 true 就必须同时是 `human_verified`；核验率 < 60% 时报告必须写「以机器预标注为主」。
"""

from __future__ import annotations

import copy
import json

import pytest

from docqa_ai.eval.live import (
    OBSERVED_OPERATING_POINT,
    LiveEvalError,
    _percentile,
    citation_supported,
    gate_violations,
    load_catalog,
    load_gates,
    rank_auc,
    validate_catalog,
    verification_summary,
)


@pytest.fixture(scope="module")
def catalog() -> dict:
    return load_catalog()


@pytest.fixture(scope="module")
def gates() -> dict:
    return load_gates()


# ---------------------------------------------------------------------------
# rank_auc
# ---------------------------------------------------------------------------


def test_rank_auc_is_one_when_perfectly_separated() -> None:
    assert rank_auc([0.9, 0.8], [0.1, 0.2]) == 1.0


def test_rank_auc_is_half_when_distributions_identical() -> None:
    assert rank_auc([0.5, 0.5], [0.5, 0.5]) == 0.5


def test_rank_auc_counts_ties_as_half_and_ignores_order() -> None:
    # 0.5 对 0.5 记 0.5；0.4 全负；0.6 全胜 => (0.5 + 0 + 1) / 3
    assert rank_auc([0.6, 0.4, 0.5], [0.5]) == pytest.approx(1.5 / 3)
    assert rank_auc([0.4, 0.6], [0.5]) == rank_auc([0.6, 0.4], [0.5])


def test_rank_auc_returns_zero_for_empty_side() -> None:
    assert rank_auc([], [0.1]) == 0.0
    assert rank_auc([0.9], []) == 0.0


# ---------------------------------------------------------------------------
# citation_supported
# ---------------------------------------------------------------------------


def test_citation_supported_accepts_verbatim_article_text() -> None:
    content = (
        "第八十七条 用人单位违反本法规定解除或者终止劳动合同的，"
        "应当依照本法第四十七条规定的经济补偿标准的二倍向劳动者支付赔偿金。"
    )
    assert citation_supported("应当依照本法第四十七条规定的经济补偿标准的二倍向劳动者支付赔偿金", content)


def test_citation_supported_rejects_paraphrase_not_in_source() -> None:
    """转述式答案不算被引用块支持。切分顺序写反时这条会误判为 True。"""
    content = "第四十七条 经济补偿按劳动者在本单位工作的年限，每满一年支付一个月工资的标准向劳动者支付。"
    assert not citation_supported("公司应当按员工工作年限逐年累加的方式给予补偿", content)


def test_citation_supported_handles_table_rows() -> None:
    content = (
        "个人所得税税率表一（综合所得适用）级数 | 全年应纳税所得额 | 税率(%) | 速算扣除数："
        "4 | 超过300000元至420000元的部分 | 25 | 31920；"
    )
    assert citation_supported("超过300000元至420000元的部分 | 25 | 31920", content)
    assert not citation_supported("超过300000元至420000元的部分 | 30 | 52920", content)


def test_citation_supported_requires_majority_of_spans() -> None:
    content = "试用期不得超过二个月。"
    # 两个片段只命中一个 => 0.5 < 0.6
    assert not citation_supported("试用期不得超过二个月；工资不得低于最低标准", content)


def test_citation_supported_is_false_for_empty_inputs() -> None:
    assert not citation_supported("", "正文")
    assert not citation_supported("答案", "")


# ---------------------------------------------------------------------------
# 题集合法性
# ---------------------------------------------------------------------------


def test_shipped_catalog_is_valid_and_meets_volume(catalog: dict) -> None:
    validate_catalog(catalog)
    positives = len(catalog["queries"])
    negatives = len(catalog["negative_queries"])
    assert 40 <= positives + negatives <= 60, "第一批题量应落在 40-60 条"
    assert negatives >= 5, "无答案题太少无法支撑拒答质量评估"
    types = {query["question_type"] for query in catalog["queries"]}
    assert {"single_hop", "multi_hop", "table", "hard_negative"} <= types


def test_every_shipped_gold_answer_is_verbatim_supported(catalog: dict) -> None:
    """gold_answer 必须是相关块原文（citation_check=false 的推理题除外）。"""
    content = {chunk["chunk_id"]: chunk["text"] for doc in catalog["documents"] for chunk in doc["chunks"]}
    checked = 0
    for query in catalog["queries"]:
        if query.get("citation_check") is False:
            continue
        joined = "".join(content[chunk_id] for chunk_id in query["relevant"])
        assert citation_supported(query["gold_answer"], joined), query["query_id"]
        checked += 1
    assert checked >= 45


def test_catalog_rejects_unknown_relevant_chunk(catalog: dict) -> None:
    broken = copy.deepcopy(catalog)
    broken["queries"][0]["relevant"] = ["no-such-chunk"]
    with pytest.raises(LiveEvalError, match="不存在的块"):
        validate_catalog(broken)


def test_shipped_catalog_is_fully_human_verified(catalog: dict) -> None:
    """2026-12-15 用户抽检确认后，56 题应全部 human_label=true 且状态自洽。"""
    items = list(catalog["queries"]) + list(catalog["negative_queries"])
    assert catalog["version"] == "2.1"
    assert all(item["human_label"] is True for item in items)
    assert all(item["label_status"] == "human_verified" for item in items)
    assert verification_summary(catalog) == {
        "verified": 56,
        "total": 56,
        "verified_ratio": 1.0,
        "machine_prelabeled_majority": False,
    }
    record = catalog["verification"]
    assert record["status"] == "human_verified"
    assert record["verified_at"] == "2026-12-15"
    assert record["items_changed"] == 0


def test_catalog_rejects_half_changed_label_status(catalog: dict) -> None:
    """human_label=true 却仍是 machine_prelabeled（只改一半）必须被拒绝。"""
    broken = copy.deepcopy(catalog)
    broken["queries"][0]["label_status"] = "machine_prelabeled"
    with pytest.raises(LiveEvalError, match="label_status"):
        validate_catalog(broken)


def test_catalog_rejects_verified_status_on_machine_label(catalog: dict) -> None:
    """反向半改：human_label=false 却声称 human_verified 也必须被拒绝。"""
    broken = copy.deepcopy(catalog)
    broken["negative_queries"][0]["human_label"] = False
    broken["negative_queries"][0]["label_status"] = "human_verified"
    with pytest.raises(LiveEvalError, match="label_status"):
        validate_catalog(broken)


def test_catalog_rejects_non_bool_human_label(catalog: dict) -> None:
    broken = copy.deepcopy(catalog)
    broken["queries"][0]["human_label"] = "true"
    with pytest.raises(LiveEvalError, match="布尔"):
        validate_catalog(broken)


def test_verification_summary_flags_machine_prelabel_majority(catalog: dict) -> None:
    """核验率 < 60% 时必须置位：报告要写「题集以机器预标注为主」（§7 第 5 步）。"""
    partial = copy.deepcopy(catalog)
    for item in partial["queries"][:24]:  # 剩 32/56 = 0.5714 < 0.6
        item["human_label"] = False
        item["label_status"] = "machine_prelabeled"
    validate_catalog(partial)  # 逐题自洽，仍应合法
    summary = verification_summary(partial)
    assert summary["verified"] == 32
    assert summary["verified_ratio"] == pytest.approx(0.5714)
    assert summary["machine_prelabeled_majority"] is True


def test_catalog_rejects_duplicate_query_id(catalog: dict) -> None:
    broken = copy.deepcopy(catalog)
    broken["queries"][1]["query_id"] = broken["queries"][0]["query_id"]
    with pytest.raises(LiveEvalError, match="query_id 重复"):
        validate_catalog(broken)


def test_catalog_rejects_negative_query_without_unanswerable_flag(catalog: dict) -> None:
    broken = copy.deepcopy(catalog)
    broken["negative_queries"][0]["unanswerable"] = False
    with pytest.raises(LiveEvalError, match="unanswerable"):
        validate_catalog(broken)


# ---------------------------------------------------------------------------
# 门禁
# ---------------------------------------------------------------------------


def _payload(**overrides: object) -> dict:
    payload = {
        "recall_at_k": {"1": 0.82, "3": 0.95, "5": 0.98},
        "mrr": 0.93,
        "ndcg_at_k": {"1": 0.82, "3": 0.9, "5": 0.94},
        "citation_support_rate": 0.89,
        "negative_false_hit_rate": 0.875,
        "negative_false_hit_rate_at_operating_point": 0.0,
        "score_separation": {"auc": 0.9974},
    }
    payload.update(overrides)
    return payload


def test_gate_passes_on_measured_payload(gates: dict) -> None:
    assert gate_violations(_payload(), gates) == []


def test_gate_ignores_legacy_false_hit_rate(gates: dict) -> None:
    """0.875 的旧口径误召回率不应触发门禁——它已被生成层拒答门禁替代。"""
    assert gate_violations(_payload(negative_false_hit_rate=0.875), gates) == []


def test_gate_fails_when_auc_collapses(gates: dict) -> None:
    violations = gate_violations(_payload(score_separation={"auc": 0.42}), gates)
    assert any("AUC" in item for item in violations)


def test_gate_fails_on_low_recall_and_mrr(gates: dict) -> None:
    violations = gate_violations(_payload(recall_at_k={"1": 0.1, "3": 0.2, "5": 0.3}, mrr=0.2), gates)
    assert any("Recall@5" in item for item in violations)
    assert any("MRR" in item for item in violations)


def test_gates_file_keeps_negative_false_hit_out_of_hard_gates(gates: dict) -> None:
    assert "negative_false_hit_rate" not in gates["retrieval"]
    assert "negative_score_auc" in gates["retrieval"]
    assert "refusal_accuracy" in gates["answers"]


def test_operating_point_sits_above_legacy_threshold() -> None:
    assert OBSERVED_OPERATING_POINT > 0.5


# ---------------------------------------------------------------------------
# 百分位
# ---------------------------------------------------------------------------


def test_percentile_uses_nearest_rank() -> None:
    values = [float(i) for i in range(1, 101)]
    assert _percentile(values, 0.5) == 50.0
    assert _percentile(values, 0.95) == 95.0
    assert _percentile(values, 1.0) == 100.0


def test_percentile_never_exceeds_max_on_small_samples() -> None:
    values = [1.0, 7.0, 3.0]
    assert _percentile(values, 0.95) <= max(values)
    assert _percentile([], 0.5) == 0.0


def test_run_record_config_never_contains_plaintext_key(tmp_path, monkeypatch) -> None:
    """原始记录不得落盘明文密钥：只允许 <set:len=..> 形式。"""
    from docqa_ai.eval.live import write_run_record

    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-should-not-appear")
    payload = _payload(catalog_version="2.0", _records=[])
    payload.update({"store": "pg", "table": "t", "top_k": 5, "negative_score_threshold": 0.5})
    directory = write_run_record(payload, runs_dir=tmp_path)
    config = (directory / "config.json").read_text(encoding="utf-8")
    assert "sk-should-not-appear" not in config
    assert "<set:len=" in config
    assert json.loads((directory / "report.json").read_text(encoding="utf-8"))["mrr"] == 0.93
