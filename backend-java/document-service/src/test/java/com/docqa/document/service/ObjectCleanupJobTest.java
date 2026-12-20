package com.docqa.document.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

import com.docqa.document.config.DocumentProperties;
import com.docqa.document.repository.ObjectCleanupTaskRepository;
import com.docqa.document.storage.ObjectStorage;
import com.docqa.document.storage.ObjectStorageException;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class ObjectCleanupJobTest {

    private static final UUID TENANT_ID = UUID.fromString("0192f3a4-a1b2-7c33-9d01-1234567890ab");
    private static final UUID USER_ID = UUID.fromString("00000000-0000-0000-0000-000000000001");
    private static final UUID DOCUMENT_ID = UUID.fromString("00000000-0000-0000-0000-000000000002");
    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");
    private static final String OBJECT_KEY = "documents/" + TENANT_ID + "/" + USER_ID + "/" + DOCUMENT_ID + "/source";

    @Mock
    private ObjectCleanupTaskRepository cleanupTasks;
    @Mock
    private ObjectStorage objectStorage;

    private DocumentProperties properties;
    private ObjectCleanupJob job;

    @BeforeEach
    void setUp() {
        properties = new DocumentProperties();
        job = new ObjectCleanupJob(
                cleanupTasks,
                objectStorage,
                properties,
                new com.docqa.common.metrics.BusinessMetrics(new io.micrometer.core.instrument.simple.SimpleMeterRegistry()),
                Clock.fixed(NOW, ZoneOffset.UTC));
    }

    @Test
    void removesObjectAndDequeuesTaskOnSuccess() {
        var task = new ObjectCleanupTaskRepository.Task(7L, TENANT_ID, DOCUMENT_ID, USER_ID, OBJECT_KEY, 0);
        when(cleanupTasks.findPending(NOW.minus(Duration.ofSeconds(5)), 50)).thenReturn(List.of(task));

        job.cleanupPendingObjects();

        verify(objectStorage).remove(OBJECT_KEY);
        verify(cleanupTasks).remove(7L);
    }

    @Test
    void keepsTaskAndRecordsAttemptWhenRemovalFails() {
        var task = new ObjectCleanupTaskRepository.Task(7L, TENANT_ID, DOCUMENT_ID, USER_ID, OBJECT_KEY, 2);
        when(cleanupTasks.findPending(any(Instant.class), eq(50))).thenReturn(List.of(task));
        doThrow(new ObjectStorageException("MINIO_UNAVAILABLE", "down", false, null))
                .when(objectStorage).remove(OBJECT_KEY);

        job.cleanupPendingObjects();

        verify(cleanupTasks).markAttempted(7L, NOW);
        verify(cleanupTasks, never()).remove(anyLong());
    }

    @Test
    void keepsRetryingTasksThatAlreadyFailedManyTimes() {
        var task = new ObjectCleanupTaskRepository.Task(7L, TENANT_ID, DOCUMENT_ID, USER_ID, OBJECT_KEY, 999);
        when(cleanupTasks.findPending(any(Instant.class), eq(50))).thenReturn(List.of(task));

        job.cleanupPendingObjects();

        verify(objectStorage).remove(OBJECT_KEY);
        verify(cleanupTasks).remove(7L);
    }

    @Test
    void doesNothingWhenNoTasksAreDue() {
        when(cleanupTasks.findPending(any(Instant.class), eq(50))).thenReturn(List.of());

        job.cleanupPendingObjects();

        verifyNoInteractions(objectStorage);
    }

    @Test
    void usesConfiguredRetryBackoffForEligibility() {
        properties.setObjectCleanupRetryBackoff(Duration.ofSeconds(30));

        job.cleanupPendingObjects();

        verify(cleanupTasks).findPending(NOW.minus(Duration.ofSeconds(30)), 50);
        assertThat(properties.getObjectCleanupRetryBackoff()).isEqualTo(Duration.ofSeconds(30));
    }
}
