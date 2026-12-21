package com.docqa.user.error;

import com.docqa.common.error.ErrorCode;
import com.docqa.common.error.ProblemDetailFactory;
import jakarta.servlet.http.HttpServletRequest;
import java.util.List;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ProblemDetail;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

@RestControllerAdvice
@Order(Ordered.HIGHEST_PRECEDENCE)
public class AuthExceptionHandler {

    @ExceptionHandler(RateLimitedException.class)
    public ResponseEntity<ProblemDetail> handleRateLimited(
            RateLimitedException exception,
            HttpServletRequest request) {
        ErrorCode errorCode = exception.getErrorCode();
        ProblemDetail problem = ProblemDetailFactory.create(
                errorCode,
                exception.getDetail(),
                List.of(),
                request.getRequestURI());
        // 补充标准限流元数据——除 Retry-After 外给出 X-RateLimit-Reset
        // （Unix 秒），便于客户端/网关做退避与监控。limit/remaining 需异常携带阈值与
        // 剩余量，跨层传递成本高，当前以 Retry-After + Reset 为准。
        long retryAfter = exception.getRetryAfterSeconds();
        long resetEpoch = java.time.Instant.now().getEpochSecond() + retryAfter;
        return ResponseEntity.status(errorCode.status())
                .header(HttpHeaders.RETRY_AFTER, Long.toString(retryAfter))
                .header("X-RateLimit-Reset", Long.toString(resetEpoch))
                .contentType(MediaType.APPLICATION_PROBLEM_JSON)
                .body(problem);
    }
}
