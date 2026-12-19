"""聊天编排服务。

生产化升级说明：
1. 多轮短期记忆注入：每次执行前从 `HistoryService.get_recent_turns` 读取最近 6 条对话写入 `GraphState["chat_history"]`，
   使意图路由、Query Rewrite 与生成节点具备多轮指代能力；
2. 高危写操作 HITL 审批挂起与恢复：自动识别 LangGraph `__interrupt__` 挂起载荷，向前端推送 `approval_required` 事件，
   并提供 `resume_streaming_chat` 支持用户确认/取消后精确从断点续跑；
3. 客户端断连取消传播（Cancellation Propagation）：SSE 流断开或消费者提前退出时，立即 `task.cancel()` 中止后台图推理与 RPC，
   防止孤儿协程持续消耗模型 Token；
4. Trace 元数据脱敏：传入 LangGraph/LangSmith 的 metadata 统一保持最小非敏感标识（仅 `thread_id` 与角色，不含手机号/身份证/明文薪酬）。
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from functools import lru_cache
from typing import Any

from langgraph.types import Command

from app.agents.office_assistant_graph import GraphRuntimeContext, get_office_assistant_graph
from app.core.security import CurrentUser
from app.core.streaming import SSEStreamer
from app.services.followup_service import answer_contextual_followup
from app.services.history_service import get_history_service


class ChatService:
    """协调 LangGraph 执行、HITL 中断恢复、流式取消与历史持久化。"""

    def __init__(self) -> None:
        self._graph = get_office_assistant_graph()
        self._history = get_history_service()

    def _build_graph_input_state(
        self,
        *,
        session_id: str,
        query: str,
        chat_history: list[dict[str, str]],
        current_user: CurrentUser,
        client_ip: str | None,
    ) -> dict[str, object]:
        """为单轮请求构造干净的图输入状态（显式重置输出字段防跨轮串台，同时注入最近对话窗口）。"""
        return {
            "session_id": session_id,
            "query": query,
            "chat_history": chat_history,
            "current_user": current_user,
            "client_ip": client_ip,
            "intent": "",
            "confidence": 0.0,
            "candidate_intents": [],
            "routing_reason": "",
            "target_user_id": "",
            "permission_allowed": False,
            "deny_message": "",
            "retrieved_docs": [],
            "draft_answer": "",
            "structured_data": {},
            "artifacts": [],
            "travel_info": {},
            "outline": "",
            "final_answer": "",
            "sources": [],
            "citations": [],
            "retrieval_debug": None,
            "retry_count": 0,
            "relevant": False,
            "retrieval_score": 0.0,
            "grounded": False,
            "grounding_feedback": "",
        }

    def _thread_config(self, session_id: str, current_user: CurrentUser) -> dict[str, Any]:
        """组装 LangGraph thread 配置（metadata 仅保留最小 thread_id，杜绝 user_id / department / client_ip 等敏感信息外流到外部 Trace）。"""
        _ = current_user
        return {
            "configurable": {"thread_id": session_id},
            "metadata": {"thread_id": session_id},
        }

    async def _finalize_graph_output(
        self,
        *,
        state: dict[str, Any],
        session_id: str,
        title: str,
        current_user: CurrentUser,
        streamer: SSEStreamer,
    ) -> None:
        """统一处理图执行完成或 HITL 挂起后的事件推送与会话落盘。"""
        interrupts = state.get("__interrupt__")
        if interrupts:
            first_intr = interrupts[0]
            payload = getattr(first_intr, "value", first_intr)
            if not isinstance(payload, dict):
                payload = {"message": str(payload)}
            approval_id = str(payload.get("approval_id") or "apr-pending")
            action_type = str(payload.get("action_type") or "approval")
            summary = dict(payload.get("summary") or {})
            msg = str(payload.get("message") or "请确认是否继续执行该操作。")

            await streamer.push_approval(
                approval_id=approval_id,
                action_type=action_type,
                summary=summary,
                message=msg,
            )
            for ch in msg:
                await streamer.push_token(ch)
            self._history.append_turn(
                user_id=current_user.user_id,
                session_id=session_id,
                title=title,
                role="assistant",
                content=msg,
                sources=state.get("sources", []),
                artifacts=[{"kind": "approval_card", "data": payload}],
            )
            await streamer.push_done()
            return

        sources = state.get("sources", [])
        if sources:
            await streamer.push_sources(sources)

        raw_debug = state.get("retrieval_debug")
        if raw_debug is not None and hasattr(streamer, "push_retrieval_debug"):
            debug_dict = (
                raw_debug.model_dump(mode="json")
                if hasattr(raw_debug, "model_dump")
                else (dict(raw_debug) if isinstance(raw_debug, dict) else None)
            )
            if debug_dict:
                await streamer.push_retrieval_debug(debug_dict)

        artifacts = state.get("artifacts", [])
        if artifacts:
            for artifact in artifacts:
                await streamer.push_artifact(artifact)

        self._history.append_turn(
            user_id=current_user.user_id,
            session_id=session_id,
            title=title,
            role="assistant",
            content=state.get("final_answer", ""),
            sources=sources,
            artifacts=artifacts,
        )
        await streamer.push_done()

    async def run_streaming_chat(
        self,
        *,
        session_id: str,
        query: str,
        current_user: CurrentUser,
        streamer: SSEStreamer,
        client_ip: str | None = None,
    ) -> None:
        """执行图并推送流式事件。"""
        title = query[:24]
        # 先读取追加前的历史对话窗口，用于指代消解与薪酬追问解释（兼容测试中仅实现部分接口的轻量 Mock History）
        recent_turns = (
            self._history.get_recent_turns(current_user.user_id, session_id, limit=6)
            if hasattr(self._history, "get_recent_turns")
            else []
        )
        last_assistant = (
            self._history.get_last_assistant_content(current_user.user_id, session_id)
            if hasattr(self._history, "get_last_assistant_content")
            else ""
        )

        self._history.append_turn(
            user_id=current_user.user_id,
            session_id=session_id,
            title=title,
            role="user",
            content=query,
        )

        try:
            followup_answer = answer_contextual_followup(query, last_assistant)
            if followup_answer is not None:
                await streamer.push_status(step="followup", label="理解追问", state="running")
                await streamer.push_progress(step="followup", detail="结合上一轮薪酬结果解释权限脱敏")
                await streamer.push_status(step="followup", label="理解追问", state="done")
                for character in followup_answer:
                    await streamer.push_token(character)
                self._history.append_turn(
                    user_id=current_user.user_id,
                    session_id=session_id,
                    title=title,
                    role="assistant",
                    content=followup_answer,
                    sources=[],
                )
                await streamer.push_done()
                return

            state = await self._graph.ainvoke(
                self._build_graph_input_state(
                    session_id=session_id,
                    query=query,
                    chat_history=recent_turns,
                    current_user=current_user,
                    client_ip=client_ip,
                ),
                self._thread_config(session_id, current_user),
                context=GraphRuntimeContext(current_user=current_user, streamer=streamer),
            )
            await self._finalize_graph_output(
                state=state,
                session_id=session_id,
                title=title,
                current_user=current_user,
                streamer=streamer,
            )
        except asyncio.CancelledError:
            # 客户端断开 SSE 连接触发取消时直接抛出以释放底层资源
            raise
        except Exception as exc:
            await streamer.push_error(str(exc))
            await streamer.push_done()

    async def resume_streaming_chat(
        self,
        *,
        session_id: str,
        approval_id: str,
        approved: bool,
        reason: str,
        current_user: CurrentUser,
        streamer: SSEStreamer,
    ) -> None:
        """从 LangGraph interrupt() 审批挂起点恢复执行并流式推送最终结果。"""
        try:
            resume_cmd = Command(
                resume={
                    "approval_id": approval_id,
                    "approved": approved,
                    "reason": reason,
                }
            )
            state = await self._graph.ainvoke(
                resume_cmd,
                self._thread_config(session_id, current_user),
                context=GraphRuntimeContext(current_user=current_user, streamer=streamer),
            )
            await self._finalize_graph_output(
                state=state,
                session_id=session_id,
                title="审批确认",
                current_user=current_user,
                streamer=streamer,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await streamer.push_error(str(exc))
            await streamer.push_done()

    async def create_stream_generator(
        self,
        *,
        session_id: str,
        query: str,
        current_user: CurrentUser,
        client_ip: str | None = None,
    ):
        """创建带客户端断连取消传播（Cancellation Propagation）的 SSE 生成器。"""
        streamer = SSEStreamer()
        task = asyncio.create_task(
            self.run_streaming_chat(
                session_id=session_id,
                query=query,
                current_user=current_user,
                streamer=streamer,
                client_ip=client_ip,
            )
        )
        try:
            async for item in streamer.iter_sse():
                yield item
        finally:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def create_resume_stream_generator(
        self,
        *,
        session_id: str,
        approval_id: str,
        approved: bool,
        reason: str,
        current_user: CurrentUser,
    ):
        """创建用于 HITL 审批恢复的 SSE 生成器（同样具备断连取消保护）。"""
        streamer = SSEStreamer()
        task = asyncio.create_task(
            self.resume_streaming_chat(
                session_id=session_id,
                approval_id=approval_id,
                approved=approved,
                reason=reason,
                current_user=current_user,
                streamer=streamer,
            )
        )
        try:
            async for item in streamer.iter_sse():
                yield item
        finally:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task


@lru_cache
def get_chat_service() -> ChatService:
    return ChatService()
