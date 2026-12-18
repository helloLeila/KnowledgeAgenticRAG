import { getApiBaseUrl } from "../lib/api";
import { sessionState } from "../stores/session";
import type { ChatArtifact, SourceFile } from "../types";

// SSE 协议：事件之间用空行（\n\n）分隔，每行以 "data:" 开头。
// 后端 app/core/streaming.py 的 iter_sse 就是按这个格式输出紧凑 JSON。
const SSE_EVENT_DELIMITER = "\n\n";
const SSE_DATA_PREFIX = "data:";

type StreamHandlers = {
  onToken: (token: string) => void;
  onThinking?: (chunk: string) => void;
  /** 后端 LangGraph 节点级进度。step 是稳定 id（intent/retrieve/grade/...），
   * label 是给用户看的中文，state 取 running | done。
   * 在'模型还没吐 token'的几秒里，前端用这个事件驱动"步骤列表"UI。 */
  onStatus?: (step: string, label: string, state: "running" | "done") => void;
  onProgress?: (step: string, detail: string) => void;
  onTrace?: (
    step: string,
    label: string,
    state: "running" | "done",
    detail: string,
  ) => void;
  onSources: (sources: SourceFile[]) => void;
  onArtifact?: (artifact: ChatArtifact) => void;
  /** 当后端后置忠实度校验打回重写时触发，前端据此清空上一版未通过校验的草稿文本 */
  onReset?: (reason: string) => void;
  /** 当高危写操作（如商旅下单）触发 LangGraph interrupt 人工确认时回调 */
  onApprovalRequired?: (payload: {
    approval_id: string;
    action_type: string;
    summary: Record<string, unknown>;
    message: string;
  }) => void;
  onDone: () => void;
  onError: (message: string) => void;
};

/** openChatStream 的返回句柄。调用方用 close() 主动中止（底层走 AbortController）。 */
export type ChatStreamHandle = {
  close: () => void;
};

type StreamPayload = {
  type: string;
  content?: string;
  files?: SourceFile[];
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

// 把一个已解析的事件分发给对应回调。返回 true 表示流应当结束（done/error）。
function dispatchEvent(payload: StreamPayload, handlers: StreamHandlers): boolean {
  switch (payload.type) {
    case "token":
      handlers.onToken(payload.content ?? "");
      return false;
    case "thinking":
      handlers.onThinking?.(payload.content ?? "");
      return false;
    case "status":
      // step/label/state 三件套缺字段就忽略，让前端对协议升级保持兼容。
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

// 从缓冲区里拆出所有「完整」的 SSE 事件并解析为 JSON。
// 最后一段可能是被 chunk 边界截断的半条事件，原样作为 rest 留到下一块再拼。
// 这是 fetch 读流相比 EventSource 必须自己做的拆包：一条 JSON 可能跨多个 chunk。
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
      // \n\n 已标记事件完整，正常不会走到这里；保留 catch 做防御，不让单条坏数据中断整条流。
    }
  }
  return { payloads, rest };
}

export function openChatStream(
  sessionId: string,
  query: string,
  handlers: StreamHandlers,
): ChatStreamHandle {
  // AbortController 既用于用户主动中止（close），也用于组件卸载时清理。
  const controller = new AbortController();

  const run = async (): Promise<void> => {
    // 走 POST + Authorization 头：发消息是有副作用的写操作，语义上就该用 POST；
    // token 放请求头而不是 URL，避免泄露到浏览器历史和服务端访问日志。
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (sessionState.accessToken) {
      headers.Authorization = `Bearer ${sessionState.accessToken}`;
    }

    let response: Response;
    try {
      response = await fetch(`${getApiBaseUrl()}/chat/stream`, {
        method: "POST",
        headers,
        body: JSON.stringify({ session_id: sessionId, query }),
        signal: controller.signal,
      });
    } catch (error) {
      // 用户主动中止不算错误，其余网络异常才上报。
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
    // stream:true 让 TextDecoder 跨 chunk 缓存不完整的多字节序列，
    // 否则一个中文字符（UTF-8 占 3 字节）被切在 chunk 边界上会解码成乱码。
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
      // 无论正常结束、提前 break（done/error）还是被中止，都取消 reader 以关闭连接。
      await reader.cancel().catch(() => undefined);
    }
  };

  void run();

  return {
    close: () => controller.abort(),
  };
}
