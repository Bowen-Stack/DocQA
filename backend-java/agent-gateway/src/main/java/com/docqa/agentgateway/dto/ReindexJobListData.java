package com.docqa.agentgateway.dto;

import java.util.List;

public record ReindexJobListData(List<ReindexJobData> items, int limit) {

    public ReindexJobListData {
        items = items == null ? List.of() : List.copyOf(items);
    }
}
