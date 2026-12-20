package com.docqa.document.storage;

import com.docqa.document.config.MinioProperties;
import io.minio.BucketExistsArgs;
import io.minio.GetObjectArgs;
import io.minio.GetPresignedObjectUrlArgs;
import io.minio.MakeBucketArgs;
import io.minio.MinioAsyncClient;
import io.minio.MinioClient;
import io.minio.RemoveObjectArgs;
import io.minio.StatObjectArgs;
import io.minio.StatObjectResponse;
import io.minio.errors.ErrorResponseException;
import io.minio.http.Method;
import io.minio.messages.Part;
import jakarta.annotation.PostConstruct;
import java.io.InputStream;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.zip.ZipEntry;
import java.util.zip.ZipException;
import java.util.zip.ZipInputStream;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Service;

@Service
@ConditionalOnProperty(name = "docqa.minio.enabled", havingValue = "true", matchIfMissing = true)
public class MinioObjectStorage implements ObjectStorage {

    private static final int BUFFER_SIZE = 8192;
    /**
     * 删除调用的硬上限。MinIO 不可达时同步 SDK 可能长时间重试（实测删除接口被拖到 70s+，
     * 超过前端 20s 超时）；这里改为异步调用 + 超时，失败立即抛出，由持久化任务继续重试。
     */
    private static final long REMOVE_TIMEOUT_SECONDS = 5L;

    private final MinioClient client;
    private final MinioAsyncClient asyncClient;
    private final MultipartMinioClient multipartClient;
    private final MinioProperties properties;

    public MinioObjectStorage(MinioClient client, MinioAsyncClient asyncClient, MinioProperties properties) {
        this.client = client;
        this.asyncClient = asyncClient;
        this.multipartClient = new MultipartMinioClient(asyncClient);
        this.properties = properties;
    }

    @PostConstruct
    void ensureBucket() {
        try {
            boolean exists = client.bucketExists(BucketExistsArgs.builder().bucket(properties.getBucket()).build());
            if (!exists) {
                client.makeBucket(MakeBucketArgs.builder().bucket(properties.getBucket()).build());
            }
        } catch (Exception ex) {
            throw new IllegalStateException("Unable to initialize MinIO bucket", ex);
        }
    }

    @Override
    public String createMultipartUpload(String objectKey) {
        try {
            return multipartClient.createMultipart(properties.getBucket(), objectKey);
        } catch (ErrorResponseException ex) {
            throw new ObjectStorageException(
                    ex.errorResponse().code(),
                    "Unable to create multipart upload",
                    true,
                    ex);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to create multipart upload", false, ex);
        }
    }

    @Override
    public String presignPart(String objectKey, String uploadId, int partNumber, Duration expiry) {
        try {
            return client.getPresignedObjectUrl(
                    GetPresignedObjectUrlArgs.builder()
                            .method(Method.PUT)
                            .bucket(properties.getBucket())
                            .object(objectKey)
                            .expiry((int) expiry.toSeconds())
                            .extraQueryParams(Map.of(
                                    "uploadId", uploadId,
                                    "partNumber", Integer.toString(partNumber)))
                            .build());
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to sign upload part", false, ex);
        }
    }

    @Override
    public void completeMultipartUpload(String objectKey, String uploadId, List<UploadPart> parts) {
        try {
            Part[] minioParts = parts.stream()
                    .map(part -> new Part(part.partNumber(), part.etag()))
                    .toArray(Part[]::new);
            multipartClient.completeMultipart(properties.getBucket(), objectKey, uploadId, minioParts);
        } catch (ErrorResponseException ex) {
            throw new ObjectStorageException(
                    ex.errorResponse().code(),
                    "Unable to complete multipart upload",
                    true,
                    ex);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to complete multipart upload", false, ex);
        }
    }

    @Override
    public void abortMultipartUpload(String objectKey, String uploadId) {
        try {
            multipartClient.abortMultipart(properties.getBucket(), objectKey, uploadId);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to abort multipart upload", false, ex);
        }
    }

    @Override
    public List<Integer> listUploadedPartNumbers(String objectKey, String uploadId) {
        try {
            return multipartClient.listUploadedPartNumbers(properties.getBucket(), objectKey, uploadId);
        } catch (ErrorResponseException ex) {
            // uploadId 已失效（如 MinIO 重启清理了未完成的 multipart）：视为无已上传分片，
            // 让上层走全量重签而不是中断断点续传。
            if ("NoSuchUpload".equals(ex.errorResponse().code())) {
                return List.of();
            }
            throw new ObjectStorageException(
                    ex.errorResponse().code(), "Unable to list uploaded parts", true, ex);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to list uploaded parts", false, ex);
        }
    }

    @Override
    public long size(String objectKey) {
        try {
            StatObjectResponse stat = client.statObject(
                    StatObjectArgs.builder()
                            .bucket(properties.getBucket())
                            .object(objectKey)
                            .build());
            return stat.size();
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to stat object", false, ex);
        }
    }

    @Override
    public String md5(String objectKey) {
        try {
            MessageDigest digest = MessageDigest.getInstance("MD5");
            try (InputStream input = client.getObject(
                    GetObjectArgs.builder()
                            .bucket(properties.getBucket())
                            .object(objectKey)
                            .build());
                 DigestInputStream digestInput = new DigestInputStream(input, digest)) {
                byte[] buffer = new byte[BUFFER_SIZE];
                while (digestInput.read(buffer) != -1) {
                    // Reading the stream updates the digest.
                }
            }
            return HexFormat.of().formatHex(digest.digest());
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException("MD5 is not available", ex);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to read object", false, ex);
        }
    }

    @Override
    public byte[] head(String objectKey, int maxBytes) {
        try (InputStream input = client.getObject(
                GetObjectArgs.builder()
                        .bucket(properties.getBucket())
                        .object(objectKey)
                        .offset(0L)
                        .length((long) maxBytes)
                        .build())) {
            return input.readNBytes(maxBytes);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to read object head", false, ex);
        }
    }

    @Override
    public List<String> zipEntryNames(String objectKey, int maxEntries) {
        try (InputStream input = client.getObject(
                     GetObjectArgs.builder()
                             .bucket(properties.getBucket())
                             .object(objectKey)
                             .build());
             ZipInputStream zip = new ZipInputStream(input)) {
            List<String> names = new ArrayList<>();
            ZipEntry entry;
            while (names.size() < maxEntries && (entry = zip.getNextEntry()) != null) {
                names.add(entry.getName());
            }
            return List.copyOf(names);
        } catch (ZipException ex) {
            // 不是合法 ZIP：交由上层按「内容与声明类型不一致」拒绝，而不是当成存储故障。
            throw new ObjectStorageException("INVALID_ZIP", "Object is not a valid ZIP archive", true, ex);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to inspect object", false, ex);
        }
    }

    @Override
    public void remove(String objectKey) {
        CompletableFuture<Void> removal = null;
        try {
            removal = asyncClient.removeObject(
                    RemoveObjectArgs.builder()
                            .bucket(properties.getBucket())
                            .object(objectKey)
                            .build());
            removal.get(REMOVE_TIMEOUT_SECONDS, TimeUnit.SECONDS);
        } catch (TimeoutException ex) {
            if (removal != null) {
                removal.cancel(true);
            }
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Timed out removing object", false, ex);
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Interrupted removing object", false, ex);
        } catch (ExecutionException ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to remove object", false, ex);
        } catch (Exception ex) {
            throw new ObjectStorageException("MINIO_UNAVAILABLE", "Unable to remove object", false, ex);
        }
    }
}
