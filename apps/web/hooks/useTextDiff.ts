"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { TaskTextDiffOut } from "@/lib/types";
import { ApiError, quotaErrorText, workbench } from "@/lib/workbench";

export type TextDiffController = {
  diff: TaskTextDiffOut | null;
  loading: boolean;
  error: string | null;
  errorCode: string | null;
  noThesisArtifact: boolean;
  hasRevisions: boolean;
  onlyChanges: boolean;
  setOnlyChanges: (value: boolean) => void;
  refresh: () => Promise<TaskTextDiffOut | null>;
};

export function useTextDiff(
  taskId: string | null | undefined,
  options: {
    baseArtifactId?: string | null;
    revisedArtifactId?: string | null;
    initialDiff?: TaskTextDiffOut | null;
    initialOnlyChanges?: boolean;
    autoLoad?: boolean;
  } = {},
): TextDiffController {
  const [diff, setDiff] = useState<TaskTextDiffOut | null>(options.initialDiff ?? null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [onlyChanges, setOnlyChanges] = useState(options.initialOnlyChanges ?? false);
  const seqRef = useRef(0);
  const autoLoad = options.autoLoad !== false;

  const refresh = useCallback(async (): Promise<TaskTextDiffOut | null> => {
    if (!taskId || !autoLoad) return null;
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const data = await workbench.fetchTaskTextDiff(taskId, {
        baseArtifactId: options.baseArtifactId,
        revisedArtifactId: options.revisedArtifactId,
        onlyChanges,
      });
      if (seq !== seqRef.current) return null;
      setDiff(data);
      setErrorCode(null);
      return data;
    } catch (err) {
      if (seq !== seqRef.current) return null;
      if (err instanceof ApiError && err.status === 409 && err.code === "no_thesis_artifact") {
        setDiff(null);
        setErrorCode("no_thesis_artifact");
        setError(null);
        return null;
      }
      setError(quotaErrorText(err));
      setErrorCode(err instanceof ApiError ? (err.code ?? null) : null);
      return null;
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [autoLoad, onlyChanges, options.baseArtifactId, options.revisedArtifactId, taskId]);

  useEffect(() => {
    void refresh();
    return () => {
      seqRef.current += 1;
    };
  }, [refresh]);

  return {
    diff,
    loading,
    error,
    errorCode,
    noThesisArtifact: errorCode === "no_thesis_artifact",
    hasRevisions: diff?.has_revisions ?? false,
    onlyChanges,
    setOnlyChanges,
    refresh,
  };
}
