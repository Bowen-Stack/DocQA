export interface ApiEnvelope<T> {
  code: 'OK';
  msg: string;
  data: T;
  traceId: string;
}

export interface FieldError {
  field: string;
  message: string;
}

export interface ProblemDetail {
  type: string;
  title: string;
  status: number;
  detail: string;
  instance: string;
  code: string;
  traceId: string;
  errors?: FieldError[];
  /** 数据面透传的上游模型错误类别；普通错误缺省或为 null。 */
  upstreamErrorKind?: string | null;
}

export interface LoginRequest {
  username: string;
  password: string;
}

export interface RegisterRequest {
  username: string;
  password: string;
  /** 仅 invite 注册模式需要；open 模式忽略，closed 模式不接受注册。 */
  inviteCode?: string;
}

/** 契约 `DeleteAccountRequest`：注销账号需要再次提供当前口令。 */
export interface DeleteAccountRequest {
  currentPassword: string;
}

/** 契约 `RegistrationMode`：当前部署的注册模式。 */
export type RegistrationMode = 'closed' | 'invite' | 'open';

export const REGISTRATION_MODES: readonly RegistrationMode[] = ['closed', 'invite', 'open'];

/** 契约 `RegistrationModeData`：公开的注册模式视图，不含任何内部配置。 */
export interface RegistrationModeData {
  mode: RegistrationMode;
}

export interface LoginData {
  accessToken: string;
  tokenType: string;
  expiresIn: number;
}

export type UserRole = 'USER' | 'ADMIN';

export const USER_ROLES: readonly UserRole[] = ['USER', 'ADMIN'];

export type UserStatus = 'ACTIVE' | 'DISABLED';

export const USER_STATUSES: readonly UserStatus[] = ['ACTIVE', 'DISABLED'];

export interface CurrentUserData {
  userId: string;
  username: string;
  status: UserStatus;
  roles: UserRole[];
  accessTokenExpiresIn: number;
}

/** 登录表单沿用契约 `LoginRequest.username` 的 1–100 字符宽松口径，注册才收紧到 32 字符。 */
export const LOGIN_USERNAME_MAX_LENGTH = 100;

export const REGISTER_USERNAME_MIN_LENGTH = 3;
export const REGISTER_USERNAME_MAX_LENGTH = 32;
export const REGISTER_USERNAME_PATTERN = /^[A-Za-z0-9_.-]{3,32}$/;

/** 契约 `RegisterRequest.inviteCode` 与 `InviteCodeCreatedData.code` 的 maxLength。 */
export const INVITE_CODE_MAX_LENGTH = 64;

export const PASSWORD_MIN_LENGTH = 10;
export const PASSWORD_MAX_LENGTH = 72;
export const PASSWORD_PATTERN = /^(?=.*[A-Za-z])(?=.*\d).{10,72}$/;
