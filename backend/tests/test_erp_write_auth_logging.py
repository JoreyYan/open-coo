"""ERP bearer authentication keeps real and delegated credentials out of diagnostics."""
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from flask import Flask, request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from middleware.auth_middleware import require_auth


class AuthLoggingTests(unittest.TestCase):
    def test_accepted_and_rejected_bearers_never_log_any_credential_prefix(self):
        app = Flask(__name__)

        @app.post('/api/erp/test-auth')
        @require_auth
        def protected():
            return {'user_id': request.user_id}

        credential = 'private-broker-credential-must-never-be-logged'
        service = Mock()
        output = io.StringIO()
        with patch('middleware.auth_middleware.AuthService', return_value=service), contextlib.redirect_stdout(output):
            service.get_user_from_token.return_value = {'id': 'actual-auth-id', 'email': 'operator@example.invalid'}
            accepted = app.test_client().post('/api/erp/test-auth', headers={'Authorization': 'Bearer ' + credential})
            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(accepted.json['user_id'], 'actual-auth-id')
            service.get_user_from_token.return_value = None
            self.assertEqual(app.test_client().post('/api/erp/test-auth', headers={'Authorization': 'Bearer ' + credential}).status_code, 401)
            self.assertEqual(app.test_client().post('/api/erp/test-auth').status_code, 401)
        self.assertNotIn(credential[:12], output.getvalue())
        service.get_user_from_token.assert_called_with(credential)


if __name__ == '__main__':
    unittest.main()
