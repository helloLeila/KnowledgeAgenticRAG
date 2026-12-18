"""聊天历史服务。

生产化升级说明：
1. 支持双后端持久化：当 PostgreSQL 业务库可用（且测试未显式指定独立 JSON 路径）时，自动读写 `chat_sessions` / `chat_turns` 关系表，
   彻底支持多进程/多副本无状态部署；
2. 本地文件回退路径改用临时文件 + `os.replace` 原子落盘，避免并发写截断导致 JSON 损坏；
3. 新增 `get_recent_turns` 滑动窗口读取接口，为多轮对话指代消解与意图路由提供短期记忆；
4. 全面升级为时区感知的 `datetime.now(UTC)`，消除 Python 3.12+ `utcnow()` 废弃告警。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy import text

from app.core.config import DATA_ROOT, get_settings
from app.models.domain import ChatTurn, HistorySession, SourceCitation

logger = logging.getLogger(__name__)
DEFAULT_CHAT_HISTORY_PATH = DATA_ROOT / "chat_history.json"


def _utc_iso() -> str:
    return datetime.now(UTC).isoformat()


def _utc_display() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


class HistoryService:
    """维护聊天历史（优先 PostgreSQL 持久化，平滑回退原子 JSON 存储）。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._path: Path = Path(self._settings.chat_history_path)
        self._pg_engine = self._try_resolve_postgres_engine()
        if self._pg_engine is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if not self._path.exists():
                self._atomic_write_json({})

    def _try_resolve_postgres_engine(self):
        """若未在测试中显式覆写 chat_history_path 且当前业务后端为 PostgreSQL，则复用关系库引擎。"""
        if self._path != DEFAULT_CHAT_HISTORY_PATH:
            return None
        try:
            from app.services.business_db_service import get_business_database_service

            db_svc = get_business_database_service()
            if db_svc.backend_name == "postgres":
                return db_svc._engine
        except Exception as exc:
            logger.debug("HistoryService 未启用 PostgreSQL，回退原子文件存储：%s", exc)
        return None

    def list_sessions(self, user_id: str, page: int = 1, page_size: int = 20) -> tuple[list[HistorySession], int]:
        """分页返回用户会话列表。"""
        if self._pg_engine is not None:
            return self._pg_list_sessions(user_id, page=page, page_size=page_size)

        sessions = list(self._load_all().get(user_id, {}).values())
        sessions.sort(key=lambda item: str(item.get("updated_at", "")), reverse=True)
        total = len(sessions)
        start = max(page - 1, 0) * page_size
        end = start + page_size
        return [HistorySession.model_validate(item) for item in sessions[start:end]], total

    def append_turn(
        self,
        *,
        user_id: str,
        session_id: str,
        title: str,
        role: str,
        content: str,
        sources: list[dict[str, object]] | None = None,
        artifacts: list[dict[str, object]] | None = None,
    ) -> None:
        """追加单轮对话消息。"""
        normalized_sources = [
            SourceCitation(
                doc_id=str(item.get("doc_id", "")),
                source_file=str(item.get("source_file", "")),
                page_num=int(item.get("page_num", 1) or 1),
                department=str(item.get("department", "")),
                score=float(item.get("score", 0.0) or 0.0),
                snippet=str(item.get("snippet", "")),
            ).model_dump()
            for item in (sources or [])
        ]
        normalized_artifacts = list(artifacts or [])

        if self._pg_engine is not None:
            self._pg_append_turn(
                user_id=user_id,
                session_id=session_id,
                title=title,
                role=role,
                content=content,
                sources=normalized_sources,
                artifacts=normalized_artifacts,
            )
            return

        payload = self._load_all()
        user_sessions = payload.setdefault(user_id, {})
        is_new_session = session_id not in user_sessions
        now_iso = _utc_iso()
        session = user_sessions.setdefault(
            session_id,
            {
                "session_id": session_id,
                "title": title,
                "updated_at": now_iso,
                "turns": [],
            },
        )
        # 仅在会话首次创建时自动生成标题，防止覆盖用户手动重命名
        if is_new_session:
            session["title"] = title
        session["updated_at"] = now_iso
        session["turns"].append(
            ChatTurn(
                role=role,
                content=content,
                created_at=_utc_display(),
                sources=[SourceCitation.model_validate(item) for item in normalized_sources],
                artifacts=normalized_artifacts,
            ).model_dump()
        )
        self._save_all(payload)

    def get_recent_turns(self, user_id: str, session_id: str, limit: int = 6) -> list[dict[str, str]]:
        """获取指定会话最近 N 条消息（供多轮指代消解与上下文窗口注入，自动排除当前尚未回复的末尾空白态）。"""
        if self._pg_engine is not None:
            with self._pg_engine.begin() as conn:
                rows = conn.execute(
                    text(
                        """
                        SELECT role, content FROM chat_turns
                        WHERE user_id = :uid AND session_id = :sid
                        ORDER BY id DESC LIMIT :lim
                        """
                    ),
                    {"uid": user_id, "sid": session_id, "lim": limit},
                ).mappings().all()
            return [{"role": str(r["role"]), "content": str(r["content"])} for r in reversed(rows)]

        session = self._load_all().get(user_id, {}).get(session_id)
        if not session:
            return []
        turns = session.get("turns", [])
        if not isinstance(turns, list):
            return []
        recent = turns[-limit:]
        return [
            {"role": str(t.get("role", "")), "content": str(t.get("content", ""))}
            for t in recent
            if isinstance(t, dict) and t.get("content")
        ]

    def get_last_assistant_content(self, user_id: str, session_id: str) -> str:
        """返回指定会话最近一条助手消息正文。"""
        for turn in reversed(self.get_recent_turns(user_id, session_id, limit=8)):
            if turn.get("role") == "assistant":
                return str(turn.get("content") or "")
        return ""

    def rename_session(self, user_id: str, session_id: str, title: str) -> bool:
        """重命名会话。"""
        clean_title = title.strip()[:60]
        if self._pg_engine is not None:
            with self._pg_engine.begin() as conn:
                res = conn.execute(
                    text(
                        """
                        UPDATE chat_sessions
                        SET title = :title, updated_at = :now
                        WHERE session_id = :sid AND user_id = :uid
                        """
                    ),
                    {"title": clean_title, "now": _utc_iso(), "sid": session_id, "uid": user_id},
                )
            return bool(res.rowcount and res.rowcount > 0)

        payload = self._load_all()
        session = payload.get(user_id, {}).get(session_id)
        if session is None:
            return False
        session["title"] = clean_title
        session["updated_at"] = _utc_iso()
        self._save_all(payload)
        return True

    def delete_session(self, user_id: str, session_id: str) -> bool:
        """删除会话及其全部轮次。"""
        if self._pg_engine is not None:
            with self._pg_engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM chat_turns WHERE session_id = :sid AND user_id = :uid"),
                    {"sid": session_id, "uid": user_id},
                )
                res = conn.execute(
                    text("DELETE FROM chat_sessions WHERE session_id = :sid AND user_id = :uid"),
                    {"sid": session_id, "uid": user_id},
                )
            return bool(res.rowcount and res.rowcount > 0)

        payload = self._load_all()
        user_sessions = payload.setdefault(user_id, {})
        deleted = user_sessions.pop(session_id, None) is not None
        self._save_all(payload)
        return deleted

    # ===== PostgreSQL 持久化辅助方法 =====

    def _pg_append_turn(
        self,
        *,
        user_id: str,
        session_id: str,
        title: str,
        role: str,
        content: str,
        sources: list[dict[str, object]],
        artifacts: list[dict[str, object]],
    ) -> None:
        now_iso = _utc_iso()
        with self._pg_engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO chat_sessions (session_id, user_id, title, updated_at)
                    VALUES (:sid, :uid, :title, :now)
                    ON CONFLICT (session_id) DO UPDATE SET updated_at = EXCLUDED.updated_at
                    """
                ),
                {"sid": session_id, "uid": user_id, "title": title, "now": now_iso},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO chat_turns (session_id, user_id, role, content, sources_json, artifacts_json, created_at)
                    VALUES (:sid, :uid, :role, :content, :sources, :artifacts, :created_at)
                    """
                ),
                {
                    "sid": session_id,
                    "uid": user_id,
                    "role": role,
                    "content": content,
                    "sources": json.dumps(sources, ensure_ascii=False),
                    "artifacts": json.dumps(artifacts, ensure_ascii=False),
                    "created_at": _utc_display(),
                },
            )

    def _pg_list_sessions(self, user_id: str, *, page: int, page_size: int) -> tuple[list[HistorySession], int]:
        offset = max(page - 1, 0) * page_size
        with self._pg_engine.begin() as conn:
            total = int(
                conn.execute(
                    text("SELECT COUNT(*) FROM chat_sessions WHERE user_id = :uid"),
                    {"uid": user_id},
                ).scalar()
                or 0
            )
            session_rows = conn.execute(
                text(
                    """
                    SELECT session_id, title, updated_at
                    FROM chat_sessions
                    WHERE user_id = :uid
                    ORDER BY updated_at DESC
                    LIMIT :lim OFFSET :off
                    """
                ),
                {"uid": user_id, "lim": page_size, "off": offset},
            ).mappings().all()

            items: list[HistorySession] = []
            for s_row in session_rows:
                sid = str(s_row["session_id"])
                turn_rows = conn.execute(
                    text(
                        """
                        SELECT role, content, sources_json, artifacts_json, created_at
                        FROM chat_turns
                        WHERE session_id = :sid AND user_id = :uid
                        ORDER BY id ASC
                        """
                    ),
                    {"sid": sid, "uid": user_id},
                ).mappings().all()
                turns = [
                    ChatTurn(
                        role=str(t["role"]),
                        content=str(t["content"]),
                        created_at=str(t["created_at"]),
                        sources=[SourceCitation.model_validate(s) for s in json.loads(str(t["sources_json"] or "[]"))],
                        artifacts=list(json.loads(str(t["artifacts_json"] or "[]"))),
                    )
                    for t in turn_rows
                ]
                items.append(
                    HistorySession(
                        session_id=sid,
                        title=str(s_row["title"]),
                        updated_at=str(s_row["updated_at"]),
                        turns=turns,
                    )
                )
        return items, total

    # ===== 本地原子 JSON 存储辅助方法 =====

    def _load_all(self) -> dict[str, dict[str, dict[str, object]]]:
        if not self._path.exists():
            return {}
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("chat_history.json 解析失败，已回退空会话字典：%s", self._path)
            return {}

    def _save_all(self, payload: dict[str, object]) -> None:
        self._atomic_write_json(payload)

    def _atomic_write_json(self, payload: dict[str, object]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._path.with_suffix(f".{os.getpid()}.tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, self._path)


@lru_cache
def get_history_service() -> HistoryService:
    return HistoryService()
