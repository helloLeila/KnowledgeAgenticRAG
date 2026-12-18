"""知识接入服务。

处理文档上传、解析、切分、索引写入的完整流程，支持失败回滚与分步重试。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.core.config import get_settings
from app.models.knowledge import DocumentMetadata, DocumentStatus, VisibilityScope

import tiktoken


def _get_tokenizer() -> tiktoken.Encoding | None:
    """统一使用 tiktoken 的 cl100k_base 作为 token 计数器。

    若首次下载失败（如测试环境无网），返回 None，由 count_tokens fallback。
    """
    try:
        return tiktoken.get_encoding("cl100k_base")
    except Exception:
        return None


_tokenizer_instance: tiktoken.Encoding | None = None


def count_tokens(text: str) -> int:
    """计算文本的 token 数。

    首版统一 tiktoken；下载不可用时按中文字符 ~1.5 token/字估算，
    保证切分流程不因 tokenizer 初始化失败而中断。
    """
    global _tokenizer_instance
    if _tokenizer_instance is None:
        _tokenizer_instance = _get_tokenizer()
    if _tokenizer_instance is not None:
        return len(_tokenizer_instance.encode(text))
    # fallback：英文字符 0.3 token/字，中文字符 1.5 token/字
    en_count = sum(1 for c in text if c.isascii())
    cn_count = len(text) - en_count
    return int(en_count * 0.3 + cn_count * 1.5)

# 文件内容校验和计算工具，用于文档去重与变更检测
def compute_checksum(content: bytes) -> str:
    """计算文件内容 checksum，用于去重与变更检测。"""
    return hashlib.sha256(content).hexdigest()


# 默认 chunk 参数（设计文档硬性规定：512 tokens + 128 overlap）
DEFAULT_CHUNK_SIZE = 512 # 单个文本块的最大 token 数
DEFAULT_CHUNK_OVERLAP = 128 # 相邻文本块之间的重叠 token 数，保证上下文连续性

# 允许特化策略的文档类型范围（设计文档硬性规定）
OVERRIDE_DOC_TYPES = {"合同", "协议", "表格", "流程表单", "审批模板", "通知", "公告"}

# 切分策略数据类与解析器，根据文档类型动态调整 chunk 参数
@dataclass
class ChunkingStrategy:
    """切分策略。"""

    chunk_size: int
    chunk_overlap: int

# 分块策略解析器，根据文档类型和标题，自动匹配对应的分块规则
class ChunkingStrategyResolver:
    """根据文档类型解析切分策略。

    默认 512/128；仅在文档类型明确属于 OVERRIDE_DOC_TYPES 时才允许覆盖为 1024/256。
    """

    def resolve(self, doc_type: str, title: str = "") -> ChunkingStrategy:
        """返回对应文档类型的切分策略。"""
        normalized = (doc_type + title).lower()
        if any(keyword in normalized for keyword in OVERRIDE_DOC_TYPES):
            # 长条款/表格类文档允许更大上下文
            return ChunkingStrategy(chunk_size=1024, chunk_overlap=256)
        return ChunkingStrategy(chunk_size=DEFAULT_CHUNK_SIZE, chunk_overlap=DEFAULT_CHUNK_OVERLAP)

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_CN_CHAPTER_RE = re.compile(r"^(第[一二三四五六七八九十百零\d]+[编章部分节]\s*.*)$")


def _parse_markdown_or_text(file_path: Path) -> tuple[list[Any], list[str | None]]:
    """按 Markdown 标题层级与中文章节边界切分文本段落，保留真实 section_path。"""
    from langchain_core.documents import Document

    text = file_path.read_text(encoding="utf-8")
    if not text.strip():
        return [], []

    heading_stack: list[tuple[int, str]] = []
    sections: list[tuple[str | None, list[str]]] = []
    current_path: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        nonlocal buffer
        body = "\n".join(buffer).strip()
        if body:
            sections.append((current_path, [body]))
        buffer = []

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        md_match = _MD_HEADING_RE.match(stripped)
        if md_match:
            flush()
            level = len(md_match.group(1))
            title = md_match.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
            current_path = " > ".join(item[1] for item in heading_stack)
            buffer.append(stripped)
            continue

        cn_match = _CN_CHAPTER_RE.match(stripped)
        if cn_match and len(stripped) < 60:
            flush()
            level = 2 if ("章" in stripped or "编" in stripped) else 3
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, stripped))
            current_path = " > ".join(item[1] for item in heading_stack)
            buffer.append(stripped)
            continue

        buffer.append(raw_line)

    flush()

    if not sections:
        first_line = text.strip().splitlines()[0].strip()
        path_hint = first_line if first_line and len(first_line) < 80 else None
        return [Document(page_content=text.strip(), metadata={"page_num": 1, "section_path": path_hint or ""})], [path_hint]

    raw_documents: list[Any] = []
    section_paths: list[str | None] = []
    for path_hint, parts in sections:
        content = "\n".join(parts).strip()
        if not content:
            continue
        raw_documents.append(
            Document(
                page_content=content,
                metadata={"page_num": 1, "section_path": path_hint or ""},
            )
        )
        section_paths.append(path_hint)
    return raw_documents, section_paths


def _parse_pdf_file(file_path: Path) -> tuple[list[Any], list[str | None]]:
    """解析真实 PDF 文档：优先可选 Docling，其次 pypdf 保留真实页码，最后回退 Unstructured。"""
    from langchain_core.documents import Document

    if os.environ.get("REAL_DOC_USE_DOCLING", "").lower() in {"1", "true", "yes"}:
        try:
            from docling.document_converter import DocumentConverter  # type: ignore

            result = DocumentConverter().convert(str(file_path))
            markdown = result.document.export_to_markdown()
            if markdown and markdown.strip():
                tmp_docs: list[Any] = []
                tmp_paths: list[str | None] = []
                heading_stack: list[tuple[int, str]] = []
                current_path: str | None = None
                buf: list[str] = []
                for line in markdown.splitlines():
                    m = _MD_HEADING_RE.match(line.strip())
                    if m:
                        if buf:
                            tmp_docs.append(Document(page_content="\n".join(buf).strip(), metadata={"page_num": 1, "section_path": current_path or ""}))
                            tmp_paths.append(current_path)
                            buf = []
                        lvl = len(m.group(1))
                        while heading_stack and heading_stack[-1][0] >= lvl:
                            heading_stack.pop()
                        heading_stack.append((lvl, m.group(2).strip()))
                        current_path = " > ".join(h[1] for h in heading_stack)
                    buf.append(line)
                if buf:
                    tmp_docs.append(Document(page_content="\n".join(buf).strip(), metadata={"page_num": 1, "section_path": current_path or ""}))
                    tmp_paths.append(current_path)
                if tmp_docs:
                    return tmp_docs, tmp_paths
        except Exception:
            pass

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        raw_documents: list[Any] = []
        section_paths: list[str | None] = []
        for page_idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if not page_text:
                continue
            first_line = next((ln.strip() for ln in page_text.splitlines() if ln.strip()), "")
            path_hint = first_line[:80] if first_line else f"Page {page_idx}"
            raw_documents.append(
                Document(
                    page_content=page_text,
                    metadata={"page_num": page_idx, "section_path": path_hint},
                )
            )
            section_paths.append(path_hint)
        if raw_documents:
            return raw_documents, section_paths
    except Exception:
        pass

    from langchain_community.document_loaders import UnstructuredFileLoader

    loader = UnstructuredFileLoader(str(file_path))
    raw_documents = loader.load()
    section_paths = []
    for idx, doc in enumerate(raw_documents, start=1):
        first_line = doc.page_content.strip().split("\n")[0].strip() if doc.page_content else ""
        path_hint = first_line if first_line and len(first_line) < 80 else None
        doc.metadata.setdefault("page_num", idx)
        doc.metadata.setdefault("section_path", path_hint or "")
        section_paths.append(path_hint)
    return raw_documents, section_paths


_MD_PIPE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_TABULAR_NUM_CELL_RE = re.compile(
    r"(?:[$¥€£]?\(?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?%?|\(?\d+\.\d+\)?%|\b20\d{2}\b)"
)


def _is_pipe_table_line(line: str) -> bool:
    """判断是否为 Markdown 竖线表格行（至少包含两个竖线分隔）。"""
    stripped = line.strip()
    if not stripped or "|" not in stripped:
        return False
    return stripped.count("|") >= 2


def _is_pdf_numeric_table_row(line: str) -> bool:
    """判断是否为 PDF 财报/统计表中的多列数值行（同一行出现 >= 2 个金额/百分比/年份列）。"""
    stripped = line.strip()
    if not stripped or len(stripped) > 180 or stripped.endswith(("。", "；", ".")):
        return False
    return len(_TABULAR_NUM_CELL_RE.findall(stripped)) >= 2


def _extract_prose_and_table_blocks(text: str) -> list[dict[str, Any]]:
    """把原始章节/页面文本拆分为顺序排列的「普通散文块（prose）」与「带表头表格块（table）」。

    核心目的：
    解决传统定长切块（RecursiveCharacterTextSplitter）把跨 512 tokens 的 Markdown 制度表
    或 PDF 财务报表从中间腰斩、导致后半截 chunk 丢失列名的核心缺陷。
    """
    lines = text.splitlines()
    blocks: list[dict[str, Any]] = []
    prose_buf: list[str] = []
    idx = 0
    n = len(lines)

    def flush_prose() -> None:
        if prose_buf:
            joined = "\n".join(prose_buf).strip()
            if joined:
                blocks.append({"kind": "prose", "text": joined})
            prose_buf.clear()

    while idx < n:
        line = lines[idx]

        # 分支 1：检测连续 Markdown 竖线表格（至少 2 行含竖线）
        if _is_pipe_table_line(line) and idx + 1 < n and _is_pipe_table_line(lines[idx + 1]):
            caption = ""
            if (
                prose_buf
                and prose_buf[-1].strip()
                and len(prose_buf[-1].strip()) <= 80
                and not prose_buf[-1].strip().endswith(("。", "；"))
            ):
                caption = prose_buf.pop().strip()
            flush_prose()

            tbl_lines: list[str] = []
            while idx < n and (_is_pipe_table_line(lines[idx]) or not lines[idx].strip()):
                if not lines[idx].strip():
                    if idx + 1 >= n or not _is_pipe_table_line(lines[idx + 1]):
                        break
                    idx += 1
                    continue
                tbl_lines.append(lines[idx].rstrip())
                idx += 1

            header_lines: list[str] = []
            if caption:
                header_lines.append(caption)
            header_lines.append(tbl_lines[0])
            data_start = 1
            if len(tbl_lines) >= 2 and _MD_PIPE_SEP_RE.match(tbl_lines[1]):
                header_lines.append(tbl_lines[1])
                data_start = 2

            blocks.append(
                {
                    "kind": "table",
                    "headers": header_lines,
                    "rows": tbl_lines[data_start:],
                }
            )
            continue

        # 分支 2：检测 PDF 财报多列数值表（连续 >= 3 行含多列金额/百分比）
        if (
            _is_pdf_numeric_table_row(line)
            and idx + 2 < n
            and _is_pdf_numeric_table_row(lines[idx + 1])
            and _is_pdf_numeric_table_row(lines[idx + 2])
        ):
            back_headers: list[str] = []
            while prose_buf and len(back_headers) < 2:
                candidate_hdr = prose_buf[-1].strip()
                if not candidate_hdr or len(candidate_hdr) > 120 or candidate_hdr.endswith(("。", ".")):
                    break
                back_headers.insert(0, prose_buf.pop().strip())
            flush_prose()

            tbl_rows: list[str] = []
            while idx < n and (
                _is_pdf_numeric_table_row(lines[idx])
                or (
                    lines[idx].strip()
                    and len(lines[idx].strip()) <= 60
                    and idx + 1 < n
                    and _is_pdf_numeric_table_row(lines[idx + 1])
                )
            ):
                tbl_rows.append(lines[idx].rstrip())
                idx += 1

            if back_headers:
                blocks.append({"kind": "table", "headers": back_headers, "rows": tbl_rows})
            else:
                blocks.append({"kind": "table", "headers": [tbl_rows[0]], "rows": tbl_rows[1:]})
            continue

        prose_buf.append(line)
        idx += 1

    flush_prose()
    return blocks


def _split_table_preserving_headers(
    headers: list[str],
    rows: list[str],
    *,
    max_tokens: int,
) -> list[str]:
    """按 token 上限切分长表格，并在**每一个切分块开头自动注入完整表头**。"""
    header_block = "\n".join(headers).strip()
    if not rows:
        return [header_block] if header_block else []

    full_table = (f"{header_block}\n" if header_block else "") + "\n".join(rows)
    if count_tokens(full_table) <= max_tokens:
        return [full_table.strip()]

    header_tokens = count_tokens(header_block) if header_block else 0
    row_budget = max(max_tokens - header_tokens - 4, 48)

    chunks: list[str] = []
    current_rows: list[str] = []
    current_tokens = 0

    for row in rows:
        row_tok = count_tokens(row)
        if current_rows and current_tokens + row_tok > row_budget:
            piece = (f"{header_block}\n" if header_block else "") + "\n".join(current_rows)
            chunks.append(piece.strip())
            current_rows = [row]
            current_tokens = row_tok
        else:
            current_rows.append(row)
            current_tokens += row_tok

    if current_rows:
        piece = (f"{header_block}\n" if header_block else "") + "\n".join(current_rows)
        chunks.append(piece.strip())

    return chunks


class _ParentChildBuilder:
    """Parent-Child（Small-to-Big）两级父子分块构建器。

    工作原理：
    1. 父块层（Parent Block，默认 768~1024 tokens）：
       保持完整法条（优先按 `\\n第X条` / 双换行切分）或完整带表头表格，用于命中后回填给大模型阅读；
    2. 子块层（Child Chunk，默认 200~240 tokens，重叠 48 tokens）：
       从每个父块中切出语义高度聚焦的细粒度检索单元（表格子块同样注入完整表头），
       用于向量 Embedding 与 Okapi BM25 索引，避免长块语义稀释。
    """

    SEPARATORS = ["\n\n", "\n第", "\n", "。", "；", "！", "？", ". ", "，", " "]

    @classmethod
    def build(cls, text: str, *, strategy: ChunkingStrategy) -> list[tuple[int, str, str, bool]]:
        """返回 `(local_parent_idx, child_text, parent_text, is_table)` 列表。"""
        from langchain_text_splitters import RecursiveCharacterTextSplitter

        parent_max_tokens = max(strategy.chunk_size, 768)
        child_max_tokens = min(240, max(160, strategy.chunk_size // 2))
        child_overlap = min(48, max(24, child_max_tokens // 5))

        parent_splitter = RecursiveCharacterTextSplitter(
            chunk_size=parent_max_tokens,
            chunk_overlap=min(96, strategy.chunk_overlap),
            separators=cls.SEPARATORS,
            length_function=count_tokens,
        )
        child_splitter = RecursiveCharacterTextSplitter(
            chunk_size=child_max_tokens,
            chunk_overlap=child_overlap,
            separators=cls.SEPARATORS,
            length_function=count_tokens,
        )

        blocks = _extract_prose_and_table_blocks(text)
        results: list[tuple[int, str, str, bool]] = []
        local_parent_idx = 0

        for block in blocks:
            if block["kind"] == "table":
                headers: list[str] = block["headers"]
                rows: list[str] = block["rows"]
                parent_tables = _split_table_preserving_headers(headers, rows, max_tokens=parent_max_tokens)
                for p_table in parent_tables:
                    if not p_table.strip():
                        continue
                    local_parent_idx += 1
                    if count_tokens(p_table) <= child_max_tokens:
                        results.append((local_parent_idx, p_table, p_table, True))
                    else:
                        p_lines = p_table.splitlines()
                        hdr_cnt = min(len(headers), len(p_lines))
                        sub_children = _split_table_preserving_headers(
                            p_lines[:hdr_cnt],
                            p_lines[hdr_cnt:],
                            max_tokens=child_max_tokens,
                        )
                        for c_table in sub_children:
                            if c_table.strip():
                                results.append((local_parent_idx, c_table.strip(), p_table, True))
            else:
                prose_text = block["text"]
                parent_pieces = (
                    [prose_text]
                    if count_tokens(prose_text) <= parent_max_tokens
                    else parent_splitter.split_text(prose_text)
                )
                for p_piece in parent_pieces:
                    p_clean = p_piece.strip()
                    if not p_clean:
                        continue
                    local_parent_idx += 1
                    if count_tokens(p_clean) <= child_max_tokens:
                        results.append((local_parent_idx, p_clean, p_clean, False))
                    else:
                        child_pieces = child_splitter.split_text(p_clean)
                        for c_piece in child_pieces:
                            c_clean = c_piece.strip()
                            if c_clean:
                                results.append((local_parent_idx, c_clean, p_clean, False))

        return results


# 文档解析
class DocumentParser:
    """2. 文档解析器，提取文本、真实页码与标题层级。"""

    def __init__(self) -> None:
        self._resolver = ChunkingStrategyResolver()

    def parse(self, file_path: Path, doc_type: str = "") -> tuple[list[Any], list[str | None]]:
        """解析文档，返回 (documents, section_paths)。

        - .md / .txt：原生按 Markdown 标题层级与中文章节提取，保留真实 section_path；
        - .pdf：优先可选 Docling，其次 pypdf 按真实页码逐页提取，最后回退 Unstructured；
        - 其他格式：走 UnstructuredFileLoader。
        """
        ext = (doc_type or file_path.suffix.lstrip(".")).lower()
        if ext in {"md", "markdown", "txt"}:
            return _parse_markdown_or_text(file_path)
        if ext == "pdf":
            return _parse_pdf_file(file_path)

        from langchain_community.document_loaders import UnstructuredFileLoader

        loader = UnstructuredFileLoader(str(file_path))
        raw_documents = loader.load()
        section_paths: list[str | None] = []
        for idx, doc in enumerate(raw_documents, start=1):
            first_line = doc.page_content.strip().split("\n")[0].strip() if doc.page_content else ""
            path_hint = first_line if first_line and len(first_line) < 80 else None
            doc.metadata.setdefault("page_num", idx)
            doc.metadata.setdefault("section_path", path_hint or "")
            section_paths.append(path_hint)
        return raw_documents, section_paths

    def split(
        self,
        raw_documents: list[Any],
        section_paths: list[str | None],
        *,
        doc_id: str,
        file_path: Path,
        department: str,
        doc_type: str,
        upload_time: str,
        chunking_strategy: ChunkingStrategy | None = None,
        visibility_scope: str = VisibilityScope.DEPARTMENT.value,
        owner_user_id: str = "",
        project_ids: list[str] | None = None,
        status: str = DocumentStatus.ACTIVE.value,
        version: str = "v1.0",
        is_latest: bool = True,
    ) -> list[Any]:
        """执行 Parent-Child（Small-to-Big）父子切块与跨块表格表头保护，并写入完整 ACL/版本 metadata。

        每个生成的 `Document`：
        - `page_content` 为高精检索子块（~200-240 tokens，若为跨块表格则自动前置完整表头行）；
        - `metadata["parent_id"]` 与 `metadata["parent_content"]` 保存所属完整父块（完整条款或整张表格），
          在检索命中后由 `KnowledgeVectorStore` 自动回填给 Grader 和生成节点，并按 `parent_id` 去重。
        """
        from langchain_core.documents import Document

        strategy = chunking_strategy or self._resolver.resolve(doc_type, file_path.name)

        documents: list[Any] = []
        chunk_index = 0
        global_parent_counter = 0

        for doc_idx, raw_doc in enumerate(raw_documents):
            text = (raw_doc.page_content or "").strip()
            if not text:
                continue
            source_page = int(raw_doc.metadata.get("page_num", doc_idx + 1)) if hasattr(raw_doc, "metadata") else doc_idx + 1
            fallback_section = section_paths[doc_idx] if doc_idx < len(section_paths) else None
            source_section = (
                str(raw_doc.metadata.get("section_path", "")).strip()
                if hasattr(raw_doc, "metadata")
                else ""
            ) or (fallback_section or "")

            parent_child_items = _ParentChildBuilder.build(text, strategy=strategy)
            seen_local_parents: dict[int, str] = {}

            for local_p_idx, child_text, parent_text, is_table in parent_child_items:
                if not child_text:
                    continue
                if local_p_idx not in seen_local_parents:
                    global_parent_counter += 1
                    seen_local_parents[local_p_idx] = f"{doc_id}-parent-{global_parent_counter}"
                parent_id = seen_local_parents[local_p_idx]

                chunk_index += 1
                section_path = source_section
                if not section_path:
                    for sp in section_paths:
                        if sp and sp in parent_text:
                            section_path = sp
                            break

                token_count = count_tokens(child_text)
                parent_token_count = count_tokens(parent_text)
                documents.append(
                    Document(
                        page_content=child_text,
                        metadata={
                            "doc_id": doc_id,
                            "chunk_id": f"{doc_id}-chunk-{chunk_index}",
                            "chunk_index": chunk_index,
                            "parent_id": parent_id,
                            "parent_content": parent_text,
                            "parent_token_count": parent_token_count,
                            "is_table_chunk": is_table,
                            "source_file": file_path.name,
                            "section_path": section_path,
                            "page_num": source_page,
                            "department": department,
                            "upload_time": upload_time,
                            "doc_type": doc_type,
                            "token_count": token_count,
                            "visibility_scope": visibility_scope,
                            "owner_user_id": owner_user_id,
                            "project_ids": list(project_ids or []),
                            "status": status,
                            "version": version,
                            "is_latest": is_latest,
                        },
                    )
                )
        return documents

# 接入结果数据类，包含 doc_id、状态、chunk_count 和可选 metadata字段
@dataclass
class IngestionResult:
    """接入结果。"""

    doc_id: str
    status: str  # active / parse_failed / index_failed / sync_pending
    chunk_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

#生成唯一文档标识（doc_id），保存原始文件，计算内容校验和（checksum）用于去重与变更检测
class KnowledgeIngestionService:
    """知识接入服务：上传 -> 解析 -> 切分 -> 索引。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._parser = DocumentParser()
        self._metadata_path = self._settings.knowledge_metadata_path
        self._metadata_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._metadata_path.exists():
            self._metadata_path.write_text("[]", encoding="utf-8")

    def ingest(
        self,
        filename: str,
        content: bytes,
        department: str,
        *,
        title: str = "",
        visibility_scope: VisibilityScope = VisibilityScope.DEPARTMENT,
        owner_user_id: str = "",
    ) -> IngestionResult:
        """执行完整接入流程。

        系统论说明：
        - 接入流程拆为三步：解析 -> 切分 -> 索引；
        - 任一步骤失败都不应留下"用户可检索但数据不完整"的中间态；
        - 解析失败保留原文件并标记 parse_failed，允许管理员不重新上传直接重试解析；
        - 切分失败按 parse_failed 处理，因为 chunk 未生成；
        - 索引失败标记 index_failed，已生成的 chunk 不发布到正式检索集合。
        """
        doc_id = f"doc-{uuid4().hex[:12]}"
        extension = Path(filename).suffix.lower().replace(".", "") or "txt"
        file_path = self._settings.upload_dir / f"{doc_id}-{filename}"
        file_path.write_bytes(content)
        checksum = compute_checksum(content)
        upload_time = datetime.now(timezone.utc).isoformat()

        # 步骤 1：解析
        try:
            raw_documents, section_paths = self._parser.parse(file_path, extension)
        except Exception:
            # 解析失败保留原文件，标记 parse_failed，不发布 chunk
            self._save_metadata(
                doc_id=doc_id,
                filename=filename,
                department=department,
                doc_type=extension,
                upload_time=upload_time,
                checksum=checksum,
                status=DocumentStatus.PARSE_FAILED,
                title=title,
                visibility_scope=visibility_scope,
                owner_user_id=owner_user_id,
                storage_path=str(file_path),
            )
            return IngestionResult(doc_id=doc_id, status=DocumentStatus.PARSE_FAILED.value)

        # 步骤 2：切分
        chunking_strategy = self._parser._resolver.resolve(extension, title)
        try:
            documents = self._parser.split(
                raw_documents,
                section_paths,
                doc_id=doc_id,
                file_path=file_path,
                department=department,
                doc_type=extension,
                upload_time=upload_time,
                chunking_strategy=chunking_strategy,
                visibility_scope=visibility_scope.value,
                owner_user_id=owner_user_id,
                status=DocumentStatus.ACTIVE.value,
                version="v1.0",
                is_latest=True,
            )
        except Exception:
            self._save_metadata(
                doc_id=doc_id,
                filename=filename,
                department=department,
                doc_type=extension,
                upload_time=upload_time,
                checksum=checksum,
                status=DocumentStatus.PARSE_FAILED,
                title=title,
                visibility_scope=visibility_scope,
                owner_user_id=owner_user_id,
                storage_path=str(file_path),
            )
            return IngestionResult(doc_id=doc_id, status=DocumentStatus.PARSE_FAILED.value)

        # 步骤 3：索引
        try:
            self._index_documents(documents)
        except Exception:
            # 索引失败不发布半成品 chunk，标记 index_failed
            self._save_metadata(
                doc_id=doc_id,
                filename=filename,
                department=department,
                doc_type=extension,
                upload_time=upload_time,
                checksum=checksum,
                status=DocumentStatus.INDEX_FAILED,
                title=title,
                visibility_scope=visibility_scope,
                owner_user_id=owner_user_id,
                storage_path=str(file_path),
                chunk_count=len(documents),
            )
            return IngestionResult(doc_id=doc_id, status=DocumentStatus.INDEX_FAILED.value)

        # 成功
        self._save_metadata(
            doc_id=doc_id,
            filename=filename,
            department=department,
            doc_type=extension,
            upload_time=upload_time,
            checksum=checksum,
            status=DocumentStatus.ACTIVE,
            title=title,
            visibility_scope=visibility_scope,
            owner_user_id=owner_user_id,
            storage_path=str(file_path),
            chunk_count=len(documents),
        )
        return IngestionResult(
            doc_id=doc_id,
            status=DocumentStatus.ACTIVE.value,
            chunk_count=len(documents),
        )

    def retry_parse(self, doc_id: str) -> IngestionResult | None:
        """对 parse_failed 的文档重试解析（不重新上传文件）。

        系统论说明：
        - 复用已保存的原始文件路径，无需用户重新上传；
        - 重试成功后从 parse_failed 转为 active，并重建索引；
        - 若再次失败，保持 parse_failed 状态，不覆盖为其他状态。
        """
        metadata_list = self._load_metadata_list()
        raw = next((m for m in metadata_list if m.get("doc_id") == doc_id), None)
        if raw is None:
            return None
        if raw.get("status") != DocumentStatus.PARSE_FAILED.value:
            return None
        file_path = Path(str(raw.get("storage_path", "")))
        if not file_path.exists():
            return None
        return self._run_from_parse(doc_id, file_path, raw)

    def retry_index(self, doc_id: str) -> IngestionResult | None:
        """对 index_failed 的文档重试索引。

        系统论说明：
        - 从 index_failed 恢复时，需要重新执行解析-切分-索引完整流程；
        - 因为 chunk 数据未持久化到检索集合，索引步骤无状态可复用；
        - 重试成功后更新 metadata 为 active，失败时保持或回退到 index_failed。
        """
        metadata_list = self._load_metadata_list()
        raw = next((m for m in metadata_list if m.get("doc_id") == doc_id), None)
        if raw is None:
            return None
        if raw.get("status") != DocumentStatus.INDEX_FAILED.value:
            return None
        file_path = Path(str(raw.get("storage_path", "")))
        if not file_path.exists():
            return None
        return self._run_from_parse(doc_id, file_path, raw)

    def _run_from_parse(self, doc_id: str, file_path: Path, raw: dict[str, Any]) -> IngestionResult:
        """从解析步骤开始重建完整接入流程。

        系统论说明：
        - 被 retry_parse 和 retry_index 复用；
        - 从 metadata 中提取原始参数，保持与首次接入一致的上下文。
        """
        department = str(raw.get("department", ""))
        doc_type = str(raw.get("doc_type", ""))
        upload_time = str(raw.get("upload_time", ""))
        title = str(raw.get("title", ""))
        visibility_scope = VisibilityScope(str(raw.get("visibility_scope", VisibilityScope.DEPARTMENT.value)))
        owner_user_id = str(raw.get("owner_user_id", ""))
        checksum = str(raw.get("checksum", ""))

        try:
            raw_documents, section_paths = self._parser.parse(file_path, doc_type)
        except Exception:
            return IngestionResult(doc_id=doc_id, status=DocumentStatus.PARSE_FAILED.value)

        chunking_strategy = self._parser._resolver.resolve(doc_type, title)
        try:
            documents = self._parser.split(
                raw_documents,
                section_paths,
                doc_id=doc_id,
                file_path=file_path,
                department=department,
                doc_type=doc_type,
                upload_time=upload_time,
                chunking_strategy=chunking_strategy,
                visibility_scope=visibility_scope.value,
                owner_user_id=owner_user_id,
                project_ids=list(raw.get("project_ids") or []),
                status=DocumentStatus.ACTIVE.value,
                version=str(raw.get("version", "v1.0")),
                is_latest=bool(raw.get("is_latest", True)),
            )
        except Exception:
            return IngestionResult(doc_id=doc_id, status=DocumentStatus.PARSE_FAILED.value)

        try:
            self._index_documents(documents)
        except Exception:
            self._update_metadata_status(doc_id, DocumentStatus.INDEX_FAILED, chunk_count=len(documents))
            return IngestionResult(doc_id=doc_id, status=DocumentStatus.INDEX_FAILED.value)

        self._update_metadata_status(doc_id, DocumentStatus.ACTIVE, chunk_count=len(documents))
        return IngestionResult(
            doc_id=doc_id,
            status=DocumentStatus.ACTIVE.value,
            chunk_count=len(documents),
        )

    def _index_documents(self, documents: list[Any]) -> None:
        """将单个文档的 chunk 列表增量写入向量索引（按 doc_id upsert，不覆盖已有其他文档索引）。

        系统论说明：
        - 作为接入流程最后一步，失败时触发 index_failed 回滚；
        - 若全部 chunk 归属同一 doc_id，走增量 upsert_document_chunks（O(1) 单文档复杂度）；
        - 若包含多份文档（如 ingest_from_manifest 全量刷新），走 index_documents 批量构建。
        """
        from app.vectorstore.milvus_client import get_knowledge_vectorstore

        vs = get_knowledge_vectorstore()
        doc_ids = {str(getattr(doc, "metadata", {}).get("doc_id", "")) for doc in documents if hasattr(doc, "metadata")}
        doc_ids.discard("")
        if len(doc_ids) == 1:
            vs.upsert_document_chunks(next(iter(doc_ids)), documents)
        else:
            vs.index_documents(documents)

    def _load_metadata_list(self) -> list[dict[str, Any]]:
        """读取当前 metadata 列表。"""
        return json.loads(self._metadata_path.read_text(encoding="utf-8"))

    def _save_metadata(
        self,
        *,
        doc_id: str,
        filename: str,
        department: str,
        doc_type: str,
        upload_time: str,
        checksum: str,
        status: DocumentStatus,
        title: str = "",
        visibility_scope: VisibilityScope = VisibilityScope.DEPARTMENT,
        owner_user_id: str = "",
        storage_path: str = "",
        chunk_count: int = 0,
    ) -> None:
        """将文档 metadata 持久化到 knowledge_metadata.json。

        系统论说明：
        - 每个文档在接入流程中仅写入一次 metadata，后续状态变更通过 _update_metadata_status；
        - metadata 同时作为文档管理入口和检索侧 ACL 过滤的数据源。
        """
        metadata_list = self._load_metadata_list()
        doc = DocumentMetadata(
            doc_id=doc_id,
            title=title,
            source_file=filename,
            department=department,
            visibility_scope=visibility_scope,
            owner_user_id=owner_user_id,
            status=status,
            version="v1.0",
            is_latest=True,
            effective_at=upload_time,
            upload_time=upload_time,
            checksum=checksum,
            doc_type=doc_type,
            chunk_count=chunk_count,
            storage_path=storage_path,
        )
        metadata_list.append(doc.model_dump(mode="json"))
        self._metadata_path.write_text(
            json.dumps(metadata_list, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def ingest_from_manifest(
        self,
        manifest_path: Path,
        *,
        persist_index: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """按 manifest.json 幂等批量接入真实文档，并统一构建带 ACL/版本元数据的检索索引。

        特点：
        - 按稳定 doc_id + checksum 去重，重复执行不产生重复文档；
        - 保留每份文档真实的 visibility_scope、department、owner_user_id、status、version、is_latest；
        - 真实统计入库 chunk 数、P50/P95 chunks/doc、ACL 分布与失败明细，绝不以估算替代实测。
        """
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = manifest.get("documents", [])
        base_dir = manifest_path.parent

        existing_list = self._load_metadata_list()
        existing_by_id: dict[str, dict[str, Any]] = {
            str(item.get("doc_id")): item for item in existing_list if item.get("doc_id")
        }

        all_chunks: list[Any] = []
        chunk_counts: list[int] = []
        by_scope: dict[str, int] = {}
        by_status: dict[str, int] = {}
        failed_docs: list[dict[str, str]] = []
        ingested = 0
        skipped_unchanged = 0
        upload_time = datetime.now(timezone.utc).isoformat()

        for entry in entries:
            doc_id = str(entry["doc_id"])
            title = str(entry.get("title", ""))
            file_path = base_dir / str(entry["relative_path"])
            department = str(entry.get("department", ""))
            doc_type = str(entry.get("doc_type") or file_path.suffix.lstrip(".") or "txt").lower()
            visibility_scope = VisibilityScope(str(entry.get("visibility_scope", VisibilityScope.DEPARTMENT.value)))
            owner_user_id = str(entry.get("owner_user_id", ""))
            project_ids = list(entry.get("project_ids") or [])
            status = DocumentStatus(str(entry.get("status", DocumentStatus.ACTIVE.value)))
            version = str(entry.get("version", "v1.0"))
            is_latest = bool(entry.get("is_latest", True))
            effective_at = str(entry.get("effective_at", upload_time))

            if not file_path.exists():
                failed_docs.append({"doc_id": doc_id, "error": f"file not found: {file_path}"})
                continue

            content = file_path.read_bytes()
            checksum = compute_checksum(content)
            prev = existing_by_id.get(doc_id)
            unchanged = (
                not force
                and prev is not None
                and prev.get("checksum") == checksum
                and prev.get("status") == status.value
                and prev.get("is_latest") == is_latest
                and prev.get("visibility_scope") == visibility_scope.value
            )

            try:
                raw_documents, section_paths = self._parser.parse(file_path, doc_type)
                strategy = self._parser._resolver.resolve(doc_type, title)
                chunks = self._parser.split(
                    raw_documents,
                    section_paths,
                    doc_id=doc_id,
                    file_path=file_path,
                    department=department,
                    doc_type=doc_type,
                    upload_time=effective_at or upload_time,
                    chunking_strategy=strategy,
                    visibility_scope=visibility_scope.value,
                    owner_user_id=owner_user_id,
                    project_ids=project_ids,
                    status=status.value,
                    version=version,
                    is_latest=is_latest,
                )
            except Exception as exc:
                failed_docs.append({"doc_id": doc_id, "error": str(exc)})
                continue

            if not chunks:
                failed_docs.append({"doc_id": doc_id, "error": "parsed 0 chunks"})
                continue

            all_chunks.extend(chunks)
            chunk_counts.append(len(chunks))
            by_scope[visibility_scope.value] = by_scope.get(visibility_scope.value, 0) + 1
            by_status[status.value] = by_status.get(status.value, 0) + 1

            doc_meta = DocumentMetadata(
                doc_id=doc_id,
                title=title,
                source_file=file_path.name,
                department=department,
                visibility_scope=visibility_scope,
                owner_user_id=owner_user_id,
                project_ids=project_ids,
                status=status,
                version=version,
                is_latest=is_latest,
                effective_at=effective_at,
                upload_time=prev.get("upload_time", upload_time) if prev else upload_time,
                checksum=checksum,
                doc_type=doc_type,
                chunk_count=len(chunks),
                storage_path=str(file_path),
            )
            existing_by_id[doc_id] = doc_meta.model_dump(mode="json")
            if unchanged:
                skipped_unchanged += 1
            else:
                ingested += 1

        self._metadata_path.write_text(
            json.dumps(list(existing_by_id.values()), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if persist_index:
            self._index_documents(all_chunks)

        sorted_counts = sorted(chunk_counts)
        p50 = sorted_counts[len(sorted_counts) // 2] if sorted_counts else 0
        p95_idx = min(len(sorted_counts) - 1, int(len(sorted_counts) * 0.95)) if sorted_counts else 0
        p95 = sorted_counts[p95_idx] if sorted_counts else 0

        return {
            "manifest": str(manifest_path),
            "planned_docs": len(entries),
            "ingested_docs": ingested,
            "skipped_unchanged_docs": skipped_unchanged,
            "failed_docs": failed_docs,
            "indexed_docs": len(chunk_counts),
            "total_chunks": len(all_chunks),
            "avg_chunks_per_doc": round(len(all_chunks) / len(chunk_counts), 2) if chunk_counts else 0.0,
            "p50_chunks_per_doc": p50,
            "p95_chunks_per_doc": p95,
            "by_scope": by_scope,
            "by_status": by_status,
        }

    def _update_metadata_status(self, doc_id: str, status: DocumentStatus, chunk_count: int | None = None) -> None:
        """更新文档状态。

        系统论说明：
        - 用于重试流程中从 parse_failed/index_failed 恢复到 active；
        - 状态变更时同步更新 chunk_count，保持 metadata 一致性。
        """
        metadata_list = self._load_metadata_list()
        for item in metadata_list:
            if item.get("doc_id") == doc_id:
                item["status"] = status.value
                if chunk_count is not None:
                    item["chunk_count"] = chunk_count
                break
        self._metadata_path.write_text(
            json.dumps(metadata_list, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def ingest_from_manifest(
        self,
        manifest_path: Path,
        *,
        persist_index: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """按 manifest.json 幂等批量接入真实文档，并统一构建带 ACL/版本元数据的检索索引。

        特点：
        - 按稳定 doc_id + checksum 去重，重复执行不产生重复文档；
        - 保留每份文档真实的 visibility_scope、department、owner_user_id、status、version、is_latest；
        - 真实统计入库 chunk 数、P50/P95 chunks/doc、ACL 分布与失败明细，绝不以估算替代实测。
        """
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = manifest.get("documents", [])
        base_dir = manifest_path.parent

        existing_list = self._load_metadata_list()
        existing_by_id: dict[str, dict[str, Any]] = {
            str(item.get("doc_id")): item for item in existing_list if item.get("doc_id")
        }

        all_chunks: list[Any] = []
        chunk_counts: list[int] = []
        by_scope: dict[str, int] = {}
        by_status: dict[str, int] = {}
        failed_docs: list[dict[str, str]] = []
        ingested = 0
        skipped_unchanged = 0
        upload_time = datetime.now(timezone.utc).isoformat()

        for entry in entries:
            doc_id = str(entry["doc_id"])
            title = str(entry.get("title", ""))
            file_path = base_dir / str(entry["relative_path"])
            department = str(entry.get("department", ""))
            doc_type = str(entry.get("doc_type") or file_path.suffix.lstrip(".") or "txt").lower()
            visibility_scope = VisibilityScope(str(entry.get("visibility_scope", VisibilityScope.DEPARTMENT.value)))
            owner_user_id = str(entry.get("owner_user_id", ""))
            project_ids = list(entry.get("project_ids") or [])
            status = DocumentStatus(str(entry.get("status", DocumentStatus.ACTIVE.value)))
            version = str(entry.get("version", "v1.0"))
            is_latest = bool(entry.get("is_latest", True))
            effective_at = str(entry.get("effective_at", upload_time))

            if not file_path.exists():
                failed_docs.append({"doc_id": doc_id, "error": f"file not found: {file_path}"})
                continue

            content = file_path.read_bytes()
            checksum = compute_checksum(content)
            prev = existing_by_id.get(doc_id)
            unchanged = (
                not force
                and prev is not None
                and prev.get("checksum") == checksum
                and prev.get("status") == status.value
                and prev.get("is_latest") == is_latest
                and prev.get("visibility_scope") == visibility_scope.value
            )

            try:
                raw_documents, section_paths = self._parser.parse(file_path, doc_type)
                strategy = self._parser._resolver.resolve(doc_type, title)
                chunks = self._parser.split(
                    raw_documents,
                    section_paths,
                    doc_id=doc_id,
                    file_path=file_path,
                    department=department,
                    doc_type=doc_type,
                    upload_time=effective_at or upload_time,
                    chunking_strategy=strategy,
                    visibility_scope=visibility_scope.value,
                    owner_user_id=owner_user_id,
                    project_ids=project_ids,
                    status=status.value,
                    version=version,
                    is_latest=is_latest,
                )
            except Exception as exc:
                failed_docs.append({"doc_id": doc_id, "error": str(exc)})
                continue

            if not chunks:
                failed_docs.append({"doc_id": doc_id, "error": "parsed 0 chunks"})
                continue

            all_chunks.extend(chunks)
            chunk_counts.append(len(chunks))
            by_scope[visibility_scope.value] = by_scope.get(visibility_scope.value, 0) + 1
            by_status[status.value] = by_status.get(status.value, 0) + 1

            doc_meta = DocumentMetadata(
                doc_id=doc_id,
                title=title,
                source_file=file_path.name,
                department=department,
                visibility_scope=visibility_scope,
                owner_user_id=owner_user_id,
                project_ids=project_ids,
                status=status,
                version=version,
                is_latest=is_latest,
                effective_at=effective_at,
                upload_time=prev.get("upload_time", upload_time) if prev else upload_time,
                checksum=checksum,
                doc_type=doc_type,
                chunk_count=len(chunks),
                storage_path=str(file_path),
            )
            existing_by_id[doc_id] = doc_meta.model_dump(mode="json")
            if unchanged:
                skipped_unchanged += 1
            else:
                ingested += 1

        self._metadata_path.write_text(
            json.dumps(list(existing_by_id.values()), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        if persist_index:
            self._index_documents(all_chunks)

        sorted_counts = sorted(chunk_counts)
        p50 = sorted_counts[len(sorted_counts) // 2] if sorted_counts else 0
        p95_idx = min(len(sorted_counts) - 1, int(len(sorted_counts) * 0.95)) if sorted_counts else 0
        p95 = sorted_counts[p95_idx] if sorted_counts else 0

        return {
            "manifest": str(manifest_path),
            "planned_docs": len(entries),
            "ingested_docs": ingested,
            "skipped_unchanged_docs": skipped_unchanged,
            "failed_docs": failed_docs,
            "indexed_docs": len(chunk_counts),
            "total_chunks": len(all_chunks),
            "avg_chunks_per_doc": round(len(all_chunks) / len(chunk_counts), 2) if chunk_counts else 0.0,
            "p50_chunks_per_doc": p50,
            "p95_chunks_per_doc": p95,
            "by_scope": by_scope,
            "by_status": by_status,
        }
