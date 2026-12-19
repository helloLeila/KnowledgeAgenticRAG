// @vitest-environment jsdom

import { beforeEach, afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../src/stores/session", () => ({
  sessionState: { accessToken: "" },
}));

// 把一个对象编码成后端 SSE 的一条事件：data: {紧凑JSON}\n\n
function encodeSSE(obj: unknown): Uint8Array {
  return new TextEncoder().encode(`data: ${JSON.stringify(obj)}\n\n`);
}

// 造一个假的 fetch Response，其 body.getReader() 按顺序吐出给定的字节块，吐完返回 done。
function makeStreamingResponse(chunks: Uint8Array[]): Response {
  let index = 0;
  const reader = {
    read: () =>
      Promise.resolve(
        index < chunks.length
          ? { value: chunks[index++], done: false }
          : { value: undefined, done: true },
      ),
    cancel: () => Promise.resolve(),
  };
  return {
    ok: true,
    status: 200,
    body: { getReader: () => reader },
  } as unknown as Response;
}

describe("openChatStream", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  // __TESTS__
  it("dispatches artifact events to the caller", async () => {
    const handlers = {
      onToken: vi.fn(),
      onSources: vi.fn(),
      onDone: vi.fn(),
      onError: vi.fn(),
      onArtifact: vi.fn(),
    };

    globalThis.fetch = vi.fn().mockResolvedValue(
      makeStreamingResponse([
        encodeSSE({
          type: "artifact",
          artifact: { kind: "date_card", version: 1, data: { title: "今天" } },
        }),
        encodeSSE({ type: "done" }),
      ]),
    );

    const { openChatStream } = await import("../src/composables/useChatStream");
    const { sessionState } = await import("../src/stores/session");
    sessionState.accessToken = "access-token";

    openChatStream("session-1", "今天几号", handlers as never);

    await vi.waitFor(() => {
      expect(handlers.onArtifact).toHaveBeenCalledWith({
        kind: "date_card",
        version: 1,
        data: { title: "今天" },
      });
    });
    expect(handlers.onDone).toHaveBeenCalled();
  });

  it("reassembles a JSON payload split across two chunks", async () => {
    const handlers = {
      onToken: vi.fn(),
      onSources: vi.fn(),
      onDone: vi.fn(),
      onError: vi.fn(),
    };

    // 把一条完整事件从中间劈成两块，模拟 JSON 跨 chunk 边界的真实情况。
    const full = `data: ${JSON.stringify({ type: "token", content: "差旅报销" })}\n\n`;
    const splitAt = 20;
    const encoder = new TextEncoder();

    globalThis.fetch = vi.fn().mockResolvedValue(
      makeStreamingResponse([
        encoder.encode(full.slice(0, splitAt)),
        encoder.encode(full.slice(splitAt)),
        encodeSSE({ type: "done" }),
      ]),
    );

    const { openChatStream } = await import("../src/composables/useChatStream");

    openChatStream("session-1", "差旅报销", handlers as never);

    await vi.waitFor(() => {
      expect(handlers.onToken).toHaveBeenCalledWith("差旅报销");
    });
    expect(handlers.onError).not.toHaveBeenCalled();
  });

  it("dispatches retrieval_debug, approval_required, reset, and supports openResumeStream", async () => {
    const handlers = {
      onToken: vi.fn(),
      onSources: vi.fn(),
      onRetrievalDebug: vi.fn(),
      onApprovalRequired: vi.fn(),
      onReset: vi.fn(),
      onDone: vi.fn(),
      onError: vi.fn(),
    };

    const mockFetch = vi.fn().mockResolvedValue(
      makeStreamingResponse([
        encodeSSE({ type: "reset", reason: "grounding_retry" }),
        encodeSSE({
          type: "retrieval_debug",
          debug: { original_query: "劳动法", rewritten_query: "劳动法", acl_filter: 'status == "active"' },
        }),
        encodeSSE({
          type: "approval_required",
          approval_id: "apr-123",
          action_type: "travel_booking",
          summary: { from_city: "上海", to_city: "深圳" },
          message: "待确认",
        }),
        encodeSSE({ type: "done" }),
      ]),
    );
    globalThis.fetch = mockFetch;

    const { openResumeStream } = await import("../src/composables/useChatStream");
    openResumeStream(
      "session-resume-1",
      { approval_id: "apr-123", approved: true, reason: "ok" },
      handlers as never,
    );

    await vi.waitFor(() => {
      expect(handlers.onDone).toHaveBeenCalled();
    });
    expect(mockFetch).toHaveBeenCalledWith(
      expect.stringContaining("/chat/resume"),
      expect.objectContaining({ method: "POST" }),
    );
    expect(handlers.onReset).toHaveBeenCalledWith("grounding_retry");
    expect(handlers.onRetrievalDebug).toHaveBeenCalledWith(
      expect.objectContaining({ original_query: "劳动法" }),
    );
    expect(handlers.onApprovalRequired).toHaveBeenCalledWith(
      expect.objectContaining({ approval_id: "apr-123" }),
    );
  });
});
