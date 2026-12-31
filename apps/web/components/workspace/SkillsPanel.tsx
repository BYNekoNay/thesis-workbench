"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { LocatorChip } from "@/components/common/LocatorChip";
import { Pill } from "@/components/common/Pill";
import type { LocatorHighlightController } from "@/hooks/useLocatorHighlight";
import { openCommentResponseTable } from "@/lib/access";
import type {
  AcademicCheckOut,
  SkillCommentOut,
  SkillCommentsOut,
  SkillProposeOut,
  SkillReferenceEntryOut,
  SkillReferencesOut,
} from "@/lib/types";
import { quotaErrorText, workbench } from "@/lib/workbench";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

/** 面板顶部边界提示：改字能力与第 3 步「一键纯格式修复」物理隔离。 */
export const SKILLS_BOUNDARY_NOTE = "以下技能仅在你主动触发后生成修改提案，绝不混入一键格式修复";

const HANDLED_LABEL: Record<string, string> = {
  pending: "已生成待审提案",
  accepted: "已接受待应用",
  applied: "已应用",
  rejected: "已拒绝",
  none: "未处理",
};

type SkillKey = "comments" | "references" | "academic";

function commentKey(comment: SkillCommentOut): string {
  return comment.comment_id;
}

function academicKey(locator: string, matched: string): string {
  return `${locator}::${matched}`;
}

function ResultSummary({ result }: { result: SkillProposeOut }) {
  return (
    <div
      data-testid="skills-result"
      className="rounded-lg border border-emerald-200 bg-emerald-50/70 px-2.5 py-2 text-[11px] leading-5 text-emerald-800"
    >
      <p className="font-medium">
        已生成 {result.created.length} 条待审提案 · 当前待审 {result.pending_edits} 条
      </p>
      <p className="text-emerald-700">
        提案不会直接写入文档：请到「修改提案」逐条批准后再生成 ChangeSet 应用。
      </p>
      {result.skipped.length > 0 ? (
        <ul className="mt-1 space-y-0.5 text-amber-800">
          {result.skipped.map((item) => (
            <li key={`${item.key}-${item.reason}`}>
              · {item.key}：{item.reason}
              {item.needs_manual ? "（需人工补齐）" : ""}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function SkillsPanel({
  taskId,
  highlight,
}: {
  taskId: string;
  highlight: LocatorHighlightController;
}) {
  const { dispatch } = useWorkspace();
  const [comments, setComments] = useState<SkillCommentsOut | null>(null);
  const [commentsLoading, setCommentsLoading] = useState(false);
  const [commentsError, setCommentsError] = useState<string | null>(null);
  const [selectedComments, setSelectedComments] = useState<Set<string>>(new Set());

  const [references, setReferences] = useState<SkillReferencesOut | null>(null);
  const [referencesLoading, setReferencesLoading] = useState(false);
  const [referencesError, setReferencesError] = useState<string | null>(null);
  const [selectedReferences, setSelectedReferences] = useState<Set<string>>(new Set());

  const [academic, setAcademic] = useState<AcademicCheckOut | null>(null);
  const [academicLoading, setAcademicLoading] = useState(false);
  const [academicError, setAcademicError] = useState<string | null>(null);
  const [academicDrafts, setAcademicDrafts] = useState<Record<string, string>>({});
  const [selectedAcademic, setSelectedAcademic] = useState<Set<string>>(new Set());

  const [busySkill, setBusySkill] = useState<SkillKey | null>(null);
  const [result, setResult] = useState<SkillProposeOut | null>(null);
  const [proposeError, setProposeError] = useState<string | null>(null);
  const [tableError, setTableError] = useState<string | null>(null);
  const [tableLoading, setTableLoading] = useState(false);

  const loadComments = useCallback(async () => {
    if (!taskId) return;
    setCommentsLoading(true);
    setCommentsError(null);
    try {
      setComments(await workbench.comments(taskId));
    } catch (err) {
      setCommentsError(quotaErrorText(err));
    } finally {
      setCommentsLoading(false);
    }
  }, [taskId]);

  const loadReferences = useCallback(async () => {
    if (!taskId) return;
    setReferencesLoading(true);
    setReferencesError(null);
    try {
      setReferences(await workbench.references(taskId));
    } catch (err) {
      setReferencesError(quotaErrorText(err));
    } finally {
      setReferencesLoading(false);
    }
  }, [taskId]);

  // 只读数据随面板挂载自动读取；改字提案永远只在用户点击后生成。
  useEffect(() => {
    void loadComments();
    void loadReferences();
  }, [loadComments, loadReferences]);

  const refreshEdits = useCallback(async () => {
    try {
      const list = await workbench.edits(taskId);
      dispatch({ type: "patch", patch: { edits: list.edits } });
    } catch {
      // 提案已入库，列表刷新失败不影响用户下一步操作。
    }
  }, [dispatch, taskId]);

  const runPropose = useCallback(
    async (skill: SkillKey, action: () => Promise<SkillProposeOut>) => {
      setBusySkill(skill);
      setProposeError(null);
      try {
        const outcome = await action();
        setResult(outcome);
        await refreshEdits();
        await loadComments();
        await loadReferences();
      } catch (err) {
        setProposeError(quotaErrorText(err));
      } finally {
        setBusySkill(null);
      }
    },
    [loadComments, loadReferences, refreshEdits],
  );

  const commentItems = useMemo(() => comments?.comments ?? [], [comments]);
  const referenceItems = useMemo(() => references?.entries ?? [], [references]);
  const academicIssues = useMemo(() => academic?.issues ?? [], [academic]);
  const academicKeyMap = useMemo(() => {
    const map = new Map<string, { locator: string; matched_text: string }>();
    for (const issue of academicIssues) {
      map.set(academicKey(issue.locator, issue.matched_text), {
        locator: issue.locator,
        matched_text: issue.matched_text,
      });
    }
    return map;
  }, [academicIssues]);

  function toggle(set: Set<string>, key: string): Set<string> {
    const next = new Set(set);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    return next;
  }

  async function handleOpenResponseTable() {
    setTableLoading(true);
    setTableError(null);
    try {
      await openCommentResponseTable(taskId);
    } catch (err) {
      setTableError(err instanceof Error ? err.message : "修改回复表生成失败");
    } finally {
      setTableLoading(false);
    }
  }

  if (!taskId) {
    return (
      <p className="text-[11px] leading-5 text-slate-500">
        请先创建任务并上传论文，再使用扩展技能。
      </p>
    );
  }

  return (
    <div data-testid="skills-panel" className="space-y-3 text-xs">
      <p
        data-testid="skills-boundary-note"
        className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] leading-5 text-amber-900"
      >
        {SKILLS_BOUNDARY_NOTE}
      </p>

      {result ? <ResultSummary result={result} /> : null}
      {proposeError ? (
        <p
          role="alert"
          className="rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-2 text-[11px] text-rose-700"
        >
          {proposeError}
        </p>
      ) : null}

      {/* 技能 1：导师批注消化 */}
      <section
        data-testid="skill-card-comments"
        className="rounded-lg border border-slate-200 bg-white p-2.5"
      >
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <h3 className="text-xs font-semibold text-slate-800">导师批注消化</h3>
          <button
            type="button"
            data-testid="skills-reload-comments"
            disabled={commentsLoading}
            onClick={() => void loadComments()}
            className="rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          >
            {commentsLoading ? "读取中…" : "重新读取"}
          </button>
        </div>
        <p className="mt-1 text-[11px] leading-5 text-slate-500">
          只读提取 Word 批注与所在段落；勾选后生成待审提案，不会直接改文档。
        </p>
        {commentsError ? (
          <p role="alert" className="mt-1 text-[11px] text-rose-700">
            {commentsError}
          </p>
        ) : null}
        {comments?.warnings && comments.warnings.length > 0 ? (
          <p className="mt-1 text-[11px] text-amber-700">{comments.warnings.join("；")}</p>
        ) : null}
        {commentItems.length === 0 && !commentsLoading ? (
          <p className="mt-2 text-[11px] text-slate-400">当前文档没有导师批注。</p>
        ) : null}
        <ul data-testid="skill-comments-list" className="mt-2 space-y-2">
          {commentItems.map((comment) => {
            const key = commentKey(comment);
            return (
              <li
                key={key}
                data-testid={`skill-comment-item-${key}`}
                className="rounded-lg border border-slate-200 px-2 py-1.5"
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <input
                    type="checkbox"
                    aria-label={`选择批注 ${key}`}
                    checked={selectedComments.has(key)}
                    onChange={() => setSelectedComments((current) => toggle(current, key))}
                  />
                  <span className="text-[11px] font-medium text-slate-700">
                    {comment.author ?? "未署名导师"}
                  </span>
                  {comment.date ? (
                    <span className="text-[10px] text-slate-400">{comment.date}</span>
                  ) : null}
                  {comment.paragraph_locator ? (
                    <LocatorChip
                      locator={comment.paragraph_locator}
                      onLocate={highlight.scrollToLocator}
                    />
                  ) : null}
                  <Pill tone={comment.handled_status === "none" ? "slate" : "green"}>
                    {HANDLED_LABEL[comment.handled_status ?? "none"] ?? "未处理"}
                  </Pill>
                </div>
                <p className="mt-1 text-[11px] leading-5 text-slate-700">
                  导师意见：{comment.comment_text}
                </p>
                {comment.quoted_text ? (
                  <p className="mt-1 rounded bg-slate-50 px-2 py-1 text-[11px] text-slate-600">
                    原文片段：{comment.quoted_text}
                  </p>
                ) : null}
                <p className="mt-1 text-[10px] leading-4 text-slate-500">
                  {comment.deterministic_available
                    ? "可按批注指令生成提案"
                    : (comment.deterministic_note ?? "需人工补齐改写文本")}
                </p>
              </li>
            );
          })}
        </ul>
        <div className="mt-2 flex flex-wrap gap-1.5">
          <button
            type="button"
            data-testid="skills-propose-comments"
            disabled={selectedComments.size === 0 || busySkill !== null}
            onClick={() =>
              void runPropose("comments", () =>
                workbench.proposeComments(taskId, {
                  items: Array.from(selectedComments).map((commentId) => ({
                    comment_id: commentId,
                  })),
                }),
              )
            }
            className="rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-40"
          >
            {busySkill === "comments" ? "生成中…" : "为所选批注生成修改提案"}
          </button>
          <button
            type="button"
            data-testid="skills-open-response-table"
            disabled={tableLoading}
            onClick={() => void handleOpenResponseTable()}
            className="rounded border border-slate-300 px-2.5 py-1 text-[11px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            {tableLoading ? "生成中…" : "查看/下载《导师意见逐条修改回复表》"}
          </button>
        </div>
        {tableError ? (
          <p role="alert" className="mt-1 text-[11px] text-rose-700">
            {tableError}
          </p>
        ) : null}
      </section>

      {/* 技能 2：GB/T 7714 参考文献改写 */}
      <section
        data-testid="skill-card-references"
        className="rounded-lg border border-slate-200 bg-white p-2.5"
      >
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <h3 className="text-xs font-semibold text-slate-800">GB/T 7714 参考文献改写</h3>
          <button
            type="button"
            data-testid="skills-reload-references"
            disabled={referencesLoading}
            onClick={() => void loadReferences()}
            className="rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          >
            {referencesLoading ? "读取中…" : "重新读取"}
          </button>
        </div>
        <p className="mt-1 text-[11px] leading-5 text-slate-500">
          只规范全角符号与空白；缺失的作者、年份、卷期、页码一律标为「需人工补齐」，绝不编造。
        </p>
        {referencesError ? (
          <p role="alert" className="mt-1 text-[11px] text-rose-700">
            {referencesError}
          </p>
        ) : null}
        {referenceItems.length === 0 && !referencesLoading ? (
          <p className="mt-2 text-[11px] text-slate-400">未识别到参考文献条目。</p>
        ) : null}
        <ul data-testid="skill-references-list" className="mt-2 space-y-2">
          {referenceItems.map((entry: SkillReferenceEntryOut) => (
            <li
              key={entry.locator}
              data-testid={`skill-reference-item-${entry.index}`}
              className="rounded-lg border border-slate-200 px-2 py-1.5"
            >
              <div className="flex flex-wrap items-center gap-1.5">
                <input
                  type="checkbox"
                  aria-label={`选择参考文献 ${entry.index}`}
                  checked={selectedReferences.has(entry.locator)}
                  onChange={() =>
                    setSelectedReferences((current) => toggle(current, entry.locator))
                  }
                />
                <span className="text-[11px] font-medium text-slate-700">[{entry.index}]</span>
                <LocatorChip locator={entry.locator} onLocate={highlight.scrollToLocator} />
                {entry.issues.length > 0 ? (
                  <Pill tone="amber">{entry.issues.map((issue) => issue.label).join("、")}</Pill>
                ) : (
                  <Pill tone="green">未见格式问题</Pill>
                )}
              </div>
              <p className="mt-1 break-words text-[11px] leading-5 text-slate-700">{entry.text}</p>
              {entry.missing_fields.length > 0 ? (
                <p className="mt-1 text-[10px] leading-4 text-amber-700">
                  需人工补齐：{entry.missing_fields.join("、")}
                </p>
              ) : null}
              {entry.normalized_differs ? (
                <p className="mt-1 rounded bg-slate-50 px-2 py-1 text-[11px] text-slate-600">
                  规范化预览：{entry.normalized_text}
                </p>
              ) : null}
            </li>
          ))}
        </ul>
        <button
          type="button"
          data-testid="skills-propose-references"
          disabled={selectedReferences.size === 0 || busySkill !== null}
          onClick={() =>
            void runPropose("references", () =>
              workbench.proposeReferences(taskId, {
                items: Array.from(selectedReferences).map((locator) => ({ locator })),
              }),
            )
          }
          className="mt-2 rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-40"
        >
          {busySkill === "references" ? "生成中…" : "为所选条目生成改写提案"}
        </button>
      </section>

      {/* 技能 3：摘要对齐与学术表达体检 */}
      <section
        data-testid="skill-card-academic"
        className="rounded-lg border border-slate-200 bg-white p-2.5"
      >
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <h3 className="text-xs font-semibold text-slate-800">摘要对齐与学术表达体检</h3>
          <button
            type="button"
            data-testid="skills-run-academic"
            disabled={academicLoading}
            onClick={() => {
              setAcademicLoading(true);
              setAcademicError(null);
              void workbench
                .academicCheck(taskId)
                .then((report) => setAcademic(report))
                .catch((err: unknown) => setAcademicError(quotaErrorText(err)))
                .finally(() => setAcademicLoading(false));
            }}
            className="rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          >
            {academicLoading ? "扫描中…" : "开始只读扫描"}
          </button>
        </div>
        <p className="mt-1 text-[11px] leading-5 text-slate-500">
          核对中英文关键词数量与缺位，并定位口语化/第一人称表述；本技能不自动润色。
        </p>
        {academicError ? (
          <p role="alert" className="mt-1 text-[11px] text-rose-700">
            {academicError}
          </p>
        ) : null}
        {academic ? (
          <div className="mt-2 space-y-2">
            <div
              data-testid="skills-keyword-alignment"
              className="rounded-lg border border-slate-200 bg-slate-50/70 px-2 py-1.5"
            >
              <p className="text-[11px] font-medium text-slate-700">
                关键词：中文 {academic.keyword_alignment.zh_count} 个 · 英文{" "}
                {academic.keyword_alignment.en_count} 个 ·{" "}
                {academic.keyword_alignment.count_match ? "数量一致" : "数量不一致"}
              </p>
              {academic.keyword_alignment.differences.length > 0 ? (
                <ul className="mt-1 space-y-0.5 text-[11px] text-amber-800">
                  {academic.keyword_alignment.differences.map((item) => (
                    <li key={item}>· {item}</li>
                  ))}
                </ul>
              ) : null}
            </div>
            <ul data-testid="skills-academic-issues" className="space-y-2">
              {academicIssues.map((issue) => {
                const key = academicKey(issue.locator, issue.matched_text);
                return (
                  <li
                    key={key}
                    data-testid={`skill-academic-item-${issue.matched_text}`}
                    className="rounded-lg border border-slate-200 px-2 py-1.5"
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <input
                        type="checkbox"
                        aria-label={`选择表述 ${issue.matched_text}`}
                        checked={selectedAcademic.has(key)}
                        onChange={() => setSelectedAcademic((current) => toggle(current, key))}
                      />
                      <Pill tone={issue.category === "first_person" ? "red" : "amber"}>
                        {issue.category_label}
                      </Pill>
                      <span className="text-[11px] font-medium text-slate-700">
                        「{issue.matched_text}」
                      </span>
                      <LocatorChip locator={issue.locator} onLocate={highlight.scrollToLocator} />
                    </div>
                    <p className="mt-1 break-words text-[11px] leading-5 text-slate-600">
                      {issue.paragraph_text}
                    </p>
                    <input
                      type="text"
                      data-testid={`skill-academic-input-${issue.matched_text}`}
                      value={academicDrafts[key] ?? ""}
                      onChange={(event) =>
                        setAcademicDrafts((current) => ({
                          ...current,
                          [key]: event.target.value,
                        }))
                      }
                      placeholder="填写改写后的整段文字（留空则只报告不生成提案）"
                      className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-[11px] text-slate-700 outline-none focus:border-slate-500"
                    />
                  </li>
                );
              })}
            </ul>
            <button
              type="button"
              data-testid="skills-propose-academic"
              disabled={selectedAcademic.size === 0 || busySkill !== null}
              onClick={() =>
                void runPropose("academic", () =>
                  workbench.proposeAcademic(taskId, {
                    items: Array.from(selectedAcademic).map((key) => {
                      const item = academicKeyMap.get(key);
                      return {
                        locator: item?.locator ?? "",
                        matched_text: item?.matched_text ?? "",
                        suggested_text: academicDrafts[key] ?? null,
                      };
                    }),
                  }),
                )
              }
              className="rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-40"
            >
              {busySkill === "academic" ? "生成中…" : "为所选表述生成润色提案"}
            </button>
          </div>
        ) : (
          <p className="mt-2 text-[11px] text-slate-400">尚未扫描：点击「开始只读扫描」。</p>
        )}
      </section>
    </div>
  );
}
