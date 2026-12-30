"use client";

import type { KeyboardEvent, PointerEvent } from "react";
import { useCallback, useEffect, useRef, useState } from "react";

export type SplitPanelSide = "left" | "right";

export function clampSplitWidth(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, Math.round(value)));
}

/** 计算拖拽后的分栏宽度；panelSide 表示被拖拽调整的面板位于分割线哪一侧。 */
export function splitResetWidth(defaultWidth: number, min: number, max: number): number {
  return clampSplitWidth(defaultWidth, min, max);
}

export function splitWidthFromDrag(
  startWidth: number,
  startX: number,
  currentX: number,
  panelSide: SplitPanelSide,
  min: number,
  max: number,
): number {
  const delta = panelSide === "left" ? currentX - startX : startX - currentX;
  return clampSplitWidth(startWidth + delta, min, max);
}

export function readStoredSplitWidth(
  storageKey: string,
  fallback: number,
  min: number,
  max: number,
): number {
  if (typeof window === "undefined") return clampSplitWidth(fallback, min, max);
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (raw === null) return clampSplitWidth(fallback, min, max);
    const parsed = Number(raw);
    if (!Number.isFinite(parsed)) return clampSplitWidth(fallback, min, max);
    return clampSplitWidth(parsed, min, max);
  } catch {
    return clampSplitWidth(fallback, min, max);
  }
}

export function storeSplitWidth(storageKey: string, width: number): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(storageKey, String(Math.round(width)));
  } catch {
    // 持久化失败时保持当前会话宽度
  }
}

export function usePersistentSplitWidth(
  storageKey: string,
  fallback: number,
  min: number,
  max: number,
): [number, (value: number) => void] {
  const [width, setWidthState] = useState(() => clampSplitWidth(fallback, min, max));
  useEffect(() => {
    setWidthState(readStoredSplitWidth(storageKey, fallback, min, max));
  }, [fallback, max, min, storageKey]);
  const setWidth = useCallback(
    (value: number) => {
      const next = clampSplitWidth(value, min, max);
      setWidthState(next);
      storeSplitWidth(storageKey, next);
    },
    [max, min, storageKey],
  );
  return [width, setWidth];
}

export function SplitHandle({
  storageKey,
  width,
  min,
  max,
  defaultWidth,
  panelSide = "left",
  onResize,
  className = "hidden lg:flex",
}: {
  storageKey: string;
  width: number;
  min: number;
  max: number;
  defaultWidth: number;
  panelSide?: SplitPanelSide;
  onResize: (width: number) => void;
  className?: string;
}) {
  const [dragging, setDragging] = useState(false);
  const cleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    return () => {
      cleanupRef.current?.();
      cleanupRef.current = null;
    };
  }, []);

  function handlePointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.preventDefault();
    cleanupRef.current?.();
    const startX = event.clientX;
    const startWidth = width;
    setDragging(true);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const handleMove = (moveEvent: globalThis.PointerEvent) => {
      onResize(splitWidthFromDrag(startWidth, startX, moveEvent.clientX, panelSide, min, max));
    };
    const stop = () => {
      setDragging(false);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("pointermove", handleMove);
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
      cleanupRef.current = null;
    };
    cleanupRef.current = stop;
    window.addEventListener("pointermove", handleMove);
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
  }

  function resetWidth() {
    const next = splitResetWidth(defaultWidth, min, max);
    onResize(next);
    storeSplitWidth(storageKey, next);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const direction = panelSide === "left" ? 1 : -1;
    const step = event.key === "ArrowRight" ? 16 * direction : -16 * direction;
    const next = clampSplitWidth(width + step, min, max);
    onResize(next);
    storeSplitWidth(storageKey, next);
  }

  return (
    // biome-ignore lint/a11y/useSemanticElements: 自定义可拖拽分隔条需承载指针与键盘宽度调整交互
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="调整分栏宽度"
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={Math.round(width)}
      tabIndex={0}
      title="拖拽调整宽度，双击恢复默认"
      data-testid={`split-handle-${storageKey}`}
      data-dragging={dragging ? "true" : "false"}
      onPointerDown={handlePointerDown}
      onDoubleClick={resetWidth}
      onKeyDown={handleKeyDown}
      className={`group relative z-20 -mx-0.5 w-1 shrink-0 cursor-col-resize touch-none select-none self-stretch outline-none ${className}`}
    >
      <span
        aria-hidden="true"
        className={`absolute inset-y-0 left-1/2 w-[2px] -translate-x-1/2 rounded-full transition-colors duration-150 ${
          dragging
            ? "bg-sky-400"
            : "bg-transparent group-hover:bg-sky-400/70 group-focus-visible:bg-sky-400"
        }`}
      />
    </div>
  );
}
