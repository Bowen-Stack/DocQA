package com.docqa.document.repository;

import java.sql.Timestamp;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;

/**
 * 待删除对象存储原始文件的持久化 outbox。
 *
 * <p>与 {@link VectorCleanupTaskRepository} 同一模式：每行自带 tenantId / userId /
 * objectKey，后台任务无需反查已软删文档，也不会把租户归属算错。只有对象存储
 * remove 成功才出队；失败持续重试（不设次数上限），避免原文件永久残留。
 */
@Repository
public class ObjectCleanupTaskRepository {

    public record Task(
            long id,
            UUID tenantId,
            UUID documentId,
            UUID userId,
            String objectKey,
            int attempts) {
    }

    private final JdbcTemplate jdbcTemplate;

    public ObjectCleanupTaskRepository(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    /** 幂等入队：同一 (租户, 文档, 对象键) 只留一行，重复删除不会放大任务。 */
    public void enqueue(
            UUID tenantId,
            UUID documentId,
            UUID userId,
            String objectKey,
            Instant now) {
        jdbcTemplate.update("""
                        INSERT INTO object_cleanup_task
                          (tenant_id, document_id, user_id, object_key, attempts, created_at, updated_at)
                        VALUES (?, ?, ?, ?, 0, ?, ?)
                        ON DUPLICATE KEY UPDATE id = id
                        """,
                tenantId.toString(),
                documentId.toString(),
                userId.toString(),
                objectKey,
                Timestamp.from(now),
                Timestamp.from(now));
    }

    /** 取一批到期任务；不按 attempts 截断，直到删除成功才会出队。 */
    public List<Task> findPending(Instant updatedBefore, int limit) {
        return jdbcTemplate.query("""
                        SELECT id, tenant_id, document_id, user_id, object_key, attempts
                        FROM object_cleanup_task
                        WHERE updated_at <= ?
                        ORDER BY updated_at ASC, id ASC
                        LIMIT ?
                        """,
                (rs, rowNum) -> new Task(
                        rs.getLong("id"),
                        UUID.fromString(rs.getString("tenant_id")),
                        UUID.fromString(rs.getString("document_id")),
                        UUID.fromString(rs.getString("user_id")),
                        rs.getString("object_key"),
                        rs.getInt("attempts")),
                Timestamp.from(updatedBefore),
                limit);
    }

    public long countPending(Instant updatedBefore) {
        Long count = jdbcTemplate.queryForObject("""
                        SELECT COUNT(*) FROM object_cleanup_task WHERE updated_at <= ?
                        """,
                Long.class,
                Timestamp.from(updatedBefore));
        return count == null ? 0L : count;
    }

    public Instant oldestPending(Instant updatedBefore) {
        Timestamp oldest = jdbcTemplate.queryForObject("""
                        SELECT MIN(updated_at) FROM object_cleanup_task WHERE updated_at <= ?
                        """,
                Timestamp.class,
                Timestamp.from(updatedBefore));
        return oldest == null ? null : oldest.toInstant();
    }

    /** 记录一次删除尝试（失败后重试间隔依靠 updated_at 推进）。 */
    public void markAttempted(long id, Instant now) {
        jdbcTemplate.update("""
                        UPDATE object_cleanup_task
                        SET attempts = attempts + 1, updated_at = ?
                        WHERE id = ?
                        """,
                Timestamp.from(now),
                id);
    }

    /** 对象确认删除后按任务主键出队。 */
    public void remove(long id) {
        jdbcTemplate.update("DELETE FROM object_cleanup_task WHERE id = ?", id);
    }

    /** 事务提交后尽力而为删除成功时，按作用域出队（此时尚未取到任务主键）。 */
    public void remove(UUID tenantId, UUID documentId, String objectKey) {
        jdbcTemplate.update("""
                        DELETE FROM object_cleanup_task
                        WHERE tenant_id = ? AND document_id = ? AND object_key = ?
                        """,
                tenantId.toString(),
                documentId.toString(),
                objectKey);
    }
}
