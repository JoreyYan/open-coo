"""Execute matter HTTP routes with runtime startup and network dependencies isolated."""
import importlib.util
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from flask import Flask, request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
from identity import Actor


class MatterTransportTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        legacy = ModuleType('app')
        legacy.app = Flask(__name__)
        legacy.agent, legacy.llm = SimpleNamespace(), SimpleNamespace()
        legacy.OPEN_ROUTES = set()
        legacy._actor_from_headers = lambda **kwargs: Actor.from_headers(request.headers)
        production = ModuleType('production')
        production.Transport = Mock()
        self.service = ModuleType('matter_service')
        self.service.list_view = Mock(return_value={'success': True, 'items': [], 'people': []})
        self.service.context = Mock(return_value={'success': True, 'task': {'task_no': 'T-20261113-001'}, 'events': []})
        patch.dict(sys.modules, {'production': production, 'app': legacy, 'matter_service': self.service}).start()
        patch.dict(os.environ, {'SOAI_DSH_STATE': 'fixture-not-used', 'SOAI_INTERNAL_KEY': 'fixture'}).start()
        patch('threading.Thread.start').start()
        patch('requests.sessions.Session.request', side_effect=AssertionError('External network forbidden')).start()
        spec = importlib.util.spec_from_file_location('matter_transport_fixture', Path(__file__).with_name('transport.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.client = legacy.app.test_client()
        self.headers = {'X-Actor-Surface': 'erp', 'X-Actor-Email': 'admin@example.invalid', 'X-Actor-Roles': 'admin'}
        self.legacy = legacy
        self.transport = module.transport

    def test_matter_routes_keep_service_auth_and_require_erp_admin(self):
        self.assertNotIn('work_matters', self.legacy.OPEN_ROUTES)
        for headers in ({}, {**self.headers, 'X-Actor-Roles': 'quality'}, {**self.headers, 'X-Actor-Surface': 'system'}):
            self.assertEqual(self.client.get('/work/matters', headers=headers).status_code, 403)
        self.service.list_view.assert_not_called()

    def test_receipt_diagnostics_require_admin_and_do_not_schedule_work(self):
        for headers in ({}, {**self.headers, 'X-Actor-Roles': 'quality'}, {**self.headers, 'X-Actor-Surface': 'system'}):
            self.assertEqual(self.client.get('/work/receipts', headers=headers).status_code, 403)
        self.transport.call.assert_not_called()
        self.transport.call.return_value = {'success': True, 'pending': []}
        response = self.client.get('/work/receipts', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.transport.call.call_args.args[:2], ('GET', '/receipts'))
        self.assertEqual(self.client.post('/work/receipts', headers=self.headers).status_code, 405)

    def test_list_and_detail_only_call_read_service_methods(self):
        response = self.client.get('/work/matters?q=PCB&person=p&verify=1&close=1', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.service.list_view.call_args.kwargs, {'q': 'PCB', 'person': 'p'})
        self.assertTrue(self.service.list_view.call_args.args[0].is_admin)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.client.get('/work/matters/T-20261113-001?offset=50', headers=self.headers).status_code, 200)
        self.assertEqual(self.service.context.call_args.kwargs, {'event_offset': 50, 'event_limit': 50})
        self.assertEqual(self.client.post('/work/matters/T-20261113-001', headers=self.headers).status_code, 405)

    def test_bad_queries_and_failed_reads_remain_explicit(self):
        for query in ('?q=' + 'x' * 201, '?offset=-1', '?offset=no'):
            self.assertEqual(self.client.get('/work/matters' + query, headers=self.headers).status_code, 400)
        self.service.list_view.assert_not_called()
        self.service.list_view.side_effect = RuntimeError('private database details')
        response = self.client.get('/work/matters', headers=self.headers)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json['success'])
        self.assertNotIn('private', response.text)


if __name__ == '__main__':
    unittest.main()
