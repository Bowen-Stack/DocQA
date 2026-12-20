package com.docqa.agentgateway.dto;

import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import java.util.List;
import java.util.UUID;

/**
 * 管理员发起批量向量重建：租户取自 JWT，documentIds 省略/为空表示该租户全部文档；
 * sourceTable/targetTable 省略时由数据面使用其配置的向量表，embeddingModel 省略时取数据面配置模型。
 */
public record ReindexJobCreateRequest(
        @Size(max = 500, message = "must contain at most 500 documents")
        List<@NotNull(message = "must not contain null") UUID> documentIds,
        @Pattern(regexp = "^[a-z][a-z0-9_]{0,63}$", message = "must be a valid table name")
        String sourceTable,
        @Pattern(regexp = "^[a-z][a-z0-9_]{0,63}$", message = "must be a valid table name")
        String targetTable,
        @Size(max = 128, message = "must be at most 128 characters")
        String embeddingModel) {
}
