"""MemoHub 在隔离临时目录中的存储和权限回归。"""

import base64
import json
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from memohub.core import Core, key_for, location, register
from memohub.server import CloudReader, Service, message
from memohub.sender import RemoteError, exchange
from memohub.seed import seed
from memohub.storage import Refused, encode, initialize
from memohub.sync import Outbox, render
from memohub.worker import cycle, pending
from memohub.manage import prepare_page
from memohub.capture import capture, summarize


class MemoHubTests(unittest.TestCase):
    """以临时目录验证用户可见的隔离、交接和版本冲突。"""

    def setUp(self):
        """准备双 Vault、空白工作区和两个独立访问身份。"""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.root = self.home / "MemoHub"
        self.workspace = self.home / "work"
        self.workspace.mkdir()
        initialize(self.root, "private")
        initialize(self.root, "shared")
        register(self.root, "private", "demo", self.workspace)
        register(self.root, "shared", "demo", self.workspace, agent=True)
        self.private = Core(self.root, "private", "demo", self.workspace)
        self.shared = Core(self.root, "shared", "demo", self.workspace)
        self.agent = Core(self.root, "shared", "demo", self.workspace, agent=True)

    def test_capture_is_private_and_deduplicated(self):
        self.private.save({'goal': '本地记忆'}, '')
        event = {'hook_event_name': 'Stop', 'cwd': str(self.workspace),
                 'last_assistant_message': '已完成项目摘要保存。\n测试通过并核对摘要。\n下一步检查交接。'}
        self.assertFalse(capture(self.private, {**event, 'cwd': str(self.home)}))
        self.assertFalse(capture(self.private, {**event, 'agent_id': 'sub'}))
        self.assertFalse(capture(self.private, {**event, 'stop_hook_active': True}, 'claude'))
        with self.assertRaises(Refused):
            capture(self.shared, event)
        self.assertTrue(capture(self.private, event))
        self.assertFalse(capture(self.private, event))
        page = self.private.resume('codex-session')['task/codex-session']['body']
        self.assertIn('已完成项目摘要保存。', page)
        self.assertIn('下一步检查交接。', page)
        self.assertEqual(Outbox(self.shared).records, {})

    def test_capture_skips_small_talk_and_sensitive_lines(self):
        self.assertEqual(summarize('你好\n下一步可以讨论。'), {})
        self.assertEqual(summarize('已完成 .env 读取。\n```\n已完成代码检查。\n```'), {})
        self.assertEqual(summarize('已修复项目索引。\n已完成 .env 读取。')['progress'], '已修复项目索引。')

    def test_save_resume_edit_and_deactivate(self):
        """确认相同内容幂等、任务按需读取、修改和过时会刷新索引。"""
        saved = self.shared.save({"goal": "跨会话接续项目"}, "")
        same = self.shared.save({"goal": "跨会话接续项目"}, "")
        self.assertEqual(saved["version"], same["version"])
        self.assertFalse(same["changed"])
        task = self.shared.save({"progress": "完成本地试用", "next": "核验下一会话"}, "", "handoff")
        resumed = self.agent.resume("handoff")
        self.assertEqual(resumed["task/handoff"]["version"], task["version"])
        next_version = self.shared.save({"next": "检查新结果"}, task["version"], "handoff")
        self.shared.expire("task/handoff", next_version["version"])
        self.assertEqual(self.agent.resume("handoff")["task/handoff"]["state"], "missing_or_inactive")

    def test_private_is_offline_and_project_bound(self):
        """确认模型入口不能打开私密库或借路径切换项目。"""
        with self.assertRaises(Refused):
            Core(self.root, "private", "demo", self.workspace, agent=True)
        private_value = self.private.save({"goal": "只保存在本机"}, "")
        self.shared.save({"goal": "共享项目背景"}, "")
        self.assertNotIn("只保存在本机", json.dumps(self.agent.resume(), ensure_ascii=False))
        with self.assertRaises(Refused):
            Core(self.root, "shared", "other", self.workspace, agent=True).resume()
        self.assertTrue(private_value["version"])

    def test_external_edit_is_reindexed_and_sensitive_text_refused(self):
        """确认 Obsidian 手改后立即重读，环境配置不会落入记忆。"""
        self.shared.save({"goal": "原内容"}, "")
        path = self.shared.folder / "PROJECT.md"
        changed = path.read_text().replace("原内容", "Obsidian 实际修改")
        path.write_text(changed)
        self.assertIn("Obsidian 实际修改", self.agent.resume()["project"]["body"])
        with self.assertRaises(Refused):
            self.shared.save({"decision": "API_KEY=do-not-store"}, "")
        self.assertNotIn("do-not-store", path.read_text())

    def test_grouped_notes_remain_indexed_and_linked(self):
        """确认分组后的笔记仍可索引、恢复和通过项目内链接引用。"""
        self.shared.save({"goal": "跨会话接续项目"}, "")
        note = self.shared.folder / "01-项目规则/数据隔离.md"
        note.parent.mkdir(parents=True)
        note.write_text(encode({
            "project_id": "demo",
            "title": "敏感内容从采集时就隔离",
            "kind": "rule",
            "status": "active",
        }, "# 敏感内容从采集时就隔离\n\n只在本机处理。"), encoding="utf-8")
        project = self.shared.folder / "PROJECT.md"
        project.write_text(
            project.read_text(encoding="utf-8").replace(
                "跨会话接续项目",
                "跨会话接续项目\n\n[[Projects/demo/01-项目规则/数据隔离|数据隔离]]",
            ),
            encoding="utf-8",
        )

        result = self.agent.resume()
        self.assertIn("01-项目规则/数据隔离", result["project"]["body"])
        self.assertEqual(self.agent.search("敏感内容")[0]["key"],
                         "note/01-项目规则/数据隔离")
        self.assertEqual(location("note/01-项目规则/数据隔离"),
                         "01-项目规则/数据隔离.md")
        with self.assertRaises(Refused):
            location("note/未授权目录/数据隔离")

    def test_conflicting_writes_preserve_proposed_version(self):
        """确认旧版本写入失败且建议内容保存在不可见的本机冲突区。"""
        first = self.shared.save({"goal": "第一版目标"}, "")
        second = self.shared.save({"goal": "当前目标"}, first["version"])
        with self.assertRaises(Refused):
            self.shared.save({"goal": "过期写入"}, first["version"])
        conflicts = list((self.root / "Runtime/shared/versions/demo").glob("conflict-*.md"))
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(self.agent.resume()["project"]["version"], second["version"])

    def test_sync_is_opt_in_delayed_and_idempotent(self):
        """确认首次开启不上传旧记忆，获准新摘要可被合并并核对。"""
        self.shared.save({"goal": "先前的本地进度"}, "")
        box = Outbox(self.shared)
        box.configure("", "owner/private-memory", 300)
        self.assertNotIn("fields", box.records["project"])
        first = self.shared.save({"goal": "授权后的新进度"},
                                 self.agent.resume()["project"]["version"])
        self.shared.save({"decision": "只发送摘要字段"}, first["version"])
        sent = []

        def fake(request):
            """只捕获临时队列里的请求，不访问网络或账户。"""
            sent.append(request)
            return {"state": "confirmed", "sha": "confirmed-sha"}

        with self.shared.session() as db:
            box = Outbox(self.shared)
            box.tick(db, fake, now=time.time() + 300)
        self.assertEqual(len(sent), 1)
        self.assertNotIn("先前的本地进度", json.dumps(sent, ensure_ascii=False))
        self.assertEqual(set(sent[0]["fields"]), {"goal", "decision"})
        self.assertEqual(sent[0]["sha"], None)
        self.assertNotIn("due", Outbox(self.shared).status()["project"])

    def test_external_edits_only_publish_changed_sections(self):
        self.shared.save({'goal': '授权前目标', 'progress': '旧状态'}, '')
        box = Outbox(self.shared)
        box.configure('', 'owner/memory')
        path = self.shared.folder / 'PROJECT.md'
        path.write_text(path.read_text().replace('旧状态', '新状态') + '\n## 自定义\n\n保留在本地')
        sent = []

        def exchange_page(request):
            sent.append(request)
            return {'state': 'confirmed', 'sha': 'ok'}

        status = cycle(self.shared, exchange_page)['project']
        self.assertEqual(status['due'] - status['saved'], 1800)
        self.assertFalse(sent)
        path.write_text(path.read_text().replace('新状态', '读取 .env 文件'))
        self.assertEqual(cycle(self.shared, exchange_page, 'project')['project']['blocked'], 'invalid_summary')
        self.assertFalse(sent)
        path.write_text(path.read_text().replace('读取 .env 文件', '已修复'))
        cycle(self.shared, exchange_page, 'project')
        self.assertEqual(sent[0]['fields'], {'progress': '已修复'})
        self.assertEqual(len(sent), 1)

    def test_independent_client_checkpoints(self):
        self.private.save({'goal': '本机记录'}, '')
        event = {'cwd': str(self.workspace), 'hook_event_name': 'Stop',
                 'last_assistant_message': '已完成本机项目检查。'}
        for client in ('claude', 'codex'):
            self.assertTrue(capture(self.private, event, client))
        for client in ('claude', 'codex'):
            self.assertIn('task/' + client + '-session', self.private.resume(client + '-session'))

    def test_reenable_preserves_published_sections(self):
        self.shared.save({'goal': '已公开目标', 'pending': '仅本地'}, '')
        remote = {'sha': 'old', 'fields': {'goal': '已公开目标'}}
        box = Outbox(self.shared)
        with self.assertRaises(Refused):
            box.configure('', 'owner/repo', remote={**remote, 'fields': {'goal': '远端另有修改'}})
        box.configure('', 'owner/repo', remote=remote)
        self.assertNotIn('due', box.records['project'])
        self.shared.save({'progress': '新进展'}, self.shared.resume()['project']['version'])
        row = Outbox(self.shared).records['project']
        self.assertEqual(row['sha'], 'old')
        self.assertEqual(row['fields'], {'goal': '已公开目标', 'progress': '新进展'})

    def test_watch_only_authorized_changes(self):
        prepare_page(self.shared, '')
        watch = set()
        self.assertEqual(pending(self.root, watch.add), (False, None))
        path = self.shared.folder / 'PROJECT.md'
        self.assertNotIn(path, watch)
        Outbox(self.shared).configure('', 'owner/repo')
        self.assertEqual(pending(self.root, watch.add), (True, None))
        self.assertIn(path, watch)
        path.write_text(path.read_text().replace('## 目标', '## 目标\n\n新目标'))
        active, due = pending(self.root, watch.add)
        self.assertTrue(active)
        self.assertGreater(due, time.time() + 1790)
        Outbox(self.shared).configure('', '')
        self.assertEqual(pending(self.root, watch.add), (False, None))

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS kqueue')
    def test_watch_wakes_on_editor_replace_and_revocation(self):
        prepare_page(self.shared, '')
        Outbox(self.shared).configure('', 'owner/repo')
        program = 'from memohub.worker import *; print(wait_for_work(Path(sys.argv[1])))'
        with subprocess.Popen([sys.executable, '-c', program, str(self.root)],
                              cwd=Path(__file__).resolve().parents[2], stdout=subprocess.PIPE) as process:
            try:
                path = self.shared.folder / 'PROJECT.md'
                time.sleep(0.4)
                temp = path.with_suffix('.tmp')
                temp.write_text(path.read_text().replace('## 目标', '## 目标\n\n文件替换'))
                temp.replace(path)
                for _ in range(50):
                    if 'due' in Outbox(self.shared).records['project']:
                        break
                    time.sleep(0.05)
                self.assertIn('due', Outbox(self.shared).records['project'])
                Outbox(self.shared).configure('', '')
                self.assertEqual(process.communicate(timeout=3)[0].strip(), b'False')
            finally:
                if process.poll() is None:
                    process.kill()

    def test_empty_template_and_task_revocation(self):
        prepare_page(self.shared, '')
        prepare_page(self.shared, 'handoff')
        box = Outbox(self.shared)
        box.configure('', 'owner/memory')
        box.configure('handoff', 'owner/memory')
        path = self.shared.folder / 'PROJECT.md'
        path.write_text(path.read_text().replace('## 目标', '## 目标\n\n编辑后的目标'))
        cycle(self.shared, self.fail)
        self.assertEqual(Outbox(self.shared).records['project']['fields'], {'goal': '编辑后的目标'})
        Outbox(self.shared).configure('handoff', '')
        self.assertEqual(list(Outbox(self.shared).records), ['project'])
        Outbox(self.shared).configure('', '')
        self.assertEqual(cycle(self.shared, self.fail, 'project'), {})

    def test_remote_requires_private_repo_and_base_version(self):
        """确认发布器只改私有仓库指定页并在远端变化时停下。"""
        state = {"sha": None, "body": None}
        calls = []

        def api(method, path, payload=None):
            """模拟 GitHub 文件接口并保留所有读取和写入记录。"""
            calls.append((method, path, payload))
            if path == "repos/owner/memory":
                return {"private": True, "full_name": "owner/memory"}
            if method == "GET":
                if state["body"] is None:
                    raise RemoteError(404)
                return {"type": "file", "encoding": "base64", "sha": state["sha"],
                        "content": base64.b64encode(state["body"].encode()).decode()}
            state.update(sha="first", body=base64.b64decode(payload["content"]).decode())
            return {}

        content = render("demo", "project", {"goal": "只读获准摘要"})
        result = exchange({"repo": "owner/memory", "project": "demo", "key": "project",
                           "sha": None, "fields": {"goal": "只读获准摘要"}}, api)
        self.assertEqual(result["state"], "confirmed")
        self.assertNotIn("source", state["body"])
        self.assertEqual(state["body"], content)
        self.assertTrue(all("Projects/demo/PROJECT.md" in call[1] or "owner/memory" in call[1]
                            for call in calls))
        state.update(sha="remote-change", body="different remote page")
        result = exchange({"repo": "owner/memory", "project": "demo", "key": "project",
                           "sha": "first", "fields": {"goal": "another local page"}}, api)
        self.assertEqual(result["state"], "conflict")
        self.assertEqual(state["body"], "different remote page")

    def test_only_transient_reads_are_retried(self):
        from memohub.sender import api
        with patch('memohub.sender.time.sleep'), patch('memohub.sender.request_once') as request:
            request.side_effect = [RemoteError(503), {'private': True}, RemoteError(503)]
            self.assertTrue(api('GET', 'repos/owner/memory')['private'])
            with self.assertRaises(RemoteError):
                api('PUT', 'repos/owner/memory')
            self.assertEqual(request.call_count, 3)

    def test_cloud_mcp_only_reads_bound_project(self):
        service = Service(CloudReader('owner/memory', 'demo'))
        self.assertEqual(service.enabled, ['memory_resume'])
        with patch('memohub.server.download', return_value={'sha': 'abc', 'fields': {'goal': '已发布'}}) as fetch:
            self.assertEqual(service.call('memory_resume', {})['project']['version'], 'abc')
            fetch.assert_called_once_with('owner/memory', 'demo', 'project')
            with self.assertRaises(Refused):
                service.call('memory_resume', {'project': 'other'})
            with self.assertRaises(Refused):
                service.call('memory_save', {})

    def test_mcp_is_bound_and_read_only_mode_hides_save(self):
        """确认只读 Agent 看不到写工具且路径参数不能改变身份。"""
        service = Service(self.agent, readonly=True)
        listed = message(service, {"method": "tools/list"})["tools"]
        self.assertNotIn("memory_save", [tool["name"] for tool in listed])
        with self.assertRaises(Refused):
            service.call("memory_save", {"project": "other"})
        self.assertEqual(message(service, {"method": "ping"}), {})

    def test_inflight_upload_does_not_hold_the_note_lock(self):
        """确认慢速上传期间可保存新进度，旧回执只推进远端 SHA。"""
        self.shared.save({"goal": "第一版"}, "")
        Outbox(self.shared).configure("", "owner/private-memory", 300)
        first = self.agent.resume()["project"]["version"]
        self.shared.save({"decision": "延迟上传"}, first)
        with self.shared.session() as db:
            box = Outbox(self.shared)
            claim, request = box.claim("project", self.shared.visible(db), time.time() + 300)
        newer = self.shared.save({"progress": "网络发送期间继续工作"},
                                 self.agent.resume()["project"]["version"])
        with self.shared.session():
            Outbox(self.shared).complete("project", claim, request,
                                          {"state": "confirmed", "sha": "first-sha"})
        status = Outbox(self.shared).status()["project"]
        self.assertEqual(status["sha"], "first-sha")
        self.assertEqual(status["due"], status["sent"])
        self.assertEqual(self.agent.resume()["project"]["version"], newer["version"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS libsandbox.dylib process isolation only")
    def test_private_process_cannot_connect_to_network(self):
        """在独立进程验证私密运行时拒绝建立网络连接。"""
        script = ("import socket\nfrom pathlib import Path\nfrom memohub.storage import isolate\n"
                  f"isolate(Path({str(self.root)!r}), 'private')\n"
                  "s=socket.socket()\ntry:\n s.connect(('127.0.0.1', 1))\n"
                  "except OSError:\n raise SystemExit(0)\nraise SystemExit(1)\n")
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)

    @unittest.skipUnless(sys.platform == "darwin", "macOS libsandbox.dylib process isolation only")
    def test_shared_process_cannot_read_private_files(self):
        """在独立进程验证共享运行时不能读取私密库文件。"""
        private_file = self.root / "Private/only-private.md"
        private_file.write_text("private-sentinel", encoding="utf-8")
        script = ("from pathlib import Path\nfrom memohub.storage import isolate\n"
                  f"isolate(Path({str(self.root)!r}), 'shared')\n"
                  f"p=Path({str(private_file)!r})\n"
                  "try:\n p.read_text()\nexcept OSError:\n raise SystemExit(0)\n"
                  "raise SystemExit(1)\n")
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)

    def test_expiring_an_uploaded_page_queues_exact_remote_removal(self):
        """确认标记过时会按远端文件 SHA 进入删除队列。"""
        first = self.shared.save({"goal": "获准分享的摘要"}, "")
        Outbox(self.shared).configure("", "owner/private-memory", 300)
        current = self.shared.save({"decision": "使用固定页面"}, first["version"])
        confirmed = []

        def publish(request):
            """记录虚拟发送的内容，避免访问真实 GitHub。"""
            confirmed.append(request)
            return {"state": "confirmed", "sha": "remote-sha"}

        with self.shared.session() as db:
            box = Outbox(self.shared)
            claim, request = box.claim("project", self.shared.visible(db), time.time() + 300)
            box.complete("project", claim, request, publish(request))
        expired = self.shared.expire("project", current["version"])
        with self.shared.session() as db:
            box = Outbox(self.shared)
            claim, request = box.claim("project", self.shared.visible(db), time.time() + 1)
            self.assertIsNone(request["fields"])
            self.assertEqual(request["sha"], "remote-sha")
            box.complete("project", claim, request, publish(request))
        self.assertEqual(len(confirmed), 2)
        self.assertTrue(expired["changed"])

    def test_import_preserves_an_obsidian_edit(self):
        """确认重导入可保存源版本供比较，但不会覆盖 Obsidian 手改。"""
        default_demo = Path(__file__).resolve().parents[2] / "docs/handoffs/memohub/obsidian-demo/Projects/memohub"
        if default_demo.exists():
            demo_source = default_demo
        else:
            # CI / Linux 克隆环境未附带本地未入库的 obsidian-demo 目录时，在临时目录构造等价的 16 篇合规源笔记
            demo_source = self.home / "obsidian-demo" / "Projects" / "memohub"
            demo_source.mkdir(parents=True, exist_ok=True)
            (demo_source / "PROJECT.md").write_text("---\nproject_id: memohub\nkind: project\nstatus: active\ntitle: MemoHub\n---\n\n初始项目摘要。\n", encoding="utf-8")
            for idx in range(1, 16):
                (demo_source / f"note-{idx:02d}.md").write_text(
                    f"---\nproject_id: memohub\nkind: decision\nstatus: active\ntitle: Note {idx}\n---\n\n笔记正文 {idx}。\n",
                    encoding="utf-8",
                )
        imported = seed(self.root, source=demo_source)
        self.assertEqual(imported, {"copied": 16, "conflicts": 0})
        path = self.root / "Private/Projects/memohub/PROJECT.md"
        path.write_text(path.read_text() + "\n本机编辑保留。\n", encoding="utf-8")
        result = seed(self.root, source=demo_source)
        self.assertEqual(result["copied"], 0)
        self.assertEqual(result["conflicts"], 1)
        self.assertIn("本机编辑保留。", path.read_text())
        self.assertEqual(len(list((self.root / "Runtime/private/conflicts/import").glob("*.md"))), 1)

    def test_publish_summary_allows_metrics_and_ratios_while_reporting_exact_error_reason(self):
        """验证短摘要放行技术指标/比例斜杠，同时对真实路径、超长与凭据返回精确字段与原因码。"""
        from memohub.core import structured
        from memohub.remote_cli import refused_payload

        valid = structured({
            "progress": "完成PostgreSQL/Milvus双库持久化与前缀Token缓存优化",
            "evidence": "三库探针20文档/1019父子块/1019向量就绪，Recall@5=100%、MRR@5=1.0000、越权=0",
            "next": "补充CI/CD回归与远程精排对比",
        }, "main")
        self.assertIn("20文档/1019父子块/1019向量", valid["evidence"])
        self.assertIn("Recall@5=100%", valid["evidence"])

        # 真实文件系统路径必须精确报 path_detected 且指明字段，不再误报 limit=600
        with self.assertRaises(Refused) as ctx_path:
            structured({"progress": "修复 backend/app/main.py 路由", "next": "继续"}, "main")
        err_payload = refused_payload("invalid_summary", ctx_path.exception)
        self.assertEqual(err_payload["reason"], "path_detected")
        self.assertEqual(err_payload["field"], "progress")
        self.assertNotIn("limit", err_payload)

        # 字数真正超限时才携带 limit 与 actual
        with self.assertRaises(Refused) as ctx_len:
            structured({"progress": "进展" * 305, "next": "继续"}, "main")
        len_payload = refused_payload("invalid_summary", ctx_len.exception)
        self.assertEqual(len_payload["reason"], "exceeds_length_limit")
        self.assertEqual(len_payload["field"], "progress")
        self.assertEqual(len_payload["limit"], 600)
        self.assertEqual(len_payload["actual"], 610)

    def test_review_notes_supports_chinese_title_punctuation_urls_code_and_blocks_real_secrets(self):
        """验证 review 长文支持中文顿号标题、文档链接、代码块与长分隔线，同时精准拦截真实密钥且不回显密钥。"""
        from memohub.remote_cli import refused_payload, review_notes

        req = {
            "date": "2026-12-19",
            "title": "main Agent Runtime体系、2026标杆选型（第一卷）",
            "record": (
                "# 项目记录\n\n"
                "--------------------------------------------\n\n"
                "- 参考文档：https://docs.onyx.app/ 与 Commit `93e2e52`\n"
                "- 生产环境禁止在 URL Query 传递 `access_token=...&query=测试` 参数，应改用 `Authorization: Bearer` 请求头。\n"
            ),
            "questions": [
                {
                    "question": "Q1：如何实现商旅退改签幂等与静态前缀缓存？",
                    "answer": (
                        "示例代码如下：\n"
                        "```python\n"
                        "STATIC_SYSTEM_PROMPT = '你是企业商旅助手'\n"
                        "DEFAULT_LIMITS = {'total_tokens_limit': 32000}\n"
                        "ranked = sorted(rows, key=lambda x: x[1], reverse=True)\n"
                        "idempotency_key = f'refund:{tenant_id}:{order_id}'\n"
                        "```\n"
                    ),
                }
            ],
        }
        notes = review_notes("knowledgeagenticrag", "task/main", req)
        self.assertEqual(len(notes), 2)
        keys = list(notes.keys())
        self.assertTrue(any("04-验证/2026-12-19 main Agent Runtime体系 2026标杆选型 第一卷 项目记录" in k for k in keys))
        self.assertTrue(any("02-系统设计/2026-12-19 main Agent Runtime体系 2026标型" not in k for k in keys))

        # 混入真实密钥时必须精准定位到 questions[0].answer，且错误输出绝不泄露密钥明文
        fake_secret = "sk-" + "A9b8C7d6E5f4G3h2I1j0K"
        bad_req = {
            **req,
            "questions": [{"question": "Q1：测试密钥拦截", "answer": f"配置 {fake_secret} 即可"}],
        }
        with self.assertRaises(Refused) as ctx_sec:
            review_notes("knowledgeagenticrag", "task/main", bad_req)
        sec_payload = refused_payload("invalid_request", ctx_sec.exception)
        self.assertEqual(sec_payload["reason"], "sensitive_content")
        self.assertEqual(sec_payload["field"], "questions[0].answer")
        self.assertNotIn(fake_secret, json.dumps(sec_payload, ensure_ascii=False))

    def test_archive_document_preserves_full_conversation_and_blocks_real_credentials(self):
        """验证 archive 完整会话归档支持多轮原文、路径与代码，但严格拦截真实凭据。"""
        from memohub.remote_cli import build_archive_document

        full_path, rel_path, raw, overwrite = build_archive_document(
            "knowledgeagenticrag",
            "task/main",
            {
                "date": "2026-12-19",
                "title": "完整会话原始上下文（第1-32轮）",
                "content": "## 第 01 轮\n\n提问：agent runtime有哪些知识点\n\n回复：包含 `/home/allrank/rui/KnowledgeAgenticRAG/backend/app/main.py` 与 https://ragflow.io/docs/dev/\n",
            },
        )
        self.assertEqual(full_path, "Projects/knowledgeagenticrag/Sessions/2026-12-19 完整会话原始上下文 第1-32轮.md")
        self.assertEqual(rel_path, "Sessions/2026-12-19 完整会话原始上下文 第1-32轮.md")
        self.assertFalse(overwrite)
        self.assertIn("detail_kind: archive", raw)

        with self.assertRaises(Refused) as ctx_cred:
            build_archive_document(
                "knowledgeagenticrag",
                "task/main",
                {
                    "date": "2026-12-19",
                    "title": "含泄漏令牌归档",
                    "content": "OPENAI_API_KEY=super_secret_value_12345",
                },
            )
        self.assertEqual(ctx_cred.exception.code, "sensitive_content")
        self.assertEqual(ctx_cred.exception.field, "content")


if __name__ == "__main__":
    unittest.main()
