#!/usr/bin/env python3
"""观察 EXP-02 的新增会话、实时并发、真实 PID 和任务门禁。"""

import argparse
import json
import math
from pathlib import Path
import time

from observe_exp01 import find_latest_run, read_events, read_summary
from dispatch_exp01 import command_failure


LABELS = {
    "setup": "准备", "contract": "总控冻结契约", "parallel": "五路并行",
    "integration": "串行总装", "signoff": "独立双签", "done": "完成",
}


def event_failure(event):
    """提取 error/turn.failed 的嵌套错误码与消息；普通事件和配置告警返回 None。"""
    if event.get("type") not in {"error", "turn.failed"}:
        return None
    value = event.get("error", event.get("message", event["type"]))
    code, parameter = None, None
    for _ in range(6):
        if isinstance(value, dict):
            code = value.get("code", code)
            parameter = value.get("param", parameter)
            value = value.get("error", value.get("message", event["type"]))
        elif isinstance(value, str):
            try:
                decoded = json.loads(value)
            except ValueError:
                break
            if not isinstance(decoded, (dict, str)) or decoded == value:
                break
            value = decoded
        else:
            break
    message = " ".join(str(value).split())
    prefix = f"{code}: " if code else ""
    suffix = f" (param={parameter})" if parameter else ""
    return f"{prefix}{message}{suffix}"[:1200]


def describe(event):
    """将结构化事件转换为可读记录，保留会话身份与真实父子关系。"""
    kind, task = event.get("event"), event.get("task")
    prefix = f"[{task}]" if task else "[流程]"
    if kind == "phase_started":
        return f"{prefix} 阶段：{LABELS.get(event['name'], event['name'])}"
    if kind == "dispatched":
        parent = event.get("coordinator_thread_id")
        issuer = f"；任务总控 session={parent}" if parent else ""
        return (
            f"{prefix} 启动 PID={event['pid']} PPID={event['os_parent_pid']}"
            f" 工作目录={event['cwd']}{issuer}"
        )
    if kind == "session_started":
        return (
            f"{prefix} 新会话已建立 session={event['thread_id']}"
            f"；本次累计 {event.get('sessions_created', '?')}"
            f"；并行批次 {event.get('wave_sessions_created', '?')}/5"
            f"；活跃 {event.get('active_sessions', '?')}"
        )
    if kind == "turn_completed":
        return f"{prefix} 模型回合完成，等待进程退出及外部验收"
    if kind == "activity":
        activity = event.get("activity", "")
        if activity == "turn.started":
            return f"{prefix} 模型回合已启动"
        if activity.startswith("agent_message:"):
            final = event.get("message_phase") == "final_answer"
            label = "最终消息" if final else "中间消息"
            return (
                f"{prefix} 收到{label} {event.get('message_chars', 0)} 字符"
                "，回合尚未完成；等待 turn.completed"
            )
        if activity.startswith("command_execution:"):
            return (
                f"{prefix} 工具执行完成 exit={event.get('exit_code')}"
                if event.get("command_completed") else f"{prefix} 工具执行中"
            )
    if kind == "heartbeat":
        return (
            f"{prefix} 等待中：已用 {event['elapsed_seconds']}s/{event['timeout']:g}s"
            f"；最近活动 {event['last_activity']}，距今 {event['idle_seconds']}s"
        )
    if kind == "agent_done":
        return f"{prefix} 进程退出 0，交付待验收"
    if kind == "probe_warning":
        return f"{prefix} 探查告警（不计入验收） {event['message']}"
    if kind == "worktree_created":
        return f"{prefix} Worktree 就绪：{event['cwd']}"
    if kind == "contract_frozen":
        return f"{prefix} 契约已冻结 SHA256={event['sha256']}"
    if kind == "accepted":
        evidence = event.get("commit") or event.get("verdict") or event.get("contract_sha256")
        return f"{prefix} 验收通过" + (f" 证据={evidence}" if evidence else "")
    if kind == "merged":
        return f"{prefix} 串行合入 commit={event['commit']}"
    if kind == "failed":
        return f"{prefix} 失败：{event['message']}"
    if kind == "provider_error":
        return f"{prefix} 上游错误：{event['message']}"
    if kind == "probe_passed":
        return f"{prefix} 探针通过，未启动并行任务"
    if kind == "passed":
        return f"{prefix} 完整流程通过"
    return None


def observe(directory, interval):
    """回放本次完整语义事件并持续观察到结束；不会混入其他运行的会话。"""
    offset, previous = 0, None
    print(f"观察目录：{directory}", flush=True)
    print("计数口径：当前运行 thread.started；五路批次 W1-W4+AUDIT；完整流程 9 会话。", flush=True)
    while True:
        summary = read_summary(directory)
        events, offset = read_events(directory / "events.jsonl", offset)
        for event in events:
            text = describe(event)
            if text:
                clock = time.strftime("%H:%M:%S", time.localtime(event["time"]))
                print(f"{clock} {text}", flush=True)
        if summary:
            signature = tuple(summary.get(key) for key in (
                "phase", "sessions_created", "wave_sessions_created", "active_sessions",
                "active_processes", "peak_sessions", "wave_peak_sessions", "status",
            ))
            if signature != previous:
                phase = LABELS.get(summary["phase"], summary["phase"])
                print(
                    f"[计数] {phase} | 新增会话 {summary['sessions_created']}/9"
                    f" | 并行批次 {summary['wave_sessions_created']}/5"
                    f" | 活跃会话 {summary['active_sessions']}"
                    f" | 进程 {summary['active_processes']}"
                    f" | 批次会话峰值 {summary['wave_peak_sessions']}/5",
                    flush=True,
                )
                previous = signature
            if summary["status"] in {"passed", "failed", "probe_passed"}:
                if summary["status"] == "failed":
                    print(f"[原因] {summary.get('error', '?')}", flush=True)
                    for task_id, task in summary["tasks"].items():
                        if task["status"] != "failed":
                            continue
                        detail = task.get("provider_error")
                        # 旧版通用失败文案缺少根因，读取原始事件恢复，不重新执行命令。
                        raw_events, _ = read_events(directory / f"{task_id}.jsonl", 0)
                        if not detail:
                            detail = next(
                                (failure for event in raw_events
                                 if (failure := event_failure(event))),
                                None,
                            )
                        if detail:
                            print(f"[{task_id}] 上游错误：{detail}", flush=True)
                        tool_error = next(
                            (failure for event in raw_events
                             if (failure := command_failure(event))),
                            None,
                        )
                        if tool_error:
                            print(f"[{task_id}] 工具失败：{tool_error}", flush=True)
                        stderr = directory / f"{task_id}.stderr.log"
                        if stderr.is_file():
                            errors = [
                                line for line in stderr.read_text(
                                    encoding="utf-8", errors="replace"
                                ).splitlines()
                                if line.lower().startswith(("error", "fatal"))
                            ]
                            if errors:
                                print(f"[{task_id}] {errors[-1][:300]}", flush=True)
                    print(f"[诊断] {directory}/*.jsonl 与 *.stderr.log", flush=True)
                print(f"[结果] {summary['status']}", flush=True)
                return 1 if summary["status"] == "failed" else 0
        time.sleep(interval)


def main():
    """选择本次或最近一次团队实验，非法参数退出 2。"""
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--latest", action="store_true")
    selection.add_argument("--run-dir", type=Path)
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be finite and positive")
    directory = args.run_dir or find_latest_run(
        Path(__file__).resolve().parents[1] / "demo-dispatch" / "team-runs"
    )
    if directory is None or not directory.is_dir():
        parser.error("尚无团队实验；先在终端 A 启动 dispatch_team.py")
    summary = read_summary(directory)
    if not summary or summary.get("schema") != "exp02-team-v1":
        parser.error("不是 EXP-02 团队实验目录")
    try:
        return observe(directory.resolve(), args.interval)
    except KeyboardInterrupt:
        print("[观测已停止] 不影响执行中的 Agent", flush=True)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
