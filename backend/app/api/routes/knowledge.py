"""知识库业务与治理路由（上传/异步入库队列/Parent-Child 分块审查/权限版本零窗口变更/安全审计查询/检索）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile, status

from app.api.deps import get_current_user
from app.chains.rag_chain import run_retrieval_pipeline
from app.core.config import get_settings
from app.core.security import CurrentUser
from app.models.knowledge import (
    DeleteKnowledgeResponse,
    DocumentMetadata,
    DocumentStatus,
    KnowledgeDocumentItem,
    KnowledgeGovernanceUpdateRequest,
    KnowledgeJobResponse,
    KnowledgeListResponse,
    KnowledgeUploadResponse,
    VisibilityScope,
)
from app.models.knowledge_retrieval import KnowledgeAnswerPayload
from app.services.access_policy_service import chunk_should_be_visible, resolve_access_policy
from app.services.knowledge_repository import get_knowledge_repository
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
    background_tasks: BackgroundTasks,
    department: str = Form(...),
    async_mode: bool = Form(False),
    visibility_scope: str = Form(VisibilityScope.DEPARTMENT.value),
    file: UploadFile = File(...),
    current_user: CurrentUser = Depends(get_current_user),
) -> KnowledgeUploadResponse:
    """上传知识文档（支持同步即时入库与 `async_mode=true` 大 PDF 后台异步队列入库）。"""
    if current_user.role not in {"hr_admin", "knowledge_admin"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="当前账号没有上传文档的权限")
    if current_user.department != department:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前账号仅可向所属部门知识库上传文档",
        )

    try:
        scope_enum = VisibilityScope(visibility_scope)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="无效的 visibility_scope") from exc

    safe_filename = _sanitize_and_validate_filename(file.filename)
    max_bytes = get_settings().max_upload_size_mb * 1024 * 1024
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

    service = get_knowledge_service()
    if async_mode:
        job = service.create_async_upload_job(
            filename=safe_filename,
            department=department,
            submitted_by=current_user.user_id,
        )
        background_tasks.add_task(
            service.execute_async_upload_job,
            job_id=str(job["job_id"]),
            filename=safe_filename,
            content=content,
            department=department,
            visibility_scope=scope_enum,
            owner_user_id=current_user.user_id,
        )
        return KnowledgeUploadResponse(
            doc_id="",
            filename=safe_filename,
            chunk_count=0,
            department=department,
            indexed=False,
            job_id=str(job["job_id"]),
            status="queued",
        )

    result = service.upload_document(
        safe_filename,
        content,
        department,
        visibility_scope=scope_enum,
        owner_user_id=current_user.user_id,
    )
    return KnowledgeUploadResponse(**result)


@router.get("/jobs/{job_id}", response_model=KnowledgeJobResponse)
async def get_ingestion_job_status(
    job_id: str,
    current_user: CurrentUser = Depends(get_current_user),
) -> KnowledgeJobResponse:
    """查询异步文档解析与向量入库任务进度。"""
    if current_user.role not in {"hr_admin", "knowledge_admin"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="当前账号没有查看入库任务的权限")
    job = get_knowledge_service().get_ingestion_job(job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="入库任务不存在")
    return KnowledgeJobResponse(**job)


@router.get("/list", response_model=KnowledgeListResponse)
async def list_documents(
    include_all_versions: bool = Query(default=False),
    current_user: CurrentUser = Depends(get_current_user),
) -> KnowledgeListResponse:
    """列出当前用户权限可见的知识库文档（管理员传 `include_all_versions=true` 时可一并查看历史废止版本以便治理）。"""
    documents = get_knowledge_service().list_documents()
    is_admin = current_user.role in {"hr_admin", "knowledge_admin"}
    access_policy = resolve_access_policy(
        current_user,
        all_documents=documents,
        history_lookup=bool(include_all_versions and is_admin),
    )
    visible_items: list[KnowledgeDocumentItem] = []
    for raw in documents:
        metadata = DocumentMetadata.model_validate(raw)
        if not (include_all_versions and is_admin):
            if metadata.status != DocumentStatus.ACTIVE or not metadata.is_latest:
                continue
            if not chunk_should_be_visible(metadata.model_dump(mode="json"), access_policy, current_user):
                continue
        visible_items.append(
            KnowledgeDocumentItem(
                doc_id=metadata.doc_id,
                title=metadata.title or str(raw.get("filename") or metadata.source_file),
                filename=str(raw.get("filename") or metadata.source_file),
                department=metadata.department,
                doc_type=metadata.doc_type,
                upload_time=metadata.upload_time,
                chunk_count=metadata.chunk_count,
                visibility_scope=metadata.visibility_scope.value,
                owner_user_id=metadata.owner_user_id,
                status=metadata.status.value,
                version=metadata.version,
                is_latest=metadata.is_latest,
            )
        )
    return KnowledgeListResponse(items=visible_items)


@router.get("/audit-logs")
async def list_retrieval_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    user_id: str | None = Query(default=None),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """查询数据库持久化的企业 RAG 检索安全审计日志（含脱敏查询、命中文档与 ACL 阻断记录，仅管理员可查）。"""
    if current_user.role not in {"hr_admin", "knowledge_admin"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅知识库/人事管理员可查看检索安全审计日志")
    items = get_knowledge_repository().list_audit_logs(limit=limit, user_id=user_id)
    return {"total": len(items), "items": items}


@router.get("/{doc_id}/chunks")
async def inspect_document_chunks(
    doc_id: str,
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """查看指定文档在数据库中持久化的 Parent-Child 父子分块与表格表头保护明细（带严格 ACL 校验）。"""
    service = get_knowledge_service()
    documents = service.list_documents()
    raw_doc = next((d for d in documents if d.get("doc_id") == doc_id), None)
    if raw_doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")

    policy = resolve_access_policy(current_user, all_documents=documents)
    if current_user.role not in {"hr_admin", "knowledge_admin"} and not chunk_should_be_visible(raw_doc, policy, current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权查看该文档的分块明细")

    chunks = service.list_document_chunks(doc_id)
    return {"doc_id": doc_id, "chunk_count": len(chunks), "chunks": chunks}


@router.patch("/{doc_id}/governance")
async def update_document_governance(
    doc_id: str,
    payload: KnowledgeGovernanceUpdateRequest,
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, Any]:
    """文档级权限、可见范围、生命周期状态与版本治理变更（先置 sync_pending 零窗口期同步数据库与 Milvus 子块镜像）。"""
    if current_user.role not in {"hr_admin", "knowledge_admin"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅管理员可执行文档权限与版本治理变更")

    service = get_knowledge_service()
    existing = service.get_document(doc_id)
    if existing is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")

    updated = service.update_document_governance(
        doc_id,
        visibility_scope=payload.visibility_scope.value if payload.visibility_scope else None,
        department=payload.department,
        owner_user_id=payload.owner_user_id,
        status=payload.status.value if payload.status else None,
        version=payload.version,
        is_latest=payload.is_latest,
    )
    return {"updated": True, "document": updated}


@router.post("/search", response_model=KnowledgeAnswerPayload)
async def search_knowledge(
    request: Request,
    query: str = Form(...),
    current_user: CurrentUser = Depends(get_current_user),
) -> KnowledgeAnswerPayload:
    """执行企业知识库两阶段混合检索并自动写入检索安全审计记录。"""
    client_ip = request.client.host if request.client else ""
    return await run_retrieval_pipeline(query, user=current_user, client_ip=client_ip)


@router.delete("/{doc_id}", response_model=DeleteKnowledgeResponse)
async def delete_document(doc_id: str, current_user: CurrentUser = Depends(get_current_user)) -> DeleteKnowledgeResponse:
    """删除知识文档（同步清理关系库文档表、分块表、原始文件与 Milvus 向量）。"""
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
