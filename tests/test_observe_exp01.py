"""验证观测器不会漏掉增量事件，并隐藏已知重复告警、保留失败证据。"""

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "observe_exp01.py"
SPEC = importlib.util.spec_from_file_location("observe_exp01", SCRIPT)
OBSERVER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OBSERVER)


class ObserverTests(unittest.TestCase):
    """验证持续写入、已完成回放与初始化失败的观测行为。"""

    def test_partial_line_is_retried_without_duplicates(self):
        """跨轮写入的半行必须保留，已经显示的事件不得再次返回。"""
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "T1.jsonl"
            event = json.dumps({"type": "thread.started", "thread_id": "new"})
            path.write_bytes(event[:20].encode())
            events, offset = OBSERVER.read_events(path, 0)
            self.assertEqual((events, offset), ([], 0))
            with path.open("ab") as stream:
                stream.write((event[20:] + "\n").encode())
            events, offset = OBSERVER.read_events(path, offset)
            self.assertEqual(events[0]["thread_id"], "new")
            self.assertEqual(OBSERVER.read_events(path, offset), ([], offset))

    def test_warning_is_hidden_and_command_string_remains_readable(self):
        """默认隐藏已知配置告警，保留其他错误，命令文本不按字符拆开。"""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            for message in (
                "Codex is ignoring 2 unrecognized configuration settings.",
                "model request failed",
            ):
                OBSERVER.emit_event("T1", {
                    "type": "item.completed",
                    "item": {"type": "error", "message": message},
                })
            OBSERVER.emit_event("T2", {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "/bin/zsh -lc 'cat /tmp/a.txt'",
                    "exit_code": 0,
                    "aggregated_output": "hello exp01-test\n",
                },
            })
        text = output.getvalue()
        self.assertNotIn("configuration settings", text)
        self.assertIn("model request failed", text)
        self.assertIn("cat artifact", text)
        self.assertEqual(text.count("hello exp01-test"), 1)

    def test_success_replays_events_then_exits(self):
        """已完成的任务应回放关键事件并自动退出，不能一直等待。"""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "summary.json").write_text(json.dumps({
                "status": "passed",
                "tasks": {"T1": {"status": "passed"}, "T2": {"status": "passed"}},
            }))
            (root / "T1.jsonl").write_text(json.dumps({
                "type": "thread.started", "thread_id": "new",
            }) + "\n")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = OBSERVER.observe(root, 0.01)
            self.assertEqual(result, 0)
            self.assertIn("会话已建立", output.getvalue())
            self.assertIn("通过（passed）", output.getvalue())

    def test_failure_without_jsonl_includes_stderr(self):
        """初始化失败没有事件文件时仍显示实际 stderr 错误和失败状态。"""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "summary.json").write_text(json.dumps({
                "status": "failed", "error": "T1 exited 1",
                "tasks": {"T1": {"status": "failed"}, "T2": {"status": "skipped"}},
            }))
            (root / "T1.stderr.log").write_text(
                "WARNING: diagnostic\nError: initialization denied\n"
            )
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                result = OBSERVER.observe(root, 0.01)
            self.assertEqual(result, 1)
            self.assertIn("Error: initialization denied", output.getvalue())
            self.assertIn("失败（failed）", output.getvalue())


if __name__ == "__main__":
    unittest.main()
