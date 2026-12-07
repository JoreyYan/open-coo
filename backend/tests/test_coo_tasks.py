"""Exercise the real auth decorator and admin proxy without external network or database access."""
import sys
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# This suite does not instantiate the unrelated database SDK.
sdk = ModuleType('infrastructure.supabase_client')
sdk.SupabaseManager = Mock(side_effect=AssertionError('Database access forbidden'))
with patch.dict(sys.modules, {'infrastructure.supabase_client': sdk}):
    import coo_api as api
    import assistant_api
    from middleware.auth_middleware import AuthService


class BoardAuthTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(api.coo_bp)
        self.client = app.test_client()
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules, {'assistant_api': assistant_api}).start()
        patch.object(assistant_api, 'COO_KEY', 'fixture-service-key').start()
        patch('requests.sessions.Session.request', side_effect=AssertionError('External network forbidden')).start()
        patch.object(api, 'COO_BASE', 'https://coo.example.invalid').start()
        patch.object(api, 'COO_KEY', 'fixture-service-key').start()
        self.admin = patch.object(api.role_api, 'is_admin', return_value=False).start()
        patch.object(AuthService, '__init__', return_value=None).start()
        self.auth = patch.object(AuthService, 'get_user_from_token', return_value={'id': 'fixture', 'email': 'staff@example.invalid'}).start()
        self.get = patch.object(api._rq, 'get', return_value=Mock(json=lambda: {'success': True, 'items': [], 'sources': [], 'partial': False})).start()
        patch('coo_projects.products', return_value=[{'code': 'ZZ-H2500011', 'name': '产品'}]).start()

    def test_anonymous_and_forged_admin_headers_cannot_read(self):
        response = self.client.get('/api/erp/coo/tasks', headers={'X-Actor-Roles': 'admin'})
        self.assertEqual(response.status_code, 401)
        self.get.assert_not_called()

    def test_logged_in_non_admin_cannot_spoof_roles(self):
        response = self.client.get('/api/erp/coo/tasks', headers={'Authorization': 'Bearer fixture', 'X-Actor-Roles': 'admin'})
        self.assertEqual(response.status_code, 403)
        self.admin.assert_called_once_with('staff@example.invalid')
        self.get.assert_not_called()

    def test_non_admin_cannot_register_tasks(self):
        response = self.client.post('/api/erp/coo/tasks', json={'title': '伪造任务'},
            headers={'Authorization': 'Bearer fixture', 'X-Actor-Roles': 'admin'})
        self.assertEqual(response.status_code, 403)
        self.get.assert_not_called()

    def test_admin_uses_server_identity_and_only_get_without_user_parameters(self):
        self.admin.return_value = True
        patch.object(assistant_api, '_me', return_value={'email': 'boss@example.invalid', 'name': '甲', 'roles': ['admin']}).start()
        response = self.client.get('/api/erp/coo/tasks?force=1&send=1', headers={
            'Authorization': 'Bearer fixture', 'X-Actor-Email': 'forged@example.invalid', 'X-COO-Key': 'forged'})
        self.assertEqual(response.status_code, 200)
        url = self.get.call_args.args[0]
        headers = self.get.call_args.kwargs['headers']
        self.assertEqual(url, 'https://coo.example.invalid/work/board')
        self.assertEqual(headers['X-Actor-Email'], 'boss@example.invalid')
        self.assertEqual(headers['X-Actor-Name'], '%E7%94%B2')
        self.assertNotEqual(headers.get('X-COO-Key'), 'forged')
        self.assertEqual(headers['X-COO-Key'], 'fixture-service-key')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertTrue(response.json['products_ok'])
        self.assertEqual(response.json['products'][0]['code'], 'ZZ-H2500011')

    def test_upstream_failure_cannot_be_successful_empty_board(self):
        self.admin.return_value = True
        patch.object(assistant_api, '_me', return_value={'email': 'boss@example.invalid', 'name': '', 'roles': ['admin']}).start()
        self.get.side_effect = TimeoutError('private details')
        response = self.client.get('/api/erp/coo/tasks', headers={'Authorization': 'Bearer fixture'})
        self.assertEqual(response.status_code, 502)
        self.assertFalse(response.json['success'])
        self.assertNotIn('private details', response.text)


if __name__ == '__main__':
    unittest.main()
