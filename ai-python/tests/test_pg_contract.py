"""真实 PG 契约测试：替身语义不可用来验证 SQL（方案 B3 / DoD ①）。

本机没有 PostgreSQL 时自动跳过；CI 需提供 postgres + pgvector service 并设置
``DOCQA_TEST_PG_DSN``，否则「写入带 tenant A → A 命中 / B 0 行 / 漏传抛错」这条门禁
不会真正运行——这正是 004 回归能穿过全绿 CI 的直接原因。
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import psycopg
import pytest

from docqa_ai.parse_worker.vector_writer import (
    PgVectorWriter,
    VectorRecord,
    VectorWriteError,
    make_vector_id,
)
from docqa_ai.protocol.models import DocumentScope
from docqa_ai.rag.pg_connection import build_pg_provider
from docqa_ai.rag.repository import PgVectorRepository, vector_literal
from tests.conftest import TENANT_ID

PG_DSN = os.getenv("DOCQA_TEST_PG_DSN")
TABLE = "chunk_embedding_1024"
EMBEDDING = tuple([1.0] + [0.0] * 1023)
VERSION = "v1"

pytestmark = pytest.mark.skipif(
    not PG_DSN,
    reason="set DOCQA_TEST_PG_DSN to a PostgreSQL instance with pgvector to run the real-SQL contract",
)

# 直接执行迁移文件，而不是在测试里手抄一份 schema：
# 「替身/手抄 DDL 与真实迁移不一致」正是 004 回归能穿过全绿 CI 的原因。
MIGRATIONS = Path(__file__).parents[1] / "migrations"
SCHEMA_MIGRATIONS = (
    "001_chunk_embedding_1024.sql",
    "003_chunk_embedding_1024_text_embedding_v4.sql",  # 004 会同时改这张表
    "004_add_tenant_id.sql",
    "005_drop_tenant_default.sql",
    "006_tenant_backfill_finalize.sql",
)


def _record(document_id: uuid.UUID, index: int) -> VectorRecord:
    return VectorRecord(
        vector_id=make_vector_id(document_id, VERSION, index),
        chunk_index=index,
        content=f"chunk {index}",
        embedding=EMBEDDING,
        metadata={"index_version": VERSION},
    )


async def _reset() -> None:
    async with await psycopg.AsyncConnection.connect(PG_DSN) as connection:
        async with connection.cursor() as cursor:
            for name in SCHEMA_MIGRATIONS:
                # 迁移文件是发布物本身；无绑定参数的多语句在 psycopg 走 simple query，可整体执行。
                await cursor.execute((MIGRATIONS / name).read_text(encoding="utf-8"))
            await cursor.execute(f"TRUNCATE {TABLE}")
        await connection.commit()


async def test_write_then_read_is_tenant_scoped_on_real_postgres() -> None:
    await _reset()
    document_id = uuid.uuid4()
    tenant_a = str(TENANT_ID)
    tenant_b = str(uuid.uuid4())
    scope = DocumentScope(document_id=document_id, index_version=VERSION)
    provider = build_pg_provider(PG_DSN)
    writer = PgVectorWriter(PG_DSN, TABLE, dimensions=1024, connection_provider=provider)
    repository = PgVectorRepository(PG_DSN, TABLE, 3, 1024, connection_provider=provider)

    try:
        assert await writer.replace(document_id, VERSION, [_record(document_id, 0)], tenant_id=tenant_a) == 1
        assert len(await repository.search(EMBEDDING, [scope], 10, tenant_id=tenant_a)) == 1
        assert await repository.search(EMBEDDING, [scope], 10, tenant_id=tenant_b) == []
    finally:
        await provider.aclose()


async def test_missing_tenant_is_rejected_before_any_row_is_written() -> None:
    await _reset()
    document_id = uuid.uuid4()
    provider = build_pg_provider(PG_DSN)
    writer = PgVectorWriter(PG_DSN, TABLE, dimensions=1024, connection_provider=provider)

    try:
        with pytest.raises(VectorWriteError, match="tenant_id is required"):
            await writer.replace(document_id, VERSION, [_record(document_id, 0)])
        async with provider.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(f"SELECT COUNT(*) FROM {TABLE}")
                row = await cursor.fetchone()
        assert row is not None and row[0] == 0
    finally:
        await provider.aclose()


async def test_unlabelled_legacy_rows_are_never_returned_by_a_tenant_query() -> None:
    await _reset()
    document_id = uuid.uuid4()
    tenant_a = str(TENANT_ID)
    scope = DocumentScope(document_id=document_id, index_version=VERSION)
    async with await psycopg.AsyncConnection.connect(PG_DSN) as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                f"INSERT INTO {TABLE} "
                "(vector_id, document_id, chunk_index, content, embedding, metadata, index_version, tenant_id) "
                "VALUES (%s, %s, %s, %s, %s::vector, %s::jsonb, %s, '')",
                (
                    make_vector_id(document_id, VERSION, 0),
                    document_id,
                    0,
                    "pre-migration row",
                    vector_literal(EMBEDDING),
                    "{}",
                    VERSION,
                ),
            )
        await connection.commit()

    provider = build_pg_provider(PG_DSN)
    repository = PgVectorRepository(PG_DSN, TABLE, 3, 1024, connection_provider=provider)
    try:
        assert await repository.search(EMBEDDING, [scope], 10, tenant_id=tenant_a) == []
    finally:
        await provider.aclose()
        # 本用例故意留下的空租户行必须清掉：下一个用例的 _reset() 会重放 006
        # 的 fail-closed 守卫，残留的 tenant_id='' 会让它误报 backfill incomplete。
        async with await psycopg.AsyncConnection.connect(PG_DSN) as cleanup:
            async with cleanup.cursor() as cursor:
                await cursor.execute(f"DELETE FROM {TABLE} WHERE tenant_id = ''")
            await cleanup.commit()


async def test_cosine_query_actually_uses_the_hnsw_index() -> None:
    """索引不是「DDL 里有就算」：纯余弦 top-k 必须能走 HNSW。

    这条最容易静默退化——把 vector_cosine_ops 写成 vector_l2_ops、或查询侧用了
    `<->` 而不是 `<=>`，计划会退回 Seq Scan：数据量小时毫无症状，上线到大文档集
    才表现为超时。这里关掉 seqscan，强制暴露索引是否真的可用。

    注意查询**不带** tenant 谓词：真实规划器面对「tenant_id 等值 + 余弦排序」时，
    8 行的规模会选租户索引 + Sort（HNSW 无法把额外谓词下推进索引），这是正常代价
    选择；因此这里验证的是索引对余弦排序本身可用，租户隔离由上面两条契约用例覆盖。
    """
    await _reset()
    document_id = uuid.uuid4()
    async with await psycopg.AsyncConnection.connect(PG_DSN) as connection:
        async with connection.cursor() as cursor:
            for index in range(8):
                embedding = [1.0] + [0.0] * 1023
                embedding[1 + index] = 0.5  # 每个块略有差异，保持余弦可比
                await cursor.execute(
                    f"INSERT INTO {TABLE} "
                    "(vector_id, document_id, chunk_index, content, embedding, metadata, index_version, tenant_id) "
                    "VALUES (%s, %s, %s, %s, %s::vector, %s::jsonb, %s, %s)",
                    (
                        make_vector_id(document_id, VERSION, index),
                        document_id,
                        index,
                        f"chunk {index}",
                        vector_literal(embedding),
                        "{}",
                        VERSION,
                        str(TENANT_ID),
                    ),
                )
            await cursor.execute("SET LOCAL enable_seqscan = off")
            await cursor.execute(
                f"EXPLAIN (FORMAT TEXT) SELECT vector_id FROM {TABLE} ORDER BY embedding <=> %s::vector LIMIT 5",
                (vector_literal(EMBEDDING),),
            )
            plan = "\n".join(row[0] for row in await cursor.fetchall())
            # 同时锁定索引定义的操作符类：cosine 查询配 L2 索引不会报错，只会悄悄变慢。
            await cursor.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_chunk_embedding_hnsw'")
            row = await cursor.fetchone()
        await connection.rollback()

    assert "idx_chunk_embedding_hnsw" in plan, plan
    assert row is not None and "vector_cosine_ops" in row[0], row


async def test_pgvector_enforces_1024_dimensions() -> None:
    """维度必须由真库强制：写入 3 维向量要报错，而不是静默截断/补零。"""
    await _reset()
    document_id = uuid.uuid4()
    async with await psycopg.AsyncConnection.connect(PG_DSN) as connection:
        async with connection.cursor() as cursor:
            with pytest.raises(psycopg.errors.DataException, match="1024"):
                await cursor.execute(
                    f"INSERT INTO {TABLE} "
                    "(vector_id, document_id, chunk_index, content, embedding, metadata, index_version, tenant_id) "
                    "VALUES (%s, %s, %s, %s, %s::vector, %s::jsonb, %s, %s)",
                    (
                        make_vector_id(document_id, VERSION, 0),
                        document_id,
                        0,
                        "wrong dims",
                        vector_literal([1.0, 0.0, 0.0]),
                        "{}",
                        VERSION,
                        str(TENANT_ID),
                    ),
                )
        await connection.rollback()
