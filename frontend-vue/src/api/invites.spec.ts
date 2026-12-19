import { beforeEach, describe, expect, it } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { createInviteCode, listInviteCodes, revokeInviteCode } from './invites';
import { ApiError } from './errors';
import { bindSessionToAuthStore } from '../stores/sessionBridge';
import { useAuthStore } from '../stores/auth';
import { DEMO_TOKEN, callLog, inviteCodeRow } from '../../tests/fixtures';

async function expectApiError(action: Promise<unknown>): Promise<ApiError> {
  try {
    await action;
  } catch (error) {
    if (error instanceof ApiError) {
      return error;
    }
    throw error;
  }
  throw new Error('预期抛出 ApiError，但调用成功了');
}

describe('invites api', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    bindSessionToAuthStore();
    useAuthStore().token = DEMO_TOKEN;
  });

  it('lists invite codes with only the supplied query parameters', async () => {
    const page = await listInviteCodes({ limit: 20 });
    await listInviteCodes({ cursor: 'PAGE2', limit: 50 });

    expect(callLog.inviteOps.map((entry) => [entry.method, entry.search])).toEqual([
      ['GET', '?limit=20'],
      ['GET', '?cursor=PAGE2&limit=50'],
    ]);
    expect(page.items[0]).toEqual(inviteCodeRow(1));
    expect(page.items[0]).not.toHaveProperty('code');
  });

  it('sends exactly role, maxUses and expiresAt when creating', async () => {
    const expiresAt = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000).toISOString();
    const created = await createInviteCode({ role: 'ADMIN', maxUses: 5, expiresAt });

    expect(callLog.inviteOps[0]).toEqual({
      method: 'POST',
      path: '/api/v1/admin/invite-codes',
      search: '',
      key: expect.any(String),
      body: { role: 'ADMIN', maxUses: 5, expiresAt },
    });
    expect(created.code).toMatch(/^INV-handler|^INV-testcode/);
    expect(created.maskedCode.endsWith('********')).toBe(true);
  });

  it('encodes the invite code id on revoke and unwraps the updated row', async () => {
    const updated = await revokeInviteCode(inviteCodeRow(1).inviteCodeId);

    expect(callLog.inviteOps[0]?.path).toBe(
      `/api/v1/admin/invite-codes/${inviteCodeRow(1).inviteCodeId}/revoke`,
    );
    expect(updated.status).toBe('REVOKED');
  });

  it('encodes ids that contain reserved characters instead of pasting them raw', async () => {
    const error = await expectApiError(revokeInviteCode('code id/with space'));

    expect(callLog.inviteOps[0]?.path).toBe('/api/v1/admin/invite-codes/code%20id%2Fwith%20space/revoke');
    expect(error.status).toBe(404);
    expect(error.code).toBe('COM-NOT_FOUND-001');
  });

  it('rejects create requests with invented fields', async () => {
    const expiresAt = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000).toISOString();
    const error = await expectApiError(
      createInviteCode({ role: 'USER', maxUses: 1, expiresAt, extra: true } as never),
    );

    expect(error.status).toBe(400);
    expect(error.code).toBe('COM-VALIDATION-001');
  });
});