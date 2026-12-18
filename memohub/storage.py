"""双库的目录、身份边界和笔记格式。"""

import ctypes
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
from contextlib import contextmanager
from pathlib import Path

import yaml


class Refused(ValueError):
    """向外只报告固定原因，避免把输入内容写进错误输出。"""


def require(condition, reason="请求不符合记忆格式"):
    """条件不满足时中止操作，不回显输入。"""
    if not condition:
        raise Refused(reason)


def identifier(value):
    """校验可移植的项目或任务名，拒绝路径和大小写别名。"""
    require(isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", value),
            "标识只允许小写英文开头、数字、下划线和短横线")
    return value


def digest(text):
    """返回文本指纹，用于检测外部编辑。"""
    return hashlib.sha256(text.encode()).hexdigest()


def canonical(data):
    """以稳定顺序编码结构化数据，无法序列化时抛错。"""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)


SENSITIVE = re.compile(
    r"(?i)(?:\b(?:[a-z0-9_]*(?:key|token|secret|password|passwd|pwd|dsn)|authorization|cookie|"
    r"database_url|webhook)\b|密码|口令|密钥|令牌)\s*[\"']?\s*[:=：]|"
    r"\.env\b(?![、，。 文件])|-----BEGIN |://|\bbearer\s+\S+|"
    r"\b(?:gh[pousr]_|github_pat_|sk-|AKIA|xox[baprs]-)\S+|"
    r"[A-Za-z0-9_+=-]{36,}|(?m:^\s*(?:export\s+)?[A-Z_]\w*\s*=)|"
    r"Traceback \(most recent call last\)|[\x00-\x08\x0b-\x1f\u200b-\u200f\u202a-\u202e\ufeff]"
)


def text(value, limit=500, *, publish=False):
    """校验摘要字段，禁止可疑配置、终端记录和发布页外链。"""
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit)
    normalized = unicodedata.normalize("NFKC", value)
    require(not SENSITIVE.search(normalized), "疑似敏感内容，已拒绝")
    if publish:
        require(not re.search(r"[\n\r`#<>\[\]{}@/\\=]|\.env\b|(?:密码|密钥|令牌)\s*\S|"
                              r"(?i:\b(?:token|secret|password|webhook|key)\b)", normalized),
                "交接摘要含不允许的字段或格式")
    return value.strip()


def safe(path):
    """确保路径没有经过符号链接，已有文件不允许硬链接或特殊设备。"""
    require(path.is_absolute() and path.resolve() == path, "路径未隔离")
    if path.exists():
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
                "文件类型不受支持")
    return path


def read(path):
    """读取有限长度的普通文件，链接、过大或无效编码时失败。"""
    safe(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        data = stream.read(65537)
    require(len(data) <= 65536, "文件过大")
    return data.decode("utf-8")


def write(path, content, expected=None):
    """同目录原子替换文件。提供旧指纹时，版本不符将保留原件。"""
    safe(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content.encode())
            stream.flush()
            os.fsync(stream.fileno())
            if expected is not None:
                current = digest(read(path)) if path.exists() else ""
                require(current == expected, "版本冲突，请重新读取")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def lock(folder):
    """串行化同一数据域的写入和权限变更，异常退出自动释放。"""
    path = safe(folder / ".lock")
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def isolate(root, role):
    """为 macOS 命令施加不可逆的进程限制，系统不支持或失败时拒绝运行。"""
    require(sys.platform == "darwin", "此启动器需要 macOS 进程隔离")
    require(role in ("private", "shared", "sender"))
    safe(root)
    rules = ["(version 1)", "(allow default)"]
    if role != "sender":
        rules.append("(deny network*)")
    # 每个进程只能看到自己负责的记忆域，联网发送进程看不到任一库。
    for name in ("private", "shared"):
        if role != name:
            for path in (root / name.title(), root / "Runtime" / name):
                quoted = json.dumps(str(path), ensure_ascii=False)
                rules.append(f"(deny file-read* file-write* (subpath {quoted}))")
    if role == "sender":
        for path in (root.parent / "Documents", root.parent / "Desktop",
                     root.parent / "Downloads", root.parent / ".ssh",
                     root.parent / ".aws", root.parent / ".gnupg",
                     root.parent / ".codex" / "memories"):
            quoted = json.dumps(str(path), ensure_ascii=False)
            rules.append(f"(deny file-read* file-write* (subpath {quoted}))")
    if role == "private":
        quoted = json.dumps(str(root / "Exchange"), ensure_ascii=False)
        rules.append(f"(deny file-read* file-write* (subpath {quoted}))")
    api = ctypes.CDLL("/usr/lib/libsandbox.dylib")
    api.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.c_void_p]
    require(api.sandbox_init("\n".join(rules).encode(), 0, None) == 0, "无法启用进程隔离")


BASE = """filters:
  and:
    - 'file.inFolder("Projects")'
    - 'file.ext == "md"'
    - 'file.name == "PROJECT"'
    - 'kind == "project"'
    - 'status == "active"'
    - 'project_id != null'
properties:
  file.name:
    displayName: 打开总结
  note.title:
    displayName: 项目
  note.project_id:
    displayName: 项目标识
  file.mtime:
    displayName: 本地修改时间
views:
  - type: table
    name: 项目列表
    order: [note.title, file.name, file.mtime]
"""


def initialize(root, domain):
    """建立一个独立笔记库和运行目录，重复调用不覆盖已有笔记和配置。"""
    require(domain in ("private", "shared"))
    safe(root).mkdir(mode=0o700, exist_ok=True)
    require(root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077,
            "记忆根目录必须只允许当前用户访问")
    vault = root / domain.title()
    runtime = root / "Runtime" / domain
    for path in (vault / "Projects", runtime):
        safe(path).mkdir(mode=0o700, parents=True, exist_ok=True)
    if domain == "shared":
        safe(root / "Exchange").mkdir(mode=0o700, exist_ok=True)
    with lock(runtime):
        for path, body in ((vault / "记忆中心.base", BASE), (runtime / "access.json", "{}")):
            if not path.exists():
                write(path, body, "")


def encode(meta, body):
    """用标准 YAML 属性和 Markdown 正文生成 Obsidian 笔记。"""
    header = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
    return f"---\n{header}---\n\n{body.strip()}\n"


def parse(raw, project, key):
    """检查正文、所属项目和任务路径，属性异常时排除整篇。"""
    require(raw.startswith("---\n"))
    header, end, body = raw[4:].partition("\n---\n")
    require(end and len(header) < 2048)
    try:
        meta = yaml.safe_load(header)
    except yaml.YAMLError:
        raise Refused("笔记属性错误") from None
    require(type(meta) is dict and meta.get("project_id") == project)
    require(meta.get("status") in ("active", "candidate", "superseded", "expired", "archived"))
    require(type(meta.get("revision", 1)) is int)
    if key == "project":
        require(meta.get("kind") == "project")
    elif key.startswith("task/"):
        require(meta.get("kind") == "checkpoint" and meta.get("task_id") == key[5:])
    else:
        require(meta.get("kind") in ("decision", "rule", "lesson", "proposal"))
    text(meta.get("title"), 120)
    return meta, text(body, 24000)
