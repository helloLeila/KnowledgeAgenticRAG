"""从授权项目的 Markdown 重建本地索引，增量保存和恢复。"""

import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .storage import (Refused, canonical, digest, encode, identifier, lock,
                      parse, read, require, safe, text, write)


FIELDS = {"goal": "目标", "constraints": "约束", "decision": "决定",
          "progress": "进展", "evidence": "验证", "blocked": "阻塞",
          "pending": "待定", "next": "下一步"}
TASK_FIELDS = {"progress", "evidence", "blocked", "next"}
NOTE_FOLDERS = (
    "01-项目规则",
    "02-系统设计",
    "03-同步与多机",
    "04-验证",
    "99-历史方案",
)


def key_for(task):
    """按任务名构造逻辑键，空字符串表示项目总结。"""
    return "project" if task == "" else "task/" + identifier(task)


def location(key):
    """从逻辑键生成相对路径，拒绝越界和未知笔记。"""
    if key == "project":
        return "PROJECT.md"
    if key.startswith("task/"):
        return f"Tasks/{identifier(key[5:])}/current.md"
    require(key.startswith("note/"))
    relative = key[5:]
    folder, separator, name = relative.partition("/")
    require(folder in NOTE_FOLDERS and separator and
            re.fullmatch(r"[\w一-龥 -]{1,80}", name))
    return relative + ".md"


def parts(body):
    """按二级标题拆分笔记，保留用户自定义内容，重复标题拒绝覆盖。"""
    items = re.split(r"^## ([^\n]+)\n", body + "\n", flags=re.M)
    sections = dict(zip(items[1::2], map(str.strip, items[2::2])))
    require(len(sections) == len(items) // 2, "请先合并重复的小节标题")
    return items[0].strip(), sections


def structured(fields, task):
    """检查有限的摘要字段，返回可合并的变更，拒绝日志和未知输入，并在拒绝时标记具体字段名。"""
    require(type(fields) is dict and fields and fields.keys() <= (TASK_FIELDS if task else FIELDS.keys()),
            "摘要字段名不在允许集合内", code="unknown_summary_field")
    return {name: text(value, 600, publish=True, field=name) for name, value in fields.items()}


def register(root, domain, project, workspace, agent=False):
    """本机登记目录和模型权限，已经绑定的项目禁止静默改绑。"""
    identifier(project)
    require(domain in ("private", "shared") and (not agent or domain == "shared"),
            "私密库禁止连接云模型")
    workspace = workspace.resolve(strict=True)
    require(workspace.is_dir() and not root.is_relative_to(workspace)
            and not workspace.is_relative_to(root), "工作区和记忆目录必须分开")
    runtime = root / "Runtime" / domain
    with lock(runtime):
        path = runtime / "access.json"
        policy = json.loads(read(path))
        require(project not in policy or policy[project]["workspace"] == str(workspace),
                "项目已绑定其他工作区")
        policy[project] = {"workspace": str(workspace), "agent": agent}
        write(path, canonical(policy))


class Core:
    """一次只处理一个固定工作区和数据域，不接收模型传来的路径。"""

    def __init__(self, root, domain, project, workspace, *, agent=False):
        """固定调用身份和目录，模型入口仅能连接共享域。"""
        require(domain in ("private", "shared") and (not agent or domain == "shared"),
                "无权读取该数据域")
        self.domain = domain
        self.root = safe(root)
        self.project = identifier(project)
        self.workspace = str(workspace.resolve(strict=True))
        self.agent = agent
        self.runtime = root / "Runtime" / domain
        self.folder = root / domain.title() / "Projects" / project

    def authorize(self):
        """每次操作重新检查绑定，策略缺失或已撤销时直接拒绝。"""
        entry = json.loads(read(self.runtime / "access.json")).get(self.project)
        require(entry and entry["workspace"] == self.workspace and
                (not self.agent or entry.get("agent") is True), "项目、目录或模型未获授权")

    @contextmanager
    def session(self, rebuild=False):
        """授权后锁定并刷新本项目，损坏索引仅在显式重建时保留副本后替换。"""
        with lock(self.runtime):
            self.authorize()
            path = safe(self.runtime / "index.sqlite")
            for suffix in ("-journal", "-wal", "-shm"):
                safe(path.with_name(path.name + suffix))
            if rebuild and path.exists():
                path.rename(self.runtime / f"old-{time.time_ns()}.sqlite")
            with closing(sqlite3.connect(path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("""CREATE TABLE IF NOT EXISTS notes(
                    project TEXT, name TEXT, title TEXT, status TEXT, version TEXT,
                    body TEXT, PRIMARY KEY(project,name))""")
                self.refresh(db)
                yield db

    def files(self):
        """只列固定笔记位置，不遍历代码、附件、隐藏目录或链接。"""
        if not safe(self.folder).exists():
            return
        for path in self.folder.iterdir():
            if path.name == "PROJECT.md":
                yield "project", path
            elif path.name in NOTE_FOLDERS and safe(path).is_dir():
                for note in path.iterdir():
                    if note.suffix == ".md" and re.fullmatch(r"[\w一-龥 -]{1,80}", note.stem):
                        yield "note/" + path.name + "/" + note.stem, note
            elif path.name == "Tasks" and safe(path).is_dir():
                for directory in path.iterdir():
                    if re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", directory.name):
                        yield key_for(directory.name), directory / "current.md"

    def refresh(self, db):
        """逐篇比对指纹并清除失效项，防止删除、手改或损坏后仍命中旧正文。"""
        old = dict(db.execute("SELECT name,version FROM notes WHERE project=?", (self.project,)))
        self.invalid = []
        for key, path in self.files():
            try:
                raw = read(path)
                version = digest(raw)
                if old.get(key) != version:
                    meta, body = parse(raw, self.project, key)
                    db.execute("INSERT OR REPLACE INTO notes VALUES (?,?,?,?,?,?)",
                               (self.project, key, meta["title"], meta["status"], version, body))
                old.pop(key, None)
            except (OSError, ValueError, RecursionError):
                self.invalid.append(key)
        db.executemany("DELETE FROM notes WHERE project=? AND name=?",
                       [(self.project, key) for key in old])

    def index(self, rebuild=False):
        """返回项目下的各状态计数及无效数量，不输出正文。"""
        with self.session(rebuild) as db:
            counts = dict(db.execute("SELECT status,count(*) FROM notes WHERE project=? GROUP BY status",
                                     (self.project,)))
            return {"counts": counts, "invalid": len(self.invalid)}

    def visible(self, db):
        """过滤过时项及引用失效资料的小节，避免把历史建议传给新会话。"""
        rows = {row["name"]: dict(row) for row in db.execute(
            "SELECT * FROM notes WHERE project=? AND status='active'", (self.project,))}
        valid = {location(key)[:-3] for key in rows}
        for row in rows.values():
            chunks = re.split(r"(?=^## )", row["body"], flags=re.M)
            kept = []
            for chunk in chunks:
                refs = re.findall(r"\[\[Projects/([^]|]+)", chunk)
                if all(ref.startswith(self.project + "/") and ref.split("/", 1)[1] in valid
                       for ref in refs):
                    kept.append(chunk)
            row["body"] = "".join(kept).strip()
        return rows

    def resume(self, task="", budget=4000):
        """返回指定项目和可选任务，按字符数限长，缺失或过期不自动替换。"""
        require(500 <= budget <= 12000)
        with self.session() as db:
            rows = self.visible(db)
            result = {}
            keys = ["project", key_for(task)] if task else ["project"]
            remaining = budget
            for index, key in enumerate(dict.fromkeys(keys)):
                row = rows.get(key)
                if not row:
                    result[key] = {"state": "missing_or_inactive"}
                    continue
                limit = budget * 2 // 5 if task and index == 0 else remaining
                body = row["body"]
                result[key] = {"version": row["version"], "source": location(key),
                               "body": body[:limit], "truncated": len(body) > limit}
                remaining -= len(body[:limit])
            return result

    def search(self, query):
        """在本项目有效资料中按标题优先匹配，最多给出五条摘要。"""
        query = text(query, 80).casefold()
        with self.session() as db:
            matches = []
            for key, row in self.visible(db).items():
                pos = row["body"].casefold().find(query)
                title_hit = query in row["title"].casefold()
                if title_hit or pos >= 0:
                    matches.append((not title_hit, key, {"key": key, "version": row["version"],
                                                        "title": row["title"],
                                                        "excerpt": row["body"][max(pos - 60, 0):pos + 160]}))
            return [item[2] for item in sorted(matches)[:5]]

    def replace(self, path, raw, proposed, expected):
        """保留旧版本，写入前检查并发编辑，冲突时另存建议版本。"""
        before = digest(raw) if raw else ""
        if proposed == raw:
            return {"version": before, "changed": False}
        history = self.runtime / "versions" / self.project
        if raw:
            write(history / (before + ".md"), raw)
        try:
            require(expected == before, "版本冲突，请重新读取")
            write(path, proposed, before)
        except Refused:
            write(history / ("conflict-" + digest(proposed) + ".md"), proposed)
            raise
        return {"version": digest(proposed), "changed": True}

    def save(self, fields, expected, task=""):
        """合并指定小节，保留其他内容，重复提交不增加版本。"""
        updates = structured(fields, task)
        key = key_for(task)
        with self.session() as db:
            path = safe(self.folder / location(key))
            raw = read(path) if path.exists() else ""
            if raw:
                meta, body = parse(raw, self.project, key)
                require(meta["status"] == "active", "旧记录已停用")
                intro, sections = parts(body)
            else:
                require(not task or "project" in self.visible(db), "先建立项目总结")
                require(not task or {"progress", "next"} <= fields.keys(), "请填写进度和下一步")
                meta = {"project_id": self.project, "title": task or self.project,
                        "kind": "checkpoint" if task else "project", "status": "active", "revision": 0}
                if task:
                    meta["task_id"] = task
                intro, sections = "# " + meta["title"], {}
            changed = any(sections.get(FIELDS[k]) != v for k, v in updates.items())
            if not changed:
                return {"version": digest(raw), "changed": False}
            sections.update({FIELDS[k]: v for k, v in updates.items()})
            body = intro + "".join(f"\n\n## {k}\n\n{v}" for k, v in sections.items())
            meta["revision"] = meta.get("revision", 1) + 1
            proposed = encode(meta, body)
            parse(proposed, self.project, key)
            result = self.replace(path, raw, proposed, expected)
            self.refresh(db)
            if self.domain == "shared":
                # 项目同步范围在本机单独授权，普通写入不会自动扩大可见范围。
                from .sync import Outbox
                Outbox(self).observe(key, self.visible(db).get(key))
            return result

    def expire(self, key, expected):
        """按版本停用一条笔记，保留原文供本机回查。"""
        with self.session() as db:
            path = self.folder / location(key)
            raw = read(path)
            meta, body = parse(raw, self.project, key)
            meta.update(status="expired", revision=meta.get("revision", 1) + 1)
            result = self.replace(path, raw, encode(meta, body), expected)
            self.refresh(db)
            if self.domain == "shared":
                from .sync import Outbox
                box = Outbox(self)
                record = box.records.get(key)
                if record:
                    if record.get("sha"):
                        record.update(remove=True, source=result["version"], due=time.time())
                        record.pop("fields", None)
                    else:
                        # 还未发布的条目删除队列，避免到期后再泄露已撤销内容。
                        box.records.pop(key, None)
                    box.persist()
            return result
