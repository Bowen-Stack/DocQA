"""Chunk 策略对比：切块边界、父块去重、语义合并与报告结构。"""

from __future__ import annotations

import pytest

from docqa_ai.eval.chunk_compare import (
    Section,
    StrategyIndex,
    build_fixed,
    build_parent_child,
    build_semantic,
    cosine,
    flatten_sections,
    label_at,
    normalize,
    render_table,
    retrieve,
    run_compare,
    select_queries,
    split_fixed,
)


def _catalog() -> dict:
    return {
        "documents": [
            {
                "document_id": "doc-a",
                "title": "员工手册",
                "chunks": [
                    {
                        "chunk_id": "a-1",
                        "article": "第一章 总则",
                        "text": "年假规定：入职满一年享受五天年假。病假三天以上需证明。",
                    },
                    {"chunk_id": "a-2", "article": "第二章 考勤", "text": "迟到超过三十分钟按旷工半天处理。"},
                ],
            },
            {
                "document_id": "doc-b",
                "title": "网关手册",
                "chunks": [
                    {"chunk_id": "b-1", "article": "端口", "text": "网关默认端口为 8080，管理端口 9090。"},
                ],
            },
        ],
        "queries": [
            {
                "query_id": "q-a1",
                "question": "年假有几天",
                "relevant": ["a-1"],
                "gold_answer": "五天年假",
            },
            {
                "query_id": "q-a2",
                "question": "迟到怎么处理",
                "relevant": ["a-2"],
                "gold_answer": "旷工半天",
            },
            {
                "query_id": "q-b1",
                "question": "网关默认端口",
                "relevant": ["b-1"],
                "gold_answer": "8080",
            },
            {
                "query_id": "q-miss",
                "question": "答案不在原文",
                "relevant": ["a-1"],
                "gold_answer": "不存在的答案",
            },
        ],
    }


def test_split_fixed_respects_size_overlap_and_boundaries() -> None:
    text = "。".join(f"第{i}句内容" for i in range(1, 41)) + "。"
    pieces = split_fixed(text, size=100, overlap=20)
    assert len(pieces) >= 2
    offsets = [o for o, _ in pieces]
    assert offsets == sorted(offsets)
    assert all(piece and piece.strip() == piece for _, piece in pieces)
    # 每块不应超过 size；且相邻块存在重叠，不会丢内容
    assert all(len(piece) <= 100 for _, piece in pieces)
    assert offsets[0] == 0
    assert pieces[0][1][:5] in text
    # 重建检查：最后一个字符必须被覆盖
    assert pieces[-1][1][-1] == text[-1]
    # 边界回退应落在句读上，而不是硬切在字中间
    assert pieces[0][1].endswith("。")
    with pytest.raises(ValueError):
        split_fixed(text, size=0)
    with pytest.raises(ValueError):
        split_fixed(text, size=50, overlap=50)


def test_split_fixed_handles_short_and_empty_text() -> None:
    assert split_fixed("", size=100, overlap=10) == []
    short = split_fixed("只有一句话。", size=100, overlap=10)
    assert short == [(0, "只有一句话。")]
    # 没有句读的长串也能按硬窗口切分并前进
    hard = split_fixed("a" * 300, size=100, overlap=10)
    assert len(hard) >= 3 and all(len(p) == 100 for _, p in hard[:-1])


def test_flatten_sections_and_label_lookup() -> None:
    doc = _catalog()["documents"][0]
    text, sections = flatten_sections(doc["chunks"])
    assert text == "年假规定：入职满一年享受五天年假。病假三天以上需证明。\n\n迟到超过三十分钟按旷工半天处理。"
    assert [s.label for s in sections] == ["第一章 总则", "第二章 考勤"]
    assert label_at(sections, 0) == "第一章 总则"
    assert label_at(sections, len(text) - 1) == "第二章 考勤"
    # 空 chunk 被跳过且不产生空段落
    text2, sections2 = flatten_sections([{"text": "  "}, {"text": "正文", "article": "A"}])
    assert text2 == "正文" and [s.label for s in sections2] == ["A"]


def test_fixed_and_contextual_prefix_labels() -> None:
    doc = _catalog()["documents"][0]
    text, sections = flatten_sections(doc["chunks"])
    fixed = build_fixed("fixed", text, sections, "员工手册")
    contextual = build_fixed("contextual", text, sections, "员工手册")
    assert len(fixed) == len(contextual)
    assert fixed[0].embed_text == fixed[0].context_text
    assert contextual[0].embed_text.startswith("《员工手册》｜第一章 总则｜")
    assert contextual[0].context_text == contextual[0].embed_text
    # contextual 的正文部分与 fixed 相同，只多前缀
    for f, c in zip(fixed, contextual, strict=True):
        assert c.embed_text.endswith(f.embed_text)
    # 每块前缀都带文档标题与所属段标签；标签与 fixed 侧按偏移回退的结果一致
    assert all(c.embed_text.startswith("《员工手册》｜") for c in contextual)
    assert [c.label for c in contextual] == [f.label for f in fixed]
    assert contextual[-1].label == "第一章 总则"

    # 超过 800 字符的文档会被切成多块，第二块应携带其后半段的段标签
    long_text = "年假规定：入职满一年享受五天年假。" * 40 + "\n\n" + "迟到超过三十分钟按旷工半天处理。" * 30
    long_sections = [
        Section(label="第一章 总则", text=long_text.split("\n\n")[0], start=0, end=len(long_text.split("\n\n")[0])),
        Section(
            label="第二章 考勤",
            text=long_text.split("\n\n")[1],
            start=len(long_text.split("\n\n")[0]) + 2,
            end=len(long_text),
        ),
    ]
    many = build_fixed("contextual", long_text, long_sections, "员工手册")
    assert len(many) >= 2
    assert many[0].label == "第一章 总则"
    assert many[-1].label == "第二章 考勤"
    assert many[-1].embed_text.startswith("《员工手册》｜第二章 考勤｜")


class _FixedEmbedder:
    """按 key 返回固定向量的 embedder，便于手工控制语义合并。"""

    model = "fixed-test"

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self.vectors = vectors
        self.calls = 0

    async def embed(self, texts: list[str], timeout_s: float) -> list[list[float]]:
        self.calls += 1
        return [self.vectors.get(t, [0.0, 1.0]) for t in texts]


@pytest.mark.asyncio
async def test_semantic_merges_similar_and_splits_dissimilar() -> None:
    text = "第一句关于年假。第二句仍然关于年假。第三句完全不同的话题。"
    sents = ["第一句关于年假。", "第二句仍然关于年假。", "第三句完全不同的话题。"]
    embedder = _FixedEmbedder(
        {
            sents[0]: [1.0, 0.0],
            sents[1]: [0.99, 0.14],
            sents[2]: [0.0, 1.0],
        }
    )
    sections = [Section(label="正文", text=text, start=0, end=len(text))]
    units = await build_semantic(text, sections, embedder=embedder, threshold=0.8)
    assert [u.embed_text for u in units] == [
        "第一句关于年假。 第二句仍然关于年假。",
        "第三句完全不同的话题。",
    ]
    assert [u.key for u in units] == ["s0", "s1"]
    # 低于阈值时不合并
    no_merge = await build_semantic(text, sections, embedder=embedder, threshold=0.9999)
    assert len(no_merge) == 3
    # max_chars 限制单块长度
    capped = await build_semantic(text, sections, embedder=embedder, threshold=0.8, max_chars=8)
    assert len(capped) == 3


@pytest.mark.asyncio
async def test_semantic_empty_text_returns_no_units() -> None:
    class _Boom:
        async def embed(self, texts, timeout_s):  # pragma: no cover - 不应被调用
            raise AssertionError("empty text should not call embedder")

    assert await build_semantic("   \n\n  ", [], embedder=_Boom()) == []


def test_parent_child_shares_parent_context_and_dedup_on_retrieve() -> None:
    doc = _catalog()["documents"][0]
    text, sections = flatten_sections(doc["chunks"])
    units = build_parent_child(text, sections, parent_max=1200, child_size=12, overlap=2)
    # 同一父块下的多个子块共享 context_text，key 相同；不同父块 key 不同
    assert len({u.context_text for u in units}) >= 1
    by_key: dict[str, str] = {}
    for u in units:
        by_key.setdefault(u.key, u.context_text)
        assert u.context_text == by_key[u.key]
        assert u.embed_text in u.context_text
        assert u.context_text != "" and u.embed_text != ""
        assert len(u.embed_text) <= 12
    # 父块超过 1200 时应产生第二个父块 key
    long_text = "。".join("这是一些用于填充的句子" for _ in range(400)) + "。"
    long_sections = [Section(label="L", text=long_text, start=0, end=len(long_text))]
    many = build_parent_child(long_text, long_sections, parent_max=1200, child_size=300, overlap=50)
    assert len({u.key for u in many}) >= 2

    index = StrategyIndex(strategy="parent_child", units=units, vectors=[[1.0, 0.0]] * len(units))
    # 所有子块向量相同，retrieve 必须按 key 去重，不能把同一父块返回多次
    contexts = retrieve(index, [1.0, 0.0], top_k=5)
    assert len(contexts) == len({u.key for u in units})
    assert len(contexts) == len(set(contexts))


def test_cosine_and_normalize() -> None:
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert normalize("网关默认端口：8080， 管理端口（9090）！") == "网关默认端口8080管理端口9090"


def test_select_queries_filters_by_doc_answer_needle_and_per_doc_cap() -> None:
    catalog = _catalog()
    selected = select_queries(catalog, ("doc-a", "doc-b", "missing"), per_doc=10)
    ids = [q["query_id"] for q in selected]
    # q-miss 的 gold_answer 不是原文子串，被剔除
    assert ids == ["q-a1", "q-a2", "q-b1"]
    assert {q["document_id"] for q in selected} == {"doc-a", "doc-b"}
    assert all(q["needle"] == normalize(q["needle"]) for q in selected)
    # per_doc 上限生效
    assert [q["query_id"] for q in select_queries(catalog, ("doc-a",), per_doc=1)] == ["q-a1"]


@pytest.mark.asyncio
async def test_run_compare_report_structure_and_render() -> None:
    report = await run_compare(_catalog(), doc_ids=("doc-a", "doc-b"), per_doc=10, top_k=2, dimensions=64)
    assert report["suite"] == "chunk-strategies"
    assert report["queries"] == 3
    assert report["topK"] == 2
    assert report["documents"] == ["doc-a", "doc-b"]
    assert report["embedding"]["dimensions"] == 64
    assert set(report["strategies"]) == {"fixed", "semantic", "parent_child", "contextual"}
    for name, stats in report["strategies"].items():
        assert 0.0 <= stats["hitRate"] <= 1.0, name
        assert 0.0 <= stats["mrr"] <= 1.0
        assert stats["avgContextChars"] > 0
        assert stats["indexedUnits"] >= 1
        assert stats["avgUnitChars"] > 0
        assert "hitRateDeltaVsFixed" in stats
    assert report["strategies"]["fixed"]["hitRateDeltaVsFixed"] == 0.0
    # 构造小语料下每种策略都应至少命中一题
    assert all(s["hitRate"] > 0 for s in report["strategies"].values())
    assert [q["query_id"] for q in report["perQuery"]] == ["q-a1", "q-a2", "q-b1"]
    table = render_table(report)
    assert "chunk 策略对比（3 题 / 2 篇文档 / Top-2）" in table
    for name in ("fixed", "semantic", "parent_child", "contextual"):
        assert name in table


@pytest.mark.asyncio
async def test_run_compare_rejects_empty_selection() -> None:
    catalog = _catalog()
    for doc in catalog["documents"]:
        doc["chunks"] = []
    with pytest.raises(ValueError):
        await run_compare(catalog, doc_ids=("doc-a",))
