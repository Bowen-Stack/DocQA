<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';

import AppAlert from '../../components/ui/AppAlert.vue';
import BaseButton from '../../components/ui/BaseButton.vue';
import BaseCard from '../../components/ui/BaseCard.vue';
import BaseField from '../../components/ui/BaseField.vue';
import EmptyState from '../../components/ui/EmptyState.vue';
import SkeletonBlock from '../../components/ui/SkeletonBlock.vue';
import { useAdminInviteCodesStore } from '../../stores/adminInviteCodes';
import type { UserRole } from '../../types/api';
import { USER_ROLES } from '../../types/api';
import {
  INVITE_CODE_MAX_USES_MAX,
  INVITE_CODE_MAX_USES_MIN,
  type InviteCodeData,
} from '../../types/users';
import {
  EMPTY_STATE_TEXT,
  INVITE_STATUS_LABELS,
  USER_ROLE_LABELS,
  formatDateTime,
} from '../../utils/display';

const inviteCodes = useAdminInviteCodesStore();

const roleValue = ref<UserRole>('USER');
const maxUsesInput = ref<string | number>('1');
const validDays = ref('7');
const confirmRevokeId = ref<string | null>(null);
const result = ref<string | null>(null);

const VALID_DAY_OPTIONS = [
  { value: '1', label: '1 天' },
  { value: '7', label: '7 天' },
  { value: '30', label: '30 天' },
] as const;

const UNSIGNED_INTEGER = /^\d+$/;
const MAX_USES_HINT = `${String(INVITE_CODE_MAX_USES_MIN)}–${String(INVITE_CODE_MAX_USES_MAX)} 的整数。`;

const maxUsesText = computed(() => String(maxUsesInput.value).trim());

const maxUsesError = computed(() => {
  const trimmed = maxUsesText.value;
  if (!UNSIGNED_INTEGER.test(trimmed)) {
    return MAX_USES_HINT;
  }
  const value = Number(trimmed);
  return value >= INVITE_CODE_MAX_USES_MIN && value <= INVITE_CODE_MAX_USES_MAX ? null : MAX_USES_HINT;
});

const busy = computed(() => inviteCodes.loading || inviteCodes.submitting);

function parseRole(value: string): UserRole {
  return USER_ROLES.includes(value as UserRole) ? (value as UserRole) : 'USER';
}

function statusChip(status: InviteCodeData['status']): string {
  return status === 'ACTIVE'
    ? 'governance__chip governance__chip--ok'
    : 'governance__chip governance__chip--warn';
}

async function generate(): Promise<void> {
  if (busy.value || maxUsesError.value !== null) {
    return;
  }
  confirmRevokeId.value = null;
  result.value = null;
  inviteCodes.clearFailure();
  const days = Number(validDays.value);
  const expiresAt = new Date(Date.now() + days * 24 * 60 * 60 * 1000).toISOString();
  const ok = await inviteCodes.create({
    role: parseRole(roleValue.value),
    maxUses: Number(maxUsesText.value),
    expiresAt,
  });
  if (ok) {
    result.value = '邀请码已生成。明文只显示这一次，请立即复制并发送给用户。';
  }
}

async function copyNewCode(): Promise<void> {
  const created = inviteCodes.lastCreated;
  if (created === null) {
    return;
  }
  try {
    await navigator.clipboard.writeText(created.code);
    result.value = '邀请码已复制到剪贴板。';
  } catch {
    result.value = '复制失败，请手动选择邀请码复制。';
  }
}

function askRevoke(row: InviteCodeData): void {
  result.value = null;
  confirmRevokeId.value = row.inviteCodeId;
}

function cancelRevoke(): void {
  confirmRevokeId.value = null;
}

async function confirmRevoke(row: InviteCodeData): Promise<void> {
  confirmRevokeId.value = null;
  if (await inviteCodes.revoke(row.inviteCodeId)) {
    result.value = `已吊销邀请码 ${row.maskedCode}：它立即无法再用于注册。`;
  }
}

async function refresh(): Promise<void> {
  confirmRevokeId.value = null;
  result.value = null;
  await inviteCodes.loadFirst();
}

onMounted(() => {
  void inviteCodes.loadFirst();
});
</script>

<template>
  <BaseCard
    title="邀请码管理"
    :level="1"
  >
    <details class="page-note">
      <summary>邀请码怎么保存、怎么失效</summary>
      <p>
        邀请码明文只在生成响应中出现一次，服务端只保存 SHA-256 摘要与打码前缀；离开或刷新本页后无法再查看明文。
        注册时名额扣减、建号与角色授予在同一事务内完成，失败不会白白消耗次数。
      </p>
      <p>
        每个邀请码可指定角色、最大使用次数与有效期；吊销后立即不可再用于注册。
        注册模式由部署配置决定，只有 <code>invite</code> 模式要求邀请码。
      </p>
    </details>

    <div class="invite-codes__create">
      <BaseField label="角色">
        <select
          v-model="roleValue"
          name="role"
          :disabled="busy"
        >
          <option
            v-for="role in USER_ROLES"
            :key="role"
            :value="role"
          >
            {{ USER_ROLE_LABELS[role] }}
          </option>
        </select>
      </BaseField>
      <BaseField
        label="最大使用次数"
        :error="maxUsesError"
      >
        <input
          v-model="maxUsesInput"
          name="maxUses"
          type="number"
          :min="INVITE_CODE_MAX_USES_MIN"
          :max="INVITE_CODE_MAX_USES_MAX"
          :disabled="busy"
          required
        >
      </BaseField>
      <BaseField label="有效期">
        <select
          v-model="validDays"
          name="validDays"
          :disabled="busy"
        >
          <option
            v-for="option in VALID_DAY_OPTIONS"
            :key="option.value"
            :value="option.value"
          >
            {{ option.label }}
          </option>
        </select>
      </BaseField>
      <div class="invite-codes__create-actions">
        <BaseButton
          :disabled="busy || maxUsesError !== null"
          @click="generate"
        >
          {{ inviteCodes.submitting ? '生成中…' : '生成邀请码' }}
        </BaseButton>
        <BaseButton
          :disabled="busy"
          @click="refresh"
        >
          {{ inviteCodes.loading ? '读取中…' : '刷新列表' }}
        </BaseButton>
      </div>
    </div>

    <div
      v-if="inviteCodes.lastCreated !== null"
      class="invite-codes__created"
      data-testid="new-invite-code"
    >
      <p class="muted">
        新生成的邀请码（仅显示这一次）：
      </p>
      <div class="invite-codes__created-row">
        <code class="mono">{{ inviteCodes.lastCreated.code }}</code>
        <BaseButton @click="copyNewCode">
          复制邀请码
        </BaseButton>
      </div>
      <p class="muted">
        角色：{{ USER_ROLE_LABELS[inviteCodes.lastCreated.role] }} ·
        可用 {{ inviteCodes.lastCreated.maxUses }} 次 ·
        过期时间：{{ formatDateTime(inviteCodes.lastCreated.expiresAt) }}
      </p>
    </div>

    <AppAlert
      :detail="inviteCodes.detail"
      :code="inviteCodes.code"
      :trace-id="inviteCodes.traceId"
    />

    <p
      v-if="result !== null"
      class="invite-codes__result"
      role="status"
    >
      {{ result }}
    </p>

    <div
      v-if="inviteCodes.items.length > 0"
      class="table-scroll"
    >
      <table class="invite-table">
        <caption>当前租户的邀请码：明文不在这里出现，只显示打码前缀、角色、使用情况与状态。</caption>
        <thead>
          <tr>
            <th scope="col">
              邀请码
            </th>
            <th scope="col">
              角色
            </th>
            <th scope="col">
              使用情况
            </th>
            <th scope="col">
              状态
            </th>
            <th scope="col">
              过期时间
            </th>
            <th scope="col">
              创建人
            </th>
            <th scope="col">
              创建时间
            </th>
            <th scope="col">
              操作
            </th>
          </tr>
        </thead>
        <tbody>
          <template
            v-for="row in inviteCodes.items"
            :key="row.inviteCodeId"
          >
            <tr>
              <td class="mono">
                {{ row.maskedCode }}
              </td>
              <td>{{ USER_ROLE_LABELS[row.role] }}</td>
              <td>{{ row.usedCount }} / {{ row.maxUses }}</td>
              <td>
                <span :class="statusChip(row.status)">{{ INVITE_STATUS_LABELS[row.status] }}</span>
              </td>
              <td>{{ formatDateTime(row.expiresAt) }}</td>
              <td><span class="mono-id">{{ row.createdBy }}</span></td>
              <td>{{ formatDateTime(row.createdAt) }}</td>
              <td class="invite-table__actions">
                <BaseButton
                  v-if="row.status !== 'REVOKED'"
                  variant="danger"
                  :disabled="busy"
                  @click="askRevoke(row)"
                >
                  吊销
                </BaseButton>
                <span
                  v-else
                  class="muted"
                >已吊销</span>
              </td>
            </tr>
            <tr
              v-if="confirmRevokeId === row.inviteCodeId"
              class="invite-table__expanded"
            >
              <td colspan="8">
                <div class="admin-confirm">
                  <p class="error-text">
                    确认吊销邀请码 {{ row.maskedCode }}？吊销后它立即无法再用于注册，
                    已经用它注册成功的账号不受影响。
                  </p>
                  <div class="admin__toolbar">
                    <BaseButton
                      variant="danger"
                      :disabled="inviteCodes.submitting"
                      @click="confirmRevoke(row)"
                    >
                      {{ inviteCodes.submitting ? '提交中…' : '确认吊销' }}
                    </BaseButton>
                    <BaseButton
                      :disabled="inviteCodes.submitting"
                      @click="cancelRevoke"
                    >
                      取消
                    </BaseButton>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <SkeletonBlock
      v-else-if="inviteCodes.loading && !inviteCodes.loaded"
      label="邀请码列表加载中"
    />
    <EmptyState
      v-else-if="inviteCodes.loaded"
      :text="EMPTY_STATE_TEXT.inviteCodesNone"
    />

    <BaseButton
      v-if="inviteCodes.canLoadMore"
      @click="inviteCodes.loadMore()"
    >
      加载更多
    </BaseButton>
    <p
      v-else-if="inviteCodes.items.length > 0"
      class="muted"
    >
      本页已加载 {{ inviteCodes.items.length }} 行。契约不返回总数，因此这个数字不是「一共有多少个邀请码」。
    </p>
  </BaseCard>
</template>