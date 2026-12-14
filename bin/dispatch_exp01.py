#!/usr/bin/env python3
"""串行派发两个独立 Codex 任务；任一步失败即停止，证据保存在独立目录。"""

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
APP_CODEX = os.environ.get("CODEX_BIN")


def save_summary(run_dir, summary):
    """将状态原子替换到 summary.json；写入失败时向调用方抛出异常。"""
    temporary = run_dir / "summary.tmp"
    temporary.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(run_dir / "summary.json")


def command_failure(event):
    """输入原始事件，返回失败命令的简要诊断；非命令完成或成功事件返回 None。"""
    if event.get("type") != "item.completed":
        return None
    item = event.get("item", {})
    if item.get("type") != "command_execution" or item.get("exit_code") == 0:
        return None
    command = " ".join(str(item.get("command", "<not recorded>")).split())[:300]
    output = str(item.get("aggregated_output", "")).strip().splitlines()
    reason = output[-1][:400] if output else "<no output recorded>"
    return f"worker command failed exit={item.get('exit_code')}; command={command}; reason={reason}"


def inspect_events(path, *, read_probe=None):
    """读取 exec JSONL 完成事件；忽略非 JSON 告警，缺完成事件或工具失败则报错。"""
    threads = set()
    completed = False
    commands = 0
    changes = 0
    outputs = []
    warnings = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        kind = event.get("type")
        if kind == "thread.started" and event.get("thread_id"):
            threads.add(event["thread_id"])
        if kind in {"turn.failed", "error"}:
            raise ValueError(f"event stream contains {kind}")
        if kind == "turn.completed":
            completed = True
        if kind != "item.completed":
            continue
        item = event.get("item", {})
        if item.get("type") == "command_execution":
            failure = command_failure(event)
            if failure:
                if read_probe and read_probe(item):
                    # 失败的探查只保留诊断，不能充当读取或验收成功的证据。
                    warnings.append(failure)
                    continue
                raise ValueError(failure)
            commands += 1
            outputs.append(item.get("aggregated_output", ""))
        if item.get("type") == "file_change":
            changes += 1
        if item.get("status") == "failed":
            raise ValueError("worker item failed")
    if len(threads) != 1 or not completed:
        raise ValueError("expected one thread.started and a turn.completed event")
    return {
        "thread_id": next(iter(threads)),
        "command_count": commands,
        "command_outputs": outputs,
        "file_change_count": changes,
        **({"probe_warnings": warnings} if read_probe else {}),
    }


def stop_process(process):
    """终止进程组并回收；组信号被拒时回收直接子进程，返回实际清理范围。"""
    scope = "group"
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        scope = "process"
        if process.poll() is None:
            process.kill()
    process.wait()
    return scope


def run_task(codex, root, run_dir, summary, task_id, prompt, timeout):
    """派发单个独立进程并记录 PID、退出码和事件；超时或执行失败则抛异常。"""
    task = summary["tasks"][task_id]
    prompt_path = run_dir / f"{task_id}.prompt.md"
    prompt_path.write_text(prompt, encoding="utf-8")
    command = [
        codex, "exec", "-C", str(root), "-s", "workspace-write",
        "-c", 'approval_policy="never"', "--json",
        "-o", str(run_dir / f"{task_id}.last.md"), "-",
    ]
    task.update(status="running", stage="spawn", command=command)
    save_summary(run_dir, summary)
    print(f"{task_id}: starting", flush=True)
    start = time.monotonic()
    with (
        prompt_path.open("rb") as stdin,
        (run_dir / f"{task_id}.jsonl").open("wb") as stdout,
        (run_dir / f"{task_id}.stderr.log").open("wb") as stderr,
    ):
        process = subprocess.Popen(
            command, cwd=root, stdin=stdin, stdout=stdout, stderr=stderr,
            start_new_session=True,
        )
        task.update(pid=process.pid, parent_pid=os.getpid(), stage="process")
        try:
            save_summary(run_dir, summary)
            task["exit_code"] = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            stop_process(process)
            task["exit_code"] = process.returncode
            raise ValueError(f"{task_id} exceeded {timeout:g} seconds") from exc
        except BaseException:
            stop_process(process)
            task["exit_code"] = process.returncode
            raise
        finally:
            task["elapsed_seconds"] = round(time.monotonic() - start, 3)
            save_summary(run_dir, summary)
    if task["exit_code"] != 0:
        raise ValueError(
            f"{task_id} exited {task['exit_code']}; inspect {task_id}.stderr.log"
        )
    task["stage"] = "events"
    task.update(inspect_events(run_dir / f"{task_id}.jsonl"))


def run_pipeline(codex, root, runs_dir, timeout):
    """运行 T1→产物验收→T2→回执验收；返回退出码和证据目录，失败跳过后继任务。"""
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(
        prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=runs_dir
    )).resolve()
    artifact = run_dir / "a.txt"
    payload = f"hello exp01-{uuid.uuid4().hex}"
    summary = {
        "status": "running",
        "root": str(root),
        "run_dir": str(run_dir),
        "orchestrator_pid": os.getpid(),
        "tasks": {
            "T1": {"status": "pending", "depends_on": []},
            "T2": {"status": "pending", "depends_on": ["T1"]},
        },
    }
    save_summary(run_dir, summary)
    print(f"RUN_DIR={run_dir}", flush=True)
    active = "T1"
    try:
        run_task(
            codex, root, run_dir, summary, "T1",
            f"Task: T1\nArtifact: {artifact}\nPayload: {payload}\n\n"
            "Create only the Artifact file. Its content must be exactly the "
            "Payload followed by one newline. Do not read or modify other "
            "experiment files. Do not launch other agents. Stop after writing.\n",
            timeout,
        )
        summary["tasks"]["T1"]["stage"] = "artifact"
        if artifact.read_bytes() != (payload + "\n").encode():
            raise ValueError("T1 artifact does not match this run's payload")
        summary["tasks"]["T1"].update(status="passed", stage="done")
        save_summary(run_dir, summary)
        print("T1: passed (process + events + artifact)", flush=True)

        active = "T2"
        run_task(
            codex, root, run_dir, summary, "T2",
            f"Task: T2\nArtifact: {artifact}\n\n"
            "Run cat on only the Artifact file using a shell tool. Return its single line "
            "verbatim as your final answer, without formatting or commentary. "
            "Do not create or modify files. Do not read T1's prompt, logs or "
            "receipt. Do not launch other agents. Stop after reading.\n",
            timeout,
        )
        summary["tasks"]["T2"]["stage"] = "receipt"
        receipt = (run_dir / "T2.last.md").read_bytes()
        if receipt not in {payload.encode(), (payload + "\n").encode()}:
            raise ValueError("T2 receipt does not match T1 artifact")
        if artifact.read_bytes() != (payload + "\n").encode():
            raise ValueError("artifact changed during T2")
        summary["tasks"]["T2"]["stage"] = "session"
        tasks = summary["tasks"]
        if tasks["T1"]["thread_id"] == tasks["T2"]["thread_id"]:
            raise ValueError("T1 and T2 reused the same thread")
        if payload + "\n" not in tasks["T2"]["command_outputs"]:
            raise ValueError("T2 has no successful command output matching the artifact")
        tasks["T2"].update(status="passed", stage="done")
        summary["status"] = "passed"
        print("T2: passed (process + events + receipt + distinct thread)", flush=True)
        result = 0
    except (OSError, ValueError, KeyboardInterrupt) as exc:
        summary["status"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        summary["error"] = str(exc) or "interrupted"
        summary["tasks"][active]["status"] = summary["status"]
        for task in summary["tasks"].values():
            if task["status"] == "pending":
                task["status"] = "skipped"
        print(f"{summary['status'].upper()}: {summary['error']}", flush=True)
        result = 130 if isinstance(exc, KeyboardInterrupt) else 1
    save_summary(run_dir, summary)
    print(f"SUMMARY={run_dir / 'summary.json'}", flush=True)
    return result, run_dir


def main():
    """解析命令行并运行实验；参数非法时退出 2，流程失败时退出非零。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", help="Codex executable path; defaults to CODEX_BIN or PATH")
    parser.add_argument("--timeout", type=float, default=240, help="seconds per task")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    candidate = args.codex or APP_CODEX or "codex"
    codex = shutil.which(candidate)
    if not codex:
        parser.error("Codex executable not found; pass --codex /absolute/path")
    result, _ = run_pipeline(codex, ROOT, ROOT / "demo-dispatch" / "runs", args.timeout)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
