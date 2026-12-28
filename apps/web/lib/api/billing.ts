/** 个人 AI Token 用量与对账单 SDK。 */

import type { UsageLedgerPageOut, UsageSummaryOut } from "@/lib/types";
import { API_BASE, queryString, requestJson } from "./client";

export type UsageFilter = {
  ownerId?: string;
  taskId?: string;
  start?: string;
  end?: string;
  limit?: number;
  offset?: number;
};

export function usageSummary(filter: UsageFilter = {}): Promise<UsageSummaryOut> {
  return requestJson<UsageSummaryOut>(
    `/api/v1/usage/summary${queryString({
      owner_id: filter.ownerId,
      task_id: filter.taskId,
      start: filter.start,
      end: filter.end,
    })}`,
  );
}

export function usageLedger(filter: UsageFilter = {}): Promise<UsageLedgerPageOut> {
  return requestJson<UsageLedgerPageOut>(
    `/api/v1/usage/ledger${queryString({
      owner_id: filter.ownerId,
      task_id: filter.taskId,
      start: filter.start,
      end: filter.end,
      limit: filter.limit,
      offset: filter.offset,
      format: "json",
    })}`,
  );
}

export function usageLedgerCsvUrl(filter: UsageFilter = {}): string {
  return `${API_BASE}/api/v1/usage/ledger${queryString({
    format: "csv",
    owner_id: filter.ownerId,
    task_id: filter.taskId,
    start: filter.start,
    end: filter.end,
  })}`;
}

export const billingApi = {
  usageSummary,
  usageLedger,
  usageLedgerCsvUrl,
};
