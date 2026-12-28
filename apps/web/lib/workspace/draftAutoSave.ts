/** 防抖自动保存控制器（纯逻辑，可在 Node 单测中用 fake timers 验证）。 */

export const DRAFT_AUTO_SAVE_DELAY_MS = 2000;
export const DRAFT_AUTO_PREVIEW_DELAY_MS = 1500;

export type DraftAutoSaveOptions<T> = {
  delayMs?: number;
  onSave: (doc: T) => Promise<boolean | undefined> | boolean | undefined;
  setTimeoutFn?: (handler: () => void, timeout: number) => ReturnType<typeof setTimeout>;
  clearTimeoutFn?: (timer: ReturnType<typeof setTimeout>) => void;
};

export type DraftAutoSaveController<T> = {
  schedule: (doc: T) => void;
  pause: (reason?: string) => void;
  resume: () => void;
  cancel: () => void;
  flush: () => Promise<void>;
  readonly paused: boolean;
  readonly pending: boolean;
  readonly pauseReason: string | null;
};

export function createDraftAutoSaveController<T>(
  options: DraftAutoSaveOptions<T>,
): DraftAutoSaveController<T> {
  const delayMs = options.delayMs ?? DRAFT_AUTO_SAVE_DELAY_MS;
  const setTimer = options.setTimeoutFn ?? ((handler, timeout) => setTimeout(handler, timeout));
  const clearTimer = options.clearTimeoutFn ?? ((timer) => clearTimeout(timer));
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pendingDoc: T | null = null;
  let paused = false;
  let pauseReason: string | null = null;
  let running: Promise<void> | null = null;

  const run = async (): Promise<void> => {
    if (paused || pendingDoc === null) return;
    const doc = pendingDoc;
    pendingDoc = null;
    timer = null;
    const work = (async () => {
      try {
        const outcome = await options.onSave(doc);
        if (outcome === false) pause("conflict");
      } catch {
        // 保存错误由调用方状态/提示处理，自动保存不抛未捕获异常
      } finally {
        running = null;
        if (!paused && pendingDoc !== null && timer === null) schedule(pendingDoc);
      }
    })();
    running = work;
    await work;
  };

  const schedule = (doc: T): void => {
    if (paused) {
      pendingDoc = null;
      return;
    }
    pendingDoc = doc;
    if (timer) clearTimer(timer);
    timer = setTimer(() => {
      void run();
    }, delayMs);
  };

  const pause = (reason = "paused"): void => {
    paused = true;
    pauseReason = reason;
    pendingDoc = null;
    if (timer) {
      clearTimer(timer);
      timer = null;
    }
  };

  const resume = (): void => {
    paused = false;
    pauseReason = null;
  };

  const cancel = (): void => {
    pendingDoc = null;
    if (timer) {
      clearTimer(timer);
      timer = null;
    }
  };

  const flush = async (): Promise<void> => {
    if (timer) {
      clearTimer(timer);
      timer = null;
    }
    await run();
    if (running) await running;
  };

  return {
    schedule,
    pause,
    resume,
    cancel,
    flush,
    get paused() {
      return paused;
    },
    get pending() {
      return pendingDoc !== null || timer !== null;
    },
    get pauseReason() {
      return pauseReason;
    },
  };
}
