import unittest
from unittest.mock import patch

import service
import install
import plistlib
from pathlib import Path
from tempfile import TemporaryDirectory


class LocalFirst(unittest.TestCase):
    def test_upgrade_restores_watch_once_and_keeps_bridge_distinct(self):
        with TemporaryDirectory() as tmp, patch.object(install, 'local_proxy', return_value={}), \
                patch('subprocess.run') as launch:
            home = Path(tmp).resolve()
            launcher = home / '.local/bin/memohub'
            launcher.parent.mkdir(parents=True)
            launcher.touch(mode=0o700)
            queue = home / 'MemoHub/Runtime/shared/sync'
            queue.mkdir(parents=True)
            path = home / 'Library/LaunchAgents/local.memohub.sync.plist'
            path.parent.mkdir(parents=True)
            client, bridge = install.sync_package(home)
            self.assertNotEqual(bridge, path)
            install.write(path, plistlib.dumps(dict(Label='local.memohub.sync',
                          ProgramArguments=[str(client), 'serve'])).decode())
            launch.return_value.returncode = 0
            install.restore_sender(home)
            job = plistlib.loads(path.read_bytes())
            self.assertEqual(job['ProgramArguments'], [str(launcher), 'watch'])
            self.assertEqual(job['WatchPaths'], [str(queue)])
            self.assertTrue(any('bootstrap' in call.args[0] for call in launch.call_args_list))
            launch.reset_mock()
            install.restore_sender(home)
            launch.assert_not_called()

    request = dict(version='old', fields={'progress': 'updated'})
    ready = dict(state='ready', queued=False, version='old')
    saved = dict(state='queued', version='new', expected='digest')
    sent = dict(state='ready', queued=False, version='new', sha='cloud')

    def test_failed_local_write_stops(self):
        with patch.object(service, 'worker', side_effect=[self.ready, {'state': 'conflict'}]) as run:
            self.assertEqual(service.sync('demo', self.request)['state'], 'conflict')
            self.assertEqual([c.args[0] for c in run.call_args_list], ['write-status', 'write'])

    def test_disconnect_after_save(self):
        with patch.object(service, 'worker', side_effect=[self.ready, self.saved, OSError()]):
            result = service.sync('demo', self.request)
            self.assertTrue(result['local_saved'])
            self.assertEqual(result['state'], 'unconfirmed')

    def test_confirmation_requires_matching_content_and_versions(self):
        for change in ({}, {'confirmed_digest': 'different'}, {'sha': 'other'}, {'version': 'edit'}):
            local = dict(state='last_confirmed', sha='cloud', confirmed_digest='digest', version='new')
            local.update(change)
            replies = [self.ready, self.saved, self.sent, dict(state='current', sha='cloud'), local]
            with patch.object(service, 'worker', side_effect=replies):
                result = service.sync('demo', self.request)
                self.assertEqual(result['state'], 'unconfirmed' if change else 'confirmed')

    def test_no_permission_changes(self):
        with self.assertRaises(ValueError):
            service.dispatch(['enable', 'demo', None])
