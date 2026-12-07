# -*- coding: utf-8 -*-
"""工位凭据 station_auth:过渡期放行、配了令牌就查、enforce 档没配令牌就关着。"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask import Flask  # noqa: E402

import auth_gate  # noqa: E402
import station_auth  # noqa: E402

ENVS = ('AUTH_GATE', 'STATION_OPEN_WITHOUT_TOKEN', *station_auth.ALL)


def _app():
    app = Flask(__name__)

    @app.route('/ingest', methods=['POST'])
    def ingest():
        return station_auth.station_guard('PRODUCTION_INGEST_TOKEN') or ('ok', 200)

    @app.route('/download')
    def download():
        return station_auth.station_guard(pd_channel=True) or ('ok', 200)

    return app


class StationAuth(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.pop(k, None) for k in ENVS}
        self.client = _app().test_client()
        p = mock.patch.object(auth_gate, 'identify', side_effect=auth_gate.Denied('no-credential'))
        self.identify = p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v

    def test_transition_lets_anonymous_station_through_in_log_mode(self):
        os.environ['AUTH_GATE'] = 'log'
        self.assertEqual(self.client.post('/ingest').status_code, 200)

    def test_enforce_without_any_token_configured_is_closed(self):
        os.environ['AUTH_GATE'] = 'enforce'
        self.assertEqual(self.client.post('/ingest').status_code, 401)
        self.assertEqual(self.client.post('/ingest', headers={'X-Ingest-Token': 'anything'}).status_code, 401)

    def test_private_switch_keeps_stations_open_under_enforce_until_a_token_is_configured(self):
        os.environ['AUTH_GATE'] = 'enforce'
        os.environ['STATION_OPEN_WITHOUT_TOKEN'] = '1'
        self.assertEqual(self.client.post('/ingest').status_code, 200)
        os.environ['PRODUCTION_INGEST_TOKEN'] = 'right-token'          # 配上令牌就开始真查
        self.assertEqual(self.client.post('/ingest').status_code, 401)
        self.assertEqual(self.client.post('/ingest', headers={'X-Ingest-Token': 'right-token'}).status_code, 200)

    def test_configured_token_is_checked_even_in_log_mode(self):
        os.environ['AUTH_GATE'] = 'log'
        os.environ['PRODUCTION_INGEST_TOKEN'] = 'right-token'
        self.assertEqual(self.client.post('/ingest').status_code, 401)
        self.assertEqual(self.client.post('/ingest', headers={'X-Ingest-Token': 'wrong'}).status_code, 401)
        self.assertEqual(self.client.post('/ingest', headers={'X-Ingest-Token': 'right-token'}).status_code, 200)

    def test_token_of_another_station_kind_does_not_count(self):
        os.environ['PRODUCTION_INGEST_TOKEN'] = 'prod-token'
        os.environ['LOADTEST_INGEST_TOKEN'] = 'load-token'
        self.assertEqual(self.client.post('/ingest', headers={'X-Ingest-Token': 'load-token'}).status_code, 401)

    def test_download_takes_any_station_token(self):
        os.environ['AUTH_GATE'] = 'enforce'
        os.environ['LOADTEST_INGEST_TOKEN'] = 'load-token'
        self.assertEqual(self.client.get('/download').status_code, 401)
        self.assertEqual(self.client.get('/download', headers={'X-Ingest-Token': 'load-token'}).status_code, 200)

    def test_staff_and_assistant_pass(self):
        os.environ['AUTH_GATE'] = 'enforce'
        self.identify.side_effect = None
        self.identify.return_value = ('user', 'someone@example.com')
        self.assertEqual(self.client.post('/ingest').status_code, 200)

    def test_pd_channel_counts_only_where_allowed(self):
        os.environ['AUTH_GATE'] = 'enforce'
        with mock.patch.object(station_auth, '_pd_channel_ok', return_value=True):
            self.assertEqual(self.client.get('/download', headers={'X-PD-Channel': 'x'}).status_code, 200)
            self.assertEqual(self.client.post('/ingest', headers={'X-PD-Channel': 'x'}).status_code, 401)


if __name__ == '__main__':
    unittest.main()
