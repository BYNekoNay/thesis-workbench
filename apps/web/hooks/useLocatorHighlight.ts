"use client";

import { useCallback, useEffect, useRef } from "react";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

/** 预览定位：把 locator 对应块滚到视口中央并短暂高亮，带 figure/equation → 段落回退链。 */
export function useLocatorHighlight() {
  const { state, dispatch } = useWorkspace();
  const previewScrollRef = useRef<HTMLDivElement | null>(null);
  const highlightTimer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (highlightTimer.current !== null) window.clearTimeout(highlightTimer.current);
    },
    [],
  );

  const clearHighlight = useCallback(() => {
    if (highlightTimer.current !== null) window.clearTimeout(highlightTimer.current);
    dispatch({ type: "patch", patch: { highlightLocator: null, locatorMiss: null } });
  }, [dispatch]);

  const scrollToLocator = useCallback(
    (locator: string) => {
      const root = previewScrollRef.current;
      if (!root) return;

      const candidates = [locator];
      const nested = /^docx:body\/p\[(\d+)\]\/(?:figure|equation)\[\d+\]$/.exec(locator);
      if (nested?.[1] !== undefined) candidates.push(`docx:body/p[${nested[1]}]`);

      let target: Element | null = null;
      for (const candidate of candidates) {
        target = root.querySelector(`[data-locator="${CSS.escape(candidate)}"]`);
        if (target) break;
      }

      if (highlightTimer.current !== null) window.clearTimeout(highlightTimer.current);
      if (target) {
        // 只滚动预览容器；scrollIntoView 会连带滚动外层页面，把整个工作台拖走。
        const rootRect = root.getBoundingClientRect();
        const targetRect = target.getBoundingClientRect();
        const nextTop =
          root.scrollTop +
          (targetRect.top - rootRect.top) -
          root.clientHeight / 2 +
          targetRect.height / 2;
        root.scrollTo({ top: Math.max(0, nextTop), behavior: "smooth" });
        dispatch({ type: "patch", patch: { highlightLocator: locator, locatorMiss: null } });
        highlightTimer.current = window.setTimeout(
          () => dispatch({ type: "patch", patch: { highlightLocator: null } }),
          2000,
        );
        return;
      }
      dispatch({ type: "patch", patch: { highlightLocator: null, locatorMiss: locator } });
      highlightTimer.current = window.setTimeout(
        () => dispatch({ type: "patch", patch: { locatorMiss: null } }),
        2000,
      );
    },
    [dispatch],
  );

  return {
    previewScrollRef,
    highlightLocator: state.highlightLocator,
    locatorMiss: state.locatorMiss,
    scrollToLocator,
    clearHighlight,
  };
}

export type LocatorHighlightController = ReturnType<typeof useLocatorHighlight>;
