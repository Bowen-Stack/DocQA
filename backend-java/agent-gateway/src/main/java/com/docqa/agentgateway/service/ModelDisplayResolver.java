package com.docqa.agentgateway.service;

import com.docqa.agentgateway.config.PythonProperties;
import com.docqa.agentgateway.repository.ModelConnectionRepository;
import java.util.UUID;
import org.springframework.stereotype.Component;

/**
 * 计算 AskData 展示用的 model / modelMode：有生效的界面模型连接时取该连接模型并标记为 real；
 * 否则回退到数据面环境的 LLM provider/model 配置（offline provider 标记为 offline）。
 */
@Component
public class ModelDisplayResolver {

    private final ModelConnectionRepository modelConnectionRepository;
    private final PythonProperties pythonProperties;

    public ModelDisplayResolver(
            ModelConnectionRepository modelConnectionRepository, PythonProperties pythonProperties) {
        this.modelConnectionRepository = modelConnectionRepository;
        this.pythonProperties = pythonProperties;
    }

    public ModelDisplay resolve(UUID tenantId) {
        return modelConnectionRepository.findActive(tenantId)
                .map(row -> new ModelDisplay(row.model(), "real"))
                .orElseGet(() -> new ModelDisplay(
                        pythonProperties.getLlmModel(),
                        "offline".equalsIgnoreCase(pythonProperties.getLlmProvider()) ? "offline" : "real"));
    }

    public record ModelDisplay(String model, String modelMode) {
    }
}
