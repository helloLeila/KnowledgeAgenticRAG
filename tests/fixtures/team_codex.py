#!/usr/bin/env python3
"""仅供测试的 CLI 替身：真实进程、真实 Worktree，固定产物替代模型推理。"""

import json
from pathlib import Path
import subprocess
import sys
import time


def event(kind, **fields):
    """输出一条可立即被执行器观测的 JSONL 事件。"""
    print(json.dumps({"type": kind, **fields}), flush=True)


def main():
    """按测试上下文生成固定计划或源码，不连接模型。"""
    prompt = sys.stdin.read()
    headers = dict(line.split(": ", 1) for line in prompt.splitlines()[:2])
    context_path = Path(headers["Context"])
    context = json.loads(context_path.read_text())
    task_id = context["task_id"]
    root = context_path.parent
    directory = Path(context["cwd"])
    mode = (root / "fake-mode").read_text() if (root / "fake-mode").exists() else "success"
    receipt = Path(sys.argv[sys.argv.index("-o") + 1])
    thread_id = "duplicate" if mode == "duplicate_session" and task_id != "COORD" else f"thread-{task_id}"
    event("thread.started", thread_id=thread_id)
    if task_id == "COORD" and mode in {"schema_compat", "schema_provider_error"}:
        schema = json.loads(Path(sys.argv[sys.argv.index("--output-schema") + 1]).read_text())
        literals = schema["properties"]["contract"].get("enum", [])
        rejected = any('"' in value or "\n" in value for value in literals)
        if rejected or mode == "schema_provider_error":
            detail = json.dumps({"error": {
                "code": "invalid_json_schema",
                "message": 'Invalid schema: contract enum contains a forbidden " string literal.',
                "param": "text.format.schema",
                "type": "invalid_request_error",
            }})
            event("error", message=detail)
            event("turn.failed", error={"message": detail})
            if mode == "schema_provider_error":
                time.sleep(5)
            return 1
    if task_id == "COORD" and mode == "coord_stalls":
        event("item.completed", item={
            "id": "draft", "type": "agent_message", "phase": "commentary",
            "text": '{"assignments":[],"contract":"draft"}',
        })
        time.sleep(5)
        return 0
    if task_id in {"W1", "W2", "W3", "W4", "AUDIT"}:
        ready = root / "fake-ready"
        ready.mkdir(exist_ok=True)
        (ready / task_id).touch()
        deadline = time.monotonic() + 10
        while len(list(ready.iterdir())) < 5:
            if time.monotonic() > deadline:
                return 9
            time.sleep(0.01)
        time.sleep(0.4)
    if mode == "fail_worker" and task_id == "W2":
        print("Error: intentional worker failure", file=sys.stderr)
        return 7
    if mode == "probe_errors" and task_id in {"W1", "W2", "AUDIT"}:
        command, code = {
            "W1": ("ls -la parts wiring", 1),
            "W2": ("PYTHONDONTWRITEBYTECODE=1 /bin/sed -n '1,240p' verify_worker.py && /bin/cat parts/__init__.py", 127),
            "AUDIT": ("pwd && printf '%s' context && sed -n '1,240p' ctx && rg --files -g '*.md'", 1),
        }[task_id]
        event("item.completed", item={
            "type": "command_execution", "command": "/bin/zsh -lc \"" + command + "\"",
            "exit_code": code, "status": "failed", "aggregated_output": "probe failed",
        })
    if task_id == "COORD":
        if mode == "coord_input":
            if "Context JSON:\n" not in prompt:
                return 12
            for key in ("runtime_graph", "wiring_receipt", "response_template"):
                if key not in context:
                    return 13
            template = context["response_template"]
            if any(
                assignment["allowed_files"] != context["assignments"][assignment["id"]]["allowed_files"]
                for assignment in template["assignments"]
            ):
                return 14
            if "--output-schema" not in sys.argv:
                return 15
            schema = json.loads(Path(sys.argv[sys.argv.index("--output-schema") + 1]).read_text())
            choices = schema["properties"]["assignments"]["items"].get("anyOf", [])
            if len(choices) != 5:
                return 16
            if "-c" not in sys.argv or 'model_reasoning_effort="medium"' not in sys.argv:
                return 17
        plan = {
            "contract": context["response_template"]["contract"],
            "assignments": [
                {"id": key, "allowed_files": value["allowed_files"], "instructions": value["rule"]}
                for key, value in context["assignments"].items()
            ],
            "integration": "Integrate four modules in checkout.py",
            "review": "Read and review source against the frozen contract",
            "qa": "Run the fixed test command",
        }
        if mode == "bad_contract":
            plan["contract"] += "\nW1-W4 must run serially."
        receipt.write_text(json.dumps(plan))
    elif task_id in {"W1", "W2", "W3", "W4"}:
        implementations = {
            "W1": "def subtotal(prices):\n    return sum(prices)\n",
            "W2": "def discount(subtotal):\n    return subtotal // 10\n",
            "W3": "def shipping(discounted):\n    return 0 if discounted >= 10000 else 500\n",
            "W4": "def tax(discounted):\n    return discounted // 20\n",
        }
        module, wiring = context["allowed_files"]
        (directory / module).write_text(implementations[task_id])
        (directory / wiring).parent.mkdir(exist_ok=True)
        (directory / wiring).write_text(json.dumps({
            "task_id": task_id, "module": module, "function": context["function"],
            "contract_sha256": context["contract_sha256"],
        }))
        if mode == "worker_unit_tests" and "test_command" not in context:
            print("Error: missing stage-specific worker test command", file=sys.stderr)
            return 18
        if "test_command" in context or (mode == "early_integration_test" and task_id == "W1"):
            command = (
                [sys.executable, "-B", "verify_checkout.py"]
                if mode == "early_integration_test" and task_id == "W1"
                else context["test_command"]
            )
            result = subprocess.run(command, cwd=directory, capture_output=True, text=True)
            event("item.completed", item={
                "id": "unit-check", "type": "command_execution",
                "exit_code": result.returncode, "command": " ".join(command),
                "aggregated_output": result.stdout + result.stderr,
                "status": "completed" if result.returncode == 0 else "failed",
            })
        if mode == "bad_scope" and task_id == "W3":
            (directory / "unauthorized.txt").write_text("forbidden")
        receipt.write_text("done")
    elif task_id == "INT":
        (directory / "checkout.py").write_text(
            "from parts.subtotal import subtotal\n"
            "from parts.discount import discount\n"
            "from parts.shipping import shipping\n"
            "from parts.tax import tax\n"
            "def checkout(prices):\n"
            "    a = subtotal(prices)\n"
            "    b = discount(a)\n"
            "    c = shipping(a-b)\n"
            "    d = tax(a-b)\n"
            "    return dict(subtotal=a, discount=b, shipping=c, tax=d, total=a-b+c+d)\n"
        )
        receipt.write_text("done")
    else:
        output = "source read"
        command = "read frozen contract and source"
        if task_id == "QA":
            result = subprocess.run(
                context["test_command"], cwd=directory, capture_output=True, text=True
            )
            output = result.stdout + result.stderr
            command = " ".join(context["test_command"])
            if result.returncode:
                return result.returncode
        event("item.completed", item={
            "type": "command_execution", "exit_code": 0,
            "command": command, "aggregated_output": output,
        })
        blocked = mode == "qa_blocked" and task_id == "QA"
        receipt.write_text(json.dumps({
            "verdict": "BLOCKED" if blocked else "PASS",
            "issues": ["intentional QA block"] if blocked else [],
        }))
    event("turn.completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
