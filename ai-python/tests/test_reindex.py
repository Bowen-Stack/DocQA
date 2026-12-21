"""DQ-15 批量重建索引：任务进度、取消、重试、目标表隔离、启动自动清理与内部端点。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import httpx
import pytest

from docqa_ai.api.main import create_app
from docqa_ai.maintenance.reindex import (
    STATUS_CANCELED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    InMemoryReindexJobStore,
    InMemoryReindexSource,
    PgReindexJobStore,
    PgReindexSource,
    ReindexConflict,
    ReindexError,
    ReindexNotFound,
    ReindexValidationError,
    VectorReindexService,
)
from docqa_ai.parse_worker.vector_writer import InMemoryVectorWriter, VectorRecord
from docqa_ai.providers.embeddings import OfflineEmbeddingProvider
from tests.conftest import DOCUMENT_ID, TENANT_ID, make_settings

TENANT = str(TENANT_ID)
OTHER_TENANT = str(uuid.uuid4())
DOC_A = DOCUMENT_ID
DOC_B = uuid.UUID("55555555-5555-4555-8555-555555555555")


def source_rows() -> list[dict[str, object]]:
    return [
        {
            "tenant_id": TENANT,
            "document_id": DOC_A,
            "index_version": "v1",
            "chunk_index": 0,
            "content": "第一段内容",
            "metadata": {"page_no": 1, "embedding_model": "old-model", "file_name": "a.pdf"},
        },
        {
            "tenant_id": TENANT,
            "document_id": DOC_A,
            "index_version": "v1",
            "chunk_index": 1,
            "content": "第二段内容，联系 13800138000",
            "metadata": {"page_no": 2, "embedding_model": "old-model", "file_name": "a.pdf"},
        },
        {
            "tenant_id": TENANT,
            "document_id": DOC_B,
            "index_version": "v2",
            "chunk_index": 0,
            "content": "另一份文档",
            "metadata": {"page_no": 1, "embedding_model": "old-model", "file_name": "b.pdf"},
        },
        {
            "tenant_id": OTHER_TENANT,
            "document_id": DOC_A,
            "index_version": "v1",
            "chunk_index": 0,
            "content": "别的租户",
            "metadata": {"embedding_model": "old-model"},
        },
    ]


class FlakyWriter(InMemoryVectorWriter):
    def __init__(self, fail_times: int = 0) -> None:
        super().__init__()
        self.fail_times = fail_times
        self.calls = 0

    async def replace(
        self,
        document_id: uuid.UUID,
        index_version: str,
        records: Sequence[VectorRecord],
        tenant_id: str | None = None,
    ) -> int:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("simulated write failure")
        return await super().replace(document_id, index_version, records, tenant_id=tenant_id)


def make_service(
    *,
    source: InMemoryReindexSource | None = None,
    writer: InMemoryVectorWriter | None = None,
    store: InMemoryReindexJobStore | None = None,
    embedder: object | None = None,
    embedding_model: str | None = None,
    batch_size: int = 2,
) -> tuple[VectorReindexService, InMemoryVectorWriter, InMemoryReindexJobStore, InMemoryReindexSource]:
    source = source or InMemoryReindexSource(source_rows())
    writer = writer or InMemoryVectorWriter()
    store = store or InMemoryReindexJobStore()
    service = VectorReindexService(
        source=source,
        embedder=embedder or OfflineEmbeddingProvider(),  # type: ignore[arg-type]
        writer_factory=lambda _table: writer,
        job_store=store,
        embedding_model=embedding_model or "offline-hashing-1024",
        batch_size=batch_size,
        clock=lambda: datetime(2026, 12, 20, tzinfo=UTC),
    )
    return service, writer, store, source


async def test_reindex_scoped_documents_writes_target_and_leaves_source_untouched() -> None:
    source = InMemoryReindexSource(source_rows())
    before = json.dumps(source.rows, default=str, sort_keys=True)
    service, writer, _, _ = make_service(source=source)
    job = await service.create_job(
        tenant_id=TENANT,
        document_ids=(DOC_A,),
        source_table="chunk_embedding_old",
        target_table="chunk_embedding_new",
        start=False,
    )
    assert job.status == STATUS_PENDING
    result = await service.run_job(job.job_id)

    assert result.status == STATUS_COMPLETED
    assert result.total_documents == 1
    assert result.processed_documents == 1
    assert result.failed_documents == 0
    assert result.total_chunks == 2
    assert result.processed_chunks == 2
    records = writer.records_for_tenant(DOC_A, "v1", TENANT)
    assert [record.chunk_index for record in records] == [0, 1]
    assert all(record.metadata["embedding_model"] == "offline-hashing-1024" for record in records)
    assert records[0].metadata["file_name"] == "a.pdf"
    assert records[0].metadata["page_no"] == 1
    assert writer.records_for_tenant(DOC_B, "v2", TENANT) == ()
    # 源表（旧向量空间）保持逐字节不变
    assert json.dumps(source.rows, default=str, sort_keys=True) == before


async def test_reindex_tenant_scope_is_enforced_when_document_ids_empty() -> None:
    service, writer, _, _ = make_service()
    job = await service.create_job(
        tenant_id=TENANT,
        source_table="chunk_embedding_old",
        target_table="chunk_embedding_new",
        start=False,
    )
    result = await service.run_job(job.job_id)
    assert result.total_documents == 2
    assert result.status == STATUS_COMPLETED
    assert writer.records_for_tenant(DOC_A, "v1", TENANT)
    assert writer.records_for_tenant(DOC_A, "v1", OTHER_TENANT) == ()


async def test_reindex_masks_content_before_embedding_but_keeps_stored_content() -> None:
    # 通过包装 embedder 捕获送入模型前的文本
    seen: list[str] = []

    class CapturingEmbedder(OfflineEmbeddingProvider):
        async def embed(self, texts: list[str], timeout_s: float) -> list[list[float]]:
            seen.extend(texts)
            return await super().embed(texts, timeout_s)

    service, writer, _, _ = make_service(embedder=CapturingEmbedder())
    job = await service.create_job(
        tenant_id=TENANT,
        document_ids=(DOC_A,),
        source_table="chunk_embedding_old",
        target_table="chunk_embedding_new",
        start=False,
    )
    await service.run_job(job.job_id)
    assert any("[PHONE]" in text for text in seen)
    assert all("13800138000" not in text for text in seen)
    records = writer.records_for_tenant(DOC_A, "v1", TENANT)
    assert records[1].content == "第二段内容，联系 13800138000"


async def test_failed_document_marks_job_failed_and_retry_runs_again() -> None:
    writer = FlakyWriter(fail_times=1)
    service, _, store, _ = make_service(writer=writer)
    job = await service.create_job(
        tenant_id=TENANT,
        document_ids=(DOC_A,),
        source_table="chunk_embedding_old",
        target_table="chunk_embedding_new",
        start=False,
    )
    failed = await service.run_job(job.job_id)
    assert failed.status == STATUS_FAILED
    assert failed.failed_documents == 1
    assert failed.processed_documents == 0
    assert failed.error_message is not None
    assert failed.attempt == 1
    assert await store.get(job.job_id) == failed

    with pytest.raises(ReindexConflict):
        await service.retry_job(
            (
                await service.create_job(
                    tenant_id=TENANT,
                    source_table="chunk_embedding_old",
                    target_table="chunk_embedding_new",
                    start=False,
                )
            ).job_id,
            start=False,
        )

    retried = await service.retry_job(job.job_id, start=False)
    assert retried.status == STATUS_PENDING
    assert retried.attempt == 2
    assert retried.failed_documents == 0
    assert retried.error_message is None
    done = await service.run_job(job.job_id)
    assert done.status == STATUS_COMPLETED
    assert done.processed_documents == 1
    assert writer.calls == 2


async def test_cancel_running_job_stops_before_writing() -> None:
    service, writer, store, _ = make_service()
    holder: dict[str, VectorReindexService] = {}

    class CancelingEmbedder(OfflineEmbeddingProvider):
        async def embed(self, texts: list[str], timeout_s: float) -> list[list[float]]:
            job_id = next(iter(store._jobs))
            await holder["service"].cancel_job(job_id)
            return await super().embed(texts, timeout_s)

    service = VectorReindexService(
        source=InMemoryReindexSource(source_rows()),
        embedder=CancelingEmbedder(),
        writer_factory=lambda _table: writer,
        job_store=store,
        embedding_model="offline-hashing-1024",
    )
    holder["service"] = service
    job = await service.create_job(
        tenant_id=TENANT,
        source_table="chunk_embedding_old",
        target_table="chunk_embedding_new",
        start=False,
    )
    result = await service.run_job(job.job_id)
    assert result.status == STATUS_CANCELED
    assert writer.records_for_tenant(DOC_A, "v1", TENANT) == ()


async def test_cancel_pending_job_is_terminal_and_retryable() -> None:
    service, _, _, _ = make_service()
    job = await service.create_job(
        tenant_id=TENANT,
        source_table="chunk_embedding_old",
        target_table="chunk_embedding_new",
        start=False,
    )
    canceled = await service.cancel_job(job.job_id)
    assert canceled.status == STATUS_CANCELED
    assert canceled.cancel_requested is True
    retried = await service.retry_job(job.job_id, start=False)
    assert retried.status == STATUS_PENDING
    assert retried.cancel_requested is False


async def test_validation_rejects_invalid_tables_and_model_mismatch() -> None:
    service, _, _, _ = make_service()
    with pytest.raises(ReindexValidationError):
        await service.create_job(
            tenant_id=TENANT, source_table="Bad-Table",
            target_table="chunk_embedding_ok", start=False
        )
    with pytest.raises(ReindexValidationError):
        await service.create_job(
            tenant_id=TENANT, source_table="chunk_embedding_old",
            target_table="new table", start=False
        )
    with pytest.raises(ReindexValidationError):
        await service.create_job(
            tenant_id="", source_table="chunk_embedding_old",
            target_table="chunk_embedding_new", start=False
        )
    with pytest.raises(ReindexValidationError):
        await service.create_job(
            tenant_id=TENANT,
            source_table="chunk_embedding_old",
            target_table="chunk_embedding_new",
            embedding_model="some-other-model",
            start=False,
        )
    with pytest.raises(ReindexNotFound):
        await service.get_job(uuid.uuid4())


async def test_empty_scope_completes_without_writing() -> None:
    service, writer, _, _ = make_service(source=InMemoryReindexSource([]))
    job = await service.create_job(
        tenant_id=TENANT, source_table="chunk_embedding_old",
        target_table="chunk_embedding_new", start=False
    )
    result = await service.run_job(job.job_id)
    assert result.status == STATUS_COMPLETED
    assert result.total_documents == 0
    assert writer.deleted_scopes == []


# ── 内部端点 ────────────────────────────────────────────────────────────────


def client_for(app: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    )


async def test_internal_reindex_endpoints_create_get_list_cancel_retry() -> None:
    service, writer, _, _ = make_service()
    app = create_app(make_settings(), agent_service=object(), reindex_service=service)  # type: ignore[arg-type]
    async with client_for(app) as client:
        created = await client.post(
            "/internal/reindex/jobs",
            json={
                "tenantId": TENANT,
                "documentIds": [str(DOC_A)],
                "sourceTable": "chunk_embedding_old",
                "targetTable": "chunk_embedding_new",
            },
        )
        assert created.status_code == 201
        payload = created.json()["data"]
        job_id = payload["jobId"]
        assert payload["targetTable"] == "chunk_embedding_new"
        for _ in range(50):
            got = await client.get(f"/internal/reindex/jobs/{job_id}")
            assert got.status_code == 200
            if got.json()["data"]["status"] in (STATUS_COMPLETED, STATUS_FAILED):
                break
            await asyncio.sleep(0.01)
        assert got.json()["data"]["status"] == STATUS_COMPLETED
        assert writer.records_for_tenant(DOC_A, "v1", TENANT)

        listed = await client.get("/internal/reindex/jobs", params={"tenantId": TENANT})
        assert listed.status_code == 200
        assert [item["jobId"] for item in listed.json()["items"]] == [job_id]

        cancel = await client.post(f"/internal/reindex/jobs/{job_id}/cancel")
        assert cancel.status_code == 200
        assert cancel.json()["data"]["status"] == STATUS_COMPLETED  # 终态不可取消

        retry = await client.post(f"/internal/reindex/jobs/{job_id}/retry")
        assert retry.status_code == 409

        missing = await client.get(f"/internal/reindex/jobs/{uuid.uuid4()}")
        assert missing.status_code == 404
        bad = await client.post("/internal/reindex/jobs", json={"tenantId": TENANT, "sourceTable": "Bad"})
        assert bad.status_code in (400, 422)
        assert (await client.get("/internal/reindex/jobs/not-a-uuid")).status_code == 404


async def test_internal_reindex_endpoints_return_503_when_unavailable() -> None:
    app = create_app(make_settings(), agent_service=object())  # type: ignore[arg-type]
    async with client_for(app) as client:
        response = await client.get("/internal/reindex/jobs")
    assert response.status_code == 503


class _FailingRetryService:
    """Reindex service stand-in whose retry always raises the given error."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def retry_job(self, job_id: uuid.UUID) -> None:
        raise self.error


async def test_internal_reindex_retry_maps_service_errors_and_hides_other_failures() -> None:
    job_id = uuid.uuid4()
    url = f"/internal/reindex/jobs/{job_id}/retry"

    # Each service error class answers with its own status and a fixed message; the
    # text carried by the exception is never part of the response.
    own_errors = (
        (ReindexNotFound("no such reindex job"), 404, "reindex job not found"),
        (ReindexValidationError("cannot retry this job"), 400, "reindex request is invalid"),
        (
            ReindexConflict("only failed or canceled reindex jobs can be retried"),
            409,
            "reindex job is in a conflicting state",
        ),
    )
    for error, status, detail in own_errors:
        app = create_app(
            make_settings(),
            agent_service=object(),
            reindex_service=_FailingRetryService(error),  # type: ignore[arg-type]
        )
        async with client_for(app) as client:
            response = await client.post(url)
        assert response.status_code == status, (type(error).__name__, response.text)
        assert response.json()["detail"] == detail
        assert str(error) not in response.text

    # The service's base error type is answered with the generic 500 body as well.
    service_detail = "vector table lookup failed for tenant 42"
    app = create_app(
        make_settings(),
        agent_service=object(),
        reindex_service=_FailingRetryService(ReindexError(service_detail)),  # type: ignore[arg-type]
    )
    async with client_for(app) as client:
        response = await client.post(url)
    assert response.status_code == 500
    assert service_detail not in response.text

    # Any other failure answers with the generic 500 body; its text stays out of the response.
    leaked = "password=hunter2 at /srv/docqa/secret.py:12"
    app = create_app(
        make_settings(),
        agent_service=object(),
        reindex_service=_FailingRetryService(RuntimeError(leaked)),  # type: ignore[arg-type]
    )
    async with client_for(app) as client:
        response = await client.post(url)
    assert response.status_code == 500
    assert leaked not in response.text
    assert "RuntimeError" not in response.text
    assert response.json()["status"] == 500


# ── PostgreSQL 源/任务表 SQL 形态 ──────────────────────────────────────────


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self.rows = rows or []
        self.statements: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, sql: str, params: tuple[object, ...] | None = None) -> None:
        self.statements.append((sql, tuple(params or ())))

    async def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    async def fetchone(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None

    async def __aenter__(self) -> _Cursor:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _Connections:
    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self.cursor = _Cursor(rows)

    def connection(self):
        cursor = self.cursor

        class _Ctx:
            async def __aenter__(self) -> _Connections:
                return self

            async def __aexit__(self, *args: object) -> bool:
                return False

            def cursor(self) -> _Cursor:
                return cursor

        return _Ctx()


async def test_pg_source_and_job_store_use_parameterized_sql() -> None:
    connections = _Connections(
        [
            (TENANT, DOC_A, "v1", 2),
        ]
    )
    source = PgReindexSource(connections)  # type: ignore[arg-type]
    scopes = await source.list_scopes("chunk_embedding_1024", TENANT, [DOC_A])
    assert scopes[0].document_id == DOC_A
    sql, params = connections.cursor.statements[-1]
    assert "SELECT" in sql and "ANY(%s)" in sql
    assert params == (TENANT, [DOC_A])

    connections.cursor.rows = [(0, "内容", {"page_no": 1})]
    chunks = await source.fetch_chunks("chunk_embedding_1024", scopes[0])
    assert chunks[0].content == "内容"
    sql, params = connections.cursor.statements[-1]
    assert "WHERE tenant_id = %s AND document_id = %s AND index_version = %s" in sql
    assert params == (TENANT, str(DOC_A), "v1")

    now = datetime(2026, 12, 20, tzinfo=UTC)
    row = (
        uuid.uuid4(),
        TENANT,
        json.dumps([str(DOC_A)]),
        "chunk_embedding_old",
        "chunk_embedding_new",
        "offline-hashing-1024",
        "COMPLETED",
        1,
        1,
        0,
        2,
        2,
        1,
        False,
        None,
        now,
        now,
        now,
        now,
    )
    connections.cursor.rows = [row]
    store = PgReindexJobStore(connections)  # type: ignore[arg-type]
    job = await store.get(row[0])
    assert job is not None and job.document_ids == (DOC_A,)
    sql, params = connections.cursor.statements[-1]
    assert "FROM vector_reindex_job WHERE job_id = %s" in sql
    assert params == (row[0],)

    await store.create(job)
    sql, params = connections.cursor.statements[-1]
    assert "INSERT INTO vector_reindex_job" in sql
    assert params[1] == TENANT and json.loads(str(params[2])) == [str(DOC_A)]

    await store.update(job)
    sql, params = connections.cursor.statements[-1]
    assert sql.startswith("UPDATE vector_reindex_job SET")
    assert params[-1] == job.job_id

    connections.cursor.rows = [row]
    await store.list(tenant_id=TENANT, limit=5)
    sql, params = connections.cursor.statements[-1]
    assert "WHERE tenant_id = %s" in sql and params == (TENANT, 5)


def test_reindex_migration_declares_job_table() -> None:
    from pathlib import Path

    sql = (
        (Path(__file__).resolve().parents[1] / "migrations" / "008_vector_reindex_job.sql")
        .read_text(encoding="utf-8")
        .lower()
    )
    assert "create table if not exists vector_reindex_job" in sql
    for column in (
        "tenant_id",
        "document_ids",
        "source_table",
        "target_table",
        "embedding_model",
        "processed_documents",
        "cancel_requested",
        "attempt",
    ):
        assert column in sql
    assert "check (status in ('pending','running','completed','failed','canceled'))" in sql
