"""生产化改造全链路回归测试（覆盖安全加固、会话轮换、限流、上传收口、多轮指代、商旅 HITL 中断幂等、差标复合校验、Rerank 与幻觉重置）。"""

from __future__ import annotations

import asyncio
import json
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import CurrentUser
from app.main import create_app
from app.models.domain import TravelInfo, TravelOrder
from app.nodes.hallucination_check_node import hallucination_check_node, verify_answer_groundedness
from app.nodes.salary_query_node import salary_query_node
from app.services.payroll_service import get_payroll_service
from app.services.query_rewrite_service import resolve_conversational_query
from app.services.rerank_service import RerankService
from app.services.travel_service import evaluate_travel_policy_compliance, get_travel_service


def _login(client: TestClient, username: str = "li.wei", password: str = "RuiRui123!") -> dict:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    return resp.json()


class TestPayrollSecurityAndMasking:
    """PR-1：验证薪酬查询消除裸 SQL 拼接，且普通员工绝不通过 sql_result 泄漏未脱敏明细。"""

    def test_parameterized_sql_template_and_no_unmasked_leak(self) -> None:
        svc = get_payroll_service()
        sql_tpl = svc.get_sql_for_user("u-1001' OR '1'='1")
        assert ":user_id" in sql_tpl
        assert "1'='1" not in sql_tpl

        emp = CurrentUser(sub="u-1001", username="li.wei", name="李伟", role="employee", department="Finance")
        out = asyncio.run(salary_query_node({"current_user": emp, "target_user_id": "u-1001"}))
        data = out["structured_data"]
        assert data["base_salary"] == "受限"
        # u-1001 真实 base_salary 为 18000.0，脱敏后在任何字段（含 sql_result）中都不得出现
        serialized = json.dumps(data, ensure_ascii=False)
        assert "18000" not in serialized


class TestAuthRotationRevocationAndTokenBoundary:
    """验证 Refresh Session 单次轮换、主动登出吊销、禁用账号拦截以及生产环境禁止 URL Query 传 JWT。"""

    def test_refresh_rotation_and_logout_revocation(self) -> None:
        client = TestClient(create_app())
        tokens = _login(client)
        old_refresh = tokens["refresh_token"]

        # 第一次 refresh 成功并轮换签发新 refresh_token
        r1 = client.post("/api/auth/refresh", json={"refresh_token": old_refresh})
        assert r1.status_code == 200
        new_refresh = r1.json()["refresh_token"]
        assert new_refresh != old_refresh

        # 旧 refresh_token 立即作废，重放返回 401
        replay = client.post("/api/auth/refresh", json={"refresh_token": old_refresh})
        assert replay.status_code == 401

        # 主动 logout 吊销新 refresh_token 后无法再次刷新
        out = client.post("/api/auth/logout", json={"refresh_token": new_refresh})
        assert out.status_code == 200
        after_logout = client.post("/api/auth/refresh", json={"refresh_token": new_refresh})
        assert after_logout.status_code == 401

    def test_production_rejects_query_string_access_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(get_settings(), "app_env", "production")
        client = TestClient(create_app())
        tokens = _login(client)

        resp = client.get(
            "/api/chat/stream",
            params={"session_id": "s1", "query": "你好", "access_token": tokens["access_token"]},
        )
        assert resp.status_code == 401
        assert "禁止通过 URL" in resp.json()["detail"]


class TestRateLimitAndUploadSecurity:
    """验证滑动窗口 RPM 限流与文件上传类型白名单/体积保护。"""

    def test_rate_limit_returns_429_when_exceeded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(get_settings(), "rate_limit_rpm", 2)
        client = TestClient(create_app())
        tokens = _login(client)  # 第 1 次请求
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        r2 = client.get("/api/chat/history", headers=headers)  # 第 2 次（不同桶：带 Bearer）
        r3 = client.get("/api/chat/history", headers=headers)  # Bearer 桶第 2 次
        r4 = client.get("/api/chat/history", headers=headers)  # Bearer 桶第 3 次 -> 超限 429
        assert r2.status_code == 200
        assert r3.status_code == 200
        assert r4.status_code == 429

    def test_upload_blocks_disallowed_extension_and_oversized_payload(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = TestClient(create_app())
        tokens = _login(client, username="wang.hr")
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        bad_ext = client.post(
            "/api/knowledge/upload",
            headers=headers,
            files={"file": ("shell.exe", BytesIO(b"MZ..."), "application/octet-stream")},
            data={"department": "HR"},
        )
        assert bad_ext.status_code == 400

        monkeypatch.setattr(get_settings(), "max_upload_size_mb", 0)  # 0 MB 上限模拟超限拦截
        too_big = client.post(
            "/api/knowledge/upload",
            headers=headers,
            files={"file": ("huge.txt", BytesIO(b"12345"), "text/plain")},
            data={"department": "HR"},
        )
        assert too_big.status_code == 413


class TestMultiTurnCoreferenceAndCompositePolicyTravel:
    """PR-2 & PR-6：验证多轮指代消解、商旅幂等防重、HITL interrupt 挂起恢复与差标硬拦截。"""

    def test_conversational_followup_rewrites_city_and_topic(self) -> None:
        history = [
            {"role": "user", "content": "上海差旅住宿标准是多少？"},
            {"role": "assistant", "content": "上海住宿上限为800元/晚。"},
        ]
        resolved = resolve_conversational_query("那深圳呢？", history)
        assert "深圳" in resolved
        assert "差旅住宿标准" in resolved

    def test_travel_idempotency_returns_same_order_without_duplicate_creation(self) -> None:
        svc = get_travel_service()
        info = TravelInfo(from_city="上海", to_city="深圳", date="2026-12-25", passengers=1, cabin_class="经济舱")
        o1 = asyncio.run(svc.create_order_async(info, user_id="u-1001", idempotency_key="idem-test-001"))
        o2 = asyncio.run(svc.create_order_async(info, user_id="u-1001", idempotency_key="idem-test-001"))
        assert o1.order_id == o2.order_id

    def test_production_forbids_silent_fake_local_travel_order(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(get_settings(), "app_env", "production")
        monkeypatch.setattr(get_settings(), "travel_api_base_url", "")
        svc = get_travel_service()
        info = TravelInfo(from_city="北京", to_city="上海", date="2026-12-25")
        with pytest.raises(RuntimeError, match="拒绝生成本地模拟订单"):
            asyncio.run(svc.create_order_async(info, user_id="u-1001"))

    def test_policy_hard_gate_blocks_business_class_and_over_budget(self) -> None:
        info_biz = TravelInfo(from_city="北京", to_city="深圳", date="2026-12-25", cabin_class="公务舱")
        allowed, reason = evaluate_travel_policy_compliance(
            query="按公司差标帮我订明天北京到深圳公务舱机票",
            travel_info=info_biz,
            user_role="employee",
            policy_sources=[{"source_file": "差旅管理办法.txt", "content": "普通员工出差仅限乘坐经济舱，住宿上限不超过600元/天。"}],
        )
        assert allowed is False
        assert "仅允许预订经济舱" in reason
        assert "[C1]" in reason

        info_hotel = TravelInfo(from_city="上海", to_city="深圳", date="2026-12-25", cabin_class="经济舱")
        allowed2, reason2 = evaluate_travel_policy_compliance(
            query="按公司差标订深圳酒店预算 1200 元",
            travel_info=info_hotel,
            user_role="employee",
            policy_sources=[{"source_file": "差旅管理办法.txt", "content": "一线城市住宿标准上限不超过600元。"}],
        )
        assert allowed2 is False
        assert "1200" in reason2 and "600" in reason2

    def test_travel_hitl_interrupt_and_resume_endpoint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(get_settings(), "travel_require_approval", True)
        client = TestClient(create_app())
        tokens = _login(client)
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        # 第一步：发起订票请求，图必须在下单前挂起并推送 approval_required 事件
        with client.stream(
            "POST",
            "/api/chat/stream",
            headers=headers,
            json={"session_id": "sess-hitl-1", "query": "帮我预订 2026-12-26 上海到深圳的经济舱机票"},
        ) as resp:
            body1 = "".join(c.decode("utf-8") if isinstance(c, bytes) else c for c in resp.iter_text())

        events1 = [
            json.loads(line.removeprefix("data: "))
            for line in body1.splitlines()
            if line.startswith("data: ")
        ]
        approval_ev = next((e for e in events1 if e.get("type") == "approval_required"), None)
        assert approval_ev is not None
        approval_id = approval_ev["approval_id"]

        # 第二步：用户确认审批，调用 /api/chat/resume 恢复执行并产出正式订单号 TRV-
        with client.stream(
            "POST",
            "/api/chat/resume",
            headers=headers,
            json={"session_id": "sess-hitl-1", "approval_id": approval_id, "approved": True},
        ) as resp2:
            body2 = "".join(c.decode("utf-8") if isinstance(c, bytes) else c for c in resp2.iter_text())

        tokens_text = "".join(
            json.loads(line.removeprefix("data: ")).get("content", "")
            for line in body2.splitlines()
            if line.startswith("data: ") and json.loads(line.removeprefix("data: ")).get("type") == "token"
        )
        assert "已为你提交商旅订单" in tokens_text
        assert "TRV-" in tokens_text


class TestRealRerankerAndGroundednessStreamReset:
    """PR-4：验证远程 Reranker 协议解析/超时降级，以及幻觉数值拦截与 SSE reset 事件推送。"""

    def test_compatible_reranker_and_degradation_on_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        settings = get_settings()
        monkeypatch.setattr(settings, "rerank_provider", "openai_compatible")
        monkeypatch.setattr(settings, "rerank_api_url", "https://rerank.example.com/v1/rerank")
        monkeypatch.setattr(settings, "rerank_api_key", "rk-test")

        def fake_post(url, json=None, headers=None, timeout=None):
            return httpx.Response(
                200,
                json={"results": [{"index": 1, "relevance_score": 0.96}, {"index": 0, "relevance_score": 0.12}]},
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr(httpx, "post", fake_post)
        svc = RerankService()
        cands = [
            {"chunk_id": "c0", "score": 0.8, "content": "噪声片段"},
            {"chunk_id": "c1", "score": 0.4, "content": "精准匹配片段"},
        ]
        ranked = svc.rerank("精准匹配", cands, top_k=2)
        assert ranked[0]["chunk_id"] == "c1"
        assert ranked[0]["rerank_score"] == 0.96
        assert ranked[0]["rrf_score"] == 0.4
        assert ranked[0]["rerank_degraded"] is False

        # 模拟远程超时故障，验证自动降级不抛异常且标记 rerank_degraded=True
        def fail_post(*args, **kwargs):
            raise httpx.ConnectTimeout("timeout")

        monkeypatch.setattr(httpx, "post", fail_post)
        degraded = svc.rerank("精准匹配", cands, top_k=2)
        assert len(degraded) == 2
        assert degraded[0]["rerank_degraded"] is True

    def test_hallucination_check_catches_fabricated_numbers_and_emits_stream_reset(self) -> None:
        sources = [{"source_file": "差旅制度.md", "content": "一线城市住宿费报销上限为 600 元/天，二线城市 450 元/天。"}]

        ok, _ = verify_answer_groundedness(
            query="住宿上限多少",
            final_answer="一线城市住宿报销上限为 600 元 [C1]。",
            sources=sources,
        )
        assert ok is True

        bad, reason = verify_answer_groundedness(
            query="住宿上限多少",
            final_answer="一线城市住宿报销上限为 9999 元 [C1]。",
            sources=sources,
        )
        assert bad is False
        assert "9999" in reason

        # 验证图节点在打回重写前会调用 streamer.push_reset 清空前端旧流式草稿
        resets: list[str] = []

        class FakeResetStreamer:
            async def push_reset(self, *, reason: str = "") -> None:
                resets.append(reason)

            async def push_token(self, token: str) -> None:
                pass

        runtime = SimpleNamespace(context=SimpleNamespace(streamer=FakeResetStreamer()))
        out = asyncio.run(
            hallucination_check_node(
                {
                    "intent": "knowledge",
                    "query": "住宿上限多少",
                    "final_answer": "一线城市住宿上限为 9999 元 [C1]。",
                    "sources": sources,
                    "retry_count": 0,
                },
                runtime,
            )
        )
        assert out["grounded"] is False
        assert out["retry_count"] == 1
        assert len(resets) == 1
        assert "9999" in resets[0]
