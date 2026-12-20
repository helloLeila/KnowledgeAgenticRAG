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
    """向外只报告固定原因码与字段名，避免把敏感输入原值回显进错误输出。"""

    def __init__(self, reason="请求不符合记忆格式", *, code="invalid_format", field=None, **meta):
        super().__init__(reason)
        self.code = code
        self.field = field
        self.meta = meta


def require(condition, reason="请求不符合记忆格式", *, code="invalid_format", field=None, **meta):
    """条件不满足时中止操作，仅携带结构化原因码，不回显原始输入。"""
    if not condition:
        raise Refused(reason, code=code, field=field, **meta)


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


# 真实凭据与控制字符基线检测（同时适用于短摘要、长文笔记与原始会话归档）：
# 1. 精确拦截真实密钥前缀（ghp_/github_pat_/sk-/AKIA/xox-）、JWT、PEM 私钥、带账密的 URL 及长 Bearer 令牌；
# 2. 拦截 export 环境变量与含 KEY/TOKEN/SECRET/PASS 等敏感词的大写环境赋值（如 API_KEY=do-not-store）；
# 3. 拦截键值型凭据赋值，同时豁免 idempotency_key / max_tokens 等常规工程标识符与空反引号说明（如 `access_token=`）；
# 4. 不再一刀切拦截普通 https:// 文档链接、Markdown 表格分隔线（---）或 Git Commit SHA，解决技术长文误杀问题。
CREDENTIAL_OR_CONTROL = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,}|"
    r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b|"
    r"\beyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{10,}\b|"
    r"-----BEGIN [A-Z0-9 ]*-----|"
    r"://[^/\s:@]+:[^/\s@]+@|"
    r"(?i:\bbearer\s+[A-Za-z0-9._~+/=-]{16,})|"
    r"(?m:^\s*export\s+[A-Z_][A-Z0-9_]*\s*=)|"
    r"(?m:^\s*[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASS|PASSWORD|PASSWD|PWD|DSN|COOKIE|WEBHOOK|DATABASE_URL|CREDENTIAL)[A-Z0-9_]*\s*=\s*\S+)|"
    r"(?i:(?:\b(?!(?:idempotency|primary|foreign|unique|cache|routing|sort|partition|group|hash|index|schema|state|config)_key\b)"
    r"(?!(?:max|min|total|input|output|prompt|completion|push)_tokens?(?:_limit)?\b)"
    r"(?:[a-z0-9_]+_(?:key|token)|(?:token|secret|password|passwd|pwd|dsn|cookie|database_url|webhook))\b|"
    r"(?:密码|口令|密钥|令牌))\s*[\"']?\s*[:=：]\s*(?!f['\"])[\"']?(?!\.\.\.|xxx\b|<)(?![\s`\"',，。；;)\]}>]|$)[^\s`\"',，。；;)\]}>]{4,})|"
    r"(?i:\bauthorization\b\s*[\"']?\s*[:=：]\s*[\"']?(?!bearer\b)(?![\s`\"',，。；;)\]}>]|$)[^\s`\"',，。；;)\]}>]{8,})|"
    r"[\x00-\x08\x0b-\x1f\u200b-\u200f\u202a-\u202e\ufeff]"
)

SENSITIVE = re.compile(
    CREDENTIAL_OR_CONTROL.pattern + r"|Traceback \(most recent call last\)"
)

# 仅针对短交接摘要（publish=True）的真实文件系统路径检测：
# 拦截 /abs/path、~/path、./rel、../rel、Windows 盘符、三段及以上纯 ASCII 路径（a/b/c）或带扩展名路径（dir/file.py），
# 放行“20文档/1019父子块/1019向量”、“PostgreSQL/Milvus”、“CI/CD”等正常技术比例与并列斜杠。
PUBLISH_PATH_RE = re.compile(
    r"(?:^|[\s(（:：,，;；])(?:/|~/|\.{1,2}/)[A-Za-z0-9_.-]+|"
    r"\b[A-Za-z]:\\|"
    r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\b|"
    r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8}\b"
)

# 放行 Recall@5、MRR@10 及 Recall@5=100%、越权=0 等量化评测指标表达，拦截邮箱、git@ 地址与非数值配置赋值。
PUBLISH_ASSIGN_OR_AT_RE = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|\bgit@[A-Za-z0-9_.-]+|@(?!\d)|=(?!\s*[+-]?\d)"
)

PUBLISH_SECRET_WORD_RE = re.compile(
    r"(?:密码|口令|密钥|令牌)\s*[:=：]?\s*[A-Za-z0-9_./+=-]{2,}|"
    r"(?i:\b(?:api_key|access_token|refresh_token|secret_key|private_key|client_secret|password|passwd|webhook|secret)\b)"
)


def text(value, limit=500, *, publish=False, field=None):
    """校验摘要或长文笔记字段，按精确原因码区分长度超限、敏感凭据、路径与格式违规。"""
    require(isinstance(value, str) and len(value.strip()) > 0,
            "字段内容不能为空", code="empty_field", field=field)
    stripped = value.strip()
    require(len(stripped) <= limit,
            "字段超出字符上限", code="exceeds_length_limit", field=field, limit=limit, actual=len(stripped))
    normalized = unicodedata.normalize("NFKC", value)
    require(not SENSITIVE.search(normalized),
            "疑似敏感凭据或原始异常堆栈，已拒绝", code="sensitive_content", field=field)
    if publish:
        require(not re.search(r"[\n\r`#<>\[\]{}\\]|://|\.env\b", normalized),
                "交接摘要禁止包含换行、代码块、外链或环境配置文件名",
                code="forbidden_markdown_or_env", field=field)
        require(not PUBLISH_PATH_RE.search(normalized),
                "交接摘要禁止包含文件路径", code="path_detected", field=field)
        require(not PUBLISH_ASSIGN_OR_AT_RE.search(normalized),
                "交接摘要禁止包含配置赋值或账号地址", code="assignment_or_address_detected", field=field)
        require(not PUBLISH_SECRET_WORD_RE.search(normalized),
                "交接摘要含敏感凭据关键字", code="sensitive_keyword", field=field)
    return stripped


def archive_text(value, limit=400000, *, field="content"):
    """校验完整原始会话归档正文：允许代码块、链接、表格与路径，但严格拦截真实密钥令牌与控制字符。"""
    require(isinstance(value, str) and len(value.strip()) > 0,
            "归档正文不能为空", code="empty_field", field=field)
    stripped = value.strip()
    require(len(stripped) <= limit,
            "归档正文超出字符上限", code="exceeds_length_limit", field=field, limit=limit, actual=len(stripped))
    normalized = unicodedata.normalize("NFKC", value)
    require(not CREDENTIAL_OR_CONTROL.search(normalized),
            "归档正文疑似包含真实密钥或控制字符，已拒绝", code="sensitive_content", field=field)
    return stripped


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
    text(meta.get("title"), 120, field="title")
    return meta, text(body, 36000, field="body")
