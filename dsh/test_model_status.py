"""Provider availability requires a same-account, read-only, strictly parsed balance response."""
import copy
import json
import os
import unittest
from unittest.mock import Mock, patch

import requests
import model_status
import worker


REQUEST = {'operation': 'model_status', 'base_url': 'https://api.deepseek.com/v1', 'model': 'deepseek-v4-pro'}
BALANCE = {'is_available': False, 'balance_infos': [
    {'currency': 'CNY', 'total_balance': '-0.03', 'granted_balance': '0.00', 'topped_up_balance': '-0.03'},
    {'currency': 'USD', 'total_balance': '0.00', 'granted_balance': '0.00', 'topped_up_balance': '0.00'}]}


class ModelStatusTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'fixture-native-private-key',
                                          'DEEPSEEK_KEY': 'fixture-legacy-other-account'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.response = Mock(status_code=200)
        self.response.json.return_value = copy.deepcopy(BALANCE)
        self.get = patch('model_status.requests.get', return_value=self.response).start()
        self.addCleanup(patch.stopall)
        self.post = patch('requests.post', side_effect=AssertionError('Generation requests forbidden')).start()

    def test_official_probe_uses_native_key_and_no_generation_or_redirects(self):
        result = worker.execute(REQUEST)
        self.assertTrue(result['ok'])
        self.assertTrue(result['value']['verified'])
        self.assertIs(result['value']['is_available'], False)
        self.assertEqual(result['value']['balance_infos'][0]['total_balance'], '-0.03')
        self.get.assert_called_once_with('https://api.deepseek.com/user/balance',
            headers={'Authorization': 'Bearer fixture-native-private-key'}, timeout=(5, 15), allow_redirects=False)
        self.post.assert_not_called()
        self.assertNotIn('private-key', json.dumps(result))
        self.assertNotIn('other-account', json.dumps(result))

    def test_available_is_an_explicit_verified_boolean(self):
        self.response.json.return_value = {**BALANCE, 'is_available': True}
        result = model_status.run(REQUEST)
        self.assertTrue(result['verified'])
        self.assertIs(result['is_available'], True)
        self.assertEqual(result['base_url'], REQUEST['base_url'])
        self.assertEqual(result['model'], REQUEST['model'])
        self.assertIsInstance(result['checked_at'], int)

    def test_unknown_provider_or_credential_failure_never_probes_another_account(self):
        for base in ('http://api.deepseek.com/v1', 'https://proxy.example.invalid/v1',
                     'https://api.deepseek.com/v1/other', 'https://key:secret@api.deepseek.com/v1',
                     'https://api.deepseek.com/v1?key=secret', 'https://api.deepseek.com:bad/v1'):
            with self.subTest(base=base):
                result = model_status.run({**REQUEST, 'base_url': base})
                self.assertFalse(result['verified'])
                self.assertIsNone(result['is_available'])
                self.assertNotIn('secret', json.dumps(result))
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY': ''}):
            self.assertEqual(model_status.run(REQUEST)['reason'], 'missing_credential')
        self.get.assert_not_called()

    def test_network_http_and_json_failures_remain_unknown_without_body_or_key(self):
        for status in (301, 401, 402, 403, 429, 500):
            with self.subTest(status=status):
                self.response.status_code = status
                self.response.text = 'fixture-native-private-key sensitive provider response'
                result = model_status.run(REQUEST)
                self.assertFalse(result['verified'])
                self.assertIsNone(result['is_available'])
                self.assertEqual(result['reason'], 'http_' + str(status))
                self.assertNotIn('private-key', json.dumps(result))
        self.get.side_effect = requests.Timeout('private request diagnostics')
        self.assertEqual(model_status.run(REQUEST)['reason'], 'transport_unavailable')

    def test_malformed_or_nonfinite_availability_response_cannot_resume_work(self):
        invalid = [None, [], {'is_available': 'true', 'balance_infos': BALANCE['balance_infos']},
                   {**BALANCE, 'balance_infos': []}, {**BALANCE, 'balance_infos': [BALANCE['balance_infos'][0]] * 2}]
        for key, value in [('currency', 'XXX'), ('total_balance', 'NaN'), ('granted_balance', 'Infinity'),
                           ('topped_up_balance', 10), ('total_balance', 'not a number')]:
            item = copy.deepcopy(BALANCE)
            item['balance_infos'][0][key] = value
            invalid.append(item)
        for value in invalid:
            with self.subTest(value=value):
                self.response.json.return_value = value
                result = model_status.run(REQUEST)
                self.assertEqual(result['reason'], 'invalid_response')
                self.assertFalse(result['verified'])
                self.assertIsNone(result['is_available'])
        self.response.json.side_effect = ValueError('private body')
        self.assertEqual(model_status.run(REQUEST)['reason'], 'invalid_response')


if __name__ == '__main__':
    unittest.main()
