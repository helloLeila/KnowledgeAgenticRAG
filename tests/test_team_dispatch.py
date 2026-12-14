"""以 CLI 替身、真实 Git 工作树和真实进程验证团队编排门禁。"""

import contextlib
import importlib
import io
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
TEAM = importlib.import_module("dispatch_team")
OBSERVER = importlib.import_module("observe_team")


class TeamTests(unittest.TestCase):
    """验证真实并发、独占文件、串行合入、会话身份和独立验收失败。"""

    def run_case(self, mode="success", probe=False, timeout=15):
        """创建临时隔离实验并运行 CLI 替身，返回结果和全部证据。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        fake = root / "fake-codex"
        fixture = ROOT / "tests" / "fixtures" / "team_codex.py"
        fake.write_text(fixture.read_text().replace(
            "#!/usr/bin/env python3", f"#!{sys.executable}", 1
        ))
        fake.chmod(0o700)
        run = TEAM.TeamRun(str(fake), root / "runs", timeout=timeout)
        (run.path / "fake-mode").write_text(mode)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = run.run(probe_only=probe)
        summary = json.loads((run.path / "summary.json").read_text())
        events = [
            json.loads(line) for line in (run.path / "events.jsonl").read_text().splitlines()
        ]
        return result, run, summary, events, output.getvalue()

    def test_parallel_worktrees_serial_integration_and_dual_signoff(self):
        """五会话必须实际同时活跃；所有合入晚于批次完成，最终双签和测试通过。"""
        result, run, summary, events, output = self.run_case()
        self.assertEqual(result, 0, output)
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["sessions_created"], 9)
        self.assertEqual(summary["wave_sessions_created"], 5)
        self.assertEqual(summary["wave_peak_sessions"], 5)
        self.assertEqual(summary["peak_processes"], 5)
        self.assertEqual(summary["active_processes"], 0)
        ids = [task["thread_id"] for task in summary["tasks"].values()]
        self.assertEqual(len(set(ids)), 9)
        merged = [event for event in events if event["event"] == "merged"]
        self.assertEqual([event["task"] for event in merged], list(TEAM.WRITERS))
        done = [event["seq"] for event in events
                if event["event"] == "agent_done" and event["task"] in TEAM.WAVE]
        self.assertGreater(merged[0]["seq"], max(done))
        for task_id in TEAM.WRITERS:
            task = summary["tasks"][task_id]
            self.assertTrue((Path(task["cwd"]) / ".git").is_file())
            self.assertEqual(len(task["commit"]), 40)
            self.assertEqual(task["coordinator_thread_id"], "thread-COORD")
        for task_id in ("REVIEW", "QA"):
            self.assertFalse(summary["tasks"][task_id]["writable"])
            self.assertEqual(summary["tasks"][task_id]["verdict"], "PASS")
        verification = json.loads((run.path / "verification.json").read_text())
        self.assertEqual(verification["exit_code"], 0)
        self.assertIn("CHECKOUT_TESTS_PASS", verification["stdout"])
        replay = io.StringIO()
        with contextlib.redirect_stdout(replay):
            self.assertEqual(OBSERVER.observe(run.path, 0.01), 0)
        self.assertIn("新增会话 9/9", replay.getvalue())
        self.assertIn("批次会话峰值 5/5", replay.getvalue())

    def test_worker_failure_skips_integration(self):
        """任一并行进程失败时，不允许启动集成或最终签字任务。"""
        result, run, summary, _, _ = self.run_case("fail_worker")
        self.assertEqual(result, 1)
        self.assertEqual(summary["tasks"]["W2"]["exit_code"], 7)
        self.assertEqual(summary["tasks"]["INT"]["status"], "skipped")
        self.assertFalse((run.path / "INT.jsonl").exists())

    def test_probe_errors_are_logged_separately_from_acceptance(self):
        """只读探查失败须留下告警，只有后续验收全部通过才允许成功。"""
        result, _, summary, _, output = self.run_case("probe_errors")
        self.assertEqual(result, 0, output)
        for role in ("W1", "W2", "AUDIT"):
            task = summary["tasks"][role]
            self.assertEqual(len(task["probe_warnings"]), 1)
            self.assertNotIn("probe failed", task["command_outputs"])
            self.assertIn(f"[{role}] 探查告警", output)
        self.assertEqual(summary["tasks"]["QA"]["verdict"], "PASS")

    def test_probe_exceptions_exclude_mutations_and_tests(self):
        """探查例外不接纳含写入、替换、未知命令或正式测试的命令行。"""
        for command in ("ls && python -B verify_checkout.py", "ls > out", "ls $(touch x)",
                        "sed -i s/a/b/ f", "cat x; false", "rg --pre foo x", "unknown"):
            self.assertFalse(TEAM.is_read_probe({"command": command, "exit_code": 1}), command)

    def test_workers_test_their_modules_before_checkout_exists(self):
        """四路在没有共享入口时实跑各自测试，完整流程仍须经过集成和双签。"""
        result, run, summary, _, output = self.run_case("worker_unit_tests")
        self.assertEqual(result, 0, output)
        for task_id in TEAM.WRITERS:
            task = summary["tasks"][task_id]
            self.assertFalse((Path(task["cwd"]) / "checkout.py").exists())
            self.assertTrue(any(
                f"{task_id}_UNIT_TESTS_PASS" in text for text in task["command_outputs"]
            ))
            self.assertEqual(task["unit_verification"]["exit_code"], 0)
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["sessions_created"], 9)

    def test_worker_commands_are_literal_shell_lines_with_frozen_tests(self):
        """从真实 shell 执行四个短命令，确认不需要转写源码且错误实现会被拒绝。"""
        result, run, summary, _, output = self.run_case()
        self.assertEqual(result, 0, output)
        for role in TEAM.WRITERS:
            directory = Path(summary["tasks"][role]["cwd"])
            context = json.loads((run.path / f"{role}.context.json").read_text())
            self.assertEqual(
                context["test_command"],
                [sys.executable, "-B", "verify_worker.py", role],
            )
            command = shlex.join(context["test_command"])
            self.assertIn(command, (run.path / f"{role}.prompt.md").read_text())
            check = subprocess.run(
                [shutil.which("zsh") or "/bin/sh", "-c", command],
                cwd=directory, capture_output=True, text=True,
            )
            self.assertEqual(check.returncode, 0, check.stderr)
            self.assertEqual(check.stdout.strip(), f"{role}_UNIT_TESTS_PASS")
        directory = Path(summary["tasks"]["W2"]["cwd"])
        (directory / "parts/discount.py").write_text("def discount(subtotal): return 0\n")
        check = subprocess.run(TEAM.worker_test_command("W2"), cwd=directory, capture_output=True)
        self.assertNotEqual(check.returncode, 0)
        self.assertIn(b"expected=1", check.stderr)

    def test_session_titles_identify_the_batch_and_role(self):
        """九个会话首行都要带同一批次号和独立角色，以便在原生历史中查找。"""
        result, run, _, _, output = self.run_case()
        self.assertEqual(result, 0, output)
        for role in TEAM.TASKS:
            title = (run.path / f"{role}.prompt.md").read_text().splitlines()[0]
            self.assertIn(run.path.name, title)
            self.assertIn(f"Task: {role}", title)

    def test_early_integration_test_is_blocked_with_actionable_error(self):
        """CLI 退出零但越阶段测试失败时，保留角色、命令、退出码及异常并阻断总装。"""
        result, run, summary, _, output = self.run_case("early_integration_test")
        self.assertEqual(result, 1, output)
        self.assertEqual(summary["tasks"]["W1"]["exit_code"], 0)
        for detail in ("W1:", "exit=1", "verify_checkout.py", "ModuleNotFoundError"):
            self.assertIn(detail, summary["error"])
        self.assertEqual(summary["tasks"]["INT"]["status"], "skipped")
        self.assertFalse((run.path / "INT.jsonl").exists())

    def test_observer_recovers_failed_command_from_legacy_run(self):
        """旧运行只有通用失败文案时，从命令事件恢复根因且不重跑模型。"""
        result, run, summary, _, _ = self.run_case("early_integration_test")
        self.assertEqual(result, 1)
        summary["error"] = "worker command did not exit successfully"
        summary["tasks"]["W1"].pop("error", None)
        TEAM.save_summary(run.path, summary)
        replay = io.StringIO()
        with contextlib.redirect_stdout(replay):
            self.assertEqual(OBSERVER.observe(run.path, 0.01), 1)
        for detail in ("[W1] 工具失败", "verify_checkout.py", "ModuleNotFoundError", "exit=1"):
            self.assertIn(detail, replay.getvalue())

    def test_whitelist_violation_blocks_merge(self):
        """进程返回零仍须检查独占路径，越界写入必须阻断合入。"""
        result, _, summary, events, _ = self.run_case("bad_scope")
        self.assertEqual(result, 1)
        self.assertIn("ownership violation", summary["error"])
        self.assertEqual(summary["tasks"]["W3"]["status"], "failed")
        self.assertFalse(any(event["event"] == "merged" for event in events))
        self.assertEqual(summary["tasks"]["INT"]["status"], "skipped")

    def test_independent_qa_can_block_success(self):
        """模型任务退出零、集成代码可运行，也不能覆盖 QA 的拒绝签字。"""
        result, _, summary, events, _ = self.run_case("qa_blocked")
        self.assertEqual(result, 1)
        self.assertIn("QA: independent signoff blocked", summary["error"])
        self.assertEqual(summary["tasks"]["QA"]["status"], "failed")
        self.assertFalse(any(event["event"] == "passed" for event in events))

    def test_probe_creates_only_coordinator_session(self):
        """先行探针只允许一个总控会话，不创建并行进程与工作树。"""
        result, run, summary, _, output = self.run_case(probe=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(summary["status"], "probe_passed")
        self.assertEqual(summary["sessions_created"], 1)
        self.assertFalse((run.path / "worktrees").exists())

    def test_duplicate_session_is_rejected(self):
        """两个任务复用同一会话 ID 时必须拒绝，不能把进程数当作独立会话数。"""
        result, _, summary, _, _ = self.run_case("duplicate_session")
        self.assertEqual(result, 1)
        self.assertIn("reused another task's thread", summary["error"])
        self.assertEqual(summary["tasks"]["INT"]["status"], "skipped")

    def test_coordinator_receives_fixed_graph_receipt_and_constrained_schema(self):
        """总控输入须内嵌固定图和精确回执，输出 schema 限定角色及相对文件路径。"""
        result, run, summary, _, output = self.run_case("coord_input", probe=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(summary["status"], "probe_passed")
        context = json.loads((run.path / "COORD.context.json").read_text())
        self.assertEqual(context["runtime_graph"]["INT"], list(TEAM.WAVE))
        self.assertEqual(context["runtime_graph"]["QA"], ["INT"])
        self.assertEqual(
            set(context["wiring_receipt"]),
            {"task_id", "module", "function", "contract_sha256"},
        )
        self.assertEqual(summary["requested_effort"], "medium")

    def test_timeout_records_session_and_last_activity_without_accepting_draft(self):
        """只有 commentary 草案而没有 turn.completed 时，超时须保留定位证据并跳过下游。"""
        result, run, summary, events, output = self.run_case(
            "coord_stalls", probe=True, timeout=0.8
        )
        self.assertEqual(result, 1)
        task = summary["tasks"]["COORD"]
        self.assertEqual(task["thread_id"], "thread-COORD")
        self.assertEqual(task["timeout_stage"], "awaiting_turn_completion")
        self.assertEqual(task["last_activity"], "agent_message:commentary")
        self.assertIn("last_activity=agent_message:commentary", summary["error"])
        self.assertIn("thread-COORD", summary["error"])
        self.assertEqual(summary["tasks"]["W1"]["status"], "skipped")
        self.assertFalse((run.path / "dispatch-plan.json").exists())
        self.assertIn("会话已建立", output)
        self.assertTrue(any(event["event"] == "activity" for event in events))
        replay = io.StringIO()
        with contextlib.redirect_stdout(replay):
            self.assertEqual(OBSERVER.observe(run.path, 0.01), 1)
        self.assertIn("中间消息", replay.getvalue())
        self.assertIn("尚未完成", replay.getvalue())

    def test_coordinator_cannot_rewrite_the_fixed_contract(self):
        """模型保留 nonce 但篡改流程语义时，也须在派发五路前阻断。"""
        result, run, summary, _, _ = self.run_case("bad_contract")
        self.assertEqual(result, 1)
        self.assertIn("changed the fixed contract", summary["error"])
        self.assertEqual(summary["tasks"]["W1"]["status"], "skipped")
        self.assertFalse((run.path / "worktrees").exists())

    def test_quoted_contract_uses_local_validation_instead_of_schema_enum(self):
        """含引号和换行的契约不得放入远端 enum，本地仍严格校验契约原文。"""
        result, run, summary, _, output = self.run_case("schema_compat", probe=True)
        self.assertEqual(result, 0, output)
        schema = json.loads((run.path / "COORD.schema.json").read_text())
        self.assertNotIn("enum", schema["properties"]["contract"])
        self.assertEqual(summary["status"], "probe_passed")

    def test_provider_error_is_visible_without_stderr_and_fails_immediately(self):
        """JSONL 中的上游错误须直接展示，不能等到超时或仅提示查看无关 stderr。"""
        result, run, summary, events, output = self.run_case(
            "schema_provider_error", probe=True, timeout=1.5
        )
        self.assertEqual(result, 1)
        self.assertIn("invalid_json_schema", summary["error"])
        self.assertNotIn("exceeded", summary["error"])
        self.assertIn("text.format.schema", summary["tasks"]["COORD"]["provider_error"])
        self.assertEqual(summary["tasks"]["COORD"]["status"], "failed")
        self.assertTrue(any(event["event"] == "provider_error" for event in events))
        self.assertIn("invalid_json_schema", output)
        replay = io.StringIO()
        with contextlib.redirect_stdout(replay):
            self.assertEqual(OBSERVER.observe(run.path, 0.01), 1)
        self.assertIn("invalid_json_schema", replay.getvalue())
        self.assertIn("contract enum", replay.getvalue())

    def test_observer_reads_provider_error_from_legacy_run(self):
        """旧版执行器只记录 exit=1 时，观测器也须从原始 JSONL 提取上游错误。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        (directory / "summary.json").write_text(json.dumps({
            "status": "failed", "phase": "contract", "sessions_created": 1,
            "wave_sessions_created": 0, "active_sessions": 0, "active_processes": 0,
            "wave_peak_sessions": 0, "error": "COORD: exit=1; see COORD.stderr.log",
            "tasks": {"COORD": {"status": "failed"}},
        }))
        (directory / "COORD.jsonl").write_text(json.dumps({
            "type": "turn.failed", "error": {"message": json.dumps({"error": {
                "code": "invalid_json_schema", "message": "schema rejected",
                "param": "text.format.schema",
            }})},
        }) + "\n")
        replay = io.StringIO()
        with contextlib.redirect_stdout(replay):
            self.assertEqual(OBSERVER.observe(directory, 0.01), 1)
        self.assertIn("invalid_json_schema", replay.getvalue())
        self.assertIn("schema rejected", replay.getvalue())

    def test_coordinator_cannot_expand_file_ownership(self):
        """总控计划含未知路径、重复角色时，在启动 Worker 之前拒绝。"""
        plan = {
            "contract": "nonce",
            "assignments": [
                {"id": task_id, "allowed_files": TEAM.allowed_files(task_id),
                 "instructions": "do scoped task"}
                for task_id in TEAM.WAVE
            ],
            "integration": "integrate", "review": "review", "qa": "test",
        }
        self.assertEqual(set(TEAM.validate_plan(plan, "nonce")), set(TEAM.WAVE))
        plan["assignments"][0]["allowed_files"].append("../outside.py")
        with self.assertRaisesRegex(ValueError, "whitelist"):
            TEAM.validate_plan(plan, "nonce")


if __name__ == "__main__":
    unittest.main()
