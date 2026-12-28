"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { UsageLedgerPageOut, UsageSummaryOut } from "@/lib/types";
import { quotaErrorText, workbench } from "@/lib/workbench";

export type UsageController = {
  summary: UsageSummaryOut | null;
  taskSummary: UsageSummaryOut | null;
  ledger: UsageLedgerPageOut | null;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  csvUrl: (scope?: "task" | "personal") => string;
};

export function useUsage(
  taskId: string | null | undefined,
  options: {
    initialSummary?: UsageSummaryOut | null;
    initialTaskSummary?: UsageSummaryOut | null;
    initialLedger?: UsageLedgerPageOut | null;
    autoLoad?: boolean;
  } = {},
): UsageController {
  const [summary, setSummary] = useState<UsageSummaryOut | null>(options.initialSummary ?? null);
  const [taskSummary, setTaskSummary] = useState<UsageSummaryOut | null>(
    options.initialTaskSummary ?? null,
  );
  const [ledger, setLedger] = useState<UsageLedgerPageOut | null>(options.initialLedger ?? null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);
  const autoLoad = options.autoLoad !== false;

  const refresh = useCallback(async () => {
    if (!autoLoad) return;
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const [personal, currentTask, page] = await Promise.all([
        workbench.usageSummary({}),
        taskId ? workbench.usageSummary({ taskId }) : Promise.resolve(null),
        workbench.usageLedger({ taskId: taskId ?? undefined, limit: 10, offset: 0 }),
      ]);
      if (seq !== seqRef.current) return;
      setSummary(personal);
      setTaskSummary(currentTask);
      setLedger(page);
    } catch (err) {
      if (seq !== seqRef.current) return;
      setError(quotaErrorText(err));
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [autoLoad, taskId]);

  useEffect(() => {
    void refresh();
    return () => {
      seqRef.current += 1;
    };
  }, [refresh]);

  const csvUrl = useCallback(
    (scope: "task" | "personal" = "task") =>
      workbench.usageLedgerCsvUrl(scope === "task" && taskId ? { taskId } : {}),
    [taskId],
  );

  return { summary, taskSummary, ledger, loading, error, refresh, csvUrl };
}
