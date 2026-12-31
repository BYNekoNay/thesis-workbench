"use client";

import {
  createContext,
  type Dispatch,
  type ReactNode,
  useCallback,
  useContext,
  useMemo,
  useReducer,
} from "react";
import type {
  Artifact,
  AuditReport,
  ChangeSet,
  ChangeSetVerifyResult,
  ChatMessage,
  EditProposal,
  ExportBundle,
  ExportPreview,
  HealthReport,
  ManualItem,
  PreviewDocument,
  RelationsReport,
  RulePack,
  Suggestion,
  Task,
  TaskDetail,
} from "@/lib/types";
import { type ChangeSetConflict, quotaErrorText } from "@/lib/workbench";

export type WorkspaceStep = "rules" | "write" | "audit" | "export";
export type DrawerTab = "chat" | "suggestions" | "edits" | "skills";

export type WorkspaceState = {
  step: WorkspaceStep;
  health: HealthReport | null;
  task: TaskDetail | null;
  tasks: Task[];
  messages: ChatMessage[];
  input: string;
  chatBusy: boolean;
  preview: PreviewDocument | null;
  edits: EditProposal[];
  manualItems: ManualItem[];
  busyEditId: string | null;
  applyingEdits: boolean;
  audit: AuditReport | null;
  relations: RelationsReport | null;
  exported: ExportBundle | null;
  exportPreviewData: ExportPreview | null;
  exportPreviewOpen: boolean;
  suggestions: Suggestion[];
  suggestionHint: string | null;
  unsupportedArtifact: Artifact | null;
  auditWarnings: string[];
  rulePackOpen: boolean;
  rulePack: RulePack | null;
  templateFile: File | null;
  thesisFile: File | null;
  fileKey: number;
  busy: string | null;
  error: string | null;
  notice: string | null;
  highlightLocator: string | null;
  locatorMiss: string | null;
  drawerOpen: boolean;
  drawerTab: DrawerTab;
  changeset: ChangeSet | null;
  changesetVerify: ChangeSetVerifyResult | null;
  changesetBusy: boolean;
  conflictGuide: ChangeSetConflict | null;
};

export const initialWorkspaceState: WorkspaceState = {
  step: "rules",
  health: null,
  task: null,
  tasks: [],
  messages: [],
  input: "",
  chatBusy: false,
  preview: null,
  edits: [],
  manualItems: [],
  busyEditId: null,
  applyingEdits: false,
  audit: null,
  relations: null,
  exported: null,
  exportPreviewData: null,
  exportPreviewOpen: false,
  suggestions: [],
  suggestionHint: null,
  unsupportedArtifact: null,
  auditWarnings: [],
  rulePackOpen: false,
  rulePack: null,
  templateFile: null,
  thesisFile: null,
  fileKey: 0,
  busy: null,
  error: null,
  notice: null,
  highlightLocator: null,
  locatorMiss: null,
  drawerOpen: false,
  drawerTab: "chat",
  changeset: null,
  changesetVerify: null,
  changesetBusy: false,
  conflictGuide: null,
};

export type WorkspaceAction =
  | { type: "patch"; patch: Partial<WorkspaceState> }
  | { type: "setStep"; step: WorkspaceStep }
  | { type: "setDrawerOpen"; open: boolean }
  | { type: "setDrawerTab"; tab: DrawerTab }
  | { type: "resetTaskScoped" };

export function workspaceReducer(state: WorkspaceState, action: WorkspaceAction): WorkspaceState {
  switch (action.type) {
    case "patch":
      return { ...state, ...action.patch };
    case "setStep":
      return {
        ...state,
        step: action.step,
        // 第 3 步需要把横向空间让给体检列表与白纸预览，进入时默认收起 AI 抽屉。
        drawerOpen: action.step === "audit" ? false : state.drawerOpen,
      };
    case "setDrawerOpen":
      return { ...state, drawerOpen: action.open };
    case "setDrawerTab":
      return { ...state, drawerTab: action.tab };
    case "resetTaskScoped":
      return {
        ...state,
        step: "rules",
        messages: [],
        input: "",
        chatBusy: false,
        preview: null,
        unsupportedArtifact: null,
        audit: null,
        auditWarnings: [],
        relations: null,
        exported: null,
        exportPreviewData: null,
        exportPreviewOpen: false,
        edits: [],
        manualItems: [],
        suggestions: [],
        suggestionHint: null,
        rulePackOpen: false,
        rulePack: null,
        templateFile: null,
        thesisFile: null,
        fileKey: state.fileKey + 1,
        highlightLocator: null,
        locatorMiss: null,
        error: null,
        notice: null,
        busyEditId: null,
        applyingEdits: false,
        changeset: null,
        changesetVerify: null,
        changesetBusy: false,
        conflictGuide: null,
        drawerTab: "chat",
        drawerOpen: false,
      };
    default:
      return state;
  }
}

type WorkspaceContextValue = {
  state: WorkspaceState;
  dispatch: Dispatch<WorkspaceAction>;
};

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(workspaceReducer, initialWorkspaceState);
  const value = useMemo(() => ({ state, dispatch }), [state]);
  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace(): WorkspaceContextValue {
  const value = useContext(WorkspaceContext);
  if (!value) {
    throw new Error("useWorkspace 必须在 WorkspaceProvider 内使用");
  }
  return value;
}

/** 便捷 patch：state 是快照，调用方只提交需要变化的字段。 */
export function useWorkspacePatch(): (patch: Partial<WorkspaceState>) => void {
  const { dispatch } = useWorkspace();
  return useCallback(
    (patch: Partial<WorkspaceState>) => {
      dispatch({ type: "patch", patch });
    },
    [dispatch],
  );
}

/** 统一的忙碌/错误/提示文案包装，保证任何失败都不会被静默吞掉。 */
export function useWorkspaceAct(): (label: string, action: () => Promise<void>) => Promise<void> {
  const { dispatch } = useWorkspace();
  return useCallback(
    async (label: string, action: () => Promise<void>) => {
      dispatch({ type: "patch", patch: { busy: label, error: null, notice: null } });
      try {
        await action();
      } catch (err) {
        dispatch({
          type: "patch",
          patch: { error: quotaErrorText(err) },
        });
      } finally {
        dispatch({ type: "patch", patch: { busy: null } });
      }
    },
    [dispatch],
  );
}
