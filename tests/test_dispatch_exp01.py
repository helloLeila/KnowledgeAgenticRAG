"""用独立假 CLI 进程验证编排边界，不调用模型或外部服务。"""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "dispatch_exp01.py"
SPEC = importlib.util.spec_from_file_location("dispatch_exp01", SCRIPT)
DISPATCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DISPATCH)

FAKE_CLI = r'''#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import time

prompt = sys.stdin.read()
fields = dict(line.split(": ", 1) for line in prompt.splitlines()[:3] if ": " in line)
task = fields["Task"]
artifact = Path(fields["Artifact"])
mode = (Path.cwd() / "mode").read_text()
with (Path.cwd() / "calls").open("a") as calls:
    calls.write(task + "\n")
if task == "T1" and mode == "process_failure":
    print("initialization denied", file=sys.stderr)
    sys.exit(7)
if task == "T1" and mode == "timeout":
    time.sleep(10)
if task == "T1" and mode != "missing_artifact":
    artifact.write_text("wrong\n" if mode == "bad_artifact" else fields["Payload"] + "\n")
if task == "T2":
    assert "Payload:" not in prompt
    text = artifact.read_text()
    receipt = Path(sys.argv[sys.argv.index("-o") + 1])
    receipt.write_text("wrong" if mode == "bad_receipt" else text.rstrip("\n"))
    if mode == "modified_artifact":
        artifact.write_text("changed\n")
thread = "shared" if mode == "shared_thread" else task + "-thread"
print("informational warning", file=sys.stderr)
print("legacy non-JSON warning")
print(json.dumps({"type": "thread.started", "thread_id": thread}))
if mode == "tool_failure" and task == "T1":
    print(json.dumps({"type": "item.completed", "item": {
        "type": "command_execution", "exit_code": 1}}))
if task == "T2" and mode != "no_read":
    print(json.dumps({"type": "item.completed", "item": {
        "type": "command_execution", "exit_code": 0,
        "aggregated_output": "unrelated\n" if mode == "bad_read_output" else text}}))
if mode != "incomplete_events":
    print(json.dumps({"type": "turn.completed"}))
'''


class DispatchTests(unittest.TestCase):
    """验证失败即停、独立会话、产物与回执门禁以及运行目录隔离。"""

    def run_case(self, mode):
        """在临时目录运行假 CLI；返回退出码、状态、派发顺序和证据目录。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        fake = root / "codex"
        fake.write_text(FAKE_CLI.replace(
            "#!/usr/bin/env python3", f"#!{sys.executable}", 1
        ))
        fake.chmod(0o700)
        (root / "mode").write_text(mode)
        with contextlib.redirect_stdout(io.StringIO()):
            result, run_dir = DISPATCH.run_pipeline(
                str(fake), root, root / "runs", 0.5 if mode == "timeout" else 5
            )
        summary = json.loads((run_dir / "summary.json").read_text())
        calls_path = root / "calls"
        calls = calls_path.read_text().splitlines() if calls_path.exists() else []
        return result, summary, calls, run_dir

    def test_success_and_separate_logs(self):
        """完整成功必须按 T1、T2 顺序派发，并分别保留 stderr 与 JSONL。"""
        result, summary, calls, run_dir = self.run_case("success")
        self.assertEqual((result, summary["status"], calls), (0, "passed", ["T1", "T2"]))
        self.assertNotEqual(summary["tasks"]["T1"]["pid"], summary["tasks"]["T2"]["pid"])
        self.assertIn("informational warning", (run_dir / "T1.stderr.log").read_text())
        self.assertNotIn("informational warning", (run_dir / "T1.jsonl").read_text())

    def test_t1_failure_blocks_t2(self):
        """启动、工具、产物和事件失败均须阻止 T2，即使进程返回零。"""
        for mode in (
            "process_failure", "missing_artifact", "bad_artifact",
            "incomplete_events", "tool_failure", "timeout",
        ):
            with self.subTest(mode=mode):
                result, summary, calls, _ = self.run_case(mode)
                self.assertEqual(result, 1)
                if mode == "timeout":
                    self.assertIn(calls, ([], ["T1"]))
                    self.assertIn("exceeded", summary["error"])
                else:
                    self.assertEqual(calls, ["T1"])
                self.assertEqual(summary["tasks"]["T2"]["status"], "skipped")
                self.assertEqual(summary["status"], "failed")

    def test_t2_cannot_pass_with_bad_evidence(self):
        """错误回执、复用会话和缺读操作证据均不能判为成功。"""
        for mode in (
            "bad_receipt", "shared_thread", "no_read", "bad_read_output", "modified_artifact",
        ):
            with self.subTest(mode=mode):
                result, summary, calls, _ = self.run_case(mode)
                self.assertEqual(result, 1)
                self.assertEqual(calls, ["T1", "T2"])
                self.assertEqual(summary["tasks"]["T1"]["status"], "passed")
                self.assertEqual(summary["tasks"]["T2"]["status"], "failed")

    def test_repeated_runs_do_not_reuse_artifacts(self):
        """同一目录再次运行不能复用上次产物，旧证据必须保留。"""
        _, _, _, first = self.run_case("success")
        root = first.parent.parent
        original = (first / "a.txt").read_bytes()
        (root / "mode").write_text("missing_artifact")
        with contextlib.redirect_stdout(io.StringIO()):
            result, second = DISPATCH.run_pipeline(
                str(root / "codex"), root, root / "runs", 5
            )
        self.assertEqual(result, 1)
        self.assertNotEqual(first, second)
        self.assertEqual((first / "a.txt").read_bytes(), original)
        self.assertFalse((second / "a.txt").exists())


if __name__ == "__main__":
    unittest.main()
