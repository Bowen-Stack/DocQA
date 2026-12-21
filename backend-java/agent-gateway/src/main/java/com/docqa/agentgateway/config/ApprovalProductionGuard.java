package com.docqa.agentgateway.config;

import com.docqa.common.config.ProductionSecretValidator;
import org.springframework.boot.ApplicationArguments;
import org.springframework.boot.ApplicationRunner;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Component;

/**
 * 生产环境强制「独立审批人」（DQ4-04）。
 *
 * <p>「独立审批人」默认关闭（单用户/本地演示需要），但公网多人部署若忽略配置，高风险
 * 工具会退化成「发起人自批」。本守卫在生产环境启动时校验：除非显式设置
 * {@code DOCQA_ALLOW_SELF_APPROVAL=true}（明确声明允许自批的部署形态），否则
 * {@code DOCQA_APPROVAL_REQUIRES_DISTINCT_APPROVER} 必须为 {@code true}，否则启动失败，
 * 与 {@link ProductionSecretValidator} 的「默认安全」口径一致。
 */
@Component
public class ApprovalProductionGuard implements ApplicationRunner {

    private static final String ALLOW_SELF_APPROVAL = "DOCQA_ALLOW_SELF_APPROVAL";

    private final ProductionSecretValidator validator;
    private final AgentProperties agentProperties;
    private final Environment environment;

    public ApprovalProductionGuard(
            ProductionSecretValidator validator,
            AgentProperties agentProperties,
            Environment environment) {
        this.validator = validator;
        this.agentProperties = agentProperties;
        this.environment = environment;
    }

    @Override
    public void run(ApplicationArguments args) {
        if (!validator.isProduction()) {
            return;
        }
        boolean allowSelfApproval = environment.getProperty(ALLOW_SELF_APPROVAL, Boolean.class, false);
        if (agentProperties.isApprovalRequiresDistinctApprover() || allowSelfApproval) {
            return;
        }
        throw new IllegalStateException(
                "production approval guard rejected the configuration: "
                        + "DOCQA_APPROVAL_REQUIRES_DISTINCT_APPROVER must be true in production, "
                        + "or explicitly set DOCQA_ALLOW_SELF_APPROVAL=true for single-user deployments. "
                        + "Leaving it false silently allows the requester to self-approve high-risk tool calls.");
    }
}
