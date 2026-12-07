"""Identity renewal is independent of transport work and never extends stale source authority."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from production import Transport


class DirectoryRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.transport = Transport(self.temp.name, 'fixture-directory-key')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.transport.db.close)
        self.path = Path(self.temp.name, 'identities.json')
        self.person = {'id': 'feishu:ou_member', 'feishuOpenId': 'ou_member', 'email': 'member@example.invalid',
                       'emails': ['member@example.invalid'], 'name': '同事', 'active': True, 'roles': ['admin']}
        self.write_snapshot()
        self.directory = patch('production.erp.directory', return_value={
            'success': True, 'people': [{'email': 'member@example.invalid', 'open_id': 'ou_member'}]}).start()
        self.roles = patch('production.erp.get', return_value={'success': True, 'roles': {'admin': []}}).start()
        self.members = patch('production.feishu_people', return_value=[{'open_id': 'ou_member', 'name': '同事'}]).start()
        self.addCleanup(patch.stopall)
        patch('requests.sessions.Session.request', side_effect=AssertionError('External network forbidden')).start()

    def write_snapshot(self, age=0):
        self.path.write_text(json.dumps({'updated_at': (time.time() - age) * 1000,
                                        'users': [self.person]}), encoding='utf-8')

    def test_blocked_group_poll_does_not_stop_identity_renewal(self):
        busy, release, renewed = threading.Event(), threading.Event(), threading.Event()
        stop_transport, stop_directory = threading.Event(), threading.Event()
        def poll():
            busy.set()
            release.wait(3)
        original_refresh = self.transport.refresh
        def refresh():
            original_refresh(force=True)
            renewed.set()
            stop_directory.set()
        with patch.object(self.transport, 'retry_deliveries'), \
                patch.object(self.transport, 'poll_waiting_groups', side_effect=poll), \
                patch.object(self.transport, 'refresh', side_effect=refresh):
            messages = threading.Thread(target=self.transport.tick, args=(stop_transport,))
            directory = threading.Thread(target=self.transport.directory_tick, args=(stop_directory,))
            messages.start()
            try:
                self.assertTrue(busy.wait(1), 'Transport loop did not enter the blocked group poll')
                directory.start()
                self.assertTrue(renewed.wait(1), 'Directory renewal waited for the unrelated group poll')
                self.assertFalse(release.is_set())
                self.assertEqual(self.transport.directory()[0]['roles'], [])
            finally:
                stop_transport.set()
                stop_directory.set()
                release.set()
                messages.join(2)
                if directory.ident is not None:
                    directory.join(2)
            self.assertFalse(messages.is_alive())
            self.assertFalse(directory.is_alive())

    def test_foreground_lock_contention_uses_only_a_still_fresh_snapshot(self):
        self.transport.refresh_lock.acquire()
        try:
            self.assertEqual(self.transport.user(self.person['id'])['id'], self.person['id'])
            self.write_snapshot(age=181)
            with self.assertRaisesRegex(RuntimeError, '过期'):
                self.transport.user(self.person['id'])
        finally:
            self.transport.refresh_lock.release()
        self.directory.assert_not_called()

    def test_source_failures_preserve_snapshot_age_and_hide_response_payloads(self):
        original = self.path.read_bytes()
        self.roles.side_effect = RuntimeError('credential-token-private-response')
        with self.assertRaises(RuntimeError):
            self.transport.refresh(force=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.transport.last_refresh, 0)
        health = self.transport.directory_health()
        self.assertEqual(health['failure'], {'source': 'erp_roles', 'kind': 'RuntimeError'})
        self.assertNotIn('credential', json.dumps(health))
        self.assertFalse(health['refreshing'])

    def test_slow_source_never_publishes_old_identity_as_new_at_any_stage(self):
        original = self.path.read_bytes()
        for source, mock in [('erp_directory', self.directory), ('erp_roles', self.roles),
                             ('feishu_directory', self.members)]:
            with self.subTest(source=source):
                clock = [1000.0]
                def delay():
                    clock[0] += 181
                    return mock.return_value
                mock.side_effect = lambda *_a, **_k: delay()
                with patch('production.time.time', side_effect=lambda: clock[0]), \
                        patch('production.time.monotonic', side_effect=lambda: clock[0]):
                    with self.assertRaisesRegex(RuntimeError, 'freshness window'):
                        self.transport.refresh(force=True)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertEqual(self.transport.directory_failure['source'], source)
                self.assertEqual(self.transport.last_refresh, 0)
                mock.side_effect = None

    def test_published_age_starts_before_sources_are_read_and_success_clears_failure(self):
        clock = [1000.0]
        def slow(mock):
            def read(*_args, **_kwargs):
                clock[0] += 20
                return mock.return_value
            return read
        for mock in (self.directory, self.roles, self.members):
            mock.side_effect = slow(mock)
        self.transport.directory_failure = {'source': 'erp_roles', 'kind': 'Timeout'}
        with patch('production.time.time', side_effect=lambda: clock[0]), \
                patch('production.time.monotonic', side_effect=lambda: clock[0]):
            self.transport.refresh(force=True)
            health = self.transport.directory_health()
        self.assertEqual(health['updated_at'], 1000000)
        self.assertEqual(health['age_ms'], 60000)
        self.assertEqual(self.transport.last_refresh, 1000)
        self.assertIsNone(health['failure'])
        self.assertTrue(health['fresh'])

    def test_failed_directory_worker_reports_the_source_without_stamping_the_old_file(self):
        original = self.path.read_bytes()
        stop = threading.Event()
        calls = []
        def failed(*_args, **_kwargs):
            calls.append(1)
            stop.set()
            raise RuntimeError('private-upstream-payload')
        self.directory.side_effect = failed
        with patch('builtins.print') as output:
            self.transport.directory_tick(stop)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertNotIn('private-upstream-payload', str(output.call_args))
        self.assertIn('erp_directory', str(output.call_args))


if __name__ == '__main__':
    unittest.main()
