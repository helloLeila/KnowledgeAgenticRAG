#!/usr/bin/env python3
"""EXP-02：Agent 冻结任务图，五会话并行，四 Worktree，串行总装及独立双签。"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from dispatch_exp01 import APP_CODEX, inspect_events, save_summary, stop_process
from observe_exp01 import read_events
from observe_team import describe, event_failure


ROOT = Path(__file__).resolve().parents[1]
WAVE = ("W1", "W2", "W3", "W4", "AUDIT")
WRITERS = {
    "W1": ("subtotal", "subtotal(prices): sum of nonnegative integer cent prices"),
    "W2": ("discount", "discount(subtotal): subtotal // 10"),
    "W3": ("shipping", "shipping(discounted): 0 if discounted >= 10000 else 500"),
    "W4": ("tax", "tax(discounted): discounted // 20"),
}
WORKER_CHECKS = '''"""冻结的 Worker 模块验收，不依赖共享 checkout 入口。"""
from importlib import import_module
import sys

CASES = {
    "W1": ("parts.subtotal", "subtotal", [([], 0), ([0], 0), ([1, 2, 3], 6), ([6000, 6000], 12000)]),
    "W2": ("parts.discount", "discount", [(0, 0), (9, 0), (10, 1), (99, 9), (10000, 1000)]),
    "W3": ("parts.shipping", "shipping", [(0, 500), (9999, 500), (10000, 0), (10001, 0)]),
    "W4": ("parts.tax", "tax", [(0, 0), (19, 0), (20, 1), (21, 1), (10000, 500)]),
}

task_id = sys.argv[1]
module_name, function_name, cases = CASES[task_id]
function = getattr(import_module(module_name), function_name)
for value, expected in cases:
    actual = function(value)
    if actual != expected:
        raise SystemExit(
            f"input={value!r}: expected={expected!r}, actual={actual!r}"
        )
print(f"{task_id}_UNIT_TESTS_PASS")
'''
TASKS = ("COORD", *WAVE, "INT", "REVIEW", "QA")
CHECKS = '''"""冻结的集成验收，不允许 Worker 修改。"""
import unittest
from checkout import checkout


class CheckoutTests(unittest.TestCase):
    def test_quotes(self):
        for prices in ([6000, 6000], [1000, 2000], [9999], [1, 2, 3], []):
            with self.subTest(prices=prices):
                subtotal = sum(prices)
                discount = subtotal // 10
                discounted = subtotal - discount
                shipping = 0 if discounted >= 10000 else 500
                tax = discounted // 20
                self.assertEqual(checkout(prices), {
                    "subtotal": subtotal, "discount": discount,
                    "shipping": shipping, "tax": tax,
                    "total": discounted + shipping + tax,
                })


if __name__ == "__main__":
    result = unittest.TextTestRunner().run(
        unittest.defaultTestLoader.loadTestsFromTestCase(CheckoutTests)
    )
    if not result.wasSuccessful():
        raise SystemExit(1)
    print("CHECKOUT_TESTS_PASS")
'''
REPORT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "BLOCKED"]},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "issues"],
}
PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "contract": {"type": "string", "maxLength": 1800},
        "assignments": {
            "type": "array", "minItems": 5, "maxItems": 5,
            "items": {"anyOf": [
                {
                    "type": "object", "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string", "enum": [task_id]},
                        "allowed_files": {
                            "type": "array",
                            "items": {"type": "string", **(
                                {"enum": [
                                    f"parts/{WRITERS[task_id][0]}.py",
                                    f"wiring/{task_id}.json",
                                ]} if task_id in WRITERS else {}
                            )},
                            "minItems": 2 if task_id in WRITERS else 0,
                            "maxItems": 2 if task_id in WRITERS else 0,
                        },
                        "instructions": {"type": "string", "maxLength": 400},
                    },
                    "required": ["id", "allowed_files", "instructions"],
                }
                for task_id in WAVE
            ]},
        },
        "integration": {"type": "string", "maxLength": 500},
        "review": {"type": "string", "maxLength": 400},
        "qa": {"type": "string", "maxLength": 400},
    },
    "required": ["contract", "assignments", "integration", "review", "qa"],
}


def write_json(path, value):
    """以 UTF-8 写结构化实验产物；失败时向上抛出异常。"""
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    """计算文件 SHA-256，用于冻结契约与交付证据。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(directory, *arguments):
    """只在指定实验目录调用 Git；非零退出码中断当前流程。"""
    result = subprocess.run(
        ["git", "-C", str(directory), "-c", "user.name=EXP-02",
         "-c", "user.email=exp02@localhost", "-c", "commit.gpgsign=false", *arguments],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise ValueError(f"git {arguments[0]} failed: {result.stderr.strip()[:400]}")
    return result.stdout.strip()


def snapshot(directory):
    """记录实验源码的内容及模式；排除 Git 元数据并拒绝符号链接。"""
    files = {}
    for path in directory.rglob("*"):
        relative = path.relative_to(directory)
        if ".git" in relative.parts:
            continue
        if path.is_symlink():
            raise ValueError(f"symlink is not allowed: {relative}")
        if path.is_file():
            files[relative.as_posix()] = (digest(path), path.stat().st_mode & 0o777)
    return files


def check_scope(before, directory, allowed):
    """检查实际新增、修改和删除路径；白名单之外的变更一律阻断。"""
    after = snapshot(directory)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    forbidden = changed - set(allowed)
    if forbidden:
        raise ValueError(f"file ownership violation: {sorted(forbidden)}")
    return changed


def allowed_files(task_id):
    """返回固定角色的独占路径，防止模型计划扩大写入范围。"""
    if task_id in WRITERS:
        return [f"parts/{WRITERS[task_id][0]}.py", f"wiring/{task_id}.json"]
    return []


def worker_test_command(task_id):
    """输入 Writer 角色，返回只依赖该模块的边界测试命令；未知角色抛 KeyError。"""
    if task_id not in WRITERS:
        raise KeyError(task_id)
    return [sys.executable, "-B", "verify_worker.py", task_id]


def is_read_probe(item):
    """仅识别普通文件探查及其短路组合；不明语法或非预期退出码仍阻断。"""
    command = item.get("command")
    if not isinstance(command, str) or item.get("exit_code") not in (1, 2, 127):
        return False
    try:
        argv = shlex.split(command)
        if len(argv) == 3 and argv[0] in ("/bin/zsh", "/bin/sh", "/bin/bash") and argv[1] in ("-c", "-lc"):
            command = argv[2]
        if any(char in command for char in "$`<>;|()\n"):
            return False
        parts = [shlex.split(part) for part in command.split("&&")]
    except ValueError:
        return False
    for args in parts:
        if args[:1] == ["PYTHONDONTWRITEBYTECODE=1"]:
            args = args[1:]
        if not args or any("&" in arg for arg in args):
            return False
        tool = Path(args[0])
        if tool.parent not in (Path("."), Path("/bin"), Path("/usr/bin")):
            return False
        if tool.name in {"ls", "pwd", "cat", "printf"}:
            continue
        if tool.name == "sed" and len(args) >= 4 and args[1] == "-n" and re.fullmatch(r"\d+,\d+p", args[2]) and all(not x.startswith("-") for x in args[3:]):
            continue
        if tool.name == "rg" and args[1:2] == ["--files"] and all(
            not arg.startswith("-") or arg in ("-g", "--glob", "--hidden") for arg in args[2:]
        ):
            continue
        return False
    return True


def validate_plan(plan, nonce, expected_contract=None):
    """校验总控生成的角色、白名单和冻结标记；不执行计划中的任意 shell。"""
    if nonce not in plan.get("contract", ""):
        raise ValueError("coordinator contract is missing this run's nonce")
    if expected_contract is not None and plan.get("contract") != expected_contract:
        raise ValueError("coordinator changed the fixed contract")
    assignments = plan.get("assignments", [])
    if len(assignments) != len(WAVE):
        raise ValueError("coordinator must assign exactly five parallel tasks")
    mapping = {}
    for assignment in assignments:
        task_id = assignment.get("id")
        if task_id not in WAVE or task_id in mapping:
            raise ValueError("coordinator assigned an unknown or duplicate task")
        if assignment.get("allowed_files") != allowed_files(task_id):
            raise ValueError(f"coordinator changed the whitelist for {task_id}")
        if not assignment.get("instructions", "").strip():
            raise ValueError(f"coordinator omitted instructions for {task_id}")
        mapping[task_id] = assignment
    if any(not plan.get(key, "").strip() for key in ("integration", "review", "qa")):
        raise ValueError("coordinator omitted integration or independent signoffs")
    return mapping


class TeamRun:
    """在独立实验 Git 仓库运行任务图，记录可回放的会话、进程及验收事件。"""

    def __init__(self, codex, runs_dir, timeout=240, model=None, effort="medium"):
        """创建单次运行目录及初始状态；不修改业务仓库的 Git 元数据。"""
        runs_dir.mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(
            prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=runs_dir
        )).resolve()
        self.codex, self.timeout, self.model = codex, timeout, model
        self.effort = None if effort == "inherit" else effort
        self.active = {}
        self.deadlines = {}
        self.heartbeats = {}
        self.offsets = {}
        self.sequence = 0
        self.summary = {
            "schema": "exp02-team-v1", "status": "running", "phase": "setup",
            "run_dir": str(self.path), "executor_pid": os.getpid(),
            "requested_effort": effort,
            "expected_sessions": 9, "parallel_target": 5,
            "sessions_created": 0, "wave_sessions_created": 0,
            "active_processes": 0, "active_sessions": 0,
            "peak_processes": 0, "peak_sessions": 0, "wave_peak_sessions": 0,
            "tasks": {task_id: {"status": "pending"} for task_id in TASKS},
        }
        for task_id, task in self.summary["tasks"].items():
            task["depends_on"] = (
                [] if task_id == "COORD" else
                ["COORD"] if task_id in WAVE else
                list(WAVE) if task_id == "INT" else ["INT"]
            )
        save_summary(self.path, self.summary)

    def sync(self):
        """按本次确切 thread ID 统计新会话，分别计算进程并发与活跃会话并发。"""
        tasks = self.summary["tasks"]
        self.summary["sessions_created"] = len({
            task["thread_id"] for task in tasks.values() if task.get("thread_id")
        })
        self.summary["wave_sessions_created"] = sum(bool(tasks[key].get("thread_id")) for key in WAVE)
        processes = sum(process.poll() is None for process in self.active.values())
        sessions = sum(
            process.poll() is None and bool(tasks[key].get("thread_id"))
            and not tasks[key].get("turn_completed", False)
            for key, process in self.active.items()
        )
        self.summary.update(active_processes=processes, active_sessions=sessions)
        self.summary["peak_processes"] = max(self.summary["peak_processes"], processes)
        self.summary["peak_sessions"] = max(self.summary["peak_sessions"], sessions)
        if self.summary["phase"] == "parallel":
            self.summary["wave_peak_sessions"] = max(self.summary["wave_peak_sessions"], sessions)
        save_summary(self.path, self.summary)

    def emit(self, event, task_id=None, **details):
        """追加带时间和序号的语义事件；原始 Codex 日志独立保存。"""
        self.sequence += 1
        entry = {
            "seq": self.sequence, "time": time.time(), "event": event,
            "task": task_id, "phase": self.summary["phase"], **details,
            "sessions_created": self.summary["sessions_created"],
            "wave_sessions_created": self.summary["wave_sessions_created"],
            "active_sessions": self.summary["active_sessions"],
            "active_processes": self.summary["active_processes"],
            "wave_peak_sessions": self.summary["wave_peak_sessions"],
        }
        with (self.path / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        text = describe(entry)
        if text:
            print(text, flush=True)

    def phase(self, name):
        """切换门禁阶段并保存状态，供第二终端即时观测。"""
        self.summary["phase"] = name
        self.sync()
        self.emit("phase_started", name=name)

    def start(self, task_id, directory, context, instructions, writable=False, schema=None):
        """启动独立 Codex 进程；记录 Agent 指挥关系和真实 OS 父进程，禁止自动续会话。"""
        context_path = self.path / f"{task_id}.context.json"
        context.update(task_id=task_id, cwd=str(directory))
        write_json(context_path, context)
        context_instruction = (
            "Context JSON 已内嵌在下方，可直接读取，不需要调用工具获取相同内容。"
            if task_id == "COORD" else (
                "请直接读取以下已知文件，路径均已提供，无需搜索目录或探查 Git。\n"
                f"{shlex.join(['cat', str(context_path), context['contract'], context['plan']])}\n"
            )
        )
        prompt = (
            f"Task: {task_id} batch={self.path.name}\nContext: {context_path}\n\n"
            "这是隔离的小型编排验证。"
            + context_instruction +
            "只执行本角色任务；不得派生其他 Agent，不得安装依赖或联网，"
            "不得执行任何 git 写操作，不得修改白名单以外文件。"
            "所有 Python 命令使用 -B 或 PYTHONDONTWRITEBYTECODE=1。\n"
            + instructions + "\n"
        )
        if task_id == "COORD":
            prompt += "Context JSON:\n" + json.dumps(context, ensure_ascii=False, indent=2) + "\n"
        prompt_path = self.path / f"{task_id}.prompt.md"
        prompt_path.write_text(prompt, encoding="utf-8")
        command = [
            self.codex, "exec", "-C", str(directory),
            "-s", "workspace-write" if writable else "read-only",
            "-c", 'approval_policy="never"', "--json",
            "-o", str(self.path / f"{task_id}.last.json"),
        ]
        if self.model:
            command.extend(["--model", self.model])
        if self.effort:
            command.extend(["-c", f'model_reasoning_effort="{self.effort}"'])
        if schema is not None:
            schema_path = self.path / f"{task_id}.schema.json"
            write_json(schema_path, schema)
            command.extend(["--output-schema", str(schema_path)])
        command.append("-")
        with (
            prompt_path.open("rb") as stdin,
            (self.path / f"{task_id}.jsonl").open("wb") as stdout,
            (self.path / f"{task_id}.stderr.log").open("wb") as stderr,
        ):
            process = subprocess.Popen(
                command, cwd=directory, stdin=stdin, stdout=stdout, stderr=stderr,
                start_new_session=True,
            )
        self.active[task_id] = process
        self.deadlines[task_id] = time.monotonic() + self.timeout
        self.heartbeats[task_id] = time.monotonic() + 15
        task = self.summary["tasks"][task_id]
        task.update(
            status="running", pid=process.pid, os_parent_pid=os.getpid(),
            coordinator_thread_id=self.summary["tasks"]["COORD"].get("thread_id"),
            started_at=time.time(), cwd=str(directory), command=command,
            writable=writable, last_activity="process_started", last_activity_at=time.time(),
        )
        self.sync()
        self.emit(
            "dispatched", task_id, pid=process.pid, os_parent_pid=os.getpid(),
            coordinator_thread_id=task["coordinator_thread_id"], cwd=str(directory),
        )

    def collect(self, task_ids):
        """读取新增事件后统一采样并发，避免把已结束会话计入并发峰值。"""
        tasks = self.summary["tasks"]
        pending_events = []
        failures = {}
        for task_id in task_ids:
            events, self.offsets[task_id] = read_events(
                self.path / f"{task_id}.jsonl", self.offsets.get(task_id, 0)
            )
            for event in events:
                tasks[task_id]["last_event_at"] = time.time()
                failure = event_failure(event)
                if failure:
                    if tasks[task_id].get("provider_error") != failure:
                        pending_events.append(("provider_error", task_id, {"message": failure}))
                    tasks[task_id].update(
                        status="failed", provider_error=failure,
                        last_activity=event["type"], last_activity_at=time.time(),
                    )
                    failures[task_id] = failure
                if event.get("type") == "thread.started":
                    thread_id = event.get("thread_id")
                    if not thread_id:
                        raise ValueError(f"{task_id}: empty thread ID")
                    if any(
                        key != task_id and value.get("thread_id") == thread_id
                        for key, value in tasks.items()
                    ):
                        raise ValueError(f"{task_id}: reused another task's thread")
                    if tasks[task_id].get("thread_id") not in (None, thread_id):
                        raise ValueError(f"{task_id}: unexpected extra thread")
                    tasks[task_id]["thread_id"] = thread_id
                    tasks[task_id].update(last_activity="thread.started", last_activity_at=time.time())
                    pending_events.append(("session_started", task_id, {"thread_id": thread_id}))
                activity = None
                details = {}
                if event.get("type") == "turn.started":
                    activity = "turn.started"
                if event.get("type") in {"item.started", "item.completed"}:
                    item = event.get("item", {})
                    if item.get("type") == "agent_message":
                        phase = item.get("phase", "unknown")
                        activity = f"agent_message:{phase}"
                        details = {"message_phase": phase, "message_chars": len(item.get("text", ""))}
                    if item.get("type") == "command_execution":
                        completed = event["type"] == "item.completed"
                        activity = "command_execution:" + ("completed" if completed else "in_progress")
                        details = {"command_completed": completed, "exit_code": item.get("exit_code")}
                if activity:
                    tasks[task_id].update(last_activity=activity, last_activity_at=time.time())
                    pending_events.append(("activity", task_id, {"activity": activity, **details}))
                if event.get("type") == "turn.completed":
                    tasks[task_id]["turn_completed"] = True
                    tasks[task_id].update(last_activity="turn.completed", last_activity_at=time.time())
                    pending_events.append(("turn_completed", task_id, {}))
        self.sync()
        for event, task_id, details in pending_events:
            self.emit(event, task_id, **details)
        if failures:
            task_id = next(iter(failures))
            raise ValueError(f"{task_id}: {failures[task_id]}")

    def wait(self):
        """轮询当前进程组，逐项捕获真实会话事件；失败或超时阻断整个后续阶段。"""
        tasks = self.summary["tasks"]
        while self.active:
            self.collect(tuple(self.active))
            for task_id, process in tuple(self.active.items()):
                task = tasks[task_id]
                exit_code = process.poll()
                if exit_code is None:
                    if time.monotonic() > self.deadlines[task_id]:
                        # 区分建会话、等回合和等退出，防止不同故障都被同一句超时掩盖。
                        stage = (
                            "awaiting_session" if not task.get("thread_id") else
                            "awaiting_process_exit" if task.get("turn_completed") else
                            "awaiting_turn_completion"
                        )
                        task.update(status="failed", timeout_stage=stage)
                        idle = time.time() - task["last_activity_at"]
                        raise ValueError(
                            f"{task_id}: exceeded {self.timeout:g} seconds; stage={stage}; "
                            f"session={task.get('thread_id', 'not_started')}; "
                            f"last_activity={task['last_activity']}; idle={idle:.0f}s; "
                            f"see {task_id}.jsonl"
                        )
                    if time.monotonic() >= self.heartbeats[task_id]:
                        self.emit(
                            "heartbeat", task_id,
                            elapsed_seconds=round(time.time() - task["started_at"]),
                            idle_seconds=round(time.time() - task["last_activity_at"]),
                            last_activity=task["last_activity"], timeout=self.timeout,
                        )
                        self.heartbeats[task_id] = time.monotonic() + 15
                    continue
                task.update(exit_code=exit_code, finished_at=time.time())
                self.collect((task_id,))
                if exit_code:
                    task["status"] = "failed"
                    raise ValueError(f"{task_id}: exit={exit_code}; see {task_id}.stderr.log")
                try:
                    evidence = inspect_events(
                        self.path / f"{task_id}.jsonl", read_probe=is_read_probe,
                    )
                except ValueError as exc:
                    task.update(status="failed", error=str(exc))
                    raise ValueError(f"{task_id}: {exc}; see {task_id}.jsonl") from exc
                if task.get("thread_id") != evidence["thread_id"]:
                    task["status"] = "failed"
                    raise ValueError(f"{task_id}: event capture mismatch")
                task.update(status="agent_done", **evidence)
                del self.active[task_id]
                for warning in evidence["probe_warnings"]:
                    self.emit("probe_warning", task_id, message=warning)
                self.emit("agent_done", task_id, exit_code=0)
            self.sync()
            if self.active:
                time.sleep(0.1)

    def passed(self, task_id, **evidence):
        """只在外部验收通过后将任务标为 passed，保留结构化证据。"""
        self.summary["tasks"][task_id].update(status="passed", **evidence)
        self.sync()
        self.emit("accepted", task_id, **evidence)

    def report(self, task_id):
        """解析独立签字结果；BLOCKED 或非空问题列表均阻断。"""
        report = json.loads((self.path / f"{task_id}.last.json").read_text(encoding="utf-8"))
        if report.get("verdict") != "PASS" or report.get("issues") != []:
            self.summary["tasks"][task_id]["status"] = "failed"
            raise ValueError(f"{task_id}: independent signoff blocked")
        return report

    def scope(self, task_id, before, directory, allowed):
        """校验文件边界，失败时把对应任务标为 failed，并保留任务归属。"""
        try:
            return check_scope(before, directory, allowed)
        except ValueError as exc:
            self.summary["tasks"][task_id]["status"] = "failed"
            raise ValueError(f"{task_id}: {exc}") from exc

    def abort(self, error):
        """终止且回收已派发进程，跳过尚未启动任务，保存真实失败结果。"""
        for task_id, process in self.active.items():
            task = self.summary["tasks"][task_id]
            if process.poll() is None:
                task["cancellation_scope"] = stop_process(process)
            else:
                process.wait()
            task.update(exit_code=process.returncode, finished_at=time.time())
            if task.get("status") != "failed":
                task["status"] = "cancelled"
        self.active.clear()
        for task in self.summary["tasks"].values():
            if task["status"] == "pending":
                task["status"] = "skipped"
        self.summary.update(status="failed", error=str(error))
        self.sync()
        self.emit("failed", message=str(error))

    def run(self, probe_only=False):
        """执行冻结、并行、串行集成和独立双签；任何门禁失败返回非零并保留证据。"""
        print(f"RUN_DIR={self.path}", flush=True)
        try:
            self.execute(probe_only)
        except (OSError, ValueError, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            self.abort(exc or "interrupted")
            print(f"FAILED: {exc}", flush=True)
            return 130 if isinstance(exc, KeyboardInterrupt) else 1
        print(f"RESULT={self.summary['status']}", flush=True)
        return 0

    def execute(self, probe_only):
        """执行固定门禁图，模型只提供计划和产物，Git 总装由单个执行器串行完成。"""
        source = self.path / "repo"
        source.mkdir()
        git(source, "init", "--quiet")
        (source / "parts").mkdir()
        (source / "parts" / "__init__.py").write_text("", encoding="utf-8")
        (source / "verify_worker.py").write_text(WORKER_CHECKS, encoding="utf-8")
        (source / "verify_checkout.py").write_text(CHECKS, encoding="utf-8")
        git(source, "add", "parts/__init__.py", "verify_worker.py", "verify_checkout.py")
        git(source, "commit", "--quiet", "-m", "EXP-02 frozen test baseline")
        baseline = git(source, "rev-parse", "HEAD")
        self.summary["baseline_commit"] = baseline
        baseline_files = snapshot(source)
        nonce = self.path.name
        specifications = {
            task_id: {
                "allowed_files": allowed_files(task_id),
                "function": WRITERS[task_id][0] if task_id in WRITERS else None,
                "rule": WRITERS[task_id][1] if task_id in WRITERS else "read-only contract audit",
            }
            for task_id in WAVE
        }
        runtime_graph = {
            key: value["depends_on"] for key, value in self.summary["tasks"].items()
        }
        canonical_contract = (
            f"Run nonce: {nonce}\n"
            + "\n".join(
                f"{key}: {value['rule']}; allowed_files={json.dumps(value['allowed_files'])}"
                for key, value in specifications.items()
            )
            + "\nW1-W4 与 AUDIT 同批并行；AUDIT 只读审查本契约。"
            "五路完成且通过验收后，由执行器串行 cherry-pick 四份提交。"
            "INT 只新增 checkout.py，调用四模块，discounted=subtotal-discount，"
            "total=discounted+shipping(discounted)+tax(discounted)，"
            "返回 subtotal、discount、shipping、tax、total。"
            "REVIEW 与 QA 在 INT 完成后独立只读双签；QA 实跑冻结测试。"
            "W1-W4 仅执行各自 Context.test_command 的模块单元测试。"
            "verify_checkout.py 依赖 INT 才创建的 checkout.py，禁止 Writer 执行集成测试、"
            "unittest discover 或 pytest 全量测试；集成测试仅在 INT 接线完成后执行。"
            "Writer 禁止修改共享文件和测试。wiring JSON 只含 "
            "task_id、module、function、contract_sha256，不增加签名或其他字段。"
        )
        response_template = {
            "contract": canonical_contract,
            "assignments": [
                {"id": key, "allowed_files": value["allowed_files"], "instructions": value["rule"]}
                for key, value in specifications.items()
            ],
            "integration": (
                "INT 在四份提交已合入后只新增 checkout.py，导入四模块实现 checkout(prices)。"
                "返回 subtotal、discount、shipping、tax、total；"
                "discounted=subtotal-discount，total=discounted+shipping(discounted)+tax(discounted)。"
            ),
            "review": "INT 完成后只读检查四模块及共享入口，符合契约则 PASS，否则 BLOCKED。",
            "qa": "INT 完成后只读执行 Context 的 test_command，依据实际输出给出 PASS 或 BLOCKED。",
        }
        self.phase("contract")
        self.start("COORD", source, {
            "nonce": nonce, "assignments": specifications, "runtime_graph": runtime_graph,
            "wiring_receipt": {
                "task_id": "<W1/W2/W3/W4>", "module": "<relative module path>",
                "function": "<function name>", "contract_sha256": "<frozen contract SHA-256>",
            },
            "response_template": response_template,
        }, (
            "你是总控 Agent，任务是确认并分派已定义的轻量任务图。"
            "仅输出一次最终 JSON，随后结束回合；不要输出中间 JSON、草案或进度消息。"
            "输入信息已完整提供，无需探查仓库。不要创建文件。\n"
            "以 response_template 为输出模板，原样保留 contract、角色 id 和 allowed_files 的相对路径。"
            "将各 instructions 补充为不超过两句的精确任务书，integration/review/qa 保持简短。"
            "runtime_graph、函数规则和 wiring_receipt 四字段是固定输入，禁止自行重新设计、"
            "添加签名字段、增加门禁或把并行执行改成串行。"
            "AUDIT 与四个 Writer 并行只读审查契约；最终双签仅指 INT 之后的 REVIEW 和 QA。"
        ), schema=PLAN_SCHEMA)
        self.wait()
        self.scope("COORD", baseline_files, source, [])
        plan = json.loads((self.path / "COORD.last.json").read_text(encoding="utf-8"))
        assignments = validate_plan(plan, nonce, canonical_contract)
        write_json(self.path / "dispatch-plan.json", {
            **plan,
            "coordinator_thread_id": self.summary["tasks"]["COORD"]["thread_id"],
            "runtime_graph": {
                key: value["depends_on"] for key, value in self.summary["tasks"].items()
            },
        })
        plan_hash = digest(self.path / "dispatch-plan.json")
        contract = self.path / "frozen-contract.md"
        contract.write_text(plan["contract"], encoding="utf-8")
        contract_hash = digest(contract)
        self.summary["contract_sha256"] = contract_hash
        self.summary["plan_sha256"] = plan_hash
        self.passed("COORD", contract_sha256=contract_hash)
        self.emit("contract_frozen", sha256=contract_hash)
        if probe_only:
            self.summary["status"] = "probe_passed"
            self.sync()
            self.emit("probe_passed")
            return

        worktrees = self.path / "worktrees"
        worktrees.mkdir()
        for task_id in (*WRITERS, "INT"):
            git(source, "worktree", "add", "--quiet", "--detach", str(worktrees / task_id), baseline)
            self.emit("worktree_created", task_id, cwd=str(worktrees / task_id), baseline=baseline)
        frozen = {
            "contract": str(contract), "contract_sha256": contract_hash,
            "baseline_commit": baseline, "plan": str(self.path / "dispatch-plan.json"),
        }
        self.phase("parallel")
        for task_id in WAVE:
            directory = worktrees / task_id if task_id in WRITERS else source
            context = {
                **frozen, **specifications[task_id], "allowed_files": allowed_files(task_id),
            }
            if task_id in WRITERS:
                context["test_command"] = worker_test_command(task_id)
                instruction = (
                    assignments[task_id]["instructions"]
                    + "\n精确实现 Context 中的 rule，只新增 allowed_files 两个文件。"
                    "parts/ 已存在，wiring/ 尚不存在，创建接线清单时一并创建该目录。"
                    "wiring JSON 必须包含 task_id、module（源码相对路径）、function（函数名）、"
                    "contract_sha256；不得修改共享入口、测试、Git 或其他任务目录。"
                    "完成后只运行以下模块测试，逐字执行整行，禁止改写成内联代码。\n"
                    f"{shlex.join(context['test_command'])}\n"
                    "当前阶段 checkout.py 尚不存在，verify_checkout.py 属于 INT 完成后的集成验收。"
                    "禁止执行 verify_checkout.py、unittest discover 或 pytest 全量测试；"
                    "不得为运行集成测试创建占位 checkout.py。"
                    "最终简短报告完成，不要提交 Git。"
                )
            else:
                instruction = (
                    assignments[task_id]["instructions"]
                    + "\n只读检查 frozen-contract.md 与 dispatch-plan.json 中的五角色契约，"
                    "确认四模块文件无重叠、分值公式与串行集成边界一致。不得写代码。"
                    '最终 JSON 为 {"verdict":"PASS","issues":[]}，有问题则 BLOCKED 并列明。'
                )
                context["plan"] = str(self.path / "dispatch-plan.json")
            self.start(
                task_id, directory, context, instruction, writable=task_id in WRITERS,
                schema=None if task_id in WRITERS else REPORT_SCHEMA,
            )
        self.wait()
        if self.summary["wave_peak_sessions"] < 5:
            raise ValueError("five simultaneous live sessions were not observed; inspect events")
        if digest(contract) != contract_hash:
            raise ValueError("frozen contract was modified")
        if digest(self.path / "dispatch-plan.json") != plan_hash:
            raise ValueError("frozen dispatch plan was modified")
        self.scope("AUDIT", baseline_files, source, [])
        if git(source, "rev-parse", "HEAD") != baseline:
            raise ValueError("AUDIT changed the source repository HEAD")
        self.report("AUDIT")
        self.passed("AUDIT", verdict="PASS")
        commits = []
        for task_id in WRITERS:
            directory = worktrees / task_id
            if git(directory, "rev-parse", "HEAD") != baseline:
                raise ValueError(f"{task_id}: worker changed Git HEAD")
            changed = self.scope(task_id, baseline_files, directory, allowed_files(task_id))
            if changed != set(allowed_files(task_id)):
                raise ValueError(f"{task_id}: required deliverables missing")
            wiring = json.loads((directory / f"wiring/{task_id}.json").read_text(encoding="utf-8"))
            module = f"parts/{WRITERS[task_id][0]}.py"
            expected = {
                "task_id": task_id, "module": module, "function": WRITERS[task_id][0],
                "contract_sha256": contract_hash,
            }
            if wiring != expected:
                raise ValueError(f"{task_id}: invalid wiring receipt")
            # 独立复验各模块，避免只凭模型回执放行尚未完成的分片。
            unit = subprocess.run(
                worker_test_command(task_id), cwd=directory,
                capture_output=True, text=True, timeout=self.timeout,
            )
            unit_verification = {
                "exit_code": unit.returncode, "stdout": unit.stdout, "stderr": unit.stderr,
            }
            write_json(self.path / f"{task_id}.verification.json", unit_verification)
            self.summary["tasks"][task_id]["unit_verification"] = unit_verification
            if unit.returncode or f"{task_id}_UNIT_TESTS_PASS" not in unit.stdout:
                self.summary["tasks"][task_id]["status"] = "failed"
                raise ValueError(
                    f"{task_id}: module verification failed exit={unit.returncode}; "
                    f"see {task_id}.verification.json"
                )
            self.scope(task_id, baseline_files, directory, allowed_files(task_id))
            git(directory, "add", "--", *allowed_files(task_id))
            git(directory, "commit", "--quiet", "-m", f"EXP-02 {task_id} exclusive module")
            commit = git(directory, "rev-parse", "HEAD")
            commits.append(commit)
            self.passed(task_id, commit=commit, module_sha256=digest(directory / module))

        self.phase("integration")
        integrated = worktrees / "INT"
        for task_id, commit in zip(WRITERS, commits):
            git(integrated, "cherry-pick", commit)
            self.emit("merged", task_id, commit=commit)
        before_integration = snapshot(integrated)
        self.start("INT", integrated, {
            **frozen, "allowed_files": ["checkout.py"],
            "wiring": [str(integrated / f"wiring/{key}.json") for key in WRITERS],
        }, plan["integration"] + (
            "\n四个独占模块已串行 cherry-pick。只新增共享入口 checkout.py，"
            "导入并调用四个 parts 模块完成 checkout(prices)，不要重新实现各模块。"
            "不得修改测试或其他文件，不得进行 Git 写操作。"
        ), writable=True)
        self.wait()
        if self.scope("INT", before_integration, integrated, ["checkout.py"]) != {"checkout.py"}:
            raise ValueError("integration did not create checkout.py")
        git(integrated, "add", "--", "checkout.py")
        git(integrated, "commit", "--quiet", "-m", "EXP-02 serial shared wiring")
        integration_commit = git(integrated, "rev-parse", "HEAD")
        self.passed("INT", commit=integration_commit)

        self.phase("signoff")
        final_snapshot = snapshot(integrated)
        for task_id, instruction in (("REVIEW", plan["review"]), ("QA", plan["qa"])):
            self.start(task_id, integrated, {
                **frozen, "allowed_files": [],
                "test_command": [sys.executable, "-B", "verify_checkout.py"],
            }, instruction + (
                "\n严格只读，先实际读取契约和源码。REVIEW 检查四模块、共享入口与冻结契约，"
                "QA 必须实际执行 Context 的 test_command 并核对退出码。"
                '最终 JSON 为 {"verdict":"PASS","issues":[]}；有阻断则 BLOCKED。'
            ), schema=REPORT_SCHEMA)
        self.wait()
        check_scope(final_snapshot, integrated, [])
        if git(integrated, "rev-parse", "HEAD") != integration_commit:
            raise ValueError("read-only signoff changed Git HEAD")
        if digest(contract) != contract_hash:
            raise ValueError("frozen contract changed during integration")
        if digest(self.path / "dispatch-plan.json") != plan_hash:
            raise ValueError("frozen dispatch plan changed during integration")
        for task_id in ("REVIEW", "QA"):
            self.report(task_id)
            if not self.summary["tasks"][task_id]["command_count"]:
                raise ValueError(f"{task_id}: no observed read/test command")
        if not any(
            "CHECKOUT_TESTS_PASS" in text
            for text in self.summary["tasks"]["QA"]["command_outputs"]
        ):
            raise ValueError("QA did not provide observed passing test output")
        result = subprocess.run(
            [sys.executable, "-B", "verify_checkout.py"], cwd=integrated,
            capture_output=True, text=True, timeout=self.timeout,
        )
        write_json(self.path / "verification.json", {
            "exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr,
        })
        if result.returncode or "CHECKOUT_TESTS_PASS" not in result.stdout:
            raise ValueError("executor integration verification failed")
        self.passed("REVIEW", verdict="PASS")
        self.passed("QA", verdict="PASS", verification="verification.json")
        if self.summary["sessions_created"] != len(TASKS):
            raise ValueError("not all nine independent sessions were observed")
        self.summary.update(status="passed", phase="done")
        self.sync()
        self.emit("passed", message="five-way concurrency, isolated changes, serial assembly, dual signoff")


def main():
    """解析真实 CLI 与探针参数；默认完整运行，探针只运行总控冻结契约。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", help="Codex 可执行文件路径")
    parser.add_argument("--model", help="显式模型；未指定时沿用 CLI 当前配置")
    parser.add_argument(
        "--effort", choices=("low", "medium", "high", "xhigh", "inherit"), default="medium",
        help="本次请求的推理强度，默认 medium；inherit 沿用 CLI 配置",
    )
    parser.add_argument("--timeout", type=float, default=240, help="每个会话的超时秒数")
    parser.add_argument("--probe-only", action="store_true", help="先只验证总控连接和契约输出")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    executable = shutil.which(args.codex or APP_CODEX or "codex")
    if executable is None:
        parser.error("Codex executable not found")
    run = TeamRun(
        executable, ROOT / "demo-dispatch" / "team-runs",
        args.timeout, args.model, args.effort,
    )
    return run.run(args.probe_only)


if __name__ == "__main__":
    raise SystemExit(main())
