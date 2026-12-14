"""知识库接口测试。"""

from io import BytesIO

from fastapi.testclient import TestClient

from app.main import create_app
import app.api.routes.knowledge as knowledge_route


def test_upload_list_and_delete_document() -> None:
    """文档应支持上传、列表查询和删除。"""
    client = TestClient(create_app())

    login_response = client.post(
        "/api/auth/login",
        json={"username": "wang.hr", "password": "RuiRui123!"},
    )
    token = login_response.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    upload_response = client.post(
        "/api/knowledge/upload",
        headers=headers,
        files={"file": ("travel_policy.txt", BytesIO("差旅报销标准".encode("utf-8")), "text/plain")},
        data={"department": "HR"},
    )

    assert upload_response.status_code == 200
    uploaded = upload_response.json()
    assert uploaded["doc_id"]

    list_response = client.get("/api/knowledge/list", headers=headers)
    assert list_response.status_code == 200
    assert any(item["doc_id"] == uploaded["doc_id"] for item in list_response.json()["items"])

    delete_response = client.delete(
        f"/api/knowledge/{uploaded['doc_id']}",
        headers=headers,
    )
    assert delete_response.status_code == 200
    assert delete_response.json()["deleted"] is True


def test_list_documents_applies_user_access_policy(monkeypatch) -> None:
    """普通用户只能看到公开、同部门及本人私有的有效文档。"""
    def document(
        doc_id: str,
        department: str,
        visibility_scope: str,
        *,
        owner_user_id: str = "",
        status: str = "active",
    ) -> dict[str, object]:
        return {
            "doc_id": doc_id,
            "filename": f"{doc_id}.txt",
            "department": department,
            "doc_type": "txt",
            "upload_time": "2026-01-01T00:00:00+00:00",
            "chunk_count": 1,
            "visibility_scope": visibility_scope,
            "owner_user_id": owner_user_id,
            "status": status,
            "is_latest": True,
        }

    documents = [
        document("public", "", "public"),
        document("same-department", "Finance", "department"),
        document("other-department", "HR", "department"),
        document("owned-private", "Finance", "private", owner_user_id="u-1001"),
        document("other-private", "Finance", "private", owner_user_id="u-2001"),
        document("draft", "Finance", "department", status="draft"),
    ]

    class FakeKnowledgeService:
        def list_documents(self):
            return documents

    monkeypatch.setattr(knowledge_route, "get_knowledge_service", lambda: FakeKnowledgeService())
    client = TestClient(create_app())
    login_response = client.post(
        "/api/auth/login",
        json={"username": "li.wei", "password": "RuiRui123!"},
    )
    headers = {"Authorization": f"Bearer {login_response.json()['access_token']}"}

    response = client.get("/api/knowledge/list", headers=headers)

    assert response.status_code == 200
    assert {item["doc_id"] for item in response.json()["items"]} == {
        "public",
        "same-department",
        "owned-private",
    }


def test_upload_rejects_another_department(monkeypatch) -> None:
    """没有跨部门授权时，管理员不能创建自己随后无法读取的部门文档。"""
    client = TestClient(create_app())
    login_response = client.post(
        "/api/auth/login",
        json={"username": "wang.hr", "password": "RuiRui123!"},
    )
    headers = {"Authorization": f"Bearer {login_response.json()['access_token']}"}

    response = client.post(
        "/api/knowledge/upload",
        headers=headers,
        files={"file": ("policy.txt", BytesIO(b"finance policy"), "text/plain")},
        data={"department": "Finance"},
    )

    assert response.status_code == 403


def test_delete_rejects_another_department_document(monkeypatch) -> None:
    """管理员不能通过删除接口绕过部门文档隔离。"""
    deleted = False

    class FakeKnowledgeService:
        def list_documents(self):
            return [
                {
                    "doc_id": "finance-doc",
                    "department": "Finance",
                    "visibility_scope": "department",
                    "status": "active",
                    "is_latest": True,
                }
            ]

        def delete_document(self, _doc_id: str) -> bool:
            nonlocal deleted
            deleted = True
            return True

    monkeypatch.setattr(knowledge_route, "get_knowledge_service", lambda: FakeKnowledgeService())
    client = TestClient(create_app())
    login_response = client.post(
        "/api/auth/login",
        json={"username": "wang.hr", "password": "RuiRui123!"},
    )
    headers = {"Authorization": f"Bearer {login_response.json()['access_token']}"}

    response = client.delete("/api/knowledge/finance-doc", headers=headers)

    assert response.status_code == 403
    assert deleted is False
