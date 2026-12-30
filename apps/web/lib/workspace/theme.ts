"use client";

import { useCallback, useSyncExternalStore } from "react";

export type Theme = "light" | "dark";
export const THEME_STORAGE_KEY = "tsw-theme";

type Listener = () => void;
const listeners = new Set<Listener>();
let memoryTheme: Theme | null = null;

function readStoredTheme(): Theme {
  if (typeof window === "undefined") return "light";
  try {
    const stored = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (stored === "dark" || stored === "light") return stored;
  } catch {
    // localStorage 不可用（隐私模式/测试环境）时回退浅色
  }
  return window.document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

export function getTheme(): Theme {
  if (typeof window === "undefined") return "light";
  const domTheme = window.document.documentElement.dataset.theme;
  if (domTheme === "dark" || domTheme === "light") {
    memoryTheme = domTheme;
    return domTheme;
  }
  if (!memoryTheme) memoryTheme = readStoredTheme();
  return memoryTheme;
}

export function applyTheme(theme: Theme): void {
  memoryTheme = theme;
  if (typeof window === "undefined") return;
  window.document.documentElement.dataset.theme = theme;
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    // 忽略持久化失败，仅当前会话生效
  }
  for (const listener of listeners) listener();
}

export function toggleTheme(current?: Theme): Theme {
  const next: Theme = (current ?? getTheme()) === "dark" ? "light" : "dark";
  applyTheme(next);
  return next;
}

function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  if (typeof window !== "undefined") {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== THEME_STORAGE_KEY) return;
      const next: Theme = event.newValue === "dark" ? "dark" : "light";
      memoryTheme = next;
      window.document.documentElement.dataset.theme = next;
      listener();
    };
    window.addEventListener("storage", onStorage);
    return () => {
      listeners.delete(listener);
      window.removeEventListener("storage", onStorage);
    };
  }
  return () => listeners.delete(listener);
}

/** 订阅当前主题；SSR/首屏水合前固定返回浅色，水合后立即同步 data-theme。 */
export function useTheme(): [Theme, () => Theme] {
  const theme = useSyncExternalStore(
    subscribe,
    () => getTheme(),
    () => "light" as const,
  );
  const toggle = useCallback(() => toggleTheme(theme), [theme]);
  return [theme, toggle];
}
