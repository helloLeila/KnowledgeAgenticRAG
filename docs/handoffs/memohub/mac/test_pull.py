import base64
import io
import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import install
import handoff
import pull
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gx10'))
import client

SAMPLE = dict(progress='read', next='verify')
from memohub.core import Core, register
from memohub.storage import initialize, read, write
from memohub.sync import Outbox, configure
from memohub.sender import exchange
from memohub.worker import cycle
from memohub.manage import prepare_page


def page(n=1, **fields):
    return {'sha': f'{n:040x}', 'fields': fields or {'goal': 'original'}}


class PullTests(unittest.TestCase):
    def setUp(self):
        repo = patch.object(pull, 'REPO', 'example/memory')
        repo.start()
        self.addCleanup(repo.stop)
        client.bind('example/memory', 'github.example', 'example')
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        root = self.home / 'vault'
        workspace = self.home / 'work'
        workspace.mkdir()
        initialize(root, 'shared')
        register(root, 'shared', pull.PROJECT, workspace)
        self.core = Core(root, 'shared', pull.PROJECT, workspace)
        self.core.save({'goal': 'original', 'pending': 'unpublished'}, '')
        self.runtime = self.core.runtime
        self.path = self.core.folder / 'PROJECT.md'
        swap = patch.object(pull, 'ROOT', root)
        swap.start()
        self.addCleanup(swap.stop)
        pull.run(self.runtime, 'enable', '', None)

    def sync(self, remote, now=100, preview=False):
        return pull.reconcile(self.core, 'project', remote, now, preview)

    def incremental(self, *replies, action='refresh'):
        pipe = SimpleNamespace(incremental=True, stdin=io.StringIO(), stdout=io.StringIO(
            ''.join(json.dumps(r) + '\n' for r in replies)))
        result = pull.run(self.runtime, action, '', pipe)
        return result, pipe.stdin.getvalue().splitlines()

    def test_incremental_retry_and_conflict(self):
        pull.run(self.runtime, 'enable', 'test', None)
        path = 'Projects/memohub/Tasks/test/current.md'
        a = dict(head='a'*40, files={path:'1'*40})
        b = dict(head='b'*40, files={path:'2'*40})
        self.incremental(a, page(), page(**SAMPLE))
        with patch.object(pull.delta, 'read', wraps=read) as reader:
            _, calls = self.incremental(dict(head=a['head']), action='hourly')
            self.assertFalse(any(c.args[0].suffix == '.md' for c in reader.call_args_list))
        self.assertEqual(calls, ['@version ' + a['head']])
        result, calls = self.incremental(b, dict(state='unavailable'))
        self.assertEqual(result['task/test']['state'], 'unavailable')
        result, retry = self.incremental(b, page(2, progress='new', next='verify'))
        self.assertEqual(calls, retry)
        self.assertEqual(calls[1:], ['task/test'])
        self.assertEqual(result['task/test']['state'], 'updated')
        task = self.core.folder / 'Tasks/test/current.md'
        write(task, read(task).replace('new', 'mine'))
        result, _ = self.incremental(a, page(**SAMPLE))
        self.assertEqual(result['task/test']['state'], 'conflict')
        self.assertIn('mine', read(task))
        self.assertEqual(pull.delta.load(self.runtime / 'pull/delta.sqlite')['head'], b['head'])

    def test_failed_version_and_rollback(self):
        a = dict(head='a'*40, files={})
        self.incremental(a, page())
        result, calls = self.incremental({})
        self.assertEqual(result['project']['reason'], 'version')
        self.assertEqual(len(calls), 1)
        self.incremental(dict(head='b'*40, files={'Projects/memohub/PROJECT.md':'2'*40}), dict(state='unavailable'))
        _, calls = self.incremental(dict(head=a['head']), page())
        self.assertEqual(calls[1:], ['project'])

    def test_incremental_week_and_corruption(self):
        a = dict(head='a'*40, files={})
        self.incremental(a, page())
        with patch.object(pull.time, 'time', return_value=pull.time.time()+pull.WEEK+1):
            self.assertEqual(self.incremental(a, page())[1], ['@version ', 'project'])
        write(self.runtime / 'pull/delta.sqlite', 'damaged')
        self.assertEqual(self.incremental(a, page())[1], ['@version ', 'project'])

    def test_version_requests(self):
        from unittest.mock import Mock
        info = dict(private=True, full_name=pull.REPO)
        head = dict(sha='a'*40, commit=dict(tree=dict(sha='b'*40)))
        api = Mock(side_effect=[info, [head]])
        self.assertEqual(pull.delta.remote(api, pull.REPO, head['sha']), dict(head=head['sha']))
        self.assertEqual(api.call_count, 2)
        with self.assertRaises(ValueError):
            pull.delta.remote(Mock(side_effect=[info, [head], dict(truncated=True)]), pull.REPO, '')

    def test_preview_and_merge(self):
        raw = read(self.path) + '\n## Personal\n\nLocal notes\n'
        write(self.path, raw)
        self.assertEqual(self.sync(page(), preview=True)['state'], 'preview')
        self.assertFalse((self.runtime / 'pull/memohub/project.json').exists())
        self.assertNotIn('unpublished', str(self.sync(page())))
        remote = page(2, goal='changed')
        self.assertEqual(self.sync(remote)['state'], 'updated')
        self.assertEqual(read(self.path), raw.replace('original', 'changed'))
        self.assertEqual(self.sync(remote)['state'], 'current')

    def test_divergence(self):
        self.sync(page())
        write(self.path, read(self.path).replace('original', 'mine'))
        merged = self.sync(page(2, goal='original', decision='new'))
        self.assertEqual(merged['local_changes'], ['goal'])
        self.assertEqual(merged['state'], 'local_changes')
        raw = read(self.path)
        self.assertIn('mine', raw)
        self.assertIn('new', raw)
        self.assertEqual(self.sync(page(3, goal='theirs', decision='new'))['conflicts'], ['goal'])
        self.assertEqual(self.sync(page(4, goal='original'))['conflicts'], ['decision'])
        self.assertEqual(read(self.path), raw)

    def test_conflict_and_missing(self):
        raw = read(self.path)
        self.assertEqual(self.sync(page(goal='unexpected'))['state'], 'conflict')
        self.assertEqual(self.sync({})['state'], 'missing_or_inaccessible')
        self.assertEqual(self.sync({'state': 'unavailable'})['state'], 'unavailable')
        with self.assertRaises(ValueError):
            self.sync(page(goal='https://invalid.example'))
        self.assertEqual(read(self.path), raw)

    def test_revoked(self):
        pull.run(self.runtime, 'disable', '', None)
        self.assertEqual(pull.run(self.runtime, 'hourly', '', None), {})
        with self.assertRaises(ValueError):
            self.sync(page())
        with self.assertRaises(ValueError):
            pull.run(self.runtime, 'recall', '', None)
        write(self.runtime / 'access.json', '{}')
        with self.assertRaises(ValueError):
            self.sync(page())

    def test_task(self):
        with self.assertRaises(ValueError):
            pull.run(self.runtime, 'enable', '../test', None)
        pull.run(self.runtime, 'enable', 'test', None)
        remote = page(2, progress='finished', next='verify')
        pipe = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(
            json.dumps(page()) + '\n' + json.dumps(remote) + '\n'))
        results = pull.run(self.runtime, 'hourly', '', pipe)
        self.assertEqual(pipe.stdin.getvalue(), 'project\ntask/test\n')
        self.assertNotIn('context', results['task/test'])
        self.assertIn('verify', read(self.core.folder / 'Tasks/test/current.md'))
        self.assertEqual(Outbox(self.core).status(), {})

    def test_discovery_read_only(self):
        pull.run(self.runtime, 'discover-on', '', None)
        pull.run(self.runtime, 'disable', 'hidden', None)
        listing = {'keys': ['task/fresh', 'task/hidden']}
        pipe = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(
            ''.join(json.dumps(p) + chr(10) for p in [listing, page(), page(2, **SAMPLE)])))
        result = pull.run(self.runtime, 'audit', '', pipe)
        self.assertEqual(result['manifest']['new'], ['task/fresh'])
        self.assertEqual(result['task/fresh']['state'], 'updated')
        self.assertNotIn('hidden', pipe.stdin.getvalue())
        self.assertEqual(pull.run(self.runtime, 'recall', 'fresh', None)['short'], SAMPLE)
        self.assertNotIn('task/fresh', pull.authorized(self.runtime))
        with self.assertRaises(ValueError):
            pull.shared_write(self.core, 'task/fresh', None)
        self.assertEqual(Outbox(self.core).status(), {})
        pull.run(self.runtime, 'discover-off', '', None)
        with self.assertRaises(ValueError):
            pull.run(self.runtime, 'recall', 'fresh', None)

    def test_pending_upload_blocks_pull(self):
        configure(self.core, pull.REPO, remote=page())
        box = Outbox(self.core)
        box.records['project']['due'] = 1234
        box.persist()
        before = read(self.path)
        self.assertEqual(self.sync(page(2, goal='remote'))['state'], 'queued')
        self.assertEqual(read(self.path), before)
        self.assertEqual(Outbox(self.core).records['project']['due'], 1234)

    def test_cross_project_mirror(self):
        for name in ('cubesandbox', 'airgapdocrag'):
            pull.bind_mirror(self.runtime, name, True)
        def batch(n):
            pages = [page()]
            for name in ('airgapdocrag', 'cubesandbox'):
                pages += [page(goal=name), {'keys': ['task/main']}, page(n, progress=name+str(n), next='verify')]
            pipe = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(''.join(json.dumps(p)+chr(10) for p in pages)))
            return pull.run(self.runtime, 'hourly', '', pipe)
        result = batch(1)
        self.assertEqual(result.get('cubesandbox:task/main', {} ).get('state'), 'updated', result)
        note = self.core.folder.parent / 'cubesandbox/Tasks/main/current.md'
        self.assertIn('cubesandbox1', read(note))
        self.assertEqual(batch(1)['cubesandbox:task/main']['state'], 'current')
        write(note, read(note).replace('cubesandbox1', 'edited'))
        result = batch(2)
        self.assertEqual(result['cubesandbox:task/main']['state'], 'conflict')
        self.assertIn('edited', read(note))
        self.assertEqual(result['airgapdocrag:task/main']['state'], 'updated')
        with self.core.session() as db:
            self.assertIn('airgapdocrag2', db.execute("SELECT body FROM notes WHERE project='airgapdocrag' AND name='task/main'").fetchone()[0])
        pull.bind_mirror(self.runtime, 'cubesandbox', False)
        self.assertNotIn('cubesandbox', pull.mirrors(self.runtime))

    def test_mirror_reading_migration(self):
        name, key = 'example', 'task/main'
        pull.bind_mirror(self.runtime, name, True)
        core = Core(pull.ROOT, 'shared', name, self.home / 'work')
        pull.mirror_page(core, 'project', page(goal='Example'))
        remote = page(2, progress='First. Second.', blocked='One; Two', next='Read. Verify.')
        note = core.folder / 'Tasks/main/current.md'
        with patch.object(pull, 'reading_body', side_effect=lambda p,k,f: pull.render(p,k,f)):
            pull.mirror_page(core, key, remote)
        self.assertEqual(pull.mirror_page(core, key, remote)['state'], 'updated')
        raw = read(note)
        self.assertIn('| 2 | Second. |', raw)
        self.assertIn('- One;'+chr(10)+'- Two', raw)
        write(note, raw.replace('[ ] Read.', '[x] Read.'))
        self.assertEqual(pull.mirror_page(core, key, remote)['state'], 'current')
        changed = page(3, progress='Edited', next='Read. Review.')
        pull.mirror_page(core, key, changed)
        self.assertIn('- [x] Read.', read(note))
        self.assertIn('- [ ] Review.', read(note))

    def test_legacy_project_without_standard_goal(self):
        raw = '# Demo\n\n## 项目目标\n\n验证原文恢复\n\n## 过程\n\n步骤一'
        page = pull.compat_page('demo', 'project', raw, '1'*40)
        self.assertEqual(page['fields']['goal'], '验证原文恢复')
        numbered = raw.replace('项目目标', '目标1') + '\n\n## 目标2\n\n保留第二项'
        combined = pull.compat_page('demo', 'project', numbered, '1'*40)
        self.assertEqual(combined['fields']['goal'], '验证原文恢复；保留第二项')
        self.assertEqual(page['original'], raw)
        for bad in [raw.replace('Demo', 'other'), raw + '\n![[file]]', raw + '\nhttps://invalid.example']:
            with self.assertRaises(ValueError):
                pull.compat_page('demo', 'project', bad, '1'*40)

    def test_bad_project_does_not_hide_following_project(self):
        replies = [dict(names=['bad','demo']), dict(state='invalid_summary'), page()]
        pipe = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(''.join(json.dumps(p)+'\n' for p in replies)))
        result = pull.discover_projects(self.runtime, pipe)
        self.assertEqual(result['failed'], {'bad': 'invalid_summary'})
        self.assertEqual(result['new'], ['demo'])
        self.assertEqual(pull.mirrors(self.runtime), ['demo'])

    def test_legacy_mirror_preserves_source(self):
        pull.bind_mirror(self.runtime, 'demo', True)
        core = Core(pull.ROOT, 'shared', 'demo', Path(self.core.workspace))
        for key, raw in [('project', '# demo\n\n## 目标\n\n多行\n目标\n\n## 决定\n\n' + '讨论。'*500),
                         ('task/main', '# demo / main\n\n## 进展\n\n' + '验证。'*400 + '\n\n## 下一步\n\n复查')]:
            data = pull.compat_page('demo', key, raw, '1'*40)
            self.assertTrue(all(len(v)<=600 for v in data['fields'].values()))
            self.assertEqual(pull.mirror_page(core,key,data)['state'], 'updated')
            self.assertEqual(pull.mirror_page(core,key,data)['state'], 'current')
            self.assertIn(raw,[read(f) for f in (core.folder/'Originals').glob('*.md')])
            folder = core.folder / 'Originals'
            files = set(folder.glob('*.md'))
            changed = raw.rstrip() + '新增内容\n'
            incoming = pull.compat_page('demo', key, changed, '2'*40)
            self.assertIn(pull.mirror_page(core, key, incoming)['state'], ('current', 'updated'))
            self.assertEqual(files, set(folder.glob('*.md')))
            path = folder / (key.replace('/', '-') + '.md')
            self.assertEqual(read(path), changed)
            write(path, 'my local edit')
            self.assertEqual(pull.mirror_page(core, key, data)['state'], 'conflict')
            self.assertEqual(read(path), 'my local edit')
            self.assertIn('查看完整原文', read(core.folder/pull.location(key)))
        for bad in ['# other\n\n## 目标\n\n项目', '# demo\n\n## 目标\n\nhttps://invalid.example',
                    '# demo\n\n## 目标\n\n测试\n\n## 未知\n\n数据']:
            with self.assertRaises(ValueError):
                pull.compat_page('demo','project',bad,'1'*40)

    def test_new_project_refresh(self):
        pull.run(self.runtime, 'projects-on', '', None)
        replies = [dict(names=['demo']), page(), page(), page(), dict(keys=['task/main','task/partial']),
                   page(progress='done', next='verify'), page(progress='done'),
                   dict(state='missing'), dict(state='missing')]
        pipe = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(''.join(json.dumps(p)+'\n' for p in replies)))
        result = pull.run(self.runtime, 'refresh', '', pipe)
        self.assertEqual(result['projects']['new'], ['demo'])
        self.assertEqual(result['demo:task/partial']['state'], 'invalid_or_changed')
        self.assertIn('done', read(self.core.folder.parent / 'demo/Tasks/main/current.md'))
        self.assertNotIn('"raw"', pipe.stdin.getvalue())
        pull.bind_mirror(self.runtime, 'demo', False)
        pipe.stdout = io.StringIO(json.dumps(replies[0]))
        self.assertEqual(pull.discover_projects(self.runtime, pipe)['new'], [])

    def test_history_roundtrip(self):
        from memohub.sender import RemoteError
        store = {}
        def api(method, path, payload=None):
            if '/contents/' not in path:
                return dict(private=True, full_name=pull.REPO)
            if method == 'PUT':
                self.assertEqual(payload.get('sha'), store.get(path, {}).get('sha'))
                store[path] = dict(type='file', path=path.split('/contents/')[1], encoding='base64',
                                   content=payload['content'], sha='1'*40, size=len(base64.b64decode(payload['content'])))
            if path not in store:
                raise RemoteError(404)
            return store[path]
        pipe = SimpleNamespace(stdin=io.StringIO())
        def reply():
            request = json.loads(pipe.stdin.getvalue().splitlines()[-1].split(' ', 1)[1])
            return json.dumps(pull.detail_transport(api, pull.PROJECT, request))
        pipe.stdout = SimpleNamespace(readline=reply)
        note = dict(title='设计', kind='topic', body='第一版', version='')
        old = pull.detail(self.core, 'detail', note)
        note.update(version=old['version'], body='新的正文\n'*3000)
        latest = pull.detail(self.core, 'detail', note)
        with self.assertRaises(ValueError):
            pull.sync_details(self.core, pipe)
        write(pull.detail_policy(self.runtime, pull.PROJECT)[0], pull.canonical(dict(repo=pull.REPO)))
        head = dict(head='a'*40, files={})
        result, _ = self.incremental(head, page(), dict(state='missing'))
        self.assertEqual(result['memohub:details']['state'], 'local_changes')
        self.assertFalse(store)
        pipe.incremental = True
        pipe.stdout = SimpleNamespace(readline=lambda: json.dumps(dict(head=head['head']))
                                      if pipe.stdin.getvalue().splitlines()[-1].startswith('@version') else reply())
        result = pull.run(self.runtime, 'hourly', '', pipe)
        self.assertEqual(result['memohub:details']['uploaded'], 2)
        self.assertEqual(pull.sync_details(self.core, pipe)['uploaded'], 0)
        root = self.home / 'other'
        initialize(root, 'shared')
        register(root, 'shared', pull.PROJECT, self.home / 'work')
        other = Core(root, 'shared', pull.PROJECT, self.home / 'work')
        other.save({'goal':'original'}, '')
        write(other.runtime / 'pull.json', pull.canonical(dict(project=pull.REPO)))
        write(pull.detail_policy(other.runtime, pull.PROJECT)[0], pull.canonical(dict(repo=pull.REPO)))
        self.assertEqual(pull.sync_details(other, pipe, True)['downloaded'], 2)
        for path in (latest['source'], 'History/' + old['version'] + '.md'):
            self.assertEqual(read(other.folder / path), read(self.core.folder / path))
        self.assertEqual(pull.detail(other, 'find', {'query':'新的正文'})['total'], 1)
        for core, body in ((self.core, '甲'), (other, '乙')):
            pull.detail(core, 'detail', dict(note, version=latest['version'], body=body))
        pull.sync_details(self.core, pipe)
        self.assertEqual(pull.sync_details(other, pipe)['state'], 'conflict')
        self.assertIn('乙', read(other.folder / latest['source']))

    def test_detail_long_form(self):
        data = dict(kind='topic', title='Input', version='', body='context ' * 180 + chr(10)*2 + 'stdin evidence')
        receipt = pull.detail(self.core, 'detail', data)
        self.assertEqual(receipt['state'], 'saved')
        found = pull.detail(self.core, 'find', dict(query='stdin', budget=8))
        self.assertIn('stdin', found['matches'][0]['excerpt'])
        self.assertTrue(found['matches'][0]['truncated'])
        self.assertEqual(pull.detail(self.core, 'detail', data)['state'], 'conflict')
        data.update(version=receipt['version'], body='changed')
        self.assertEqual(pull.detail(self.core, 'detail', data)['state'], 'saved')
        self.assertIn('stdin evidence', read(self.core.folder / 'History' / (receipt['version']+'.md')))
        self.assertEqual(Outbox(self.core).status(), {})

    def test_manifest_scope(self):
        info = dict(private=True, full_name=pull.REPO)
        entries = [dict(type='dir', name=n, path='Projects/memohub/Tasks/' + n)
                   for n in ('ok', '../bad', 'project-handoff')]
        self.assertEqual(pull.manifest(lambda m, p: entries if '/contents/' in p else info)['keys'], ['task/ok'])
        with self.assertRaises(ValueError):
            pull.manifest(lambda m, p: dict(info, private=False))

    def test_outbox(self):
        configure(self.core, pull.REPO, remote=page())
        stale = pull.reconcile(self.core, 'project', page(), 100, upload_before='null')
        self.assertEqual(stale['state'], 'upload_changed')
        self.sync(page())
        self.sync(page(2, goal='new'))
        with self.core.session() as db:
            box = Outbox(self.core)
            box.observe('project', self.core.visible(db)['project'])
            self.assertNotIn('due', box.records['project'])
            self.assertEqual(box.records['project']['fields'], {'goal': 'new'})
        write(self.path, read(self.path).replace('new', 'mine'))
        self.sync(page(3, goal='theirs'))
        self.assertEqual(Outbox(self.core).status()['project']['blocked'], 'conflict')

    def test_retention(self):
        remote = page(goal='original', next='review')
        self.sync(remote, 1)
        self.sync(remote, 100)
        ctx = self.sync(remote, 1 + pull.WEEK)['context']
        self.assertEqual(ctx['long'], {'goal': 'original'})
        self.assertEqual(ctx['short'], {})
        self.assertEqual(pull.compact({'goal': 'abc', 'decision': 'abc', 'constraints': 'xy'},
                                      {}, 0, 4)['omitted'], ['goal', 'decision'])
        ctx = pull.compact({'constraints': 'abc', 'next': 'abc', 'blocked': 'xy'},
                           {'next': 0, 'blocked': 0}, 0, 3)
        self.assertEqual(ctx['missing_required'], ['blocked'])
        self.assertEqual(ctx['duplicates'], {'next': 'constraints'})

    def save(self, **fields):
        with patch('sys.stdin', io.StringIO(json.dumps(fields))):
            return pull.run(self.runtime, 'save', '', None)

    def test_incremental(self):
        with patch('pull.time.time', return_value=100):
            first = self.save(progress='read', next='verify', blocked='no write', evidence='receipt')
        with patch('pull.time.time', return_value=200):
            second = self.save(version=first['version'], next='check')
        self.assertFalse(self.save(version=second['version'], next='check')['changed'])
        with self.assertRaises(ValueError):
            self.save(version=second['version'], blocked=None)
        with self.assertRaises(ValueError):
            self.save(version=second['version'], blocked='resolved')
        with self.assertRaises(ValueError):
            self.save(version=second['version'], progress='https://invalid.example')
        self.assertEqual(self.save(version=first['version'], next='stale')['state'], 'conflict')
        ctx = pull.checkpoint(self.core, 'project', 101 + pull.WEEK)
        self.assertEqual(ctx['short'], {'next': 'check'})
        self.assertIn('blocked', ctx['missing_required'])
        self.assertEqual(ctx['saved'], 200)
        self.save(version=second['version'], blocked=None, evidence='verified write')
        self.assertNotIn('blocked', pull.run(self.runtime, 'recall', '', None)['short'])

    def test_local_section(self):
        pull.run(self.runtime, 'enable', 'test', None)
        key = 'task/test'
        path = self.core.folder / 'Tasks/test/current.md'
        remote = page(progress='shared', next='verify')
        pull.reconcile(self.core, key, remote, 10)
        write(path, read(path) + '\n## Personal\n\nother notes\n')
        configure(self.core, pull.REPO, task='test', remote=remote)
        version = pull.checkpoint(self.core, key, 20)['version']
        pull.checkpoint(self.core, key, 20, dict(version=version, progress='local', next='review'))
        with self.core.session() as db:
            box = Outbox(self.core)
            box.observe(key, self.core.visible(db)[key])
            self.assertEqual(box.records[key]['fields'], remote['fields'])
            self.assertNotIn('due', box.records[key])
        self.assertTrue(self.core.search('local'))
        pull.reconcile(self.core, key, page(2, progress='new', next='verify'), 30)
        self.assertIn('other notes', read(path))
        ctx = pull.checkpoint(self.core, key, 30)
        self.assertEqual(ctx['short'], {'progress': 'local', 'next': 'review'})
        recovered = pull.recall_task(self.core, key, 30, 800)
        self.assertEqual(recovered['short'], dict(progress='new', next='verify'))
        self.assertEqual(recovered['local_checkpoint']['short'], ctx['short'])
        self.assertEqual(recovered['overlap'], ['next', 'progress'])
        self.assertEqual(recovered['sha'], f'{2:040x}')
        self.assertEqual(pull.recall_task(self.core, key, 30 + pull.WEEK, 800)['short'], {})
        self.assertNotIn('other notes', str(ctx))
        write(path, read(path).replace('local', 'modified'))
        with self.assertRaises(ValueError):
            pull.checkpoint(self.core, key, 31)

    def test_legacy(self):
        path = self.runtime / 'checkpoints/memohub/project.json'
        old = json.dumps(dict(saved=1, fields=dict(progress='read', next='verify')))
        write(path, old)
        ctx = pull.checkpoint(self.core, 'project', 10)
        self.assertEqual(ctx['saved'], 1)
        self.assertEqual(ctx, pull.checkpoint(self.core, 'project', 20))
        self.assertEqual(read(path.with_suffix('.v1.json')), old)
        self.assertIn('verify', read(self.core.folder / ctx['source']))

    def test_interrupted_save(self):
        with patch.object(Core, 'replace', side_effect=OSError):
            with self.assertRaises(OSError):
                self.save(progress='not written', next='retry')
        self.assertEqual(pull.run(self.runtime, 'recall', '', None)['state'], 'missing')

        def fail_final(path, content, expected=None):
            if 'pending' not in json.loads(content):
                raise OSError
            write(path, content, expected)
        with patch.object(pull, 'write', side_effect=fail_final):
            with self.assertRaises(OSError):
                self.save(progress='written', next='check')
        self.assertEqual(pull.run(self.runtime, 'recall', '', None)['short']['progress'], 'written')

    def test_reserved_page_and_revocation(self):
        with self.assertRaises(ValueError):
            pull.run(self.runtime, 'enable', 'project-handoff', None)
        self.core.save(dict(progress='manual', next='other'), '', 'project-handoff')
        with self.assertRaises(ValueError):
            self.save(progress='new', next='verify')
        pull.run(self.runtime, 'enable', 'test', None)
        pull.checkpoint(self.core, 'task/test', 10, dict(progress='done', next='review'))
        pull.run(self.runtime, 'disable', 'test', None)
        with self.assertRaises(ValueError):
            pull.run(self.runtime, 'recall', 'test', None)

    def test_checkpoint(self):
        data = {'progress': 'done', 'next': 'review'}
        with patch('sys.stdin', io.StringIO(json.dumps(data))):
            pull.run(self.runtime, 'save', '', None)
        result = pull.run(self.runtime, 'recall', '', None)
        self.assertEqual(result['short'], data)
        expired = pull.checkpoint(self.core, 'project', result['saved'] + pull.WEEK)
        self.assertEqual(expired['state'], 'expired')
        with self.assertRaises(ValueError):
            pull.checkpoint(self.core, 'project', 1, dict(version=result['version'], next='x y ' * 150, progress='a b ' * 100))
        self.assertNotIn('review', read(self.path))

    def test_upgrade_preserves_permissions(self):
        with patch.object(install, 'HOME', self.home), patch('sys.argv', ['install.py', '--upgrade']), \
                patch.object(install, 'local_proxy', return_value={}), patch('shutil.which', return_value='gh'), \
                patch('subprocess.run') as invoke:
            install.main()
        self.assertFalse(any('enable' in call.args[0] for call in invoke.call_args_list))
        self.assertIn('missing_required', read(self.home / '.local/bin/memohub-pull'))

    def test_write_and_confirm(self):
        pull.run(self.runtime, 'enable', 'demo', None)
        prepare_page(self.core, 'demo')
        configure(self.core, pull.REPO, task='demo')
        key = 'task/demo'
        version = pull.run(self.runtime, 'write-status', 'demo', None)['version']
        data = dict(version=version, fields=dict(progress='read', next='verify'))
        with patch('sys.stdin', io.StringIO(json.dumps(data))):
            self.assertEqual(pull.run(self.runtime, 'write', 'demo', None)['state'], 'queued')
        self.assertEqual(pull.shared_write(self.core, key, data)['state'], 'conflict')
        self.assertEqual(pull.run(self.runtime, 'recall', 'demo', None)['state'], 'queued')
        remote = {}

        def api(method, endpoint, payload=None):
            if '/contents/' not in endpoint:
                return {'private': True, 'full_name': pull.REPO}
            self.assertTrue(endpoint.endswith('Projects/memohub/Tasks/demo/current.md'))
            if method == 'PUT':
                remote.update(type='file', encoding='base64', content=payload['content'], sha='a'*40)
            if not remote:
                from memohub.sender import RemoteError
                raise RemoteError(404)
            return remote

        status = cycle(self.core, lambda req: exchange(req, api), key)
        self.assertEqual(status[key]['sha'], 'a'*40)
        recovered = pull.run(self.runtime, 'recall', 'demo', None)
        self.assertEqual(recovered['short'], data['fields'])
        self.assertEqual(recovered['state'], 'last_confirmed')
        self.assertEqual(recovered['sha'], 'a'*40)
        self.assertEqual(base64.b64decode(remote['content']).decode(), pull.render(pull.PROJECT, key, data['fields']))
        data['version'] = pull.shared_write(self.core, key, None)['version']
        self.assertEqual(pull.shared_write(self.core, key, data)['state'], 'unchanged')

    def test_task_recall_versions(self):
        pull.run(self.runtime, 'enable', 'demo', None)
        key = 'task/demo'
        remote = page(progress='shared', next='verify')
        pull.reconcile(self.core, key, remote, 10)
        configure(self.core, pull.REPO, task='demo', remote=remote)
        path = self.core.folder / 'Tasks/demo/current.md'
        pull.checkpoint(self.core, key, 12, dict(version=pull.digest(read(path)), progress='shared', next='local'))
        ctx = pull.recall_task(self.core, key, 15, 800)
        self.assertEqual(ctx['local_checkpoint']['short'], {'next': 'local'})
        self.assertEqual(ctx['short'], remote['fields'])
        self.assertEqual(ctx['version'], pull.digest(read(path)))
        write(path, read(path).replace('verify', 'edited'))
        self.assertEqual(pull.recall_task(self.core, key, 16, 800)['state'], 'local_changes')
        pull.reconcile(self.core, key, page(2, progress='shared', next='other'), 17)
        ctx = pull.recall_task(self.core, key, 18, 800)
        self.assertEqual(ctx['state'], 'conflict')
        self.assertEqual(ctx['short'], {})
        self.assertEqual(ctx['local_checkpoint']['short']['next'], 'local')

    def test_write_guard(self):
        self.assertEqual(pull.shared_write(self.core, 'project', None)['state'], 'upload_disabled')
        configure(self.core, pull.REPO, remote=page())
        self.sync(page())
        write(self.path, read(self.path).replace('unpublished', 'manual edit'))
        raw = read(self.path)
        req = dict(version=pull.digest(raw), fields=dict(progress='demo'))
        self.assertEqual(pull.shared_write(self.core, 'project', req)['state'], 'review_required')
        self.assertEqual(read(self.path), raw)
        req['fields'] = dict(constraints='override')
        with self.assertRaises(ValueError):
            pull.shared_write(self.core, 'project', req)

    def test_project_write_excludes_local(self):
        configure(self.core, pull.REPO, remote=page())
        self.sync(page())
        self.save(progress='local', next='hidden')
        req = dict(version=pull.digest(read(self.path)), fields=dict(progress='public'))
        self.assertEqual(pull.shared_write(self.core, 'project', req)['state'], 'queued')
        self.assertEqual(Outbox(self.core).records['project']['fields'], dict(goal='original', progress='public'))

    def test_session_handoff(self):
        def local(action, *args, payload=None):
            with patch('sys.stdin', io.StringIO(json.dumps(payload))):
                return pull.run(self.runtime, action, '', None)

        with patch.object(handoff, 'command', side_effect=local), patch('builtins.input', return_value=''), \
                patch('subprocess.run') as invoke, patch('builtins.print'):
            handoff.main(SAMPLE)
            invoke.assert_called_once()
            self.assertEqual(local('recall')['short'], SAMPLE)
            self.assertEqual(Outbox(self.core).status(), {})
            self.save(version=local('recall')['version'], next='manual')
            with self.assertRaises(SystemExit):
                handoff.main(SAMPLE)
            self.assertEqual(local('recall')['short']['next'], 'manual')

    def test_session_remote_mismatch(self):
        results = [dict(state='active', source='Tasks/project-handoff/current.md', short=SAMPLE),
                   {}, dict(version='abc'), dict(state='queued'),
                   dict(uploads={'task/session-sync': dict(sent=1, sha='abc')}),
                   {'task/session-sync': dict(sha='def')}]
        with patch.object(handoff, 'command', side_effect=results), patch('builtins.input', return_value='YES'), \
                patch('subprocess.run'), patch('builtins.print'), patch('subprocess.check_output',
                return_value=json.dumps(dict(repo=pull.REPO, scheduled=True))):
            with self.assertRaisesRegex(SystemExit, '远端回读不一致'):
                handoff.main(SAMPLE)

    def test_confirm(self):
        with patch('builtins.input', side_effect=['invalid', ' yes ', 'test', '']), patch('builtins.print'):
            self.assertTrue(handoff.confirm('YES', ''))
            self.assertTrue(handoff.confirm('TEST', ''))
            self.assertFalse(handoff.confirm('YES', ''))

    def test_remote_receipt(self):
        initial = dict(sha='a'*40, fields=SAMPLE)
        changed = dict(state='confirmed', sha='b'*40)
        fields = dict(SAMPLE, evidence=handoff.RECEIPT)
        page = dict(state='updated', sha=changed['sha'], context=dict(short=fields))
        with patch('subprocess.run', side_effect=[SimpleNamespace(stdout=json.dumps(item))
                   for item in (initial, changed)]), patch('builtins.input', return_value='TEST'), \
                patch('builtins.print'), patch.object(handoff, 'command', return_value={'task/session-sync': page}):
            handoff.verify_remote('server-2', SAMPLE, initial['sha'])

    def test_gx10_mismatch(self):
        with patch('subprocess.run', return_value=SimpleNamespace(stdout='{}')) as run:
            with self.assertRaisesRegex(SystemExit, '远端读取版本'):
                handoff.verify_remote('server-2', SAMPLE, 'a'*40)
            run.assert_called_once()

    def test_session_hooks_preserve_config(self):
        path = self.home / '.codex/hooks.json'
        old = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'existing'}]}]}}
        write(path, json.dumps(old))
        install.session_hooks(self.home, True)
        install.session_hooks(self.home, True)
        self.assertEqual(len(json.loads(read(path))['hooks']['Stop']), 2)
        install.session_hooks(self.home, False)
        self.assertEqual(json.loads(read(path)), old)

    def test_session_candidates(self):
        event = dict(hook_event_name='Stop', session_id='alpha', turn_id='first',
                     cwd=str(Path(self.core.workspace) / 'docs/handoffs/memohub/mac'),
                     last_assistant_message='进展：已读项目页\n阻塞：写入未验证\n下一步：验证任务页')
        def send(**changes):
            with patch('sys.stdin', io.StringIO(json.dumps({**event, **changes}))):
                return pull.run(self.runtime, 'session-hook', '', None)
        self.assertEqual(send(cwd=self.core.workspace), 'ignored')
        self.assertEqual(send(agent_id='other'), 'ignored')
        self.assertEqual(send(last_assistant_message='你好'), 'ignored')
        self.assertEqual(send(), 'saved')
        self.assertEqual(send(), 'duplicate')
        self.assertEqual(send(session_id='beta', last_assistant_message='进展：另一条进展'), 'saved')
        self.assertEqual(send(hook_event_name='PreCompact'), 'prior_checkpoint_only')
        sid = pull.digest('alpha')[:20]
        ctx = pull.run(self.runtime, 'session-recall', sid, None)
        self.assertEqual(ctx['short']['progress'], '已读项目页')
        self.assertEqual(ctx['short']['blocked'], '写入未验证')
        self.assertEqual(Outbox(self.core).status(), {})
        self.assertEqual(pull.run(self.runtime, 'recall', '', None)['state'], 'missing')
        with self.assertRaises(ValueError):
            send(turn_id='new', last_assistant_message='进展：https://invalid.example')
        write(self.core.folder / ctx['source'], 'manual')
        with self.assertRaises(ValueError):
            send(turn_id='edited')
        pull.run(self.runtime, 'disable', '', None)
        with self.assertRaises(ValueError):
            send(session_id='other')

    def test_gx10(self):
        remote = page(progress='read', next='verify', blocked='not checked')
        data = dict(sha=remote['sha'], fields=dict(next='write'))
        with patch.object(client, 'download', return_value=remote), patch.object(client, 'exchange') as post, \
                patch.object(client, 'check_identity', return_value=True), patch.object(client, 'hidden', return_value=True):
            self.assertEqual(client.run('write', dict(data, sha='stale'))['state'], 'conflict')
            with self.assertRaises(ValueError):
                client.run('write', dict(data, fields=dict(blocked='resolved')))
            post.assert_not_called()
            post.return_value = dict(state='confirmed', sha='a'*40)
            self.assertEqual(client.run('write', data)['state'], 'confirmed')
            self.assertEqual(post.call_args.args[0]['fields'], dict(remote['fields'], next='write'))
            self.assertEqual(post.call_args.args[0]['key'], 'task/session-sync')
            post.return_value = dict(state='conflict', remote={'body': 'external'})
            self.assertEqual(client.run('write', data), {'state': 'conflict'})

    def test_package(self):
        files = install.package(self.home)
        install.deploy(files)
        install.deploy(files)
        command, skill, plist = files
        config = plistlib.loads(plist.read_bytes())
        self.assertEqual(config['StartInterval'], 3600)
        self.assertEqual(config['ProgramArguments'], [str(command), 'hourly'])
        self.assertIn('拉取记忆', read(skill))
        self.assertTrue(command.stat().st_mode & 0o100)


if __name__ == '__main__':
    unittest.main()
