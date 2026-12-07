"""Actual verified senders, not David's registration or mentions, connect people to work."""
import copy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'coo'))
import identity
import matter_people as people
import matter_service as service

ACTOR = identity.Actor(email='david@example.invalid', name='David', surface='system')
PARTIES = [{'id': 'employee', 'display_name': '钱立新', 'kind': 'employee', 'profile': {}, 'active': True},
           {'id': 'david', 'display_name': 'David', 'kind': 'service', 'profile': {}, 'active': True},
           {'id': 'other', 'display_name': '另一同事', 'kind': 'employee', 'profile': {}, 'active': True}]
IDENTITIES = [{'party_id': 'employee', 'channel': 'feishu', 'namespace': 'soai-feishu', 'external_id': 'ou-liu', 'verified_at': '2026-11-13T00:00:00Z'},
              {'party_id': 'employee', 'channel': 'wecom', 'namespace': 'wecom-bot:our-bot', 'external_id': 'encrypted-liu', 'verified_at': '2026-11-13T00:00:00Z'},
              {'party_id': 'other', 'channel': 'wecom', 'namespace': 'wecom-bot:another-bot', 'external_id': 'encrypted-liu', 'verified_at': '2026-11-13T00:00:00Z'},
              {'party_id': 'employee', 'channel': 'email', 'namespace': 'email-address', 'external_id': 'liu@example.invalid', 'verified_at': '2026-11-13T00:00:00Z'}]
TASK = 'T-20261113-001'
EVENT = {'id': 'event', 'task_no': TASK, 'actor': {'name': 'David', 'principal_id': 'david'},
         'source': {'channel': 'feishu', 'source_id': 'om-real', 'actor_id': 'ou-liu'},
         'payload': {'record': {'sender_id': 'ou-liu', 'sender_name': '名称不能覆盖身份', 'mentions': [{'id': 'other'}]}}}


class SourcePeopleTests(unittest.TestCase):
    def test_real_sender_not_registrar_or_mention_gets_participation(self):
        sender = people.source_person(EVENT, PARTIES, IDENTITIES)
        self.assertTrue(sender['verified'])
        self.assertEqual(sender['display_name'], '钱立新')
        self.assertEqual(people.interaction_index([EVENT], PARTIES, IDENTITIES), {TASK: ['employee']})
        event = copy.deepcopy(EVENT)
        event['source'].pop('actor_id')
        event['payload']['record'].pop('sender_id')
        self.assertFalse(people.source_person(event, PARTIES, IDENTITIES)['verified'])

    def test_wecom_namespace_is_required_and_same_encrypted_id_does_not_cross_bots(self):
        event = copy.deepcopy(EVENT)
        event['source'] = {'channel': 'wecom', 'source_id': 'real', 'actor_id': 'encrypted-liu'}
        event['payload']['record'] = {'sender_id': 'encrypted-liu'}
        self.assertFalse(people.source_person(event, PARTIES, IDENTITIES)['verified'])
        event['payload']['record']['wecom_bot_id'] = 'our-bot'
        self.assertEqual(people.source_person(event, PARTIES, IDENTITIES)['party_id'], 'employee')
        event['payload']['record']['wecom_bot_id'] = 'another-bot'
        self.assertEqual(people.source_person(event, PARTIES, IDENTITIES)['party_id'], 'other')
        event['payload']['record']['wecom_bot_id'] = 'unknown-bot'
        self.assertFalse(people.source_person(event, PARTIES, IDENTITIES)['verified'])

    def test_mail_header_even_with_known_email_is_not_verified_sender(self):
        event = {'task_no': TASK, 'source': {'channel': 'email', 'source_id': 'mail'},
                 'payload': {'record': {'from': '钱立新 <LIU@example.invalid>', 'sender_identity_verified': False}}}
        result = people.source_person(event, PARTIES, IDENTITIES)
        self.assertFalse(result['verified'])
        self.assertEqual(result['external_id'], 'liu@example.invalid')
        self.assertEqual(result['candidate_display_name'], '钱立新')
        self.assertNotIn('party_id', result)
        self.assertEqual(people.interaction_index([event], PARTIES, IDENTITIES), {})

    def test_conflicting_or_duplicate_identity_is_not_silently_selected(self):
        event = copy.deepcopy(EVENT)
        event['payload']['record']['sender_id'] = 'ou-other'
        self.assertFalse(people.source_person(event, PARTIES, IDENTITIES)['verified'])
        duplicated = IDENTITIES + [{**IDENTITIES[0], 'party_id': 'other'}]
        self.assertFalse(people.source_person(EVENT, PARTIES, duplicated)['verified'])


class PeopleViewTests(unittest.TestCase):
    def test_find_original_matter_by_business_ref_only_present_in_a_message(self):
        task = {'task_no': TASK, 'title': '核对图纸', 'status': 'open'}
        row = {'task': task, 'matter': {'plan': {}}, 'latest_verification': None}
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), \
             patch.object(service, '_rows', side_effect=lambda table: [task] if table == 'harness_task' else []), \
             patch.object(service.repository, 'summaries', return_value={'items': [row]}), \
             patch.object(service, '_interaction_events', return_value=[]), \
             patch.object(service.store, 'select', return_value=[{'id': 'original', 'task_no': TASK, 'message': '收到 NF36063AAS 图纸'}]):
            result = service.list_view(ACTOR, q='nf36063aas')
            self.assertEqual(result['items'][0]['matched_source_event_ids'], ['original'])
            self.assertEqual(service.list_view(ACTOR, q='NF36063AASX')['items'], [])

    def test_nonowner_sender_is_filterable_without_reassigning_original_work(self):
        task = {'task_no': TASK, 'title': '催供应商', 'owner': '另一同事', 'status': 'open'}
        row = {'task': task, 'matter': {'plan': {}, 'revision': 0}, 'latest_verification': None}
        data = {'harness_task': [task], 'coo_party': PARTIES, 'coo_party_identity': IDENTITIES}
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), patch.object(service, '_rows', side_effect=lambda table: copy.deepcopy(data[table])) as reads, \
             patch.object(service.repository, 'summaries', return_value={'success': True, 'items': [row]}), \
             patch.object(service, '_interaction_events', return_value=[EVENT]) as evidence:
            result = service.list_view(ACTOR, person='employee')
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['task']['owner'], '另一同事')
        self.assertEqual(result['items'][0]['matter']['plan'], {})
        self.assertEqual(result['items'][0]['interaction_party_ids'], ['employee'])
        self.assertEqual(next(p for p in result['people'] if p['id'] == 'employee')['matter_count'], 1)
        evidence.assert_called_once_with([TASK])
        self.assertEqual(reads.call_count, 3)

    def test_context_keeps_sender_and_registrar_separate_and_includes_interaction_party(self):
        context = {'success': True, 'task': {'task_no': TASK}, 'matter': {'plan': {}, 'revision': 0},
                   'events': [EVENT], 'event_total': 1, 'parties': [], 'latest_verification': None}
        with patch.dict(os.environ, SOAI_MATTER_WORK='on'), patch.object(service.repository, 'get_context', return_value=context), \
             patch.object(service, '_rows', side_effect=lambda table: copy.deepcopy(PARTIES if table == 'coo_party' else IDENTITIES)), \
             patch.object(service, '_interaction_events', return_value=[EVENT]):
            result = service.context(TASK, ACTOR)
        self.assertEqual(result['events'][0]['actor']['name'], 'David')
        self.assertEqual(result['events'][0]['source_person']['display_name'], '钱立新')
        self.assertEqual(result['interaction_party_ids'], ['employee'])
        self.assertEqual([p['id'] for p in result['parties']], ['employee'])

    def test_batch_source_read_paginates_once_per_task_batch_not_each_task(self):
        numbers = [f'T-20261113-{i:03}' for i in range(101)]
        with patch.object(service.store, 'select', side_effect=[[EVENT] * 500, [EVENT], []]) as read:
            self.assertEqual(len(service._interaction_events(numbers)), 501)
        self.assertEqual(read.call_count, 3)
        filters = [call.args[1] for call in read.call_args_list]
        self.assertEqual([f['offset'] for f in filters], ['0', '500', '0'])
        self.assertEqual(len(filters[0]['task_no'][4:-1].split(',')), 100)
        self.assertEqual(filters[2]['task_no'], 'in.(' + numbers[100] + ')')
        self.assertTrue(all(f['source->>channel'] == 'in.(feishu,wecom,email,inquiry)' for f in filters))


if __name__ == '__main__':
    unittest.main()
