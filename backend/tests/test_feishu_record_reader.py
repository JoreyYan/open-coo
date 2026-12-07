"""Business list reads must complete every provider page or report a failure."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from feishu_record_reader import list_records


def response(data):
    return Mock(json=lambda: data)


class RecordReaderTests(unittest.TestCase):
    def test_all_pages_are_read_with_explicit_timeout(self):
        with patch('feishu_record_reader.requests.get', side_effect=[
            response({'code': 0, 'data': {'items': [{'record_id': 'one'}], 'has_more': True, 'page_token': 'next'}}),
            response({'code': 0, 'data': {'items': [{'record_id': 'two'}], 'has_more': False}}),
        ]) as read:
            self.assertEqual([r['record_id'] for r in list_records('app', 'table', 'token')], ['one', 'two'])
            self.assertEqual(read.call_args.kwargs['params']['page_token'], 'next')
            self.assertEqual(read.call_args.kwargs['timeout'], (10, 60))

    def test_provider_errors_and_malformed_pages_are_not_empty_successes(self):
        for data in [{'code': 999, 'msg': 'private-data'}, {}, {'code': 0, 'data': {}},
                     {'code': 0, 'data': {'items': [], 'has_more': True}},
                     {'code': 0, 'data': {'items': [], 'has_more': 'false'}}]:
            with self.subTest(data=data), patch('feishu_record_reader.requests.get', return_value=response(data)):
                with self.assertRaises(RuntimeError) as caught:
                    list_records('app', 'table', 'token')
                self.assertNotIn('private-data', str(caught.exception))

    def test_failed_or_repeating_later_page_never_returns_partial_data(self):
        first = {'code': 0, 'data': {'items': [{'record_id': 'one'}], 'has_more': True, 'page_token': 'same'}}
        for second in [first, {'code': 999}]:
            with patch('feishu_record_reader.requests.get', side_effect=[response(first), response(second)]):
                with self.assertRaises(RuntimeError):
                    list_records('app', 'table', 'token')

    def test_http_errors_are_not_empty_successes(self):
        failed = response({})
        failed.raise_for_status.side_effect = RuntimeError('HTTP failed')
        with patch('feishu_record_reader.requests.get', return_value=failed):
            with self.assertRaises(RuntimeError):
                list_records('app', 'table', 'token')


if __name__ == '__main__':
    unittest.main()
