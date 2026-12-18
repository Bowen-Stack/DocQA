"""真实链路评测脚本（live.py）：装配、迁移/灌库、落盘与 CLI 的离线回归。

真实评测需要 PG 与外部 embedding/rerank 端点，CI 不连外网；这里用替身把
「循环装配、重试、指标汇总、门禁、CLI 退出码」这些容易写错的分支钉住，
保证真正跑线上评测时脚本自身不会半路崩掉或写出错误报告。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from docqa_ai.eval import live


def _catalog() -> dict[str, Any]:
    return {
        "version": "test-1",
        "documents": [
            {
                "document_id": "doc-1",
                "chunks": [
                    {"chunk_id": "c1", "chunk_index": 0, "text": "第一段 100 元"},
                    {"chunk_id": "c2", "chunk_index": 1, "text": "第二段 200 元"},
                ],
            }
        ],
        "queries": [
            {
                "query_id": "q1",
                "question": "问1",
                "question_type": "single_hop",
                "relevant": ["c1"],
                "gold_answer": "第一段",
                "human_label": True,
                "label_status": "human_verified",
            },
            {
                "query_id": "q2",
                "question": "问2",
                "question_type": "multi_hop",
                "relevant": ["c2"],
                "gold_answer": "第二段",
                "citation_check": False,
                "human_label": True,
                "label_status": "human_verified",
            },
        ],
        "negative_queries": [
            {
                "query_id": "n1",
                "question": "无答案1",
                "unanswerable": True,
                "human_label": True,
                "label_status": "human_verified",
            },
            {
                "query_id": "n2",
                "question": "无答案2",
                "unanswerable": True,
                "human_label": True,
                "label_status": "human_verified",
            },
        ],
    }


class _Chunk:
    def __init__(self, document_id: Any, chunk_index: int, content: str, score: float) -> None:
        self.document_id = document_id
        self.chunk_index = chunk_index
        self.content = content
        self.score = score


class _Retrieved:
    def __init__(self, chunks: list[_Chunk], top_score: float) -> None:
        self.chunks = chunks
        self.top_score = top_score


class _FakeService:
    def __init__(self, doc_uuid: Any) -> None:
        self.doc_uuid = doc_uuid
        self.calls: dict[str, int] = {}

    async def retrieve(self, question: str, scopes: Any) -> _Retrieved:
        count = self.calls.get(question, 0) + 1
        self.calls[question] = count
        if question == "问1" and count == 1:
            raise TimeoutError("transient")
        if question == "问1":
            return _Retrieved([_Chunk(self.doc_uuid, 0, "第一段 100 元", 0.9)], 0.9)
        if question == "问2":
            return _Retrieved([], 0.0)
        if question == "无答案1":
            return _Retrieved([_Chunk("unknown-doc", 0, "无关内容", 0.8)], 0.8)
        return _Retrieved([], 0.0)


class _Embedder:
    max_batch_rows = 1

    def __init__(self, *, closable: bool = False) -> None:
        self.closed = False
        self._closable = closable

    async def embed(self, texts: list[str], timeout_s: float = 60.0) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]

    async def aclose(self) -> None:
        self.closed = True


class _Reranker:
    def __init__(self, *, closable: bool = False) -> None:
        self.closed = False
        self._closable = closable

    async def aclose(self) -> None:
        self.closed = True


def test_validate_catalog_covers_each_invariant() -> None:
    duplicate_chunks = _catalog()
    duplicate_chunks["documents"][0]["chunks"][1]["chunk_id"] = "c1"
    with pytest.raises(live.LiveEvalError, match="chunk_id 重复"):
        live.validate_catalog(duplicate_chunks)

    empty_relevant = _catalog()
    empty_relevant["queries"][0]["relevant"] = []
    with pytest.raises(live.LiveEvalError, match="没有相关块"):
        live.validate_catalog(empty_relevant)

    no_gold = _catalog()
    del no_gold["queries"][0]["gold_answer"]
    with pytest.raises(live.LiveEvalError, match="gold_answer"):
        live.validate_catalog(no_gold)

    conflict = _catalog()
    conflict["negative_queries"][0]["query_id"] = "q1"
    with pytest.raises(live.LiveEvalError, match="query_id 冲突"):
        live.validate_catalog(conflict)


def test_iter_chunks_and_verification_summary() -> None:
    rows = live.iter_chunks(_catalog())
    assert [row["chunk_id"] for row in rows] == ["c1", "c2"]
    assert rows[0]["metadata"]["kind"] == "article"
    assert rows[0]["metadata"]["is_table"] is False
    summary = live.verification_summary(_catalog())
    assert summary == {
        "verified": 4,
        "total": 4,
        "verified_ratio": 1.0,
        "machine_prelabeled_majority": False,
    }
    assert live.verification_summary({"queries": [], "negative_queries": []})["verified_ratio"] == 0.0


def test_citation_supported_short_circuits() -> None:
    assert live.citation_supported("答案", "!!!") is False
    assert live.citation_supported("!!!", "正文") is False
    assert live.citation_supported("100", "金额 100 元") is True


def test_migrations_dir_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DOCQA_EVAL_MIGRATIONS", str(tmp_path))
    assert live._migrations_dir() == tmp_path
    monkeypatch.delenv("DOCQA_EVAL_MIGRATIONS")
    assert live._migrations_dir().name == "migrations"


class _FakeCursor:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    async def __aenter__(self) -> _FakeCursor:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute(self, sql: str, params: Any = None) -> None:
        self.log.append((sql, params))


class _FakeConnection:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    async def __aenter__(self) -> _FakeConnection:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.log)

    async def commit(self) -> None:
        self.log.append("COMMIT")


def _install_fake_pg(monkeypatch: pytest.MonkeyPatch, log: list[Any]) -> None:
    async def fake_connect(dsn: str) -> _FakeConnection:
        return _FakeConnection(log)

    monkeypatch.setattr(live.psycopg.AsyncConnection, "connect", fake_connect)


async def test_apply_migrations_success_and_failures(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log: list[Any] = []
    _install_fake_pg(monkeypatch, log)
    for name in live._MIGRATION_FILES:
        (tmp_path / name).write_text(f"-- {name}", encoding="utf-8")
    monkeypatch.setattr(live, "_migrations_dir", lambda: tmp_path)

    assert await live.apply_migrations("postgresql://unused") == len(live._MIGRATION_FILES)
    assert log[-1] == "COMMIT"

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    monkeypatch.setattr(live, "_migrations_dir", lambda: empty_dir)
    with pytest.raises(live.LiveEvalError, match="缺少迁移文件"):
        await live.apply_migrations("postgresql://unused")

    monkeypatch.setattr(live, "_migrations_dir", lambda: tmp_path / "missing")
    with pytest.raises(live.LiveEvalError, match="找不到迁移目录"):
        await live.apply_migrations("postgresql://unused")


async def test_reset_table_and_seed_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    log: list[Any] = []
    _install_fake_pg(monkeypatch, log)
    await live.reset_table("postgresql://unused", "tbl")
    assert log[0] == ("TRUNCATE tbl", None)
    assert log[1] == "COMMIT"

    rows = live.iter_chunks(_catalog())
    embedder = _Embedder()
    stats = await live.seed_chunks("postgresql://unused", "tbl", rows, embedder)
    assert stats == {"chunks": 2, "vectors": 2}
    assert any("INSERT INTO tbl" in str(entry[0]) for entry in log if isinstance(entry, tuple))

    class _ShortEmbedder:
        async def embed(self, texts: list[str], timeout_s: float = 60.0) -> list[list[float]]:
            return [[0.0] for _ in texts][:1]

    with pytest.raises(live.LiveEvalError, match="向量数量"):
        await live.seed_chunks("postgresql://unused", "tbl", rows, _ShortEmbedder())

    async def fake_migrations(dsn: str) -> int:
        return 5

    async def fake_reset(dsn: str, table: str) -> None:
        return None

    async def fake_seed(dsn: str, table: str, seeded: Any, emb: Any) -> dict[str, int]:
        return {"chunks": len(seeded), "vectors": len(seeded)}

    monkeypatch.setattr(live, "apply_migrations", fake_migrations)
    monkeypatch.setattr(live, "reset_table", fake_reset)
    monkeypatch.setattr(live, "seed_chunks", fake_seed)
    assert await live.prepare_store("postgresql://unused", "tbl", _catalog(), embedder) == (
        5,
        {"chunks": 2, "vectors": 2},
    )


async def test_retrieve_with_retry_recovers_and_gives_up() -> None:
    class _Flaky:
        def __init__(self) -> None:
            self.calls = 0

        async def retrieve(self, question: str, scopes: Any) -> str:
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("first fails")
            return "ok"

    result, retries = await live.retrieve_with_retry(_Flaky(), "q", [], attempts=2)
    assert result == "ok"
    assert retries == 1

    class _Broken:
        async def retrieve(self, question: str, scopes: Any) -> str:
            raise ConnectionError("always fails")

    with pytest.raises(live.LiveEvalError, match="检索连续失败 1 次"):
        await live.retrieve_with_retry(_Broken(), "q", [], attempts=1)


async def test_run_live_builds_report_with_fake_service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    catalog = _catalog()
    doc_uuid = live._document_uuid("doc-1")
    service = _FakeService(doc_uuid)
    embedder = _Embedder(closable=True)
    reranker = _Reranker(closable=True)
    prepared: list[tuple[str, str]] = []

    async def fake_prepare(dsn: str, table: str, cat: dict[str, Any], emb: Any) -> tuple[int, dict[str, int]]:
        prepared.append((dsn, table))
        return len(live._MIGRATION_FILES), {"chunks": 2, "vectors": 2}

    monkeypatch.setattr(live, "load_catalog", lambda path: catalog)
    monkeypatch.setattr(live, "_build_embedder", lambda: embedder)
    monkeypatch.setattr(live, "_build_reranker", lambda: reranker)
    monkeypatch.setattr(live, "prepare_store", fake_prepare)
    monkeypatch.setattr(live, "build_service", lambda *args: service)
    monkeypatch.setenv("DOCQA_EVAL_PRICE_EMBEDDING_PER_1K", "0.1")
    monkeypatch.setenv("DOCQA_EVAL_PRICE_RERANK_PER_1K", "0.2")

    payload = await live.run_live(
        dsn="postgresql://fake", table="tbl", seed=True, repeat=2, catalog_path=tmp_path / "c.json"
    )

    assert prepared == [("postgresql://fake", "tbl")]
    assert payload["query_count"] == 4
    assert payload["negative_query_count"] == 4
    assert payload["migrations_applied"] == 7
    assert payload["seeded"] == {"chunks": 2, "vectors": 2}
    assert payload["recall_at_k"]["5"] == 0.5
    assert payload["citation_support_rate"] == 1.0
    assert payload["gold_answer_citation_checked_count"] == 2
    assert payload["negative_false_hit_rate"] == 0.5
    assert payload["negative_false_hit_rate_at_operating_point"] == 0.5
    assert payload["score_separation"]["auc"] > 0.5
    assert payload["cost"]["embedding_price_per_1k_tokens"] == 0.1
    assert payload["cost"]["rerank_price_per_1k_tokens"] == 0.2
    assert payload["latency_ms"]["max"] >= 0.0
    assert payload["by_question_type"]["single_hop"]["query_count"] == 2
    # 问1 第一轮瞬时失败，重试 1 次；repeat=2 → 第二轮不再失败。
    q1_retries = [
        row.get("retrieval_retries")
        for row in payload["_records"]
        if row["query_id"] == "q1" and not row.get("unanswerable")
    ]
    assert q1_retries == [1, 0]
    assert embedder.closed is True
    assert reranker.closed is True


async def test_run_live_without_seed_or_closable_resources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    catalog = _catalog()
    doc_uuid = live._document_uuid("doc-1")
    service = _FakeService(doc_uuid)
    service.calls["问1"] = 10  # 跳过瞬时失败，避免等待重试

    async def fake_prepare(*args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise AssertionError("seed=False 不应重建库")

    monkeypatch.setattr(live, "load_catalog", lambda path: catalog)
    monkeypatch.setattr(live, "_build_embedder", lambda: _Embedder(closable=False))
    monkeypatch.setattr(live, "_build_reranker", lambda: _Reranker(closable=False))
    monkeypatch.setattr(live, "prepare_store", fake_prepare)
    monkeypatch.setattr(live, "build_service", lambda *args: service)
    monkeypatch.delenv("DOCQA_EVAL_PRICE_EMBEDDING_PER_1K", raising=False)
    monkeypatch.delenv("DOCQA_EVAL_PRICE_RERANK_PER_1K", raising=False)

    payload = await live.run_live(
        dsn="postgresql://fake", table="tbl", seed=False, repeat=0, catalog_path=tmp_path / "c.json"
    )
    assert payload["seeded"] == {}
    assert payload["migrations_applied"] == 0
    assert "embedding_price_per_1k_tokens" not in payload["cost"]
    assert payload["repeat"] == 1


def test_prices_and_environment_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCQA_EVAL_PRICE_EMBEDDING_PER_1K", "0.5")
    monkeypatch.setenv("DOCQA_EVAL_PRICE_RERANK_PER_1K", "0.6")
    monkeypatch.setenv("DOCQA_EVAL_EMBEDDING", "dashscope")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-secret")
    assert live._prices() == {"embedding_price_per_1k_tokens": 0.5, "rerank_price_per_1k_tokens": 0.6}
    snapshot = live._environment()
    assert snapshot["DOCQA_EVAL_EMBEDDING"] == "dashscope"
    assert snapshot["DASHSCOPE_API_KEY"] == "<set:len=9>"
    monkeypatch.delenv("DOCQA_EVAL_PRICE_EMBEDDING_PER_1K")
    monkeypatch.delenv("DOCQA_EVAL_PRICE_RERANK_PER_1K")
    assert live._prices() == {}


def test_write_run_record_persists_records_and_run_config(tmp_path: Path) -> None:
    payload = {
        "catalog_version": "test-1",
        "store": "pg",
        "table": "tbl",
        "top_k": 5,
        "run_config": {"suite": "closed_loop"},
        "_records": [{"query_id": "q1"}, {"query_id": "q2"}],
    }
    directory = live.write_run_record(payload, runs_dir=tmp_path)
    config = __import__("json").loads((directory / "config.json").read_text(encoding="utf-8"))
    assert config["run_config"] == {"suite": "closed_loop"}
    assert config["table"] == "tbl"
    lines = (directory / "per_question.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2


def _main_payload() -> dict[str, Any]:
    return {
        "query_count": 2,
        "negative_query_count": 2,
        "recall_at_k": {"1": 0.5, "3": 0.5, "5": 1.0},
        "mrr": 0.75,
        "ndcg_at_k": {"1": 0.5, "3": 0.5, "5": 1.0},
        "gold_answer_citation_support_rate": 0.5,
        "negative_false_hit_rate": 0.5,
        "latency_ms": {"p50": 1.0, "p95": 2.0},
        "by_question_type": {"single_hop": {"query_count": 1, "recall_at_1": 1.0, "mrr": 1.0, "ndcg_at_5": 1.0}},
        "_records": [],
    }


def test_live_main_requires_dsn(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("DOCQA_EVAL_PG_DSN", raising=False)
    assert live.main([]) == 2
    assert "DOCQA_EVAL_PG_DSN" in capsys.readouterr().err


def test_live_main_outputs_and_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DOCQA_EVAL_PG_DSN", "postgresql://fake")
    calls: list[dict[str, Any]] = []

    async def fake_run_live(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return _main_payload()

    monkeypatch.setattr(live, "run_live", fake_run_live)
    monkeypatch.setattr(live, "write_run_record", lambda payload, runs_dir=None: tmp_path)

    assert live.main(["--json", "--runs-dir", str(tmp_path)]) == 0
    assert '"query_count": 2' in capsys.readouterr().out
    assert calls[-1]["seed"] is True

    monkeypatch.setattr(live, "gate_violations", lambda payload, gates: ["Recall@5 0.1 不满足 min 0.9"])
    assert live.main(["--gate", "--no-seed"]) == 1
    captured = capsys.readouterr()
    assert "queries=2" in captured.out
    assert "single_hop" in captured.out
    assert "GATE FAIL" in captured.err
    assert calls[-1]["seed"] is False

    monkeypatch.setattr(live, "gate_violations", lambda payload, gates: [])
    assert live.main(["--gate"]) == 0
