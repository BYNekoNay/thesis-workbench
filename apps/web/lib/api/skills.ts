/** 扩展技能箱：导师批注消化、GB/T 7714 参考文献改写、摘要对齐与学术表达体检。 */

import type {
  AcademicCheckOut,
  AcademicProposeIn,
  CommentProposeIn,
  ReferenceProposeIn,
  SkillCommentsOut,
  SkillProposeOut,
  SkillReferencesOut,
} from "@/lib/types";
import { queryString, requestJson } from "./client";

export const skillsApi = {
  /** 只读提取当前文档的全部导师批注与段落定位。 */
  comments: (taskId: string, artifactId?: string | null) =>
    requestJson<SkillCommentsOut>(
      `/api/v1/tasks/${taskId}/skills/comments${queryString({ artifact_id: artifactId })}`,
    ),

  /** 为勾选的批注生成修改提案（写入待审队列，不直接修改文档）。 */
  proposeComments: (taskId: string, payload: CommentProposeIn) =>
    requestJson<SkillProposeOut>(`/api/v1/tasks/${taskId}/skills/comments/propose`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  /** 只读列出参考文献条目与 GB/T 7714 待修问题。 */
  references: (taskId: string) =>
    requestJson<SkillReferencesOut>(`/api/v1/tasks/${taskId}/skills/references`),

  /** 为勾选的参考文献条目生成规范化改写提案（不编造缺失字段）。 */
  proposeReferences: (taskId: string, payload: ReferenceProposeIn) =>
    requestJson<SkillProposeOut>(`/api/v1/tasks/${taskId}/skills/references/propose`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  /** 只读：中英文摘要关键词对齐与口语化/第一人称表述体检。 */
  academicCheck: (taskId: string) =>
    requestJson<AcademicCheckOut>(`/api/v1/tasks/${taskId}/skills/academic-check`, {
      method: "POST",
      body: "{}",
    }),

  /** 为勾选的口语化/第一人称表述生成润色提案（需用户给出改写文本）。 */
  proposeAcademic: (taskId: string, payload: AcademicProposeIn) =>
    requestJson<SkillProposeOut>(`/api/v1/tasks/${taskId}/skills/academic-check/propose`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
