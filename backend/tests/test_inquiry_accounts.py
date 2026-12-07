"""ERP inboxes include verified native principals without widening ownership to other people."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch
from flask import Flask
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import assistant_api
import assistant_store
import role_api

EMAIL = 'colleague@example.invalid'
PRINCIPAL = 'feishu:ou_fixture'
ME = {'id': 'viewer', 'email': EMAIL, 'name': '同事', 'roles': []}


class Query:
    def __init__(self, rows):
        self.rows, self.filters = rows, []
    def select(self, _value): return self
    def order(self, *_args, **_kwargs): return self
    def limit(self, _value): return self
    def in_(self, key, values):
        self.filters.append(lambda row: row.get(key) in values)
        return self
    def eq(self, key, value):
        self.filters.append(lambda row: row.get(key) == value)
        return self
    def execute(self):
        return SimpleNamespace(data=deepcopy([row for row in self.rows if all(f(row) for f in self.filters)]))


class InquiryAccountsTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch('requests.sessions.Session.request', side_effect=AssertionError('External HTTP forbidden')).start()
        self.rows = [
            {'thread_no': 'Q-NATIVE', 'to_email': PRINCIPAL, 'from_email': 'boss@example.invalid', 'status': 'open'},
            {'thread_no': 'Q-EMAIL', 'to_email': EMAIL, 'from_email': 'boss@example.invalid', 'status': 'open'},
            {'thread_no': 'Q-REPLY', 'to_email': 'other@example.invalid', 'from_email': PRINCIPAL, 'status': 'answered'},
            {'thread_no': 'Q-PRIVATE', 'to_email': 'victim@example.invalid', 'from_email': 'other@example.invalid', 'status': 'open'},
        ]
        database = SimpleNamespace(table=lambda _table: Query(self.rows))
        patch.object(assistant_store, '_sb', return_value=database).start()

    def test_verified_aliases_read_native_and_email_records_once_with_matching_counts(self):
        owned = [EMAIL, PRINCIPAL, PRINCIPAL]
        inbox = assistant_store.list_for(EMAIL, accounts=owned)
        self.assertEqual({r['thread_no'] for r in inbox}, {'Q-NATIVE', 'Q-EMAIL'})
        self.assertEqual(assistant_store.counts(EMAIL, owned), {'inbox_open': 2, 'outbox_answered': 1})
        self.assertEqual([r['thread_no'] for r in assistant_store.list_for(EMAIL, 'outbox', accounts=owned)], ['Q-REPLY'])
        self.assertEqual([r['thread_no'] for r in assistant_store.list_for(EMAIL)], ['Q-EMAIL'])
        self.assertEqual(assistant_store.list_for('', accounts=owned), [])

    def test_resolver_uses_service_authenticated_current_user_not_query_aliases(self):
        app = Flask(__name__)
        response = Mock(json=lambda: {'success': True, 'accounts': [EMAIL, PRINCIPAL]})
        with app.test_request_context('/?accounts=victim@example.invalid'), \
                patch.object(assistant_api, 'COO_BASE', 'https://fixture.invalid'), \
                patch.object(assistant_api._rq, 'get', return_value=response) as get:
            self.assertEqual(assistant_api._inquiry_accounts(ME), [EMAIL, PRINCIPAL])
            self.assertEqual(get.call_args.kwargs['headers']['X-Actor-Email'], EMAIL)
            self.assertEqual(get.call_args.args[0], 'https://fixture.invalid/work/accounts')
        for data in [[], {'success': True, 'accounts': ['victim@example.invalid']}, {'success': True, 'accounts': []}]:
            with patch.object(assistant_api, 'COO_BASE', 'https://fixture.invalid'), \
                    patch.object(assistant_api._rq, 'get', return_value=Mock(json=lambda: data)):
                with self.assertRaises(RuntimeError): assistant_api._inquiry_accounts(ME)

    def test_inquiry_handler_filters_both_inbox_and_badges_with_server_accounts(self):
        app = Flask(__name__)
        with app.test_request_context('/?box=inbox&accounts=victim@example.invalid'), \
                patch.object(assistant_api, '_me', return_value=ME), \
                patch.object(assistant_api, '_inquiry_accounts', return_value=[EMAIL, PRINCIPAL]):
            value = assistant_api.assistant_inquiries.__wrapped__().get_json()
        self.assertEqual({r['thread_no'] for r in value['items']}, {'Q-NATIVE', 'Q-EMAIL'})
        self.assertEqual(value['counts']['inbox_open'], 2)

    def test_directory_links_the_authoritative_profile_before_self_selected_display_name(self):
        database = Mock()
        database.auth.admin.list_users.return_value = [SimpleNamespace(email=EMAIL, user_metadata={'display_name': 'nickname'})]
        replies = [Mock(json=lambda: {'code': 0, 'data': {'items': []}}),
                   Mock(json=lambda: {'code': 0, 'data': {'items': [{'open_id': 'ou_fixture', 'name': '同事'}]}})]
        app = Flask(__name__)
        with app.test_request_context('/'), patch.object(role_api, '_sb', return_value=database), \
                patch('infrastructure.supabase_client.SupabaseManager', return_value=SimpleNamespace(client=database)), \
                patch.object(role_api, '_feishu_token', return_value='fixture'), \
                patch.object(role_api._rq, 'get', side_effect=replies), \
                patch.object(role_api, 'authoritative_name', return_value='同事'), \
                patch.object(role_api, 'get_names', return_value={EMAIL: '同事'}):
            value = role_api.roles_directory().get_json()
        self.assertEqual(len(value['people']), 1)
        self.assertEqual(value['people'][0]['open_id'], 'ou_fixture')
        self.assertEqual(value['people'][0]['email'], EMAIL)

    def test_erp_stream_immediately_opens_and_relays_small_heartbeat_frames(self):
        app = Flask(__name__)
        service = Mock()
        service.get_owned_session.return_value = {'success': True}
        upstream = Mock(status_code=200)
        upstream.iter_lines.return_value = iter([': keep-alive', '', 'event: done',
                                                 'data: {"reply":"已登记","used":[]}', ''])
        with app.test_request_context('/api/erp/assistant/chat/stream', method='POST',
                json={'text':'hi', 'chat_session_id':'7ed617fa-5b03-4b91-bb1d-65fb650b5ae0'}), \
                patch.object(assistant_api, 'COO_BASE', 'https://fixture.invalid'), \
                patch.object(assistant_api, '_me', return_value=ME), \
                patch.object(assistant_api, 'SessionService', return_value=service), \
                patch.object(assistant_api, '_history', return_value=[]), \
                patch.object(assistant_api._rq, 'post', return_value=upstream):
            response = assistant_api.assistant_chat_stream.__wrapped__()
            content = response.get_data(as_text=True)
        self.assertTrue(content.startswith(': connected\n\n'))
        self.assertIn(': keep-alive\n\n', content)
        self.assertIn('event: done', content)
        self.assertEqual(upstream.iter_lines.call_args.kwargs['chunk_size'], 1)
        self.assertEqual(service.add_message.call_args.args[2], '已登记')


if __name__ == '__main__': unittest.main()
