"""安全启动入口：先启用 macOS Seatbelt，再加载可能联网的客户端代码。"""

import argparse
import json
import os
import sys
from pathlib import Path

from .storage import canonical, identifier, isolate, require


def arguments(argv):
    """解析固定命令和受限根目录，未知参数不改变数据域。"""
    parser = argparse.ArgumentParser(prog="memohub")
    parser.add_argument("--root", type=Path, default=Path.home() / "MemoHub")
    parser.add_argument("--project")
    parser.add_argument("--task", default="")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--domain", choices=("private", "shared"), default="shared")
    parser.add_argument("--allow-cloud-model", action="store_true")
    parser.add_argument("--agent", action="store_true")
    parser.add_argument('--client', choices=('codex', 'claude'), default='codex')
    parser.add_argument("command", choices=("init", "seed-demo", "register", "serve", "serve-agent", "sync-once",
                                             "resume", "index", "save", "expire", "sync-enable",
                                             "sync-disable", "sync-status", "handoff", "daemon", "watch",
                                             "wait-for-work", "capture"))
    args = parser.parse_args(argv)
    args.root = args.root.expanduser().absolute()
    require(args.root.parent != args.root and args.root != Path.home().resolve(),
            "根目录必须是独立子目录")
    require(str(args.root).startswith(str(Path.home().resolve()) + "/"),
            "根目录必须位于当前用户目录")
    if args.project is not None:
        identifier(args.project)
    if args.task:
        identifier(args.task)
    if args.workspace is not None:
        args.workspace = args.workspace.resolve(strict=True)
    return args


def cli(args):
    """运行本地管理命令；开始处理记忆前先固定数据域。"""
    from .storage import initialize

    if args.command == 'capture':
        from .capture import main as capture
        capture(args)
        return

    if args.command == "init":
        require(not args.agent and not args.allow_cloud_model)
        initialize(args.root, "private")
        initialize(args.root, "shared")
        print(canonical({"state": "initialized", "private": "Private/", "shared": "Shared/"}))
        return
    if args.command == "seed-demo":
        require(not args.agent and not args.allow_cloud_model and args.domain == "private")
        isolate(args.root, "private")
        from .seed import seed
        result = seed(args.root)
        print(canonical({"state": "imported", "domain": "private", **result}))
        return
    if args.command == 'wait-for-work':
        require(args.domain == 'shared' and not args.agent)
        from .worker import wait_for_work
        if wait_for_work(args.root):
            print('due')
        return
    if args.command == 'watch':
        require(args.domain == 'shared' and not args.agent)
        from .worker import watch
        watch(args.root)
        return
    if args.command in ('daemon', 'sync-once'):
        require(args.domain == "shared" and not args.agent)
        from .worker import run
        print(canonical(run(args)))
        return
    require(args.project and args.workspace, "本命令需要项目 ID 和项目目录")
    if args.command == "register":
        require(not args.agent)
        require(args.domain == "shared" or not args.allow_cloud_model,
                "私密项目不能连接云端模型")
        if args.domain == "shared":
            isolate(args.root, "shared")
        else:
            isolate(args.root, "private")
        from .core import register
        register(args.root, args.domain, args.project, args.workspace, args.allow_cloud_model)
        print(canonical({"state": "registered", "project": args.project,
                         "domain": args.domain, "cloud_model": args.allow_cloud_model}))
        return
    local_only = args.command in ("resume", "index", "save", "expire", "sync-status")
    require(not args.agent or args.command in ("serve-agent", "resume", "index", "save", "sync-status"),
            "Agent 工具不能修改同步授权")
    if local_only:
        isolate(args.root, args.domain)
    else:
        require(args.domain == "shared", "联网命令只允许共享库")
        isolate(args.root, "shared")
    from .core import Core
    core = Core(args.root, args.domain, args.project, args.workspace, agent=args.agent)
    if args.command in ("serve", "serve-agent"):
        require(args.agent == (args.command == "serve-agent"), "入口权限不匹配")
        from .server import serve
        serve(core, readonly=args.agent)
    elif args.command in ("resume", "index"):
        if args.command == "resume":
            print(canonical(core.resume(args.task)))
        else:
            print(canonical(core.index()))
    elif args.command == "save":
        payload = json.load(sys.stdin)
        require(type(payload) is dict and payload.keys() <= {"task", "expected_version", "fields"}
                and {"expected_version", "fields"} <= payload.keys(), "保存参数不正确")
        print(canonical(core.save(payload["fields"], payload["expected_version"], payload.get("task", ""))))
    elif args.command == "expire":
        payload = json.load(sys.stdin)
        require(type(payload) is dict and payload.keys() == {"key", "expected_version"})
        print(canonical(core.expire(payload["key"], payload["expected_version"])))
    elif args.command.startswith("sync-") or args.command == "handoff":
        from .sync import configure, handoff, Outbox
        if args.command in ("sync-enable", "sync-disable"):
            payload = json.load(sys.stdin) if args.command == "sync-enable" else {}
            require(args.command != "sync-enable" or
                    type(payload) is dict and payload.keys() <= {"repo", "task", "interval"}
                    and "repo" in payload)
            require(not args.task or payload.get('task', args.task) == args.task)
            print(canonical(configure(core, payload.get("repo", ""), payload.get("task", args.task),
                                      payload.get("interval", 1800))))
        elif args.command == "sync-status":
            if args.domain == "private":
                print(canonical({"state": "private_offline", "pending": False}))
            else:
                with core.session():
                    print(canonical(Outbox(core).status()))
        else:
            print(canonical(handoff(core, args.task)))


def main():
    """失败仅写固定消息到标准错误，MCP 标准输出不含诊断或正文。"""
    try:
        cli(arguments(sys.argv[1:]))
    except Exception as error:
        from .storage import Refused
        print(str(error) if isinstance(error, Refused) else "操作失败，未返回正文或凭据",
              file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
