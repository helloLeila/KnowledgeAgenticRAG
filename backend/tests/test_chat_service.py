"""聊天服务测试。"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.core.security import CurrentUser
from app.core.streaming import SSEStreamer
from app.services.chat_service import ChatService


def test_run_streaming_chat_passes_thread_metadata_and_preserves_response_flow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = "session-trace-test"
    current_user = CurrentUser(
        user_id="user-trace-test",
        username="trace-test",
        name="Trace Test",
        role="employee",
        department="Finance",
    )
    graph = type("Graph", (), {})()
    graph.ainvoke = AsyncMock(
        return_value={
            "final_answer": "A test response.",
            "sources": [{"title": "Policy"}],
            "artifacts": [{"kind": "test_card"}],
        }
    )

    history_calls: list[dict[str, object]] = []

    class InMemoryHistory:
        def append_turn(self, **kwargs: object) -> None:
            history_calls.append(kwargs)

        def get_last_assistant_content(self, user_id: str, session_id: str) -> str:
            return ""

    service = ChatService.__new__(ChatService)
    service._graph = graph
    service._history = InMemoryHistory()
    monkeypatch.setattr("app.services.chat_service.answer_contextual_followup", lambda *_: None)
    streamer = SSEStreamer()

    asyncio.run(
        service.run_streaming_chat(
            session_id=session_id,
            query="Summarize the policy",
            current_user=current_user,
            streamer=streamer,
            client_ip="203.0.113.10",
        )
    )

    graph_config = graph.ainvoke.await_args.args[1]
    assert graph_config["configurable"]["thread_id"] == session_id
    assert graph_config["metadata"]["thread_id"] == session_id
    assert graph_config["metadata"] == {"thread_id": session_id}
    assert not {"user_id", "department", "client_ip"} & graph_config["metadata"].keys()

    graph_input = graph.ainvoke.await_args.args[0]
    assert graph_input["session_id"] == session_id
    assert graph_input["query"] == "Summarize the policy"
    assert graph_input["client_ip"] == "203.0.113.10"
    assert graph_input["current_user"] == current_user

    assert [call["role"] for call in history_calls] == ["user", "assistant"]
    assert history_calls[0]["content"] == "Summarize the policy"
    assert history_calls[1]["content"] == "A test response."
    assert history_calls[1]["sources"] == [{"title": "Policy"}]
    assert history_calls[1]["artifacts"] == [{"kind": "test_card"}]

    async def collect_events() -> list[dict[str, object]]:
        return [json.loads(item.removeprefix("data: ")) async for item in streamer.iter_sse()]

    events = asyncio.run(collect_events())
    assert [event["type"] for event in events] == ["source", "artifact", "done"]
    assert events[0]["files"] == [{"title": "Policy"}]
    assert events[1]["artifact"] == {"kind": "test_card"}
