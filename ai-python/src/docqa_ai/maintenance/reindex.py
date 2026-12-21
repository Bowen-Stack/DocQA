"""批量重建向量索引（DQ-15）：按文档范围重嵌入到目标向量表。

设计要点：
- 任务状态持久化在向量库（PostgreSQL `vector_reindex_job` 表，迁移 008）或内存替身；
- 源数据来自现有向量表里的 `content`，不需要重新读取原始文件或重新解析；
- 目标表由任务显式指定：更换向量化模型时指向新的向量表，**旧表只读、不被修改**；
- 进度按文档与分块计数，支持取消（文档/批次之间检查）与失败重试（幂等 replace）；
- 每个分块写入前使用与解析 worker 相同的 `mask_text` 预处理，保证同一空间的向量口径一致。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from docqa_ai.parse_worker.vector_writer import VectorRecord, VectorWriter, make_vector_id
from docqa_ai.pii.masker import mask_text
from docqa_ai.providers.embeddings import EmbeddingProvider
from docqa_ai.rag.pg_connection import PgConnectionProvider

LOGGER = logging.getLogger(__name__)

_TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

STATUS_PENDING = "PENDING"
STATUS_RUNNING = "RUNNING"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"
STATUS_CANCELED = "CANCELED"
_TERMINAL_STATUSES = frozenset({STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELED})

_COLUMNS = (
    "job_id, tenant_id, document_ids, source_table, target_table, embedding_model, status, "
    "total_documents, processed_documents, failed_documents, total_chunks, processed_chunks, "
    "attempt, cancel_requested, error_message, created_at, started_at, finished_at, updated_at"
)


class ReindexError(Exception):
    """Base class for sanitized reindex failures."""

    code = "COM-INTERNAL-001"
    status = 500


class ReindexValidationError(ReindexError):
    code = "COM-VALIDATION-001"
    status = 400


class ReindexNotFound(ReindexError):
    code = "COM-NOT_FOUND-001"
    status = 404


class ReindexConflict(ReindexError):
    code = "COM-CONFLICT-001"
    status = 409


@dataclass(frozen=True)
class ReindexJob:
    job_id: uuid.UUID
    tenant_id: str
    document_ids: tuple[uuid.UUID, ...] = ()
    source_table: str = "chunk_embedding_1024"
    target_table: str = "chunk_embedding_1024"
    embedding_model: str = ""
    status: str = STATUS_PENDING
    total_documents: int = 0
    processed_documents: int = 0
    failed_documents: int = 0
    total_chunks: int = 0
    processed_chunks: int = 0
    attempt: int = 1
    cancel_requested: bool = False
    error_message: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    finished_at: datetime | None = None
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_api(self) -> dict[str, object]:
        return {
            "jobId": str(self.job_id),
            "tenantId": self.tenant_id,
            "documentIds": [str(item) for item in self.document_ids],
            "sourceTable": self.source_table,
            "targetTable": self.target_table,
            "embeddingModel": self.embedding_model,
            "status": self.status,
            "totalDocuments": self.total_documents,
            "processedDocuments": self.processed_documents,
            "failedDocuments": self.failed_documents,
            "totalChunks": self.total_chunks,
            "processedChunks": self.processed_chunks,
            "attempt": self.attempt,
            "cancelRequested": self.cancel_requested,
            "errorMessage": self.error_message,
            "createdAt": self.created_at.isoformat(),
            "startedAt": self.started_at.isoformat() if self.started_at else None,
            "finishedAt": self.finished_at.isoformat() if self.finished_at else None,
            "updatedAt": self.updated_at.isoformat(),
        }


@dataclass(frozen=True)
class ReindexScope:
    tenant_id: str
    document_id: uuid.UUID
    index_version: str
    chunk_count: int


@dataclass(frozen=True)
class SourceChunk:
    chunk_index: int
    content: str
    metadata: dict[str, object]


class ReindexSource:
    """Read side of the old vector space; implementations must stay read-only."""

    async def list_scopes(
        self,
        table: str,
        tenant_id: str,
        document_ids: Sequence[uuid.UUID],
    ) -> list[ReindexScope]:
        raise NotImplementedError

    async def fetch_chunks(
        self,
        table: str,
        scope: ReindexScope,
    ) -> list[SourceChunk]:
        raise NotImplementedError


class PgReindexSource:
    """PostgreSQL source reader; only SELECTs from the caller-specified source table."""

    def __init__(self, connections: PgConnectionProvider) -> None:
        self._connections = connections

    def _validate_table(self, table: str) -> str:
        if not _TABLE_NAME.fullmatch(table):
            raise ReindexValidationError("invalid vector table name")
        return table

    async def list_scopes(
        self,
        table: str,
        tenant_id: str,
        document_ids: Sequence[uuid.UUID],
    ) -> list[ReindexScope]:
        table = self._validate_table(table)
        params: list[object] = [tenant_id]
        document_clause = ""
        if document_ids:
            document_clause = " AND document_id = ANY(%s)"
            params.append(list(document_ids))
        sql = (
            f"SELECT tenant_id, document_id, index_version, COUNT(*) "
            f"FROM {table} WHERE tenant_id = %s{document_clause} "
            "GROUP BY tenant_id, document_id, index_version "
            "ORDER BY document_id, index_version"
        )
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, tuple(params))
                    rows = await cursor.fetchall()
        except Exception as exc:  # noqa: BLE001 - driver details are sanitized
            raise ReindexError("unable to read source vector table") from exc
        return [
            ReindexScope(
                tenant_id=str(row[0]),
                document_id=row[1] if isinstance(row[1], uuid.UUID) else uuid.UUID(str(row[1])),
                index_version=str(row[2]),
                chunk_count=int(row[3]),
            )
            for row in rows
        ]

    async def fetch_chunks(self, table: str, scope: ReindexScope) -> list[SourceChunk]:
        table = self._validate_table(table)
        sql = (
            f"SELECT chunk_index, content, metadata FROM {table} "
            "WHERE tenant_id = %s AND document_id = %s AND index_version = %s "
            "ORDER BY chunk_index"
        )
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, (scope.tenant_id, str(scope.document_id), scope.index_version))
                    rows = await cursor.fetchall()
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to read source chunks") from exc
        return [
            SourceChunk(
                chunk_index=int(row[0]),
                content=str(row[1] or ""),
                metadata=dict(row[2] or {}),
            )
            for row in rows
        ]


class InMemoryReindexSource:
    """Deterministic source double for tests; never mutated by reindex."""

    def __init__(self, rows: Sequence[dict[str, object]] | None = None) -> None:
        # row keys: tenant_id, document_id, index_version, chunk_index, content, metadata
        self.rows: list[dict[str, object]] = [dict(row) for row in rows or []]

    async def list_scopes(
        self,
        table: str,
        tenant_id: str,
        document_ids: Sequence[uuid.UUID],
    ) -> list[ReindexScope]:
        wanted = set(document_ids)
        grouped: dict[tuple[str, uuid.UUID, str], int] = {}
        for row in self.rows:
            if str(row["tenant_id"]) != tenant_id:
                continue
            document_id = row["document_id"]
            if not isinstance(document_id, uuid.UUID):
                document_id = uuid.UUID(str(document_id))
            if wanted and document_id not in wanted:
                continue
            key = (str(row["tenant_id"]), document_id, str(row["index_version"]))
            grouped[key] = grouped.get(key, 0) + 1
        return [
            ReindexScope(tenant_id=key[0], document_id=key[1], index_version=key[2], chunk_count=count)
            for key, count in sorted(grouped.items(), key=lambda item: (str(item[0][1]), item[0][2]))
        ]

    async def fetch_chunks(self, table: str, scope: ReindexScope) -> list[SourceChunk]:
        chunks = [
            SourceChunk(
                chunk_index=ReindexJobStore._as_int(row["chunk_index"]),
                content=str(row["content"]),
                metadata=dict(raw_meta) if isinstance((raw_meta := row.get("metadata")), dict) else {},
            )
            for row in self.rows
            if str(row["tenant_id"]) == scope.tenant_id
            and (
                row["document_id"] if isinstance(row["document_id"], uuid.UUID) else uuid.UUID(str(row["document_id"]))
            )
            == scope.document_id
            and str(row["index_version"]) == scope.index_version
        ]
        return sorted(chunks, key=lambda chunk: chunk.chunk_index)


class ReindexJobStore:
    """Persistence port for re-index jobs; row shapes are validated at the boundary."""

    async def create(self, job: ReindexJob) -> None:
        raise NotImplementedError

    async def get(self, job_id: uuid.UUID) -> ReindexJob | None:
        raise NotImplementedError

    async def update(self, job: ReindexJob) -> None:
        raise NotImplementedError

    async def list(self, *, tenant_id: str | None = None, limit: int = 50) -> list[ReindexJob]:
        raise NotImplementedError

    async def update_progress(self, job: ReindexJob) -> None:
        raise NotImplementedError

    async def request_cancel(self, job_id: uuid.UUID, now: datetime) -> None:
        raise NotImplementedError

    async def retry_cas(self, job: ReindexJob, now: datetime) -> bool:
        raise NotImplementedError

    async def recover_stale(self, stale_before: datetime) -> int:
        raise NotImplementedError

    async def count_active_for_tenant(self, tenant_id: str) -> int:
        raise NotImplementedError

    @staticmethod
    def _as_int(value: object) -> int:
        """Numeric columns come back as int, Decimal or str depending on the driver."""
        if isinstance(value, (int, float, Decimal)):
            return int(value)
        if isinstance(value, str):
            return int(value)
        raise TypeError(f"re-index job column is not numeric: {type(value).__name__}")

    @staticmethod
    def _as_datetime(value: object) -> datetime:
        if isinstance(value, datetime):
            return value
        raise TypeError(f"re-index job column is not a timestamp: {type(value).__name__}")

    @classmethod
    def _as_optional_datetime(cls, value: object) -> datetime | None:
        return None if value is None else cls._as_datetime(value)


class InMemoryReindexJobStore:
    def __init__(self) -> None:
        self._jobs: dict[uuid.UUID, ReindexJob] = {}

    async def create(self, job: ReindexJob) -> None:
        self._jobs[job.job_id] = job

    async def get(self, job_id: uuid.UUID) -> ReindexJob | None:
        return self._jobs.get(job_id)

    async def update(self, job: ReindexJob) -> None:
        self._jobs[job.job_id] = job

    async def update_progress(self, job: ReindexJob) -> None:
        existing = self._jobs.get(job.job_id)
        if existing is None:
            return
        # 内存实现同样保留 cancel_requested，模拟  的语义
        self._jobs[job.job_id] = replace(
            existing,
            status=job.status,
            total_documents=job.total_documents,
            processed_documents=job.processed_documents,
            failed_documents=job.failed_documents,
            total_chunks=job.total_chunks,
            processed_chunks=job.processed_chunks,
            error_message=job.error_message,
            started_at=job.started_at,
            finished_at=job.finished_at,
            updated_at=job.updated_at,
        )

    async def request_cancel(self, job_id: uuid.UUID, now: datetime) -> None:
        existing = self._jobs.get(job_id)
        if existing is not None:
            self._jobs[job_id] = replace(existing, cancel_requested=True, updated_at=now)

    async def retry_cas(self, job: ReindexJob, now: datetime) -> bool:
        existing = self._jobs.get(job.job_id)
        if existing is None or existing.status not in (STATUS_FAILED, STATUS_CANCELED):
            return False
        self._jobs[job.job_id] = replace(
            existing,
            status=STATUS_PENDING,
            processed_documents=0,
            failed_documents=0,
            processed_chunks=0,
            attempt=existing.attempt + 1,
            cancel_requested=False,
            error_message=None,
            started_at=None,
            finished_at=None,
            updated_at=now,
        )
        return True

    async def recover_stale(self, stale_before: datetime) -> int:
        count = 0
        for job_id, job in list(self._jobs.items()):
            if job.status in (STATUS_RUNNING, STATUS_PENDING) and job.updated_at < stale_before:
                self._jobs[job_id] = replace(
                    job,
                    status=STATUS_FAILED,
                    error_message="interrupted by restart",
                    finished_at=self._now_naive(),
                    updated_at=self._now_naive(),
                )
                count += 1
        return count

    async def count_active_for_tenant(self, tenant_id: str) -> int:
        return sum(
            1
            for job in self._jobs.values()
            if job.tenant_id == tenant_id and job.status in (STATUS_RUNNING, STATUS_PENDING)
        )

    @staticmethod
    def _now_naive() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    async def list(self, *, tenant_id: str | None = None, limit: int = 50) -> list[ReindexJob]:
        jobs = [job for job in self._jobs.values() if tenant_id is None or job.tenant_id == tenant_id]
        jobs.sort(key=lambda job: job.created_at, reverse=True)
        return jobs[:limit]


class PgReindexJobStore:
    """Job table persisted in the vector database (migration 008)."""

    def __init__(self, connections: PgConnectionProvider) -> None:
        self._connections = connections

    @staticmethod
    def _job_from_row(row: Sequence[object]) -> ReindexJob:
        raw_ids: object = row[2] or []
        if isinstance(raw_ids, str):
            raw_ids = json.loads(raw_ids)
        if not isinstance(raw_ids, (list, tuple)):
            raise TypeError("re-index job document_ids column is not a JSON array")
        as_int = ReindexJobStore._as_int
        return ReindexJob(
            job_id=row[0] if isinstance(row[0], uuid.UUID) else uuid.UUID(str(row[0])),
            tenant_id=str(row[1]),
            document_ids=tuple(uuid.UUID(str(item)) for item in raw_ids),
            source_table=str(row[3]),
            target_table=str(row[4]),
            embedding_model=str(row[5]),
            status=str(row[6]),
            total_documents=as_int(row[7]),
            processed_documents=as_int(row[8]),
            failed_documents=as_int(row[9]),
            total_chunks=as_int(row[10]),
            processed_chunks=as_int(row[11]),
            attempt=as_int(row[12]),
            cancel_requested=bool(row[13]),
            error_message=str(row[14]) if row[14] is not None else None,
            created_at=ReindexJobStore._as_datetime(row[15]),
            started_at=ReindexJobStore._as_optional_datetime(row[16]),
            finished_at=ReindexJobStore._as_optional_datetime(row[17]),
            updated_at=ReindexJobStore._as_datetime(row[18]),
        )

    async def create(self, job: ReindexJob) -> None:
        sql = (
            f"INSERT INTO vector_reindex_job ({_COLUMNS}) "
            "VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        )
        params = self._params(job)
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, params)
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to persist reindex job") from exc

    async def update(self, job: ReindexJob) -> None:
        sql = (
            "UPDATE vector_reindex_job SET tenant_id = %s, document_ids = %s::jsonb, source_table = %s, "
            "target_table = %s, embedding_model = %s, status = %s, total_documents = %s, "
            "processed_documents = %s, failed_documents = %s, total_chunks = %s, processed_chunks = %s, "
            "attempt = %s, cancel_requested = %s, error_message = %s, created_at = %s, started_at = %s, "
            "finished_at = %s, updated_at = %s WHERE job_id = %s"
        )
        params = self._params(job)[1:] + (job.job_id,)
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, params)
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to persist reindex job") from exc

    async def update_progress(self, job: ReindexJob) -> None:
        """只更新进度字段，绝不覆盖 cancel_requested。

        旧实现 update() 全列写回，运行中的任务在完成每个文档后会把本请求置位的
        cancel_requested 覆盖回 False，取消信号被抹掉。这里只写进度/状态/时间戳。
        """
        sql = (
            "UPDATE vector_reindex_job SET status = %s, total_documents = %s, "
            "processed_documents = %s, failed_documents = %s, total_chunks = %s, "
            "processed_chunks = %s, error_message = %s, started_at = %s, finished_at = %s, "
            "updated_at = %s WHERE job_id = %s"
        )
        params = (
            job.status,
            job.total_documents,
            job.processed_documents,
            job.failed_documents,
            job.total_chunks,
            job.processed_chunks,
            job.error_message,
            job.started_at,
            job.finished_at,
            job.updated_at,
            job.job_id,
        )
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, params)
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to persist reindex job progress") from exc

    async def request_cancel(self, job_id: uuid.UUID, now: datetime) -> None:
        """只置取消位，不覆盖进度字段。运行中的实例下一轮读到该位即收尾。"""
        sql = "UPDATE vector_reindex_job SET cancel_requested = true, updated_at = %s WHERE job_id = %s"
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, (now, job_id))
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to request reindex job cancel") from exc

    async def retry_cas(self, job: ReindexJob, now: datetime) -> bool:
        """CAS 重试：仅当状态仍是 FAILED/CANCELED 时原子地转回 PENDING。

        两个实例并发 retry 同一任务时只有一个能成功；返回 False 表示已被抢先。
        """
        sql = (
            "UPDATE vector_reindex_job SET status = 'PENDING', processed_documents = 0, "
            "failed_documents = 0, processed_chunks = 0, attempt = %s, cancel_requested = false, "
            "error_message = NULL, started_at = NULL, finished_at = NULL, updated_at = %s "
            "WHERE job_id = %s AND status IN ('FAILED','CANCELED')"
        )
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, (job.attempt + 1, now, job.job_id))
                    return cursor.rowcount == 1
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to retry reindex job") from exc

    async def recover_stale(self, stale_before: datetime) -> int:
        """把超过阈值的 RUNNING/PENDING 任务置为 FAILED。

        进程被强停（kill/OOM/容器重启）后 DB 行停留在 RUNNING，且无任何恢复逻辑，
        只能手工改库。启动时调用本方法把这些「僵尸」任务标为可重试的 FAILED。
        """
        sql = (
            "UPDATE vector_reindex_job SET status = 'FAILED', "
            "error_message = 'interrupted by restart', finished_at = NOW(), updated_at = NOW() "
            "WHERE status IN ('RUNNING','PENDING') AND updated_at < %s"
        )
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, (stale_before,))
                    return cursor.rowcount
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to recover stale reindex jobs") from exc

    async def count_active_for_tenant(self, tenant_id: str) -> int:
        sql = "SELECT COUNT(*) FROM vector_reindex_job WHERE tenant_id = %s AND status IN ('RUNNING','PENDING')"
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, (tenant_id,))
                    row = await cursor.fetchone()
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to count active reindex jobs") from exc
        return ReindexJobStore._as_int(row[0]) if row is not None else 0

    async def get(self, job_id: uuid.UUID) -> ReindexJob | None:
        sql = f"SELECT {_COLUMNS} FROM vector_reindex_job WHERE job_id = %s"
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, (job_id,))
                    row = await cursor.fetchone()
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to read reindex job") from exc
        return self._job_from_row(row) if row is not None else None

    async def list(self, *, tenant_id: str | None = None, limit: int = 50) -> list[ReindexJob]:
        params: list[object] = []
        where = ""
        if tenant_id is not None:
            where = " WHERE tenant_id = %s"
            params.append(tenant_id)
        params.append(max(1, min(limit, 200)))
        sql = f"SELECT {_COLUMNS} FROM vector_reindex_job{where} ORDER BY created_at DESC LIMIT %s"
        try:
            async with self._connections.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute(sql, tuple(params))
                    rows = await cursor.fetchall()
        except Exception as exc:  # noqa: BLE001
            raise ReindexError("unable to list reindex jobs") from exc
        return [self._job_from_row(row) for row in rows]

    @staticmethod
    def _params(job: ReindexJob) -> tuple[object, ...]:
        return (
            job.job_id,
            job.tenant_id,
            json.dumps([str(item) for item in job.document_ids]),
            job.source_table,
            job.target_table,
            job.embedding_model,
            job.status,
            job.total_documents,
            job.processed_documents,
            job.failed_documents,
            job.total_chunks,
            job.processed_chunks,
            job.attempt,
            job.cancel_requested,
            job.error_message,
            job.created_at,
            job.started_at,
            job.finished_at,
            job.updated_at,
        )


class VectorReindexService:
    """Runs reindex jobs to a target table without touching the source table."""

    def __init__(
        self,
        *,
        source: ReindexSource,
        embedder: EmbeddingProvider,
        writer_factory: Callable[[str], VectorWriter],
        job_store: ReindexJobStore,
        embedding_model: str | None = None,
        embedding_timeout_s: float = 10.0,
        batch_size: int = 32,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._source = source
        self._embedder = embedder
        self._writer_factory = writer_factory
        self._jobs = job_store
        self._embedding_model = embedding_model or embedder.model
        self._embedding_timeout_s = embedding_timeout_s
        self._batch_size = max(1, batch_size)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}

    def _validate_table(self, table: str, field_name: str) -> str:
        if not _TABLE_NAME.fullmatch(table):
            raise ReindexValidationError(f"{field_name} must be a valid vector table name")
        # 只允许向量表（chunk_embedding_ 前缀）。旧实现只做标识符正则，管理员
        # 若误填 users/app_user 等带同名列的业务表，会按 tenant+document+index_version
        # 误删数据。收紧到已知前缀，杜绝误伤业务表。
        if not table.startswith("chunk_embedding_"):
            raise ReindexValidationError(f"{field_name} must be a vector table (chunk_embedding_*), got: {table}")
        return table

    async def create_job(
        self,
        *,
        tenant_id: str,
        document_ids: Sequence[uuid.UUID] = (),
        source_table: str,
        target_table: str,
        embedding_model: str | None = None,
        start: bool = True,
    ) -> ReindexJob:
        if not tenant_id or not tenant_id.strip():
            raise ReindexValidationError("tenantId is required")
        source_table = self._validate_table(source_table, "sourceTable")
        target_table = self._validate_table(target_table, "targetTable")
        if embedding_model is not None and embedding_model != self._embedding_model:
            raise ReindexValidationError("embeddingModel must match the configured embedding model of this data plane")
        # 每租户最多 1 个活动任务，避免并发重建造成 embedding 费用洪峰。
        active = await self._jobs.count_active_for_tenant(tenant_id)
        if active >= 1:
            raise ReindexConflict("another reindex job is already active for this tenant")
        now = self._clock()
        job = ReindexJob(
            job_id=uuid.uuid4(),
            tenant_id=tenant_id,
            document_ids=tuple(document_ids),
            source_table=source_table,
            target_table=target_table,
            embedding_model=self._embedding_model,
            status=STATUS_PENDING,
            created_at=now,
            updated_at=now,
        )
        await self._jobs.create(job)
        if start:
            self._schedule(job.job_id)
        return job

    def _schedule(self, job_id: uuid.UUID) -> None:
        existing = self._tasks.get(job_id)
        if existing is not None and not existing.done():
            return
        task = asyncio.create_task(self._run_guarded(job_id))
        self._tasks[job_id] = task
        task.add_done_callback(lambda _task: self._tasks.pop(job_id, None))

    async def _run_guarded(self, job_id: uuid.UUID) -> None:
        try:
            await self.run_job(job_id)
        except asyncio.CancelledError:
            job = await self._jobs.get(job_id)
            if job is not None and job.status not in _TERMINAL_STATUSES:
                now = self._clock()
                await self._jobs.update_progress(replace(job, status=STATUS_CANCELED, finished_at=now, updated_at=now))
            raise

    async def get_job(self, job_id: uuid.UUID) -> ReindexJob:
        job = await self._jobs.get(job_id)
        if job is None:
            raise ReindexNotFound("reindex job not found")
        return job

    async def list_jobs(self, *, tenant_id: str | None = None, limit: int = 50) -> list[ReindexJob]:
        return await self._jobs.list(tenant_id=tenant_id, limit=limit)

    async def cancel_job(self, job_id: uuid.UUID) -> ReindexJob:
        job = await self.get_job(job_id)
        if job.status in (STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELED):
            return job
        now = self._clock()
        if job.status == STATUS_PENDING:
            updated = replace(job, status=STATUS_CANCELED, cancel_requested=True, finished_at=now, updated_at=now)
            await self._jobs.update(updated)
        else:
            # 运行中只置取消位，不与进度写回互相覆盖
            await self._jobs.request_cancel(job_id, now)
            updated = replace(job, cancel_requested=True, updated_at=now)
        return updated

    async def retry_job(self, job_id: uuid.UUID, *, start: bool = True) -> ReindexJob:
        job = await self.get_job(job_id)
        if job.status not in (STATUS_FAILED, STATUS_CANCELED):
            raise ReindexConflict("only failed or canceled reindex jobs can be retried")
        now = self._clock()
        # CAS 重试——并发 retry 同一任务只有一个成功
        if not await self._jobs.retry_cas(job, now):
            raise ReindexConflict("reindex job was retried concurrently")
        updated = replace(
            job,
            status=STATUS_PENDING,
            processed_documents=0,
            failed_documents=0,
            processed_chunks=0,
            attempt=job.attempt + 1,
            cancel_requested=False,
            error_message=None,
            started_at=None,
            finished_at=None,
            updated_at=now,
        )
        if start:
            self._schedule(job_id)
        return updated

    async def run_job(self, job_id: uuid.UUID) -> ReindexJob:
        job = await self.get_job(job_id)
        if job.status in _TERMINAL_STATUSES:
            return job
        now = self._clock()
        job = replace(job, status=STATUS_RUNNING, started_at=job.started_at or now, updated_at=now)
        await self._jobs.update_progress(job)
        try:
            scopes = await self._source.list_scopes(job.source_table, job.tenant_id, job.document_ids)
        except ReindexValidationError:
            raise
        except Exception:
            LOGGER.exception("reindex job %s could not enumerate source scopes", job_id)
            return await self._finish(job, STATUS_FAILED, "unable to enumerate source documents")
        job = replace(
            job,
            total_documents=len(scopes),
            total_chunks=sum(scope.chunk_count for scope in scopes),
            updated_at=self._clock(),
        )
        await self._jobs.update_progress(job)
        if not scopes:
            return await self._finish(job, STATUS_COMPLETED, None)

        writer = self._writer_factory(job.target_table)
        failed = 0
        for scope in scopes:
            latest = await self._jobs.get(job_id)
            if latest is not None and latest.cancel_requested:
                return await self._finish(job, STATUS_CANCELED, None)
            try:
                chunks = await self._source.fetch_chunks(job.source_table, scope)
                records = await self._embed_scope(job_id, scope, chunks)
                if records is None:
                    return await self._finish(job, STATUS_CANCELED, None)
                latest = await self._jobs.get(job_id)
                if latest is not None and latest.cancel_requested:
                    return await self._finish(job, STATUS_CANCELED, None)
                await writer.replace(
                    scope.document_id,
                    scope.index_version,
                    records,
                    tenant_id=scope.tenant_id,
                )
                job = replace(
                    job,
                    processed_documents=job.processed_documents + 1,
                    processed_chunks=job.processed_chunks + len(records),
                    updated_at=self._clock(),
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                failed += 1
                job = replace(
                    job,
                    failed_documents=failed,
                    updated_at=self._clock(),
                )
                LOGGER.warning("reindex job %s failed for document %s", job_id, scope.document_id, exc_info=True)
            await self._jobs.update_progress(job)
        if failed:
            return await self._finish(job, STATUS_FAILED, f"{failed} document(s) failed to reindex")
        return await self._finish(job, STATUS_COMPLETED, None)

    async def _finish(self, job: ReindexJob, status: str, error: str | None) -> ReindexJob:
        now = self._clock()
        updated = replace(job, status=status, error_message=error, finished_at=now, updated_at=now)
        await self._jobs.update_progress(updated)
        return updated

    async def _embed_scope(
        self,
        job_id: uuid.UUID,
        scope: ReindexScope,
        chunks: Sequence[SourceChunk],
    ) -> list[VectorRecord] | None:
        if not chunks:
            return []
        # 与解析 worker 同一预处理口径：进入 embedding 前统一掩码；落库 content 保持原文。
        texts = [mask_text(chunk.content).masked for chunk in chunks]
        batch_size = min(self._batch_size, getattr(self._embedder, "max_batch_rows", self._batch_size))
        vectors: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            latest = await self._jobs.get(job_id)
            if latest is not None and latest.cancel_requested:
                return None
            batch = texts[start : start + batch_size]
            embedded = await self._embedder.embed(batch, self._embedding_timeout_s)
            if len(embedded) != len(batch):
                raise ReindexError("embedding response size mismatch")
            vectors.extend(embedded)
        records: list[VectorRecord] = []
        for chunk, vector in zip(chunks, vectors, strict=True):
            metadata = dict(chunk.metadata)
            metadata["content_hash"] = hashlib.sha256(chunk.content.encode("utf-8")).hexdigest()
            metadata["embedding_model"] = self._embedding_model
            records.append(
                VectorRecord(
                    vector_id=make_vector_id(scope.document_id, scope.index_version, chunk.chunk_index),
                    chunk_index=chunk.chunk_index,
                    content=chunk.content,
                    embedding=tuple(float(value) for value in vector),
                    metadata=metadata,
                )
            )
        return records

    async def startup_recovery(self, stale_after: timedelta = timedelta(minutes=5)) -> int:
        """启动时把僵尸 RUNNING/PENDING 任务标为可重试的 FAILED。

        进程被强停（kill/OOM/容器重启）时 DB 行停留在 RUNNING，且此前无任何恢复逻辑，
        只能手工改库。启动时把 updated_at 超过阈值的任务置为 FAILED。
        """
        stale_before = self._clock() - stale_after
        return await self._jobs.recover_stale(stale_before)

    async def aclose(self) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        closer = getattr(self._embedder, "aclose", None)
        if closer is not None:
            result = closer()
            if isinstance(result, Awaitable):
                await result
