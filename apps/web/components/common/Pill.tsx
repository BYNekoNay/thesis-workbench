import type { ReactNode } from "react";

export type Tone = "slate" | "blue" | "green" | "amber" | "red";

export const TASK_STATUS: Record<string, string> = {
  created: "已创建",
  collecting: "收集材料",
  planned: "已计划",
  running: "执行中",
  awaiting_confirmation: "等待确认",
  paused: "已暂停",
  completed: "已完成",
  failed: "失败",
};

export const STEP_STATUS: Record<string, string> = {
  pending: "待执行",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
};

export const SUGGESTION_STATUS: Record<string, string> = {
  pending: "待决定",
  needs_review: "需人工复核",
  accepted: "已接受",
  rejected: "已拒绝",
};

const TONE_CLASS: Record<Tone, string> = {
  slate: "bg-slate-100 text-slate-700",
  blue: "bg-sky-100 text-sky-700",
  green: "bg-emerald-100 text-emerald-700",
  amber: "bg-amber-100 text-amber-800",
  red: "bg-rose-100 text-rose-700",
};

export function Pill({ tone = "slate", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span
      className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${TONE_CLASS[tone]}`}
    >
      {children}
    </span>
  );
}

export function taskTone(status: string): Tone {
  if (status === "completed") return "green";
  if (status === "failed") return "red";
  if (status === "paused") return "amber";
  if (status === "awaiting_confirmation") return "blue";
  return "slate";
}

export function suggestionTone(status: string): Tone {
  if (status === "accepted") return "green";
  if (status === "rejected") return "red";
  if (status === "needs_review") return "amber";
  return "blue";
}

export function severityTone(severity: string): Tone {
  if (severity === "P0" || severity === "P1") return "red";
  if (severity === "P2") return "amber";
  return "slate";
}
