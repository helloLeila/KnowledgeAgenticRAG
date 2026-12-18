"""只把当前真实 MemoHub 项目笔记导入本地私密 Vault。"""

from pathlib import Path

from .storage import Refused, digest, identifier, read, safe, write


def seed(root, source=None):
    """复制已核对的项目笔记，不覆盖目标库中已有内容。"""
    identifier("memohub")
    source = source or Path(__file__).resolve().parent.parent / \
        "docs/handoffs/memohub/obsidian-demo/Projects/memohub"
    source = source.resolve(strict=True)
    target = root / "Private" / "Projects" / "memohub"
    source_notes = sorted(source.rglob("*.md"))
    if not 12 <= len(source_notes) <= 32:
        raise Refused("项目笔记数量不符合预期")
    copied = 0
    conflicts = 0
    for origin in source_notes:
        if origin.is_symlink() or not origin.resolve(strict=True).is_relative_to(source):
            raise Refused("拒绝导入链接或目录外文件")
        if any(part.startswith(".") for part in origin.relative_to(source).parts):
            raise Refused("拒绝导入隐藏目录")
        relative = origin.relative_to(source)
        destination = safe(target / relative)
        content = origin.read_text(encoding="utf-8")
        version = digest(content)
        key = relative.as_posix()
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            write(destination, content, "")
            copied += 1
        else:
            current = digest(read(destination))
            if current != version:
                # Obsidian 中现存内容一律不覆盖，源版本另存供用户比较。
                conflict = root / "Runtime/private/conflicts/import" / (digest(key + version) + ".md")
                if not conflict.exists():
                    write(conflict, content, "")
                conflicts += 1
    base = source.parent.parent / "记忆中心.base"
    if base.exists():
        destination = root / "Private" / "记忆中心.base"
        if not destination.exists():
            write(destination, base.read_text(encoding="utf-8"), "")
    return {"copied": copied, "conflicts": conflicts}
