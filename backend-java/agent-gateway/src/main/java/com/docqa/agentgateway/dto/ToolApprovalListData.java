package com.docqa.agentgateway.dto;

import java.util.List;

public record ToolApprovalListData(List<ToolApprovalData> items, int limit) {

    public ToolApprovalListData {
        items = items == null ? List.of() : List.copyOf(items);
    }
}
