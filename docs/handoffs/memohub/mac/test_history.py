import json
import tempfile
import unittest
from pathlib import Path

import pull
import history
from memohub.storage import canonical, digest, encode, initialize, read, write


class HistoryTest(unittest.TestCase):
    def test_early_questions_survive_compaction_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            vault = home / 'MemoHub'
            initialize(vault, 'shared')
            runtime = vault / 'Runtime/shared'
            workspace = home / 'demo'
            workspace.mkdir()
            write(runtime / 'access.json', canonical({'demo': dict(agent=True, workspace=str(workspace))}))
            path = home / '.codex/sessions/2026/01/01/rollout-2026-01-01-abc.jsonl'
            args = runtime, home, 'demo', 'demo/notes'
            rows = [dict(type='session_meta', payload=dict(id='abc', cwd=str(workspace))),
                    dict(type='event_msg', payload=dict(type='user_message', message='最早的问题')),
                    dict(type='response_item', payload=dict(type='reasoning', message='excluded')),
                    dict(type='event_msg', payload=dict(type='agent_message', message='早期答案')),
                    dict(type='event_msg', payload=dict(type='user_message', message='追问')),
                    dict(type='event_msg', payload=dict(type='agent_message', message='最终答案'))]
            write(path, ''.join(canonical(row)+'\n' for row in rows))
            event = dict(session_id='abc', cwd=str(workspace), hook_event_name='PreCompact')
            self.assertTrue(history.queue(*args, path, event))
            sid = digest('abc')[:20]
            self.assertEqual(history.review(*args, {'scan':True})['pending'], {sid:2})
            batch = history.review(*args, dict(session=sid))
            self.assertEqual([row[1] for row in batch['messages']], ['最早的问题','早期答案','追问','最终答案'])
            self.assertNotIn('追问', read(runtime / 'review/demo' / (sid+'.json')))
            ack = dict(session=sid, receipt=batch['receipt'], saved={})
            with self.assertRaises(ValueError):
                history.review(*args, ack)
            for kind, folder in [('session','04-验证'), ('topic','02-系统设计')]:
                raw = encode(dict(kind='lesson', status='active', project_id='demo', title=kind,
                                  detail_kind=kind), '来源：'+batch['receipt'][:20])
                write(vault / 'Shared/Projects/demo' / folder / (kind+'.md'), raw)
                ack['saved'][kind] = [kind, digest(raw)]
            self.assertEqual(history.review(*args, ack)['remaining'], 0)
            self.assertEqual(history.review(*args, {'scan':True})['pending'], {})
            with self.assertRaises(ValueError):
                history.review(*args, ack)
