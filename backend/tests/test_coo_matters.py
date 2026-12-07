"""Exercise authenticated read-only matter proxy requests without external access."""
import sys
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sdk = ModuleType('infrastructure.supabase_client')
sdk.SupabaseManager = Mock(side_effect=AssertionError('Database access forbidden'))
with patch.dict(sys.modules, {'infrastructure.supabase_client': sdk}):
    import coo_api as api
    import assistant_api
    from middleware.auth_middleware import AuthService


class MattersProxyTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(api.coo_bp)
        self.client = app.test_client()
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules, {'assistant_api': assistant_api}).start()
        patch('requests.sessions.Session.request', side_effect=AssertionError('Network forbidden')).start()
        patch.object(api, 'COO_BASE', 'https://coo.example.invalid').start()
        patch.object(api, 'COO_KEY', 'fixture').start()
        patch.object(assistant_api, 'COO_KEY', 'fixture').start()
        patch.object(assistant_api, '_me', return_value={'email': 'admin@example.invalid', 'name': '甲', 'roles': ['admin']}).start()
        self.admin = patch.object(api.role_api, 'is_admin', return_value=True).start()
        patch.object(AuthService, '__init__', return_value=None).start()
        patch.object(AuthService, 'get_user_from_token', return_value={'id': 'admin', 'email': 'admin@example.invalid'}).start()
        self.get = patch.object(api._rq, 'get', return_value=Mock(status_code=200, json=lambda: {'success': True, 'items': [], 'people': []})).start()
        self.headers = {'Authorization': 'Bearer fixture'}

    def test_anonymous_or_nonadmin_cannot_spoof_admin(self):
        self.assertEqual(self.client.get('/api/erp/coo/matters', headers={'X-Actor-Roles': 'admin'}).status_code, 401)
        self.admin.return_value = False
        self.assertEqual(self.client.get('/api/erp/coo/matters/T-20261113-001', headers={**self.headers, 'X-Actor-Roles': 'admin'}).status_code, 403)
        self.get.assert_not_called()

    def test_only_filters_are_forwarded_under_server_identity(self):
        response = self.client.get('/api/erp/coo/matters?q=PCB&person=party&force=1&close=1', headers={**self.headers, 'X-Actor-Email': 'spoof', 'X-COO-Key': 'spoof'})
        self.assertEqual(response.status_code, 200)
        args = self.get.call_args
        self.assertEqual(args.args[0], 'https://coo.example.invalid/work/matters')
        self.assertEqual(args.kwargs['params'], {'q': 'PCB', 'person': 'party'})
        self.assertEqual(args.kwargs['headers']['X-Actor-Email'], 'admin@example.invalid')
        self.assertEqual(args.kwargs['headers']['X-Actor-Name'], '%E7%94%B2')
        self.assertEqual(args.kwargs['headers']['X-COO-Key'], 'fixture')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_detail_pagination_is_read_only_and_post_is_rejected(self):
        response = self.client.get('/api/erp/coo/matters/T-20261113-001?offset=50', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.get.call_args.args[0], 'https://coo.example.invalid/work/matters/T-20261113-001')
        self.assertEqual(self.get.call_args.kwargs['params']['offset'], '50')
        self.assertEqual(self.client.post('/api/erp/coo/matters/T-20261113-001', headers=self.headers, json={'close': True}).status_code, 405)
        self.assertEqual(self.get.call_count, 1)

    def test_invalid_query_and_task_no_never_reach_upstream(self):
        for suffix in ('/bad', '/T-20261113-001?offset=-1', '?q=' + 'x' * 201):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.client.get('/api/erp/coo/matters' + suffix, headers=self.headers).status_code, 400)
        self.get.assert_not_called()

    def test_service_errors_are_not_empty_success_or_private_error_leaks(self):
        for status in (400, 403, 404):
            self.get.return_value = Mock(status_code=status)
            response = self.client.get('/api/erp/coo/matters', headers=self.headers)
            self.assertEqual(response.status_code, status)
            self.assertFalse(response.json['success'])
        self.get.side_effect = TimeoutError('secret internal details')
        response = self.client.get('/api/erp/coo/matters', headers=self.headers)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn('secret', response.text)


if __name__ == '__main__':
    unittest.main()
