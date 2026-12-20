package com.docqa.document.storage;

import java.time.Duration;
import java.util.List;

public interface ObjectStorage {

    String createMultipartUpload(String objectKey);

    String presignPart(String objectKey, String uploadId, int partNumber, Duration expiry);

    void completeMultipartUpload(String objectKey, String uploadId, List<UploadPart> parts);

    void abortMultipartUpload(String objectKey, String uploadId);

    /** 返回已上传的分片号（1-based，升序），用于断点续传时只签发缺失分片的 presigned URL。 */
    List<Integer> listUploadedPartNumbers(String objectKey, String uploadId);

    long size(String objectKey);

    String md5(String objectKey);

    /** 读取对象头部至多 {@code maxBytes} 字节，用于文件头（魔数）校验。 */
    byte[] head(String objectKey, int maxBytes);

    /** 读取 ZIP 结构的前 {@code maxEntries} 个条目名；不是合法 ZIP 或无法读取时抛出存储异常。 */
    List<String> zipEntryNames(String objectKey, int maxEntries);

    void remove(String objectKey);
}
