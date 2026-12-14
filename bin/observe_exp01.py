#!/usr/bin/env python3
"""以简洁状态和关键事件观察一次 EXP-01 运行。"""

import argparse
import json
import math
from pathlib import Path
import time


TERMINAL_STATES = {"passed", "failed", "interrupted"}


def find_latest_run(runs_dir):
    """返回最近创建的运行目录；没有运行目录时返回 None。"""
    if not runs_dir.is_dir():
        return None
    candidates = [
        path for path in runs_dir.iterdir()
        if path.is_dir() and (path / "summary.json").is_file()
    ]
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None


def read_summary(run_dir):
    """读取编排器的原子状态文件；文件尚未出现或正在替换时返回 None。"""
    try:
        return json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def short_command(command):
    """把执行命令压缩成终端可读的一行。"""
    text = " ".join(command) if isinstance(command, list) else str(command)
    if "cat " in text:
        return "cat artifact"
    return text.rsplit("/", 1)[-1][:100]


def read_events(path, offset):
    """从字节位置读取完整事件；未写完的末行留到下一轮，文件截断时从头读取。"""
    try:
        with path.open("rb") as stream:
            if path.stat().st_size < offset:
                offset = 0
            stream.seek(offset)
            events = []
            while True:
                raw_line = stream.readline()
                if not raw_line.endswith(b"\n"):
                    break
                offset += len(raw_line)
                try:
                    event = json.loads(raw_line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(event, dict):
                    events.append(event)
            return events, offset
    except FileNotFoundError:
        return [], offset


def emit_event(task_id, event, diagnostics=False):
    """把一个 Codex JSONL 事件转换成一行关键日志；无关事件返回 False。"""
    kind = event.get("type")
    item = event.get("item", {})
    if kind == "thread.started":
        print(f"[{task_id}] 会话已建立", flush=True)
        if diagnostics:
            print(f"[{task_id}] session {event.get('thread_id', '?')}", flush=True)
        return True
    if kind in {"turn.failed", "error"}:
        error = event.get("error", event.get("message", "执行失败"))
        if isinstance(error, dict):
            error = error.get("message", "执行失败")
        print(f"[{task_id}] 错误：{' '.join(str(error).split())[:240]}", flush=True)
        return True
    if kind != "item.completed":
        return False
    item_type = item.get("type")
    if item_type == "command_execution":
        command = short_command(item.get("command", ""))
        exit_code = item.get("exit_code")
        output = item.get("aggregated_output", "").strip()
        print(f"[{task_id}] 命令完成：{command}（退出码 {exit_code}）", flush=True)
        if output:
            print(f"[{task_id}] 内容：{' '.join(output.split())[-240:]}", flush=True)
        return True
    if item_type == "file_change":
        changes = item.get("changes", [])
        paths = ", ".join(Path(change.get("path", "?")).name for change in changes)
        print(f"[{task_id}] 文件已更新：{paths or '?'}", flush=True)
        return True
    if diagnostics and item_type == "agent_message" and item.get("phase") == "final_answer":
        text = " ".join(item.get("text", "").split())
        if text:
            print(f"[{task_id}] 回答：{text[:240]}", flush=True)
        return True
    if item_type == "error":
        message = item.get("message", "unknown error")
        if diagnostics or "unrecognized configuration setting" not in message:
            print(f"[{task_id}] 提示：{' '.join(message.split())[:240]}", flush=True)
        return True
    return False


def observe(run_dir, interval, diagnostics=False):
    """持续观察到编排结束，输出状态变化和关键事件，返回流程退出码。"""
    offsets = {}
    last_status = None
    last_tasks = None
    labels = {
        "pending": "等待", "running": "运行中", "passed": "通过",
        "failed": "失败", "interrupted": "中断", "skipped": "跳过",
    }
    print(f"观察目录：{run_dir}", flush=True)
    while True:
        summary = read_summary(run_dir)
        if summary:
            status = summary.get("status", "unknown")
            tasks = tuple(
                f"{task_id} {labels.get(summary.get('tasks', {}).get(task_id, {}).get('status'), '?')}"
                for task_id in ("T1", "T2")
            )
            if (status, tasks) != (last_status, last_tasks):
                print(
                    f"[状态] {labels.get(status, status)} | {' | '.join(tasks)}",
                    flush=True,
                )
                last_status, last_tasks = status, tasks

        for task_id in ("T1", "T2"):
            path = run_dir / f"{task_id}.jsonl"
            events, offsets[task_id] = read_events(path, offsets.get(task_id, 0))
            for event in events:
                emit_event(task_id, event, diagnostics)

        if summary and summary.get("status") in TERMINAL_STATES:
            if summary["status"] != "passed":
                error = summary.get("error", "请查看 summary.json")
                print(f"[原因] {' '.join(str(error).split())[:240]}", flush=True)
                for task_id, task in summary.get("tasks", {}).items():
                    if task.get("status") not in {"failed", "interrupted"}:
                        continue
                    stderr = run_dir / f"{task_id}.stderr.log"
                    if stderr.exists():
                        errors = [
                            line for line in stderr.read_text(
                                encoding="utf-8", errors="replace"
                            ).splitlines()
                            if line.lower().startswith(("error", "fatal"))
                        ]
                        if errors:
                            print(f"[{task_id}] {errors[-1][:240]}", flush=True)
                    print(f"[诊断文件] {stderr}", flush=True)
            print(f"[结果] {labels[summary['status']]}（{summary['status']}）", flush=True)
            return 0 if summary["status"] == "passed" else 1
        time.sleep(interval)


def main():
    """解析运行目录并启动简洁观测器。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, help="具体运行目录，复制 A 终端打印的 RUN_DIR")
    parser.add_argument(
        "--latest", action="store_true",
        help="观察 demo-dispatch/runs 下最近创建的运行目录",
    )
    parser.add_argument("--interval", type=float, default=0.5, help="轮询间隔秒数")
    parser.add_argument(
        "--diagnostics", action="store_true",
        help="显示 Codex 配置告警和其他诊断事件",
    )
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be finite and positive")
    if bool(args.run_dir) == args.latest:
        parser.error("choose exactly one of --run-dir or --latest")
    run_dir = args.run_dir
    if args.latest:
        run_dir = find_latest_run(Path(__file__).resolve().parents[1] / "demo-dispatch" / "runs")
        if run_dir is None:
            parser.error("no EXP-01 run directory found")
    if not run_dir.is_dir():
        parser.error(f"run directory not found: {run_dir}")
    try:
        return observe(run_dir.resolve(), args.interval, args.diagnostics)
    except KeyboardInterrupt:
        print("[观测已停止] 执行任务继续运行", flush=True)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
