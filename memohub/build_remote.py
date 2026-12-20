"""将 memohub 远端客户端源码安全打包安装至 ~/.local/bin/memohub-remote（及可选 memohub-gx10）。

设计约束：
- 从已安装的 zipapp 中读取既有 binding.json（不在公开代码仓硬编码绑定配置）；
- 保持原有 #!/usr/bin/python3 -I 解释器头、确定性时间戳与 0o700 仅当前用户可执行权限；
- 同步更新 ~/.agents/skills/memohub-remote/SKILL.md，保证 CLI 行为与 Agent 技能说明严格一致。
"""

import argparse
import io
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SHEBANG = b"#!/usr/bin/python3 -I\n"
DET_DATE = (1980, 1, 1, 0, 0, 0)


def _add_deterministic(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    info = zipfile.ZipInfo(filename=arcname, date_time=DET_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def build_remote_zipapp(target_bin: Path, skill_target: Path | None = None, binding_override: dict | None = None) -> dict:
    if binding_override is not None:
        binding_raw = json.dumps(binding_override, ensure_ascii=False).encode("utf-8")
    else:
        if not target_bin.exists():
            raise FileNotFoundError(f"未找到已安装的 {target_bin}，请通过 --binding-json 提供初始绑定配置")
        with zipfile.ZipFile(target_bin, "r") as existing:
            binding_raw = existing.read("binding.json")
        # 校验 JSON 结构合法
        json.loads(binding_raw.decode("utf-8"))

    skill_bytes = (ROOT / "SKILL_REMOTE.md").read_bytes()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _add_deterministic(zf, "__main__.py", (ROOT / "remote_cli.py").read_bytes())
        _add_deterministic(zf, "memohub_compat.py", (ROOT / "compat.py").read_bytes())
        _add_deterministic(zf, "SKILL.md", skill_bytes)
        _add_deterministic(zf, "binding.json", binding_raw)
        for mod in ("__init__.py", "core.py", "sync.py", "storage.py", "sender.py"):
            _add_deterministic(zf, f"memohub/{mod}", (ROOT / mod).read_bytes())

    payload = SHEBANG + buf.getvalue()
    target_bin.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target_bin.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.chmod(tmp_path, stat.S_IRWXU)
            os.replace(tmp_path, target_bin)
        finally:
            tmp_path.unlink(missing_ok=True)

    if skill_target is not None:
        skill_target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=skill_target.parent, delete=False) as tmp:
            s_tmp = Path(tmp.name)
            try:
                tmp.write(skill_bytes)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.chmod(s_tmp, stat.S_IRUSR | stat.S_IWUSR)
                os.replace(s_tmp, skill_target)
            finally:
                s_tmp.unlink(missing_ok=True)

    return {
        "binary": str(target_bin),
        "bytes": len(payload),
        "skill": str(skill_target) if skill_target else None,
    }


def refresh_gx10_zipapp(gx10_bin: Path) -> dict | None:
    """同步刷新同机 memohub-gx10 内嵌的 memohub 核心模块，保持校验规则一致。"""
    if not gx10_bin.exists():
        return None
    with zipfile.ZipFile(gx10_bin, "r") as existing:
        main_raw = existing.read("__main__.py")
        skill_raw = existing.read("SKILL.md")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        _add_deterministic(zf, "__main__.py", main_raw)
        _add_deterministic(zf, "SKILL.md", skill_raw)
        for mod in ("__init__.py", "core.py", "sync.py", "storage.py", "sender.py"):
            _add_deterministic(zf, f"memohub/{mod}", (ROOT / mod).read_bytes())

    payload = SHEBANG + buf.getvalue()
    with tempfile.NamedTemporaryFile(dir=gx10_bin.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.chmod(tmp_path, stat.S_IRWXU)
            os.replace(tmp_path, gx10_bin)
        finally:
            tmp_path.unlink(missing_ok=True)
    return {"binary": str(gx10_bin), "bytes": len(payload)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and install memohub-remote zipapp")
    parser.add_argument("--target", default=str(Path.home() / ".local/bin/memohub-remote"))
    parser.add_argument("--skill", default=str(Path.home() / ".agents/skills/memohub-remote/SKILL.md"))
    parser.add_argument("--gx10", default=str(Path.home() / ".local/bin/memohub-gx10"))
    parser.add_argument("--binding-json", help="Optional JSON string overriding binding.json")
    args = parser.parse_args()

    override = json.loads(args.binding_json) if args.binding_json else None
    res = build_remote_zipapp(
        Path(args.target),
        Path(args.skill) if args.skill else None,
        binding_override=override,
    )
    gx10_res = refresh_gx10_zipapp(Path(args.gx10)) if args.gx10 else None
    print(json.dumps({"memohub_remote": res, "memohub_gx10": gx10_res}, ensure_ascii=False))


if __name__ == "__main__":
    main()
