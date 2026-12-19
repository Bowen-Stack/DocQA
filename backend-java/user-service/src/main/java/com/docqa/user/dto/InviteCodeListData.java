package com.docqa.user.dto;

import java.util.List;

/** 邀请码 keyset 分页信封，与其余只读列表接口同构：有意不返回 total。 */
public record InviteCodeListData(List<InviteCodeData> items, String nextCursor, int limit) {
}