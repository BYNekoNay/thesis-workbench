/**
 * 工作台前端 API 聚合入口（向后兼容）：
 * 各领域 SDK 位于 ./api/*，此文件只汇总 workbench 对象并重导出既有工具函数与类型。
 */

import { authApi } from "./api/auth";
import { billingApi } from "./api/billing";
import {
  API_BASE,
  ApiError,
  apiBaseUrl,
  apiToken,
  clearAuthToken,
  fileUrl,
  getAuthToken,
  quotaErrorText,
  requestJson,
  setAuthToken,
} from "./api/client";
import { draftApi } from "./api/drafts";
import { skillsApi } from "./api/skills";
import { structureApi } from "./api/structure";
import {
  type ChangeSetConflict,
  type ChangeSetConflictKind,
  fetchTaskTextDiff,
  parseChangeSetConflict,
  taskApi,
} from "./api/tasks";

export type { UsageFilter } from "./api/billing";
export type { AccessTicket } from "./api/client";
export type * from "./types";
export type { ChangeSetConflict, ChangeSetConflictKind };
export {
  API_BASE,
  ApiError,
  apiBaseUrl,
  apiToken,
  clearAuthToken,
  fetchTaskTextDiff,
  fileUrl,
  getAuthToken,
  parseChangeSetConflict,
  quotaErrorText,
  requestJson,
  setAuthToken,
};

export const workbench = {
  ...taskApi,
  ...draftApi,
  ...structureApi,
  ...skillsApi,
  ...billingApi,
  ...authApi,
  fetchTaskTextDiff,
};
