import { getApiBaseUrl } from "../lib/api";
import { sessionState } from "../stores/session";
import type { ChatArtifact, RetrievalDebugTrace, SourceFile } from "../types";

// SSE 协议：事件之间用空行（\n\n）分隔，每行以 "data:" 开头。
const SSE_EVENT_DELIMITER = "\n\n";
const SSE_DATA_PREFIX = "data:";

export type StreamHandlers = {
  onToken: (token: string) => void;
  onThinking?: (chunk: string) => void;
  onStatus?: (step: string, label: string, state: "running" | "done") => void;
  onProgress?: (step: string, detail: string) => void;
  onTrace?: (
    step: string,
    label: string,
    state: "running" | "done",
    detail: string,
  ) => void;
  onSources: (sources: SourceFile[]) => void;
  /** 接收后端两阶段检索链路透视数据（Dense / Okapi BM25 / RRF / Rerank / ACL 表达式） */
  onRetrievalDebug?: (debug: RetrievalDebugTrace) => void;
  onArtifact?: (artifact: ChatArtifact) => void;
  /** 后置忠实度核验（hallucination_check_node）打回重写前清空草稿气泡 */
  onReset?: (reason: string) => void;
  /** LangGraph interrupt() 挂起等待人工审批确认（如商旅下单） */
  onApprovalRequired?: (payload: {
    approval_id: string;
    action_type: string;
    summary: Record<string, unknown>;
    message: string;
  }) => void;
  onDone: () => void;
  onError: (message: string) => void;
};

export type ChatStreamHandle = {
  close: () => void;
};

type StreamPayload = {
  type: string;
  content?: string;
  files?: SourceFile[];
  debug?: RetrievalDebugTrace;
  message?: string;
  artifact?: ChatArtifact;
  step?: string;
  label?: string;
  state?: "running" | "done";
  detail?: string;
  reason?: string;
  approval_id?: string;
  action_type?: string;
  summary?: Record<string, unknown>;
};

function dispatchEvent(payload: StreamPayload, handlers: StreamHandlers): boolean {
  switch (payload.type) {
    case "token":
      handlers.onToken(payload.content ?? "");
      return false;
    case "thinking":
      handlers.onThinking?.(payload.content ?? "");
      return false;
    case "status":
      if (payload.step && payload.label && payload.state) {
        handlers.onStatus?.(payload.step, payload.label, payload.state);
      }
      return false;
    case "progress":
      if (payload.step && payload.detail) {
        handlers.onProgress?.(payload.step, payload.detail);
      }
      return false;
    case "trace":
      if (payload.step && payload.label && payload.state) {
        handlers.onTrace?.(payload.step, payload.label, payload.state, payload.detail ?? "");
      }
      return false;
    case "source":
      handlers.onSources(payload.files ?? []);
      return false;
    case "retrieval_debug":
      if (payload.debug) {
        handlers.onRetrievalDebug?.(payload.debug);
      }
      return false;
    case "artifact":
      if (payload.artifact) {
        handlers.onArtifact?.(payload.artifact);
      }
      return false;
    case "reset":
      handlers.onReset?.(payload.reason ?? "");
      return false;
    case "approval_required":
      if (payload.approval_id) {
        handlers.onApprovalRequired?.({
          approval_id: payload.approval_id,
          action_type: payload.action_type ?? "approval",
          summary: payload.summary ?? {},
          message: payload.message ?? "",
        });
      }
      return false;
    case "done":
      handlers.onDone();
      return true;
    case "error":
      handlers.onError(payload.message ?? "流式请求失败");
      return true;
    default:
      return false;
  }
}

function drainEvents(buffer: string): { payloads: StreamPayload[]; rest: string } {
  const segments = buffer.split(SSE_EVENT_DELIMITER);
  const rest = segments.pop() ?? "";
  const payloads: StreamPayload[] = [];
  for (const segment of segments) {
    const line = segment.trim();
    if (!line.startsWith(SSE_DATA_PREFIX)) {
      continue;
    }
    const json = line.slice(SSE_DATA_PREFIX.length).trim();
    if (!json) {
      continue;
    }
    try {
      payloads.push(JSON.parse(json) as StreamPayload);
    } catch {
      // 忽略单条损坏帧，避免打断整条 SSE 流
    }
  }
  return { payloads, rest };
}

function startPostSseStream(
  endpointPath: string,
  bodyPayload: Record<string, unknown>,
  handlers: StreamHandlers,
): ChatStreamHandle {
  const controller = new AbortController();

  const run = async (): Promise<void> => {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (sessionState.accessToken) {
      headers.Authorization = `Bearer ${sessionState.accessToken}`;
    }

    let response: Response;
    try {
      response = await fetch(`${getApiBaseUrl()}${endpointPath}`, {
        method: "POST",
        headers,
        body: JSON.stringify(bodyPayload),
        signal: controller.signal,
      });
    } catch (error) {
      if ((error as Error).name !== "AbortError") {
        handlers.onError("连接中断，请稍后重试。");
      }
      return;
    }

    if (!response.ok || !response.body) {
      handlers.onError(`请求失败（${response.status}）`);
      return;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        const { payloads, rest } = drainEvents(buffer);
        buffer = rest;
        let finished = false;
        for (const payload of payloads) {
          if (dispatchEvent(payload, handlers)) {
            finished = true;
            break;
          }
        }
        if (finished) {
          break;
        }
      }
    } catch (error) {
      if ((error as Error).name !== "AbortError") {
        handlers.onError("连接中断，请稍后重试。");
      }
    } finally {
      await reader.cancel().catch(() => undefined);
    }
  };

  void run();

  return {
    close: () => controller.abort(),
  };
}

export function openChatStream(
  sessionId: string,
  query: string,
  handlers: StreamHandlers,
): ChatStreamHandle {
  return startPostSseStream("/chat/stream", { session_id: sessionId, query }, handlers);
}

/** 从 LangGraph interrupt() 审批挂起点恢复执行并继续读取 SSE 流（调用 POST /api/chat/resume） */
export function openResumeStream(
  sessionId: string,
  decision: { approval_id: string; approved: boolean; reason?: string },
  handlers: StreamHandlers,
): ChatStreamHandle {
  return startPostSseStream(
    "/chat/resume",
    {
      session_id: sessionId,
      approval_id: decision.approval_id,
      approved: decision.approved,
      reason: decision.reason ?? "",
    },
    handlers,
  );
}
