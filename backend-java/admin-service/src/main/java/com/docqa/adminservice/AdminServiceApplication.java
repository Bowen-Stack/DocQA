package com.docqa.adminservice;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/**
 * DocQA 管理面只读/治理服务：从 agent-gateway 下沉出来的管理接口。
 *
 * <p>边界：不承载问答、会话、文档路由；只做 AI 用量汇总、审计查询、可观测配置下发、
 * 长期记忆清单与删除。数据所有权仍在原库/原服务，本服务按已验签 JWT 的 tenant_id 过滤。
 */
@SpringBootApplication
public class AdminServiceApplication {

    public static void main(String[] args) {
        SpringApplication.run(AdminServiceApplication.class, args);
    }
}
