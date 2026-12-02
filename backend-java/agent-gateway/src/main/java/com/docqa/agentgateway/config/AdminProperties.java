package com.docqa.agentgateway.config;

import jakarta.validation.constraints.NotBlank;
import java.util.Set;
import java.util.UUID;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.validation.annotation.Validated;

@Validated
@ConfigurationProperties(prefix = "docqa.admin")
public class AdminProperties {

    /** 与 agent:kill-switch 同一次写入的管理员元数据；缺失只影响展示。 */
    @NotBlank
    private String killSwitchMetaKey = "agent:kill-switch:meta";

    /** Python 启动时发布的实验账本上限；网关只读。 */
    @NotBlank
    private String experimentBudgetKey = "agent:budget:session-tokens";

    /** 全局开关运维身份；默认空集合，不能由租户 ADMIN 通过业务 API 修改。 */
    private Set<UUID> platformOperatorIds = Set.of();

    public boolean isPlatformOperator(UUID userId) {
        return userId != null && platformOperatorIds.contains(userId);
    }

    public Set<UUID> getPlatformOperatorIds() {
        return platformOperatorIds;
    }

    public void setPlatformOperatorIds(Set<UUID> platformOperatorIds) {
        this.platformOperatorIds = platformOperatorIds == null ? Set.of() : Set.copyOf(platformOperatorIds);
    }

    public String getKillSwitchMetaKey() {
        return killSwitchMetaKey;
    }

    public void setKillSwitchMetaKey(String killSwitchMetaKey) {
        this.killSwitchMetaKey = killSwitchMetaKey;
    }

    public String getExperimentBudgetKey() {
        return experimentBudgetKey;
    }

    public void setExperimentBudgetKey(String experimentBudgetKey) {
        this.experimentBudgetKey = experimentBudgetKey;
    }
}
