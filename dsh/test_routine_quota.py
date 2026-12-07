"""Routine quota failures reach the durable runtime without sending per-person failure messages."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import requests

from business import coo_agent, identity
from model_status import ModelQuotaUnavailable
import routine_provider


class RoutineQuotaTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = self.stack.enter_context(TemporaryDirectory())
        path = Path(folder, 'identities.json')
        path.write_text(json.dumps({'users': []}), encoding='utf-8')
        self.stack.enter_context(patch.dict(os.environ, {
            'SOAI_DSH_IDENTITIES': str(path), 'SOAI_INTERNAL_KEY': 'fixture-secret',
            'SOAI_RUNTIME_BASE': 'http://127.0.0.1:18767',
            'SOAI_TRANSPORT_BASE': 'http://127.0.0.1:18888'}))
        self.operation = SimpleNamespace(feishu=SimpleNamespace(), remind=SimpleNamespace(_alias=lambda v: ''),
            _state={'last': {}}, job_evening=Mock(), job_watch=Mock(), job_poll=Mock())
        self.stack.enter_context(patch.dict('sys.modules', {'app': self.operation}))
        self.stack.enter_context(patch.object(identity, '_directory'))
        self.stack.enter_context(patch.object(coo_agent.llm, 'complete_text'))
        self.stack.enter_context(patch.object(coo_agent.llm, 'chat_with_tools'))
        self.stack.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('No external requests')))

    def run_morning(self):
        return routine_provider.run({'job_id': 'same-durable-job', 'action': 'morning'})

    def test_exact_quota_survives_http_error_and_swallowed_failure_and_blocks_later_callbacks(self):
        swallowed = []
        def morning():
            for call in (lambda: coo_agent.llm.complete_text('first prompt'),
                         lambda: self.operation.feishu.send_dm('ou_owner', 'failure notice'),
                         lambda: coo_agent.llm.complete_text('next recipient')):
                try:
                    call()
                except Exception as error:
                    swallowed.append(error)
        self.operation.job_morning = morning
        # The real runtime gateway reports an error-only body with HTTP 400.
        response = Mock(json=lambda: {'error': 'dsh request failed: QUOTA'})
        response.raise_for_status.side_effect = requests.HTTPError('400 Bad Request')
        with patch.object(routine_provider.requests, 'post', return_value=response) as post:
            with self.assertRaisesRegex(ModelQuotaUnavailable, '^dsh request failed: QUOTA$'):
                self.run_morning()
        self.assertEqual(post.call_count, 1)
        self.assertEqual(len(swallowed), 3)
        self.assertTrue(all(isinstance(e, ModelQuotaUnavailable) for e in swallowed))
        response.raise_for_status.assert_not_called()

    def test_nonquota_http_and_protocol_failures_keep_their_existing_error(self):
        self.operation.job_morning = lambda: coo_agent.llm.complete_text('prompt')
        for error in ('dsh request failed: RATE_LIMIT', 'QUOTA', 'network unavailable'):
            response = Mock(json=lambda: {'error': error})
            response.raise_for_status.side_effect = requests.HTTPError('400 Bad Request')
            with self.subTest(error=error), patch.object(routine_provider.requests, 'post', return_value=response):
                with self.assertRaises(requests.HTTPError):
                    self.run_morning()
        response = Mock()
        response.json.side_effect = ValueError('invalid JSON')
        response.raise_for_status.side_effect = requests.HTTPError('502 Bad Gateway')
        with patch.object(routine_provider.requests, 'post', return_value=response):
            with self.assertRaises(requests.HTTPError):
                self.run_morning()

    def test_successful_result_text_is_not_treated_as_an_error_signal(self):
        self.operation.job_morning = lambda: coo_agent.llm.complete_text('prompt')
        response = Mock(json=lambda: {'success': True, 'text': 'dsh request failed: QUOTA'})
        with patch.object(routine_provider.requests, 'post', return_value=response):
            self.assertTrue(self.run_morning()['success'])


if __name__ == '__main__':
    unittest.main()
