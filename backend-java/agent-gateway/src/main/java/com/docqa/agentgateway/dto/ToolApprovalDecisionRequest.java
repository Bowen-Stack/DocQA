package com.docqa.agentgateway.dto;

import jakarta.validation.constraints.NotNull;

public record ToolApprovalDecisionRequest(@NotNull Boolean approved) {
}
