import { setupServer } from 'msw/node';
import {
  adminHandlers,
  authHandlers,
  conversationHandlers,
  documentHandlers,
  inviteHandlers,
  usersHandlers,
} from './fixtures';

export const server = setupServer(
  ...authHandlers,
  ...documentHandlers,
  ...conversationHandlers,
  // 管理面八个操作（S9 六个平台级 + 2.0.0 两个租户级）：api、store 与管理视图共用同一份按契约校验入参形态的桩。
  ...adminHandlers,
  //  用户管理面三个操作（改密走 authHandlers 里的 `/auth/password`）：同一套桩纪律。
  ...usersHandlers,
  // 3.1.0 邀请码管理面：生成 / 列表 / 吊销，桩态按契约校验入参。
  ...inviteHandlers,
);
