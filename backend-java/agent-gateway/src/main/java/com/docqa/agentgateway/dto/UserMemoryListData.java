package com.docqa.agentgateway.dto;

import java.util.List;

public record UserMemoryListData(List<UserMemoryItem> items) {

    public UserMemoryListData {
        items = items == null ? List.of() : List.copyOf(items);
    }
}
