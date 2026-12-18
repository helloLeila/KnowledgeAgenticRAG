import tempfile
import unittest
from unittest.mock import patch

import client


class ClientTests(unittest.TestCase):
    def setUp(self):
        client.bind('example/memory', 'github-work', 'example')

    def test_binding(self):
        self.assertEqual(client.REMOTE, 'git@github-work:example/memory.git')
        with self.assertRaises(ValueError):
            client.bind('example/memory', '-oProxyCommand', 'example')
        with self.assertRaises(ValueError):
            client.bind('example/../another', 'github-work', 'example')

    def test_identity_stops_before_fetch(self):
        with patch.object(client, 'check_identity', return_value=False), patch.object(client, 'git') as git:
            self.assertEqual(client.run('project')['state'], 'identity_mismatch')
            git.assert_not_called()

    def test_visibility_stops_before_fetch(self):
        with patch.object(client, 'check_identity', return_value=True), \
                patch.object(client, 'hidden', return_value=False), patch.object(client, 'git') as git:
            self.assertEqual(client.run('task')['state'], 'visibility_unverified')
            git.assert_not_called()

    def test_route(self):
        client.bind('example/memory', 'github-work', 'example', ['CubeSandbox'])
        with patch('subprocess.check_output', return_value='/work/CubeSandbox'), patch('subprocess.run') as config:
            config.return_value.returncode = 1
            self.assertEqual(client.route('auto'), ('cubesandbox', 'task/main'))
            config.return_value.returncode = 0
            config.return_value.stdout = 'unknown'
            with self.assertRaises(ValueError):
                client.route('auto')
            config.return_value.stdout = 'cubesandbox'
            with patch('subprocess.check_output', return_value='/work/sandbox'):
                self.assertEqual(client.route('auto'), ('cubesandbox', 'task/main'))
        for project, task in [('unknown', None), ('CubeSandbox', '../x'), ('CubeSandbox', 'project-handoff')]:
            with self.assertRaises(ValueError):
                client.route(project, task)

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as repo, patch.object(client, 'REMOTE', repo), \
                patch.object(client, 'check_identity', return_value=True), \
                patch.object(client, 'hidden', return_value=True):
            git = client.git
            git(repo, 'init', '--bare', '--template=')
            git(repo, 'config', 'uploadpack.allowFilter', 'true')
            git(repo, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
            fields = dict(progress='first', next='check')
            for key, data in [(client.TASK, fields), ('project', dict(goal='test'))]:
                path = client.target(client.REPO, client.PROJECT, key)
                body = client.render(client.PROJECT, key, data).encode()
                oid = git(repo, 'hash-object', '-w', '--stdin', data=body).decode().strip()
                git(repo, 'update-index', '--add', '--cacheinfo', '100644', oid, path)
            tree = git(repo, 'write-tree').decode().strip()
            base = git(repo, '-c', 'user.name=test', '-c', 'user.email=test@localhost',
                       'commit-tree', tree, '-m', 'seed').decode().strip()
            git(repo, 'update-ref', 'refs/heads/main', base)
            page = client.run('task')
            self.assertEqual(page['fields'], fields)
            request = dict(sha=page['sha'], fields=dict(progress='second'))
            result = client.run('write', request)
            self.assertEqual(result['state'], 'confirmed')
            self.assertEqual(client.run('task')['sha'], result['sha'])
            self.assertEqual(client.run('write', request)['state'], 'conflict')
            self.assertEqual(client.run('project')['fields'], dict(goal='test'))
            client.PROJECTS.update(['cubesandbox', 'airgapdocrag'])
            for project in ('CubeSandbox', 'AirGapDocRAG'):
                first = dict(sha='', fields=dict(goal=project))
                self.assertEqual(client.run('write-project', first, project, create=True)['state'], 'confirmed')
                data = dict(sha='', fields=dict(progress=project, next='verify'))
                self.assertEqual(client.run('write', data, project, 'demo')['state'], 'missing')
                self.assertEqual(client.run('write', data, project, 'demo', True)['state'], 'confirmed')
                self.assertEqual(client.run('write', data, project, 'demo', True)['state'], 'conflict')
            for project in ('CubeSandbox', 'AirGapDocRAG'):
                self.assertEqual(client.run('task', project=project, task='demo')['fields']['progress'], project)
            self.assertEqual(client.run('task')['sha'], result['sha'])


if __name__ == '__main__':
    unittest.main()
