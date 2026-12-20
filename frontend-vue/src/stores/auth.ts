import { defineStore } from 'pinia';
import { deleteAccount as deleteAccountApi, fetchCurrentUser, login, logout, refreshSession, register } from '../api/auth';
import { ApiError, isEndpointUnavailable } from '../api/errors';
import type { CurrentUserData, LoginData, UserRole, UserStatus } from '../types/api';

const LOGOUT_BLOCKED_COOKIE = 'docqa_logout_blocked';
const LOGOUT_BLOCKED_MESSAGE = '退出未完成：服务器尚未吊销刷新会话。当前仍保持登录，请恢复连接后重试。';

// This is a non-sensitive logout tombstone, not a credential or refresh token.
// A SameSite session cookie survives page reload without violating the project's
// browser-storage ownership rule; explicit login or acknowledged logout clears it.
function readLogoutBlock(): string | null {
  return document.cookie.split('; ').includes(`${LOGOUT_BLOCKED_COOKIE}=1`)
    ? LOGOUT_BLOCKED_MESSAGE
    : null;
}

function persistLogoutBlock(blocked: boolean): void {
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = blocked
    ? `${LOGOUT_BLOCKED_COOKIE}=1; Path=/; SameSite=Strict${secure}`
    : `${LOGOUT_BLOCKED_COOKIE}=; Path=/; SameSite=Strict; Max-Age=0${secure}`;
}

interface AuthState {
  token: string | null;
  userId: string | null;
  username: string | null;
  status: UserStatus | null;
  roles: UserRole[];
  /**
   * `/auth/me` 回显的剩余秒数快照（契约 `accessTokenExpiresIn`，1–900）。
   * 只在每次读到 `/auth/me` 时刷新，界面按快照呈现、不本地倒数。
   */
  accessTokenExpiresIn: number | null;
  resolved: boolean;
  /** 同一时刻只允许一次刷新在途，多个 401 共用同一个结果，避免轮换链被并发请求互相作废。 */
  refreshInFlight: Promise<string | null> | null;
  /** 服务端未确认退出时保持原会话并显示可重试警告，绝不伪装成已退出。 */
  logoutPending: boolean;
  logoutError: string | null;
  /** 注销账号流程状态：成功后 clear()，后端未提供接口时标记为不可用。 */
  accountDeletePending: boolean;
  accountDeleteError: string | null;
  accountDeleteSupported: boolean | null;
}

export const useAuthStore = defineStore('auth', {
  state: (): AuthState => ({
    token: null,
    userId: null,
    username: null,
    status: null,
    roles: [],
    accessTokenExpiresIn: null,
    resolved: false,
    refreshInFlight: null,
    logoutPending: false,
    logoutError: readLogoutBlock(),
    accountDeletePending: false,
    accountDeleteError: null,
    accountDeleteSupported: null,
  }),

  getters: {
    isAuthenticated: (state): boolean => state.token !== null,
    isAdmin: (state): boolean => state.roles.includes('ADMIN'),
  },

  actions: {
    async signIn(username: string, password: string): Promise<void> {
      this.acceptSession(await login(username, password));
      await this.loadCurrentUser();
    },

    async signUp(username: string, password: string, inviteCode?: string): Promise<void> {
      this.acceptSession(await register(username, password, inviteCode));
      await this.loadCurrentUser();
      // 注册重放时服务端可能不重新发送 refresh cookie（安全设计）。
      // 立即验证 refresh cookie 是否存在；不存在则提示用户需要重新登录。
      const refreshed = await this.refreshAccessToken();
      if (refreshed === null) {
        this.clear();
        throw new ApiError(
          0, 'INCOMPLETE_SESSION',
          '注册成功，但会话不完整（可能是重试导致）。请重新登录。',
          null
        );
      }
    },

    /** 访问令牌只放在内存里；刷新令牌由浏览器持有，页面脚本读不到也写不了。 */
    acceptSession(data: LoginData): void {
      this.token = data.accessToken;
      this.logoutError = null;
      persistLogoutBlock(false);
    },

    async loadCurrentUser(): Promise<void> {
      this.applyUser(await fetchCurrentUser());
      this.resolved = true;
    },

    applyUser(user: CurrentUserData): void {
      this.userId = user.userId;
      this.username = user.username;
      this.status = user.status;
      this.roles = [...user.roles];
      this.accessTokenExpiresIn = user.accessTokenExpiresIn;
    },

    /**
     * 页面加载后没有内存令牌，唯一恢复会话的途径是让浏览器带上 HttpOnly 刷新 Cookie。
     * 刷新失败等同于未登录；网络故障也不保留伪会话，用户重新登录即可。
     */
    async hydrate(): Promise<void> {
      if (this.resolved || this.logoutPending || this.logoutError !== null) {
        return;
      }
      const token = await this.refreshAccessToken();
      if (token === null) {
        this.clear();
        return;
      }
      try {
        this.applyUser(await fetchCurrentUser());
        this.resolved = true;
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) {
          this.clear();
          return;
        }
        // 非 401（/auth/me 网络抖动、5xx）：原实现吞掉异常却仍置 resolved=true，
        // 留下「token 在、user/roles 全空」的伪会话让守卫判定已登录，且此后不再重试。
        // 改为清空本地状态、保持 resolved=false，让下一次导航的守卫重新水合（即重试）。
        // clear() 内部会把 resolved 置真，这里必须显式改回 false。
        // 守卫只在 !resolved 时水合；/login 允许匿名访问、守卫直接提交，不会形成重定向环。
        this.clear();
        this.resolved = false;
      }
    },

    refreshAccessToken(): Promise<string | null> {
      if (this.logoutPending || this.logoutError !== null) {
        return Promise.resolve(null);
      }
      if (this.refreshInFlight !== null) {
        return this.refreshInFlight;
      }
      const pending = refreshSession()
        .then((data) => {
          this.token = data.accessToken;
          return data.accessToken;
        })
        .catch(() => null)
        .finally(() => {
          this.refreshInFlight = null;
        });
      this.refreshInFlight = pending;
      return pending;
    },

    /**
     * 只有服务端确认吊销并清除刷新 Cookie 后才清本地会话。
     * 失败时保留当前身份和显式警告，禁止静默刷新；调用方不得导航到已退出页面。
     */
    async signOut(): Promise<void> {
      const token = this.token;
      this.logoutPending = true;
      this.logoutError = null;
      // Persist the blocked state before the first await. A reload while revocation
      // is in flight must not silently refresh the still-live HttpOnly session.
      persistLogoutBlock(true);
      try {
        await logout(token ?? undefined);
        this.clear();
      } catch (error) {
        this.logoutError = LOGOUT_BLOCKED_MESSAGE;
        persistLogoutBlock(true);
        throw error;
      } finally {
        this.logoutPending = false;
      }
    },

    /**
     * 注销账号（契约 deleteAccount）。需要再次提供当前口令；成功后服务端吊销全部凭据，
     * 本地会话必须立刻清空。接口尚不存在时保持登录并给出可读提示。
     */
    async deleteAccount(currentPassword: string): Promise<boolean> {
      if (this.accountDeletePending) {
        return false;
      }
      this.accountDeletePending = true;
      this.accountDeleteError = null;
      try {
        await deleteAccountApi({ currentPassword });
        this.clear();
        this.accountDeleteError = null;
        return true;
      } catch (error) {
        if (isEndpointUnavailable(error)) {
          this.accountDeleteSupported = false;
          this.accountDeleteError = '当前服务端版本暂不支持注销账号。';
        } else if (error instanceof ApiError) {
          this.accountDeleteError = error.detail;
        } else {
          this.accountDeleteError = '注销账号失败，请稍后重试。';
        }
        return false;
      } finally {
        this.accountDeletePending = false;
      }
    },

    clear(): void {
      this.token = null;
      this.userId = null;
      this.username = null;
      this.status = null;
      this.roles = [];
      this.accessTokenExpiresIn = null;
      this.resolved = true;
      this.refreshInFlight = null;
      this.logoutPending = false;
      this.logoutError = null;
      persistLogoutBlock(false);
    },
  },
});
