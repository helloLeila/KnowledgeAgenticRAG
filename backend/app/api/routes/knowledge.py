"""知识库路由。

本模块提供知识库的文档管理与检索接口。上传/列出/删除由 KnowledgeService 处理；
检索查询由 run_retrieval_pipeline 处理，返回结构化的 KnowledgeAnswerPayload，
包含回答文本、引用来源与检索调试追踪。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.api.deps import get_current_user
from app.chains.rag_chain import run_retrieval_pipeline
from app.core.config import get_settings
from app.core.security import CurrentUser
from app.models.knowledge import (
    DeleteKnowledgeResponse,
    DocumentMetadata,
    DocumentStatus,
    KnowledgeDocumentItem,
    KnowledgeListResponse,
    KnowledgeUploadResponse,
)
from app.models.knowledge_retrieval import KnowledgeAnswerPayload
from app.services.access_policy_service import chunk_should_be_visible, resolve_access_policy
from app.services.knowledge_service import get_knowledge_service

router = APIRouter(prefix="/knowledge")


ALLOWED_UPLOAD_EXTENSIONS = {".txt", ".md", ".markdown", ".pdf", ".docx", ".doc", ".csv", ".json", ".html"}


def _sanitize_and_validate_filename(raw_filename: str | None) -> str:
    """清洗上传文件名并校验扩展名白名单，防御路径穿越与非法可执行文件上传。"""
    safe_name = Path(raw_filename or "").name.strip()
    if not safe_name or safe_name.startswith("."):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="无效的文件名")
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_UPLOAD_EXTENSIONS))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的文件类型 '{ext or '无后缀'}'，仅允许：{allowed}",
        )
    return safe_name


@router.post("/upload", response_model=KnowledgeUploadResponse)
async def upload_document(
    department: str = Form(...),
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(get_current_user),
) -> KnowledgeUploadResponse:
    """上传知识文档（带角色权限校验、文件名清洗、扩展名白名单、流式体积上限保护与增量索引）。"""
    if current_user.role not in {"hr_admin", "knowledge_admin"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="当前账号没有上传文档的权限")
    if current_user.department != department:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前账号仅可向所属部门知识库上传文档",
        )

    safe_filename = _sanitize_and_validate_filename(file.filename)
    max_bytes = get_settings().max_upload_size_mb * 1024 * 1024
    # 按块流式读取并检查累计字节数，避免恶意超大文件一次性 await file.read() 引发容器 OOM
    chunks: list[bytes] = []
    total = 0
    while True:
        block = await file.read(64 * 1024)
        if not block:
            break
        total += len(block)
        if total > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"上传文件超出最大限制（{get_settings().max_upload_size_mb} MB）",
            )
        chunks.append(block)
    content = b"".join(chunks)
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="上传文件内容不能为空")

    result = get_knowledge_service().upload_document(safe_filename, content, department)
    return KnowledgeUploadResponse(**result)


@router.get("/list", response_model=KnowledgeListResponse)
async def list_documents(current_user: CurrentUser = Depends(get_current_user)) -> KnowledgeListResponse:
    """列出知识库文档。"""
    documents = get_knowledge_service().list_documents()
    access_policy = resolve_access_policy(current_user, all_documents=documents)
    visible_items: list[KnowledgeDocumentItem] = []
    for raw in documents:
        metadata = DocumentMetadata.model_validate(raw)
        if metadata.status != DocumentStatus.ACTIVE or not metadata.is_latest:
            continue
        if not chunk_should_be_visible(metadata.model_dump(mode="json"), access_policy, current_user):
            continue
        visible_items.append(
            KnowledgeDocumentItem(
                doc_id=metadata.doc_id,
                filename=str(raw.get("filename") or metadata.source_file),
                department=metadata.department,
                doc_type=metadata.doc_type,
                upload_time=metadata.upload_time,
                chunk_count=metadata.chunk_count,
            )
        )
    return KnowledgeListResponse(items=visible_items)


@router.post("/search", response_model=KnowledgeAnswerPayload)
async def search_knowledge(
    query: str = Form(...),
    current_user: CurrentUser = Depends(get_current_user),
) -> KnowledgeAnswerPayload:
    """执行知识库检索，返回结构化检索结果。

    本路由直接调用 run_retrieval_pipeline 执行完整的企业 RAG 检索链路，
    返回包含 answer、citations（引用来源）与 retrieval_debug（调试追踪）的
    KnowledgeAnswerPayload，供前端直接展示或进一步处理。

    参数：
    - query: 用户查询字符串（Form 格式）；
    - current_user: 当前登录用户，用于 ACL 权限解析。

    返回值：
    KnowledgeAnswerPayload，包含回答文本、引用列表与检索调试信息。
    """
    return await run_retrieval_pipeline(query, user=current_user)


@router.delete("/{doc_id}", response_model=DeleteKnowledgeResponse)
async def delete_document(doc_id: str, current_user: CurrentUser = Depends(get_current_user)) -> DeleteKnowledgeResponse:
    """删除知识文档。"""
    if current_user.role not in {"hr_admin", "knowledge_admin"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="当前账号没有删除文档的权限")
    service = get_knowledge_service()
    documents = service.list_documents()
    raw_document = next((item for item in documents if item.get("doc_id") == doc_id), None)
    if raw_document is not None:
        metadata = DocumentMetadata.model_validate(raw_document)
        access_policy = resolve_access_policy(current_user, all_documents=documents)
        if not chunk_should_be_visible(metadata.model_dump(mode="json"), access_policy, current_user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前账号没有删除该部门文档的权限",
            )
    deleted = service.delete_document(doc_id)
    return DeleteKnowledgeResponse(deleted=deleted, doc_id=doc_id)
