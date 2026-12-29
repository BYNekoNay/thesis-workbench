/** v1.4.0-alpha：AI 全文结构诊断 → 大纲确认 → 批量安全落盘。 */

import type { StructureApplyIn, StructureApplyOut, StructureDiagnoseOut } from "@/lib/types";
import { requestJson } from "./client";

export const structureApi = {
  diagnoseStructure: (taskId: string) =>
    requestJson<StructureDiagnoseOut>(`/api/v1/tasks/${taskId}/structure/diagnose`, {
      method: "POST",
    }),

  applyStructure: (taskId: string, payload: StructureApplyIn) =>
    requestJson<StructureApplyOut>(`/api/v1/tasks/${taskId}/structure/apply`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
