package com.docqa.document.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.docqa.common.metrics.BusinessMetrics;
import com.docqa.document.config.DocumentProperties;
import com.docqa.document.domain.DocumentRow;
import com.docqa.document.domain.DocumentStatus;
import com.docqa.document.domain.TenantDocument;
import com.docqa.document.repository.DocumentRepository;
import com.docqa.document.repository.DocumentTagRepository;
import com.docqa.document.transaction.TransactionRunner;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.UUID;
import java.util.function.Supplier;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;

@ExtendWith(MockitoExtension.class)
class DocumentRetentionJobTest {

    private static final Instant NOW = Instant.parse("2026-12-20T10:00:00Z");
    private static final UUID TENANT_ID = UUID.fromString("11111111-1111-1111-1111-111111111111");
    private static final UUID DOCUMENT_ID = UUID.fromString("00000000-0000-0000-0000-000000000002");

    @Mock
    private DocumentRepository documentRepository;
    @Mock
    private DocumentTagRepository tagRepository;
    @Mock
    private TransactionRunner transactionRunner;

    private final DocumentProperties properties = new DocumentProperties();
    private final SimpleMeterRegistry registry = new SimpleMeterRegistry();
    private DocumentRetentionJob job;

    @BeforeEach
    void setUp() {
        properties.setRetentionBatchSize(50);
        job = new DocumentRetentionJob(
                documentRepository, tagRepository, transactionRunner, properties,
                new BusinessMetrics(registry), Clock.fixed(NOW, ZoneOffset.UTC));
        org.mockito.Mockito.lenient().doAnswer(invocation -> ((Supplier<?>) invocation.getArgument(0)).get())
                .when(transactionRunner).execute(any());
    }

    @Test
    void purgesSoftDeletedDocumentsAndOrphanTagsAfterRetention() {
        Instant cutoff = NOW.minus(Duration.ofDays(30));
        when(documentRepository.countRetentionCandidates(cutoff)).thenReturn(2L);
        when(documentRepository.oldestRetentionCandidate(cutoff)).thenReturn(cutoff.minusSeconds(30));
        when(documentRepository.findRetentionCandidates(cutoff, 50))
                .thenReturn(List.of(new TenantDocument(TENANT_ID, document())));
        when(documentRepository.deleteSoftDeleted(TENANT_ID, DOCUMENT_ID, cutoff)).thenReturn(1);
        when(tagRepository.countOrphanTagsBefore(cutoff)).thenReturn(1L);
        when(tagRepository.oldestOrphanTagBefore(cutoff)).thenReturn(cutoff);
        when(tagRepository.deleteOrphanTagsBefore(cutoff, 50)).thenReturn(1);

        job.purgeExpiredData();

        verify(documentRepository).deleteSoftDeleted(TENANT_ID, DOCUMENT_ID, cutoff);
        verify(tagRepository).deleteOrphanTagsBefore(cutoff, 50);
        assertThat(registry.get("docqa_background_job_items_total")
                .tag("job", "document_retention").tag("outcome", "OK").counter().count()).isEqualTo(1);
        assertThat(registry.get("docqa_background_job_pending")
                .tag("job", "tag_retention").gauge().value()).isEqualTo(1.0);
    }

    private static DocumentRow document() {
        return new DocumentRow(
                DOCUMENT_ID, UUID.randomUUID(), "[deleted]", null, "application/pdf", 100L,
                "0".repeat(32), "documents/x/source", DocumentStatus.INDEXED, 0, 3,
                null, null, "v1", null, 1L, NOW, null, null, NOW, NOW, NOW);
    }
}
