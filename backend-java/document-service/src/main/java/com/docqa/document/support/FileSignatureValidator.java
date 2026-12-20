package com.docqa.document.support;

import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * 上传文件的内容与声明类型一致性校验（DQ-08）。
 *
 * <p>客户端声明的 {@code contentType} 和文件名扩展名都不可信：初始化时校验扩展名与类型匹配，
 * 合并分片后再读取对象头/ ZIP 结构验证真实格式。纯函数，便于单测覆盖边界。
 */
public final class FileSignatureValidator {

    public static final String PDF = "application/pdf";
    public static final String DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
    public static final String PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation";
    public static final String TEXT = "text/plain";

    private static final Set<String> PDF_EXTENSIONS = Set.of("pdf");
    private static final Set<String> DOCX_EXTENSIONS = Set.of("docx");
    private static final Set<String> PPTX_EXTENSIONS = Set.of("pptx");
    private static final Set<String> TEXT_EXTENSIONS = Set.of("txt", "md");
    private static final int PDF_MAGIC_SCAN_BYTES = 1024;
    private static final int MAX_ZIP_ENTRIES = 1000;

    private FileSignatureValidator() {
    }

    /** 声明的 contentType 是否被允许（与 DocumentService 的允许集合一致）。 */
    public static boolean isAllowedContentType(String contentType) {
        return PDF.equals(contentType) || DOCX.equals(contentType) || PPTX.equals(contentType)
                || TEXT.equals(contentType);
    }

    /** 扩展名必须与声明的类型一致；没有扩展名或不匹配一律拒绝。 */
    public static boolean extensionMatches(String fileName, String contentType) {
        String extension = extensionOf(fileName);
        if (extension.isEmpty()) {
            return false;
        }
        return switch (contentType) {
            case PDF -> PDF_EXTENSIONS.contains(extension);
            case DOCX -> DOCX_EXTENSIONS.contains(extension);
            case PPTX -> PPTX_EXTENSIONS.contains(extension);
            case TEXT -> TEXT_EXTENSIONS.contains(extension);
            default -> false;
        };
    }

    /**
     * 校验真实文件头。ZIP 类文档还需要条目名列表（由对象存储流式读取前若干条目，
     * 不解压内容，避免压缩炸弹）。
     */
    public static boolean matchesContent(String contentType, byte[] head, List<String> zipEntries) {
        if (head == null || head.length == 0) {
            return false;
        }
        return switch (contentType) {
            case PDF -> hasPdfMagic(head);
            case DOCX -> isOfficeZip(head, zipEntries, "word/");
            case PPTX -> isOfficeZip(head, zipEntries, "ppt/");
            case TEXT -> looksLikeText(head);
            default -> false;
        };
    }

    public static int maxZipEntries() {
        return MAX_ZIP_ENTRIES;
    }

    private static boolean hasPdfMagic(byte[] head) {
        int limit = Math.min(head.length, PDF_MAGIC_SCAN_BYTES);
        byte[] magic = "%PDF-".getBytes(StandardCharsets.US_ASCII);
        for (int offset = 0; offset <= limit - magic.length; offset++) {
            boolean match = true;
            for (int index = 0; index < magic.length; index++) {
                if (head[offset + index] != magic[index]) {
                    match = false;
                    break;
                }
            }
            if (match) {
                return true;
            }
        }
        return false;
    }

    private static boolean isOfficeZip(byte[] head, List<String> zipEntries, String mainFolder) {
        if (!isZipMagic(head) || zipEntries == null || zipEntries.isEmpty()) {
            return false;
        }
        boolean hasContentTypes = false;
        boolean hasMainPart = false;
        for (String name : zipEntries) {
            if (name == null) {
                continue;
            }
            if ("[Content_Types].xml".equals(name)) {
                hasContentTypes = true;
            }
            if (name.startsWith(mainFolder)) {
                hasMainPart = true;
            }
        }
        return hasContentTypes && hasMainPart;
    }

    private static boolean isZipMagic(byte[] head) {
        if (head.length < 4) {
            return false;
        }
        return head[0] == 'P' && head[1] == 'K'
                && ((head[2] == 3 && head[3] == 4)
                || (head[2] == 5 && head[3] == 6)
                || (head[2] == 7 && head[3] == 8));
    }

    private static boolean looksLikeText(byte[] head) {
        if (isZipMagic(head) || hasPdfMagic(head)) {
            return false;
        }
        if (startsWith(head, new byte[] {(byte) 0x89, 'P', 'N', 'G'})
                || startsWith(head, new byte[] {(byte) 0xFF, (byte) 0xD8, (byte) 0xFF})) {
            return false;
        }
        int control = 0;
        for (byte value : head) {
            int unsigned = value & 0xFF;
            if (unsigned == 0) {
                return false;
            }
            if (unsigned < 0x20 && unsigned != '\n' && unsigned != '\r' && unsigned != '\t'
                    && unsigned != '\f') {
                control++;
            }
        }
        // 少量控制字符可能是特殊文本，超过 5% 按二进制处理。
        return control * 20 <= head.length;
    }

    private static boolean startsWith(byte[] value, byte[] prefix) {
        return value.length >= prefix.length
                && Arrays.equals(Arrays.copyOf(value, prefix.length), prefix);
    }

    private static String extensionOf(String fileName) {
        if (fileName == null) {
            return "";
        }
        String trimmed = fileName.trim();
        int dot = trimmed.lastIndexOf('.');
        if (dot <= 0 || dot == trimmed.length() - 1) {
            return "";
        }
        return trimmed.substring(dot + 1).toLowerCase(Locale.ROOT);
    }
}
