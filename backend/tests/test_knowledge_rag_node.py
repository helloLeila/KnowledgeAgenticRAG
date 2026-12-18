"""知识检索节点与路由测试。

本测试锁定 knowledge_rag_node、grader_node 与知识接口对新旧 payload 的兼容行为：
- knowledge_rag_node 必须返回 citations、retrieval_debug 等新字段；
- 同时保留 draft_answer、sources、retrieved_docs 供旧节点使用；
- grader_node 优先从 citations 构建评估输入，缺失时回退到 sources；
- 知识接口 /search 路由返回 KnowledgeAnswerPayload。

任何对节点 state 字段或路由响应格式的调整都必须在此验证。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.models.knowledge_retrieval import CitationItem, KnowledgeAnswerPayload, RetrievalDebugTrace
from app.nodes.grader_node import grader_node
from app.nodes.knowledge_rag_node import knowledge_rag_node


def _authenticated_user():
    from app.core.security import CurrentUser

    return CurrentUser(
        user_id="test-user",
        username="test",
        name="Test User",
        role="employee",
        department="HR",
    )


class MockGradeResult:
    """GradeResult 的 mock，用于替代 grading_chain.grade_retrieval 返回值。"""

    def __init__(self, relevant: bool = True, score: float = 0.8, reason: str = "ok"):
        self.relevant = relevant
        self.score = score
        self.reason = reason


class TestKnowledgeRagNode:
    """测试知识检索节点适配新 payload。"""

    def test_passes_authenticated_user_to_retrieval_pipeline(self, monkeypatch) -> None:
        """LangGraph state 中的 current_user 必须传递给 RAG ACL。"""
        from app.core.security import CurrentUser

        user = CurrentUser(
            user_id="test-user",
            username="test",
            name="Test User",
            role="employee",
            department="HR",
        )
        captured: dict[str, object] = {}

        async def mock_pipeline(query: str, *, user: CurrentUser) -> KnowledgeAnswerPayload:
            captured["query"] = query
            captured["user"] = user
            return KnowledgeAnswerPayload()

        monkeypatch.setattr("app.nodes.knowledge_rag_node.run_retrieval_pipeline", mock_pipeline)

        asyncio.run(knowledge_rag_node({"query": "年假怎么休", "current_user": user}))

        assert captured == {"query": "年假怎么休", "user": user}

    def test_rejects_missing_authenticated_user(self) -> None:
        """缺少身份时不能以开放策略继续检索。"""
        with pytest.raises(PermissionError, match="需要有效的登录用户身份"):
            asyncio.run(knowledge_rag_node({"query": "年假怎么休"}))

    def test_returns_new_payload_fields(self) -> None:
        """knowledge_rag_node 必须返回 citations 与 retrieval_debug。"""
        state = {"query": "测试查询", "current_user": _authenticated_user()}
        result = asyncio.run(knowledge_rag_node(state))
        assert "citations" in result
        assert "retrieval_debug" in result
        assert isinstance(result["citations"], list)
        assert isinstance(result["retrieval_debug"], RetrievalDebugTrace)

    def test_returns_legacy_fields(self) -> None:
        """knowledge_rag_node 必须保留 draft_answer / sources / retrieved_docs。"""
        state = {"query": "测试查询", "current_user": _authenticated_user()}
        result = asyncio.run(knowledge_rag_node(state))
        assert "draft_answer" in result
        assert "sources" in result
        assert "retrieved_docs" in result
        assert isinstance(result["sources"], list)
        assert isinstance(result["retrieved_docs"], list)

    def test_citations_match_sources_length(self) -> None:
        """citations 与 sources 长度应一致（同源不同格式）。"""
        state = {"query": "测试查询", "current_user": _authenticated_user()}
        result = asyncio.run(knowledge_rag_node(state))
        assert len(result["citations"]) == len(result["sources"])

    def test_citations_items_are_typed(self) -> None:
        """citations 列表中的元素应为 CitationItem 类型。"""
        state = {"query": "测试查询", "current_user": _authenticated_user()}
        result = asyncio.run(knowledge_rag_node(state))
        for c in result["citations"]:
            assert isinstance(c, CitationItem)

    def test_preserves_full_content_and_real_page_num_without_blocking_draft_llm(self, monkeypatch) -> None:
        """回归：knowledge_rag_node 应传 generate_answer=False，且保留完整 content 与真实页码。"""
        full_text = "跨页表格完整正文：" + ("差旅住宿标准一线城市600元；" * 30)  # > 180 字
        captured_kwargs: dict[str, object] = {}

        async def mock_pipeline(query: str, *, user, generate_answer: bool = True) -> KnowledgeAnswerPayload:
            captured_kwargs["generate_answer"] = generate_answer
            return KnowledgeAnswerPayload(
                answer="",
                citations=[
                    CitationItem(
                        doc_id="doc-full",
                        chunk_id="doc-full-c2",
                        source_file="差旅手册.pdf",
                        section_path="第三章 住宿标准",
                        snippet=full_text[:180],
                    )
                ],
                retrieval_debug=RetrievalDebugTrace(
                    original_query=query,
                    reranked_top=[
                        {
                            "doc_id": "doc-full",
                            "chunk_id": "doc-full-c2",
                            "source_file": "差旅手册.pdf",
                            "section_path": "第三章 住宿标准",
                            "page_num": 7,
                            "department": "Finance",
                            "score": 0.91,
                            "snippet": full_text[:180],
                            "content": full_text,
                        }
                    ],
                ),
            )

        monkeypatch.setattr("app.nodes.knowledge_rag_node.run_retrieval_pipeline", mock_pipeline)
        out = asyncio.run(knowledge_rag_node({"query": "住宿标准", "current_user": _authenticated_user()}))

        assert captured_kwargs["generate_answer"] is False
        assert out["sources"][0]["content"] == full_text
        assert len(out["sources"][0]["content"]) > 180
        assert out["sources"][0]["page_num"] == 7
        assert out["sources"][0]["score"] == 0.91
        assert out["retrieved_docs"][0].page_content == full_text


class TestGraderNode:
    """测试评估节点对 citations 与 sources 的兼容读取。"""

    def test_reads_from_citations_when_available(self, monkeypatch) -> None:
        """state 中存在 citations 时，grader_node 应从 citations 构建 documents。"""
        captured: list[list[dict[str, Any]]] = []

        async def mock_grade(q: str, docs: list[dict[str, Any]]) -> MockGradeResult:
            captured.append(docs)
            return MockGradeResult()

        monkeypatch.setattr("app.nodes.grader_node.grade_retrieval", mock_grade)

        state = {
            "query": "测试",
            "citations": [
                CitationItem(doc_id="d1", source_file="a.txt", snippet="内容A"),
                CitationItem(doc_id="d2", source_file="b.txt", snippet="内容B"),
            ],
            "sources": [],  # 即使 sources 为空，也应优先读 citations
        }
        result = asyncio.run(grader_node(state))
        assert len(captured) == 1
        docs = captured[0]
        assert len(docs) == 2
        assert docs[0]["source_file"] == "a.txt"
        assert docs[0]["content"] == "内容A"
        assert "relevant" in result

    def test_fallback_to_sources_when_no_citations(self, monkeypatch) -> None:
        """state 中无 citations 时，grader_node 应回退到 sources 构建 documents。"""
        captured: list[list[dict[str, Any]]] = []

        async def mock_grade(q: str, docs: list[dict[str, Any]]) -> MockGradeResult:
            captured.append(docs)
            return MockGradeResult()

        monkeypatch.setattr("app.nodes.grader_node.grade_retrieval", mock_grade)

        state = {
            "query": "测试",
            "sources": [
                {
                    "source_file": "旧文件.txt",
                    "page_num": 3,
                    "snippet": "旧内容",
                    "score": 0.5,
                }
            ],
        }
        result = asyncio.run(grader_node(state))
        assert len(captured) == 1
        docs = captured[0]
        assert len(docs) == 1
        assert docs[0]["source_file"] == "旧文件.txt"
        assert docs[0]["page_num"] == 3
        assert docs[0]["content"] == "旧内容"
        assert docs[0]["score"] == 0.5
        assert "relevant" in result

    def test_empty_both_returns_grading_result(self, monkeypatch) -> None:
        """citations 与 sources 均为空时，grade_retrieval 应收到空列表。"""
        captured: list[list[dict[str, Any]]] = []

        async def mock_grade(q: str, docs: list[dict[str, Any]]) -> MockGradeResult:
            captured.append(docs)
            return MockGradeResult(relevant=False, score=0.0, reason="无文档")

        monkeypatch.setattr("app.nodes.grader_node.grade_retrieval", mock_grade)

        state = {"query": "测试"}
        result = asyncio.run(grader_node(state))
        assert len(captured) == 1
        assert captured[0] == []
        assert result["relevant"] is False
        assert result["retrieval_score"] == 0.0


class TestRouteAfterGrade:
    """测试评估后路由决策。"""

    def test_routes_to_generate_when_relevant(self) -> None:
        """relevant 为 True 时路由到 generate_node。"""
        from app.nodes.grader_node import route_after_grade

        assert route_after_grade({"relevant": True}) == "generate_node"

    def test_routes_to_web_search_when_not_relevant(self) -> None:
        """relevant 为 False 时路由到 web_search_node。"""
        from app.nodes.grader_node import route_after_grade

        assert route_after_grade({"relevant": False}) == "web_search_node"


class TestKnowledgeSearchRoute:
    """测试知识库检索路由 /search。"""

    def test_search_route_returns_payload(self) -> None:
        """/knowledge/search 应返回 KnowledgeAnswerPayload 类型。"""
        from fastapi.testclient import TestClient
        from app.api.deps import get_current_user
        from app.core.security import CurrentUser
        from app.main import app

        def mock_get_current_user() -> CurrentUser:
            return CurrentUser(
                user_id="test-user",
                username="test",
                name="Test User",
                role="employee",
                department="HR",
            )

        app.dependency_overrides[get_current_user] = mock_get_current_user
        try:
            client = TestClient(app)
            response = client.post("/api/knowledge/search", data={"query": "年假怎么休"})
            assert response.status_code == 200
            payload = response.json()
            assert "answer" in payload
            assert "citations" in payload
            assert "retrieval_debug" in payload
        finally:
            del app.dependency_overrides[get_current_user]
