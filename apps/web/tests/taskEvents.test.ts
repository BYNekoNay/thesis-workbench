import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { TASK_EVENT_TYPES, type TaskEventSourceLike, watchTaskEvents } from "../lib/taskEvents";
import type { TaskDetail } from "../lib/types";
import { workbench } from "../lib/workbench";

class FakeEventSource implements TaskEventSourceLike {
  readonly url: string;
  onerror: ((event: Event) => void) | null = null;
  closed = false;
  private readonly listeners = new Map<string, Array<(event: Event) => void>>();

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(type: string, listener: (event: Event) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  emit(type: string): void {
    const event = { type } as Event;
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }

  listenerTypes(): string[] {
    return [...this.listeners.keys()].sort();
  }

  close(): void {
    this.closed = true;
  }
}

describe("Task SSE event subscription", () => {
  it("subscribes to every named event declared by the backend schema", () => {
    const schemaUrl = new URL(
      "../../../packages/contracts/schemas/agent-event.schema.json",
      import.meta.url,
    );
    const schema = JSON.parse(readFileSync(schemaUrl, "utf-8")) as {
      properties: { type: { enum: string[] } };
    };
    expect([...TASK_EVENT_TYPES]).toEqual(schema.properties.type.enum);
  });

  it("reloads task detail when a named status change event arrives", async () => {
    const sources: FakeEventSource[] = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      json: async () => ({
        task: { id: "task-1", status: "completed" },
        steps: [],
        artifacts: [],
        confirmations: [],
        pending_confirmation: null,
      }),
    } as unknown as Response);

    let detail: TaskDetail | null = null;
    const close = watchTaskEvents(
      "task-1",
      async (taskId) => {
        detail = await workbench.task(taskId);
      },
      {
        baseUrl: "http://api.test",
        createEventSource: (url) => {
          const source = new FakeEventSource(url);
          sources.push(source);
          return source;
        },
      },
    );

    try {
      const source = sources[0];
      expect(source).toBeDefined();
      if (!source) throw new Error("EventSource 未创建");
      expect(source.url).toBe("http://api.test/api/v1/tasks/task-1/events");
      expect(source.listenerTypes()).toEqual([...TASK_EVENT_TYPES].sort());

      source.emit("task.status_changed");

      await vi.waitFor(() => {
        expect(detail).not.toBeNull();
        expect((detail as TaskDetail | null)?.task.status).toBe("completed");
      });
      expect(String(fetchSpy.mock.calls[0]?.[0])).toContain("/api/v1/tasks/task-1");

      close();
      expect(source.closed).toBe(true);
    } finally {
      close();
      fetchSpy.mockRestore();
    }
  });

  it("keeps the stream alive on EventSource error and closes only via returned close()", () => {
    const sources: FakeEventSource[] = [];
    const close = watchTaskEvents("task-1", () => {}, {
      createEventSource: (url) => {
        const source = new FakeEventSource(url);
        sources.push(source);
        return source;
      },
    });
    const source = sources[0];
    expect(source).toBeDefined();
    if (!source) throw new Error("EventSource 未创建");
    source.onerror?.({} as Event);
    expect(source.closed).toBe(false);
    close();
    expect(source.closed).toBe(true);
  });

  it("uses a short-lived ticket for EventSource and stops reconnecting on 401", async () => {
    const previous = process.env.NEXT_PUBLIC_TSW_API_TOKEN;
    process.env.NEXT_PUBLIC_TSW_API_TOKEN = "secret-token";
    const sources: FakeEventSource[] = [];
    let ticketCalls = 0;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      if (String(url).endsWith("/events-ticket")) {
        ticketCalls += 1;
        if (ticketCalls === 1) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              ticket: "t-1",
              expires_in: 300,
              url: "/api/v1/tasks/task-1/events?ticket=t-1",
            }),
          } as unknown as Response;
        }
        return {
          ok: false,
          status: 401,
          json: async () => ({
            error: { code: "authentication_required", message: "需要有效鉴权" },
          }),
        } as unknown as Response;
      }
      throw new Error(`unexpected fetch ${String(url)}`);
    });
    const authErrors: string[] = [];
    const close = watchTaskEvents("task-1", () => {}, {
      baseUrl: "http://api.test",
      createEventSource: (url) => {
        const source = new FakeEventSource(url);
        sources.push(source);
        return source;
      },
      onAuthError: (message) => authErrors.push(message),
    });
    try {
      await vi.waitFor(() => expect(sources).toHaveLength(1));
      expect(sources[0]?.url).toBe("http://api.test/api/v1/tasks/task-1/events?ticket=t-1");
      sources[0]?.onerror?.({} as Event);
      await vi.waitFor(() => expect(sources[0]?.closed).toBe(true));
      expect(authErrors[0]).toContain("鉴权");
      expect(authErrors[0]).toContain("已停止重连");
    } finally {
      close();
      process.env.NEXT_PUBLIC_TSW_API_TOKEN = previous;
      fetchSpy.mockRestore();
    }
  });

  it("does not create EventSource and reports auth error when ticket fetch is rejected", async () => {
    const previous = process.env.NEXT_PUBLIC_TSW_API_TOKEN;
    process.env.NEXT_PUBLIC_TSW_API_TOKEN = "bad-token";
    const sources: FakeEventSource[] = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 403,
      json: async () => ({
        error: { code: "authentication_required", message: "需要有效鉴权" },
      }),
    } as unknown as Response);
    const authErrors: string[] = [];
    const close = watchTaskEvents("task-1", () => {}, {
      baseUrl: "http://api.test",
      createEventSource: (url) => {
        const source = new FakeEventSource(url);
        sources.push(source);
        return source;
      },
      onAuthError: (message) => authErrors.push(message),
    });
    try {
      await vi.waitFor(() => expect(authErrors).toHaveLength(1));
      expect(sources).toHaveLength(0);
    } finally {
      close();
      process.env.NEXT_PUBLIC_TSW_API_TOKEN = previous;
      fetchSpy.mockRestore();
    }
  });
});
