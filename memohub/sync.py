"""离线生成发布页并管理版本，联网端只接收单页请求。"""

import json
import re
import time
import uuid
from pathlib import Path

from .core import FIELDS, TASK_FIELDS, key_for, location, parts, structured
from .storage import canonical, digest, identifier, parse, read, require, safe, write


def summary(body, key):
    sections = parts(body)[1]
    return {name: sections[label] for name, label in FIELDS.items()
            if label in sections and (key == 'project' or name in TASK_FIELDS)}


def target(repo, project, key):
    """限定 GitHub 仓库和目标路径，禁止自由拼接文件名。"""
    require(re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_-]+", repo), "仓库名须为 owner/repo")
    require(key == "project" or key.startswith("task/"))
    return f"Projects/{identifier(project)}/{location(key)}"


def render(project, key, fields):
    """只用授权的结构化变更构造独立交接页，不复制原文及本地链接。"""
    task = key[5:] if key != "project" else ""
    require(key == key_for(task))
    safe_fields = structured(fields, task)
    return f"# {identifier(project)}" + (f" / {task}" if task else "") + "\n" + "".join(
        f"\n## {label}\n\n{safe_fields[name]}\n" for name, label in FIELDS.items()
        if name in safe_fields)


class Outbox:
    """状态保存在共享运行目录中。所有调用在 Core.session 锁内完成。"""

    def __init__(self, core):
        """加载独立于 Obsidian 的授权与队列。不存在时默认禁止上传。"""
        require(core.domain == "shared", "仅共享域允许同步")
        self.core = core
        self.path = safe(core.runtime / "sync" / (core.project + ".json"))
        self.records = json.loads(read(self.path)) if self.path.exists() else {}

    def persist(self):
        """整体替换状态，禁止写入下次无法读取的超大队列。"""
        data = canonical(self.records)
        require(len(data.encode()) < 65536, "队列容量不足")
        write(self.path, data)

    def configure(self, task, repo, interval=1800, remote=None):
        """本机授权单个范围，空仓库表示关闭并清除尚未发送的内容。"""
        require(not self.core.agent, "模型不能修改同步权限")
        key = key_for(task)
        if repo:
            target(repo, self.core.project, key)
            require(type(interval) is int and 30 <= interval <= 86400)
            previous = self.records.get(key, {})
            require(not previous or previous["repo"] == repo, "切换仓库前请先停用")
            if not previous:
                path = safe(self.core.folder / location(key))
                previous = {"baseline": {}, "seen": ""}
                if path.exists():
                    raw = read(path)
                    meta, body = parse(raw, self.core.project, key)
                    require(meta['status'] == 'active')
                    previous.update(seen=digest(raw), baseline={
                        k: digest(v) for k, v in summary(body, key).items()})
                if remote and 'fields' in remote:
                    # 只继承已发布且本地相同的字段，其他历史小节仍受基线保护。
                    fields = remote['fields']
                    require(all(previous['baseline'].get(k) == digest(v) for k, v in fields.items()),
                            '远端与本地内容不同，请先核对共享页')
                    for name in fields:
                        previous['baseline'].pop(name)
                    previous.update(sha=remote['sha'], confirmed=digest(render(self.core.project, key, fields)))
            self.records[key] = {**previous, "repo": repo, "interval": interval}
        else:
            self.records.pop(key, None)
        self.persist()

    def observe(self, key, row, now=None):
        """按授权时的小节指纹筛选变更，失效或格式异常时暂停发送。"""
        record = self.records.get(key)
        if not record or record.get('remove') or record.get('blocked') not in (None, 'invalid_summary'):
            return
        if not row and record.get('seen') == '' and not safe(self.core.folder / location(key)).exists():
            return
        if row and row['version'] == record.get('seen') and not record.get('blocked'):
            return
        try:
            require(row and 'baseline' in record)
            fields = {k: v for k, v in summary(row['body'], key).items()
                      if v and digest(v) != record['baseline'].get(k)}
            if not fields and not record.get('sha') and not record.get('uncertain'):
                for name in ('fields', 'source', 'due', 'blocked'):
                    record.pop(name, None)
                record.update(seen=row['version'])
                self.persist()
                return
            require(key == 'project' or {'progress', 'next'} <= fields.keys())
            content = render(self.core.project, key, fields)
        except ValueError:
            if not record.get('blocked'):
                record.update(blocked='invalid_summary')
                record.pop('due', None)
                record.pop('fields', None)
                self.persist()
            return
        now = time.time() if now is None else now
        record.pop('blocked', None)
        record.update(source=row['version'], seen=row['version'], fields=fields, saved=now)
        if digest(content) == record.get("confirmed") and not record.get("uncertain"):
            record.pop("due", None)
        else:
            # 连续写入只替换内容，避免一直延后发送。
            record.setdefault("due", now + record["interval"])
        self.persist()

    def status(self):
        """向 Agent 仅返回同步时间、状态和版本，不泄露队列正文。"""
        return {key: {field: value for field, value in row.items() if field in (
            "interval", "saved", "due", "sent", "sha", "blocked", "attempts", "remove", "uncertain")}
                for key, row in self.records.items()}

    def tick(self, db, exchange, *, now=None, force=None):
        """锁内重查授权及版本，按期限发送有效页，冲突保留两端版本。"""
        now = time.time() if now is None else now
        rows = self.core.visible(db)
        for key in list(self.records):
            record = self.records.get(key)
            if force is not None and key != force:
                continue
            if not record or record.get("blocked") or "due" not in record:
                continue
            if force is None and record["due"] > now:
                continue
            claim = self.claim(key, rows, max(now, record["due"]))
            if not claim:
                continue
            claim_id, req = claim
            self.core.authorize()
            try:
                result = exchange(req)
            except (OSError, TimeoutError):
                result = {"state": "retry"}
            self.complete(key, claim_id, req, result, now)
        return self.status()

    def claim(self, key, rows, now=None):
        """标记一份到期请求并复制其内容，供网络子进程在锁外发送。"""
        now = time.time() if now is None else now
        record = self.records.get(key)
        if not record or record.get("blocked") or "due" not in record or record["due"] > now:
            return None
        row = rows.get(key)
        removal = record.get("remove") is True and record.get("fields") is None
        path = self.core.folder / location(key)
        source_matches = (digest(read(path)) == record.get("source") if path.exists() else False) \
            if removal else bool(row and row["version"] == record.get("source"))
        if not source_matches:
            record.update(blocked="local_version_changed")
            record.pop("fields", None)
            record.pop("source", None)
            record.pop("due", None)
            self.persist()
            return None
        if record.get('claim') and record.get('lease', 0) > time.time():
            return None
        claim = uuid.uuid4().hex
        record.update(uncertain=True, claim=claim, lease=time.time() + 130)
        self.persist()
        request = {"repo": record["repo"], "project": self.core.project, "key": key,
                   "sha": record.get("sha"), "fields": record.get("fields"),
                   "source": record.get("source")}
        return claim, request

    def complete(self, key, claim, request, result, now=None):
        """回写网络结果，仅更新与请求相同的队列代次。"""
        now = time.time() if now is None else now
        record = self.records.get(key)
        if not record or record.get("claim") != claim:
            return
        record.pop("claim", None)
        record.pop('lease', None)
        if result["state"] == "confirmed":
            record.pop("uncertain", None)
            for name in ("attempts", "due"):
                record.pop(name, None)
            record.update(sha=result["sha"], sent=now)
            if request["fields"] is None:
                self.records.pop(key)
            else:
                record["confirmed"] = digest(render(self.core.project, key, request["fields"]))
                if record.get("source") != request.get("source"):
                    # 网络期间有新保存时，以回读确认的 SHA 作为下一版基准。
                    record["due"] = now
        elif result["state"] == "retry":
            attempts = record.get("attempts", 0)
            delay = (60, 900, 3600, 21600)[min(attempts, 3)]
            record.update(uncertain=True, attempts=attempts + 1,
                          due=now + max(delay, result.get("delay", 0)))
        else:
            record.pop("uncertain", None)
            record["blocked"] = result["state"]
            if result['state'] == 'conflict':
                folder = self.core.runtime / 'conflicts' / self.core.project
                write(folder / f'{time.time_ns()}.json',
                      canonical({'local': request, 'remote': result['remote']}))
        self.persist()


def configure(core, repo, task="", interval=1800, remote=None):
    """在授权锁内修改同步范围，不读取历史笔记作为发布材料。"""
    with core.session():
        box = Outbox(core)
        box.configure(task, repo, interval, remote)
        return box.status()


def handoff(core, task=""):
    """加速已授权的待发任务，实际发送由独立后台完成。"""
    with core.session():
        box = Outbox(core)
        target_key = key_for(task)
        require(target_key in box.records, "未启用此项同步")
        row = box.records[target_key]
        if "due" in row and not row.get("blocked"):
            row["due"] = time.time()
            box.persist()
        return box.status()
