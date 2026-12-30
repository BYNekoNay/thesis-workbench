"use client";

import { useEffect, useRef, useState } from "react";

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined") return true;
  if (process.env.NODE_ENV === "test") return true;
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

export function easeOutCubic(progress: number): number {
  const clamped = Math.max(0, Math.min(1, progress));
  return 1 - (1 - clamped) ** 3;
}

/** 280ms 缓动数字过渡；测试环境、SSR 与 reduced-motion 直接渲染终值，避免抖动。 */
export function AnimatedNumber({
  value,
  duration = 280,
  className = "",
}: {
  value: number;
  duration?: number;
  className?: string;
}) {
  const target = Number.isFinite(value) ? value : 0;
  const [display, setDisplay] = useState<number>(target);
  const fromRef = useRef<number>(target);

  useEffect(() => {
    if (prefersReducedMotion()) {
      fromRef.current = target;
      setDisplay(target);
      return;
    }
    const from = fromRef.current;
    if (from === target) return;
    let raf = 0;
    const startedAt = performance.now();
    const tick = (now: number) => {
      const progress = Math.min(1, (now - startedAt) / Math.max(1, duration));
      const next = Math.round(from + (target - from) * easeOutCubic(progress));
      setDisplay(next);
      if (progress < 1) {
        raf = requestAnimationFrame(tick);
      } else {
        fromRef.current = target;
        setDisplay(target);
      }
    };
    raf = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(raf);
      fromRef.current = target;
    };
  }, [duration, target]);

  return (
    <span className={`inline-block tabular-nums ${className}`} data-animated-number={target}>
      {display}
    </span>
  );
}
