"""占位符与绑定参数对齐的静态护栏（无需真实 PG）。

背景：PgVectorRepository.search 曾把 tenant_value 放在参数列表首位，而 SQL 的
第一个 %s 是 SELECT 里的相似度向量。736 个用内存替身的单测全绿，真实 PG 却
100% 报 InvalidTextRepresentation —— 只有接 pgvector 的契约用例能抓到。
这里用捕获型 cursor 在任何环境都把「逐位对齐」钉住，避免同类回归再次穿过 CI。
"""

from __future__ import annotations

import uuid

import psycopg
import pytest

from docqa_ai.config import Settings
from docqa_ai.protocol.models import DocumentScope
from docqa_ai.rag.pg_connection import PgConnectionProvider
from docqa_ai.rag.repository import PgVectorRepository, vector_literal

TABLE = "chunk_embedding_1024"
EMBEDDING = tuple([1.0] + [0.0] * 1023)


def test_hnsw_ef_search_defaults_to_80_in_settings() -> None:
    assert Settings(_env_file=None).pg_hnsw_ef_search == 80


class _CaptureCursor:
    def __init__(self) -> None:
        self.captured: tuple[str, list[object]] | None = None
        self.calls: list[tuple[str, list[object]]] = []

    async def execute(self, sql: str, params: list[object] | None = None) -> _CaptureCursor:
        bound = list(params or [])
        self.calls.append((sql, bound))
        self.captured = (sql, bound)
        return self

    async def fetchall(self) -> list[object]:
        return []

    async def __aenter__(self) -> _CaptureCursor:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _CaptureConnection:
    def __init__(self, cursor: _CaptureCursor) -> None:
        self._cursor = cursor

    def cursor(self) -> _CaptureCursor:
        return self._cursor

    async def __aenter__(self) -> _CaptureConnection:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _CaptureProvider:
    def __init__(self) -> None:
        self.cursor = _CaptureCursor()

    def connection(self) -> _CaptureConnection:
        return _CaptureConnection(self.cursor)


async def _search(tenant_id: object | None, *, ef_search: int = 80) -> tuple[str, list[object]]:
    provider = _CaptureProvider()
    repository = PgVectorRepository(
        "postgresql://unused",
        TABLE,
        3,
        1024,
        connection_provider=provider,
        hnsw_ef_search=ef_search,
    )
    scope = DocumentScope(document_id=uuid.uuid4(), index_version="v1")
    await repository.search(EMBEDDING, [scope], 10, tenant_id=tenant_id)
    assert provider.cursor.captured is not None
    assert provider.cursor.calls[0] == (f"SET hnsw.ef_search = {ef_search}", [])
    return provider.cursor.captured


@pytest.mark.asyncio
async def test_tenant_scoped_search_binds_the_vector_first() -> None:
    sql, params = await _search("tenant-a")

    assert sql.count("%s") == len(params), "占位符数量与绑定参数数量必须一致"
    assert params[0] == vector_literal(EMBEDDING), "第一个 %s 是 SELECT 的相似度向量"
    assert params[0].startswith("["), "参数错位时 PG 会把 UUID 当 vector 解析"
    assert params[1] == "tenant-a", "第二个 %s 才是 WHERE tenant_id"
    assert params[-2] == vector_literal(EMBEDDING)
    assert params[-1] == 10
    assert "tenant_id = %s AND" in sql


@pytest.mark.asyncio
async def test_unscoped_search_keeps_the_same_alignment() -> None:
    sql, params = await _search(None)

    assert sql.count("%s") == len(params)
    assert params[0] == vector_literal(EMBEDDING)
    assert params[-1] == 10
    assert "tenant_id = %s AND" not in sql


@pytest.mark.asyncio
@pytest.mark.parametrize("ef_search", [40, 80, 160])
async def test_hnsw_ef_search_is_set_on_the_query_session(ef_search: int) -> None:
    provider = _CaptureProvider()
    repository = PgVectorRepository(
        "postgresql://unused",
        TABLE,
        3,
        1024,
        connection_provider=provider,
        hnsw_ef_search=ef_search,
    )
    scope = DocumentScope(document_id=uuid.uuid4(), index_version="v1")
    await repository.search(EMBEDDING, [scope], 10)
    assert provider.cursor.calls[0] == (f"SET hnsw.ef_search = {ef_search}", [])
    assert provider.cursor.calls[1][0].startswith("SELECT document_id")


@pytest.mark.asyncio
async def test_pg_connection_applies_configured_statement_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    class _Connection:
        async def close(self) -> None:
            return None

    async def fake_connect(dsn: str, **kwargs: object) -> _Connection:
        calls.append((dsn, kwargs))
        return _Connection()

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", staticmethod(fake_connect))
    provider = PgConnectionProvider("postgresql://unused", 3, statement_timeout_ms=4321)
    async with provider.connection():
        pass
    assert calls == [
        (
            "postgresql://unused",
            {"connect_timeout": 3, "options": "-c statement_timeout=4321"},
        )
    ]
    assert Settings(_env_file=None).pg_statement_timeout_ms == 15000


def test_pg_connection_reports_pool_stats_when_pool_is_injected() -> None:
    class _Pool:
        def get_stats(self) -> dict[str, int | float | str]:
            return {"pool_size": 2, "pool_available": 1, "pool_max": 8, "requests_waiting": 0, "name": "x"}

    provider = PgConnectionProvider("postgresql://unused", 3, pool=_Pool())
    assert provider.pool_stats() == {"pool_size": 2, "pool_available": 1, "pool_max": 8, "requests_waiting": 0}
    assert PgConnectionProvider("postgresql://unused", 3).pool_stats() is None
