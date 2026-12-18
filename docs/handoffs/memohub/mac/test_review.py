import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pull
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gx10'))
import client


class ReviewTests(unittest.TestCase):
    def test_manual_local_pair(self):
        from memohub.core import Core, register
        from memohub.storage import initialize, read, write, canonical
        with tempfile.TemporaryDirectory() as tmp, patch.object(pull, 'REPO', 'example/notes'):
            root = Path(tmp).resolve() / 'vault'
            initialize(root, 'shared')
            workspace = root.parent / 'work'
            workspace.mkdir()
            register(root, 'shared', pull.PROJECT, workspace)
            core = Core(root, 'shared', pull.PROJECT, workspace)
            core.save({'goal': 'test'}, '')
            write(core.runtime / 'pull.json', canonical(dict(project=pull.REPO)))
            data = dict(date='2026-12-18', task='demo', title='复习', record='实际验证',
                        questions=[dict(question='为什么', answer='理由'), dict(question='追问', answer='边界')])
            self.assertFalse(any(k.startswith('note/') for k, _ in core.files()))
            result = pull.manual_notes(core, data.copy())
            self.assertFalse(result['sync_enabled'])
            self.assertEqual(result['questions'], 2)
            self.assertEqual(result, pull.manual_notes(core, data.copy()))
            self.assertEqual(len(result['notes']), 2)
            self.assertIn('追问', read(core.folder / result['notes'][1]))
            self.assertEqual(pull.manual_notes(core, dict(data, record='改写'))['state'], 'conflict')
            self.assertIn('实际验证', read(core.folder / result['notes'][0]))
            with self.assertRaises(ValueError):
                pull.manual_notes(core, dict(data, questions=[]))

    def test_publish_pair_and_retry(self):
        data = dict(date='2026-12-18', title='设计 第一卷', record='方案取舍与验证结果。',
                    questions=[dict(question='为什么分卷？', answer='保留关键细节。'),
                               dict(question='怎样核验？', answer='逐项对照。' * 2000)])
        with tempfile.TemporaryDirectory() as root, patch.object(client, 'hidden', return_value=True), \
                patch.object(client, 'check_identity', return_value=True), patch.object(client, 'REMOTE', root + '/remote'):
            git = client.git
            git(root, 'init', '--bare', '--initial-branch=main', 'remote')
            work = root + '/work'
            git(root, 'init', '--bare', '--initial-branch=main', 'work')
            tree = git(work, 'mktree').decode().strip()
            initial = git(work, '-c', 'user.name=Test', '-c', 'user.email=test@localhost',
                          'commit-tree', tree, '-m', 'init').decode().strip()
            git(work, 'push', client.REMOTE, initial + ':refs/heads/main')
            git(work, 'fetch', client.REMOTE, 'main')
            for project in ('demo', 'another'):
                def publish():
                    return client.publish_review(work, project, 'task/start', data)
                self.assertEqual(publish()['questions'], 2)
                head = git(work, 'rev-parse', 'FETCH_HEAD')
                self.assertEqual(publish()['state'], 'confirmed')
                self.assertEqual(head, git(work, 'rev-parse', 'FETCH_HEAD'))
                prefix = 'Projects/' + project + '/Details/'
                index = json.loads(client.blob(work, prefix + 'index.json'))
                self.assertEqual(len(index['heads']), 2)
                for name, version in index['heads'].items():
                    raw = client.blob(work, prefix + version + '.md')
                    self.assertEqual(pull.digest(raw), version)
                    self.assertEqual(pull.detail_key(project, raw), name)
                    if '学习笔记' in name:
                        self.assertIn(data['questions'][1]['answer'], raw)
                with patch.dict(data, record='不同版本'):
                    self.assertEqual(publish()['state'], 'conflict')
                with patch.dict(data, questions=[]):
                    with self.assertRaises(ValueError):
                        publish()
