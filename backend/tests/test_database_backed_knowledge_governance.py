"""关系型数据库持久化、零窗口权限版本治理、检索安全审计入库与异步入库队列端到端测试。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.knowledge_repository import get_knowledge_repository


def _login(client: TestClient, username: str, password: str = "RuiRui123!") -> str:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])


def test_relational_persistence_async_upload_chunk_inspection_governance_and_audit() -> None:
    """完整验证：
    1. `POST /api/knowledge/upload` (`async_mode=true`) 创建数据库异步任务并后台完成 Parent-Child 表格切块入库；
    2. `GET /api/knowledge/{doc_id}/chunks` 从数据库 `knowledge_chunks` 读取保留了表头的父子分块；
    3. `PATCH /api/knowledge/{doc_id}/governance` 执行 `sync_pending` 零窗口权限收紧（public -> private），普通员工立即不可见；
    4. 越权查询自动将 `blocked_doc_ids` 与脱敏查询持久化进数据库 `retrieval_audit_logs`，可通过 `/api/knowledge/audit-logs` 审计；
    5. `GET /api/health/ready` 返回完整数据库、向量库、缓存与 Checkpointer 就绪状态。
    """
    app = create_app()
    client = TestClient(app)

    # HR 管理员（wang.hr，HR 部门 hr_admin）与普通财务员工（li.wei，Finance 部门 employee）
    admin_token = _login(client, "wang.hr")
    emp_token = _login(client, "li.wei")

    md_content = (
        "# 薪酬职级与补贴专项表\n\n"
        "表1：2026职级专项补贴标准\n"
        "| 职级序列 | 通讯补贴(元/月) | 交通补贴(元/月) | 专项津贴说明 |\n"
        "| --- | --- | --- | --- |\n"
        + "\n".join(
            f"| P{level}级工程师 | {200 + level * 50} | {300 + level * 80} | 按月随薪资发放 |"
            for level in range(4, 16)
        )
    ).encode("utf-8")

    # 1. 异步模式上传（公开可见 public），验证数据库 job 状态流转到 succeeded
    upload_resp = client.post(
        "/api/knowledge/upload",
        headers={"Authorization": f"Bearer {admin_token}"},
        data={"department": "HR", "async_mode": "true", "visibility_scope": "public"},
        files={"file": ("补贴专项表.md", md_content, "text/markdown")},
    )
    assert upload_resp.status_code == 200, upload_resp.text
    upload_body = upload_resp.json()
    job_id = upload_body["job_id"]
    assert job_id.startswith("job-")

    job_resp = client.get(
        f"/api/knowledge/jobs/{job_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert job_resp.status_code == 200
    job_data = job_resp.json()
    assert job_data["status"] == "succeeded"
    doc_id = job_data["doc_id"]
    assert doc_id.startswith("doc-")
    assert job_data["chunk_count"] >= 1

    # 2. 验证文档与分块均真实存储在关系型数据库表中，且分块审查接口返回完整父子结构
    repo = get_knowledge_repository()
    db_doc = repo.get_document(doc_id)
    assert db_doc is not None
    assert db_doc["visibility_scope"] == "public"

    chunks_resp = client.get(
        f"/api/knowledge/{doc_id}/chunks",
        headers={"Authorization": f"Bearer {emp_token}"},
    )
    assert chunks_resp.status_code == 200
    chunks_payload = chunks_resp.json()
    assert chunks_payload["chunk_count"] >= 2
    table_chunks = [c for c in chunks_payload["chunks"] if c["is_table_chunk"]]
    assert table_chunks
    for tc in table_chunks:
        assert "| 职级序列 |" in tc["child_content"]
        assert "P15级工程师" in tc["parent_content"]

    # 此时文档为 public，研发普通员工检索应能正常命中
    emp_hit_public = client.post(
        "/api/knowledge/search",
        headers={"Authorization": f"Bearer {emp_token}"},
        data={"query": "P12级工程师通讯补贴标准是多少"},
    )
    assert emp_hit_public.status_code == 200
    assert any(c["doc_id"] == doc_id for c in emp_hit_public.json()["citations"])

    # 3. 管理员调用治理接口将该文档收紧为 private（触发 sync_pending -> DB & 向量镜像同步 -> private）
    gov_resp = client.patch(
        f"/api/knowledge/{doc_id}/governance",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"visibility_scope": "private", "version": "v2.0"},
    )
    assert gov_resp.status_code == 200
    assert gov_resp.json()["document"]["visibility_scope"] == "private"
    assert gov_resp.json()["document"]["version"] == "v2.0"

    # 4. 权限收紧后，研发普通员工再次携带手机号敏感词查询，必须 0 泄露，且安全审计表记录 blocked_doc_ids 与手机号脱敏
    emp_hit_blocked = client.post(
        "/api/knowledge/search",
        headers={"Authorization": f"Bearer {emp_token}"},
        data={"query": "手机号13812345678查询P12级工程师通讯补贴标准"},
    )
    assert emp_hit_blocked.status_code == 200
    assert all(c["doc_id"] != doc_id for c in emp_hit_blocked.json()["citations"])

    audit_resp = client.get(
        "/api/knowledge/audit-logs?limit=10",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert audit_resp.status_code == 200
    audits = audit_resp.json()["items"]
    assert audits
    latest_emp_audit = next(a for a in audits if "通讯补贴" in a["query"])
    # 手机号已被自动脱敏为 11 个星号，不得明文落库
    assert "13812345678" not in latest_emp_audit["query"]
    assert "***********" in latest_emp_audit["query"]
    assert doc_id in latest_emp_audit["blocked_doc_ids"]

    # 5. 深度就绪探针可正常返回真实组件统计
    ready_resp = client.get("/api/health/ready")
    assert ready_resp.status_code == 200
    ready_data = ready_resp.json()
    assert ready_data["status"] == "ready"
    assert ready_data["components"]["knowledge_documents_count"] >= 1
    assert ready_data["components"]["knowledge_chunks_count"] >= 1
