package com.docqa.document.support;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.charset.StandardCharsets;
import java.util.List;
import org.junit.jupiter.api.Test;

class FileSignatureValidatorTest {

    @Test
    void extensionMustMatchTheDeclaredContentType() {
        assertThat(FileSignatureValidator.extensionMatches("a.PDF", FileSignatureValidator.PDF)).isTrue();
        assertThat(FileSignatureValidator.extensionMatches("a.docx", FileSignatureValidator.DOCX)).isTrue();
        assertThat(FileSignatureValidator.extensionMatches("a.pptx", FileSignatureValidator.PPTX)).isTrue();
        assertThat(FileSignatureValidator.extensionMatches("a.txt", FileSignatureValidator.TEXT)).isTrue();
        assertThat(FileSignatureValidator.extensionMatches("a.md", FileSignatureValidator.TEXT)).isTrue();

        assertThat(FileSignatureValidator.extensionMatches("a.pdf", FileSignatureValidator.DOCX)).isFalse();
        assertThat(FileSignatureValidator.extensionMatches("a.txt", FileSignatureValidator.PDF)).isFalse();
        assertThat(FileSignatureValidator.extensionMatches("noext", FileSignatureValidator.PDF)).isFalse();
        assertThat(FileSignatureValidator.extensionMatches(".pdf", FileSignatureValidator.PDF)).isFalse();
        assertThat(FileSignatureValidator.extensionMatches("a.exe", FileSignatureValidator.PDF)).isFalse();
    }

    @Test
    void pdfRequiresPdfMagicWithinTheFirstKilobyte() {
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.PDF, "%PDF-1.7\n".getBytes(StandardCharsets.US_ASCII), List.of()))
                .isTrue();
        byte[] padded = new byte[1100];
        byte[] magic = "%PDF-".getBytes(StandardCharsets.US_ASCII);
        System.arraycopy(magic, 0, padded, 20, magic.length);
        assertThat(FileSignatureValidator.matchesContent(FileSignatureValidator.PDF, padded, List.of()))
                .isTrue();
        byte[] tooLate = new byte[1200];
        System.arraycopy(magic, 0, tooLate, 1100, magic.length);
        assertThat(FileSignatureValidator.matchesContent(FileSignatureValidator.PDF, tooLate, List.of()))
                .isFalse();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.PDF, "<html>not pdf</html>".getBytes(StandardCharsets.UTF_8), List.of()))
                .isFalse();
    }

    @Test
    void officeDocumentsRequireZipMagicAndTheMatchingMainFolder() {
        byte[] zip = new byte[] {'P', 'K', 3, 4, 0, 0};
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.DOCX, zip, List.of("[Content_Types].xml", "word/document.xml")))
                .isTrue();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.PPTX, zip, List.of("[Content_Types].xml", "ppt/presentation.xml")))
                .isTrue();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.DOCX, zip, List.of("[Content_Types].xml", "ppt/presentation.xml")))
                .isFalse();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.DOCX, zip, List.of("word/document.xml")))
                .isFalse();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.DOCX, "%PDF-1.7".getBytes(StandardCharsets.US_ASCII),
                List.of("[Content_Types].xml", "word/document.xml")))
                .isFalse();
        assertThat(FileSignatureValidator.matchesContent(FileSignatureValidator.DOCX, zip, List.of()))
                .isFalse();
    }

    @Test
    void textRejectsBinaryContentButAcceptsUnicodeText() {
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.TEXT, "你好，世界\nline two".getBytes(StandardCharsets.UTF_8), List.of()))
                .isTrue();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.TEXT, new byte[] {'a', 0, 'b'}, List.of()))
                .isFalse();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.TEXT, new byte[] {(byte) 0x89, 'P', 'N', 'G'}, List.of()))
                .isFalse();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.TEXT, "%PDF-1.7".getBytes(StandardCharsets.US_ASCII), List.of()))
                .isFalse();
        assertThat(FileSignatureValidator.matchesContent(
                FileSignatureValidator.TEXT, new byte[] {'P', 'K', 3, 4}, List.of()))
                .isFalse();
    }
}
