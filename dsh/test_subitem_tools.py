"""Subitem creation stays pending, source-bound and recoverable without duplicate mutations."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from jsonschema import ValidationError
from business import BusinessTools, coo_agent
import identity
import policy
import subitem_tools as tools


class SubitemApplicationTests(unittest.TestCase):
    def setUp(self):
        self.args = {'product_code': 'ZZ-FIXTURE', 'name': 'NTC线束V2', 'category': '线材',
                     'specification': 'V2；胶壳A1251-H03；装配后距壳35±1cm，单体380±5mm分别保留',
                     'apply_type': '量产', 'source_quote': '请提交这份新规格的子件承认申请',
                     'task_no': 'T-20261112-004'}
        self.binding = {'email': 'member@example.invalid', 'name': '同事', 'roles': [],
                        'surface': 'erp', 'allow_send': False}
        self.context = {'actor': identity.Actor(email=self.binding['email'], name='同事', surface='erp'),
                        'source_message': self.args['source_quote'], 'source_session_id': 'session-fixture'}
        self.application = None
        self.mutations = []
        self.reads = []
        self.patches = [patch('requests.sessions.Session.request', side_effect=AssertionError('External I/O forbidden')),
                        patch.object(tools.erp, 'subitem_application_receipt', side_effect=self.receipt),
                        patch.object(tools.erp, 'subitem_application_submit', side_effect=self.submit)]
        self.mocks = [p.start() for p in self.patches]
        for p in self.patches:
            self.addCleanup(p.stop)

    def envelope(self):
        found = self.application is not None
        return {'success': True, 'verified': True, 'found': found, 'state': 'confirmed' if found else 'absent',
                'request_key': 'a' * 64, 'application': deepcopy(self.application),
                'identity': {k: tools.lookup_of(self.args)[k] for k in tools.IDENTITY_FIELDS},
                'requested_product_code': self.args['product_code'], 'original_product_code': self.args['product_code'],
                'requested_product_id': self.args.get('product_id', 'product-fixture'),
                'original_product_id': 'product-fixture',
                'effect_state': 'confirmed' if found else 'not_started',
                'submitted': found and self.application['status'] in ('待审', '已批准'), 'attachments_verified': found}

    def receipt(self, params):
        self.reads.append(deepcopy(params))
        return self.envelope()

    def submit(self, payload):
        self.mutations.append(deepcopy(payload))
        self.application = {'id': 'fixture-application', 'name': self.args['name'], 'status': '待审',
                            'zb_code': None, 'applicant': self.binding['email'], 'files': []}
        for file in payload.get('attachments') or []:
            self.application['files'].append({'kind': 'soai_subitem_attachment', 'title': file['file_name'],
                'doc_type': file['doc_type'], 'source_message_id': file['source_message_id'],
                'file_url': 'https://example.invalid/file.pdf', 'sha256': 'b' * 64})
        return self.envelope()

    def test_identified_employee_submits_to_pending_without_claiming_approved_zb(self):
        business = BusinessTools(self.binding, source_message=self.args['source_quote'], source_session_id='session-fixture')
        result = business.execute('submit_subitem_application', self.args)
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(result['application']['status'], '待审')
        self.assertIsNone(result['application']['zb_code'])
        self.assertTrue(result['can_report_submitted'])
        self.assertIn('不等于品质批准', result['approval_note'])
        self.assertEqual(self.mutations[0]['source'], {'session_id': 'session-fixture',
            'quote': self.args['source_quote'], 'task_no': self.args['task_no']})
        self.assertNotIn('applicant', self.mutations[0])
        self.assertEqual(self.mutations[0]['maker'], '')
        self.assertIn('380±5mm', self.mutations[0]['specification'])
        self.assertIn('35±1cm', self.mutations[0]['specification'])
        self.assertEqual(len(self.reads), 2)

    def test_repeating_the_complete_identity_reuses_the_original_pending_application(self):
        first = tools.submit(self.args, self.context)
        second = tools.submit(self.args, self.context)
        self.assertEqual(first['request_key'], second['request_key'])
        self.assertTrue(second['reused'])
        self.assertEqual(len(self.mutations), 1)

    def test_selected_product_record_is_preserved_in_submit_and_reconciliation_lookup(self):
        self.args['product_id'] = 'product-fixture'
        result = tools.submit(self.args, self.context)
        self.assertEqual(self.mutations[0]['product_id'], 'product-fixture')
        self.assertTrue(all(read['product_id'] == 'product-fixture' for read in self.reads))
        self.assertEqual(result['lookup']['product_id'], 'product-fixture')
        wrong = self.envelope()
        wrong['requested_product_id'] = 'other-product-with-same-code'
        self.mocks[-2].side_effect = None
        self.mocks[-2].return_value = wrong
        with self.assertRaisesRegex(ValueError, '请求产品记录'):
            tools.read({'lookup': tools.lookup_of(self.args)})
        self.assertEqual(len(self.mutations), 1)

    def test_product_discovery_exposes_candidates_and_accepts_an_explicit_record_id(self):
        value = {'success': True, 'product': None, 'requires_product_selection': True,
                 'product_candidates': [{'id': 'product-fixture', 'name': '原产品', 'status': '量产'},
                                        {'id': 'other-product', 'name': '原产品（东拓）', 'status': None}]}
        args = {'product_code': self.args['product_code'], 'product_id': 'product-fixture', 'query': 'NTC'}
        with patch.object(tools.erp, 'subitem_application_options', return_value=value) as discover:
            result = BusinessTools(self.binding).execute('get_subitem_application_options', args)
        self.assertEqual(result, value)
        discover.assert_called_once_with(args)

    def test_lost_creation_response_is_verified_by_readback_without_resending(self):
        def lost(payload):
            self.submit(payload)
            raise TimeoutError('reply lost')
        self.mocks[-1].side_effect = lost
        value = tools.submit(self.args, self.context)
        self.assertTrue(value['verified'])
        self.assertEqual(len(self.mutations), 1)

    def test_unknown_creation_does_not_trigger_a_second_post(self):
        self.mocks[-1].side_effect = TimeoutError('unknown')
        with self.assertRaises(TimeoutError):
            tools.submit(self.args, self.context)
        self.assertEqual(self.mocks[-1].call_count, 1)
        self.assertEqual(len(self.reads), 2)

    def test_wrong_or_unverified_readback_never_claims_success(self):
        bad = self.envelope()
        bad['verified'] = False
        self.mocks[-2].return_value = bad
        self.mocks[-2].side_effect = None
        with self.assertRaisesRegex(ValueError, '未核实'):
            tools.submit(self.args, self.context)
        self.assertFalse(self.mutations)
        self.mocks[-2].side_effect = self.receipt
        self.submit({})
        wrong = self.envelope()
        wrong['identity']['specification'] = '旧45cm版本'
        self.mocks[-2].side_effect = None
        self.mocks[-2].return_value = wrong
        with self.assertRaisesRegex(ValueError, '规格身份'):
            tools.read({'lookup': tools.lookup_of(self.args)})

    def test_erp_source_requires_the_bound_session_and_current_human_text(self):
        for changes in [{'source_session_id': None}, {'source_message': '别的交代'}]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, '入口绑定'):
                tools.submit(self.args, {**self.context, **changes})
        self.assertFalse(self.mutations)

    def test_model_cannot_choose_applicant_chat_or_session(self):
        business = BusinessTools(self.binding, source_message=self.args['source_quote'], source_session_id='session-fixture')
        for field in ['applicant', 'by', 'roles', 'chat_id', 'session_id']:
            with self.subTest(field=field), self.assertRaises(ValidationError):
                business.execute('submit_subitem_application', {**self.args, field: 'forged'})
        self.assertFalse(self.mutations)

    def test_feishu_source_uses_actual_chat_and_original_quote(self):
        binding = {**self.binding, 'surface': 'feishu', 'chat_id': 'oc_fixture', 'source_message_id': 'om_source'}
        business = BusinessTools(binding, source_message=self.args['source_quote'])
        with patch('quality_tools.source_message', return_value={'text': self.args['source_quote']}) as source:
            result = business.execute('submit_subitem_application', {**self.args, 'source_message_id': 'om_source'})
        self.assertTrue(result['verified'])
        source.assert_called_once_with('om_source', {'oc_fixture'})
        self.assertEqual(self.mutations[0]['source']['chat_id'], 'oc_fixture')
        with self.assertRaisesRegex(ValueError, '入口'):
            business.execute('submit_subitem_application', {**self.args, 'source_message_id': 'om_other'})

    def test_nearby_candidate_acknowledgement_and_real_difference_are_not_dropped(self):
        args = {**self.args, 'acknowledge_candidate_ids': ['old-45cm'],
                'difference_note': '旧版45cm，本次为V2单体图纸及另列装配距壳要求'}
        tools.submit(args, self.context)
        self.assertEqual(self.mutations[0]['acknowledge_candidate_ids'], ['old-45cm'])
        self.assertEqual(self.mutations[0]['difference_note'], args['difference_note'])

    def test_anonymous_and_unattended_system_actors_cannot_submit(self):
        for actor in [identity.Actor(surface='erp'), identity.Actor(email='system@example.invalid', surface='system')]:
            with self.subTest(actor=actor):
                allowed, _, _ = policy.allowed('submit_subitem_application', self.args, actor)
                self.assertFalse(allowed)

    def test_catalog_exposes_both_reads_and_pending_write_without_approval_tools(self):
        catalog = BusinessTools(self.binding).catalog()
        names = {t['name'] for t in catalog}
        self.assertTrue({'get_subitem_application_options', 'get_subitem_application', 'submit_subitem_application'} <= names)
        self.assertNotIn('approve_subitem_application', names)
        with patch.object(tools.erp, 'subitem_application_options', return_value={'success': True, 'candidates': []}):
            self.assertEqual(BusinessTools(self.binding).execute('get_subitem_application_options', {}),
                             {'success': True, 'candidates': []})

    def test_rejected_or_deleted_application_is_not_reported_as_a_new_submission(self):
        self.submit({})
        for status in ('已驳回', '已删除'):
            self.application['status'] = status
            value = tools.submit(self.args, self.context)
            self.assertTrue(value['found'])
            self.assertFalse(value['can_report_submitted'])
            self.assertEqual(value['application']['status'], status)
        self.assertEqual(len(self.mutations), 1)

    def test_source_file_resolves_its_key_and_chat_from_authorized_rows_only(self):
        file = {'source_message_id': 'om_pdf', 'file_name': '规格V2.pdf', 'doc_type': '图纸'}
        rows = [{'message_id': 'om_pdf', 'chat_id': 'oc_authorized', 'files': [
            {'file_name': '规格V2.pdf', 'file_key': 'file_original', 'kind': 'file'}]}]
        args = {**self.args, 'source_files': [file]}
        value = tools.submit(args, self.context, rows)
        self.assertTrue(value['attachments_complete'])
        self.assertEqual(self.mutations[0]['attachments'], [{**file, 'chat_id': 'oc_authorized', 'file_key': 'file_original'}])
        with self.assertRaisesRegex(ValueError, '未在当前授权范围'):
            tools.submit(args, self.context, [])
        business = BusinessTools(self.binding, source_message=self.args['source_quote'], source_session_id='session-fixture')
        for field in ('file_key', 'chat_id', 'url'):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                business.execute('submit_subitem_application', {**self.args, 'source_files': [{**file, field: 'forged'}]})

    def test_existing_application_missing_original_pdf_cannot_be_called_complete_or_recreated(self):
        self.submit({})
        file = {'source_message_id': 'om_pdf', 'file_name': '规格V2.pdf', 'doc_type': '图纸'}
        rows = [{'message_id': 'om_pdf', 'chat_id': 'oc_authorized', 'files': [
            {'file_name': '规格V2.pdf', 'file_key': 'file_original'}]}]
        with self.assertRaises(tools.SubitemProblem) as error:
            tools.submit({**self.args, 'source_files': [file]}, self.context, rows)
        self.assertTrue(error.exception.details['needs_attachment'])
        self.assertEqual(len(self.mutations), 1)

    def test_duplicate_review_rejection_keeps_candidate_ids_and_does_not_repeat_post(self):
        self.mocks[-1].return_value = {'success': False, 'effect_state': 'not_started',
            'error': '需要核对近似旧料', 'candidates': [{'candidate_id': 'application:old'}],
            'requires_duplicate_review': True, 'request_key': 'a' * 64}
        self.mocks[-1].side_effect = None
        with self.assertRaises(tools.SubitemProblem) as error:
            tools.submit(self.args, self.context)
        self.assertEqual(error.exception.details['candidates'][0]['candidate_id'], 'application:old')
        self.assertEqual(error.exception.details['effect_state'], 'not_started')
        self.assertEqual(self.mocks[-1].call_count, 1)

    def test_ambiguous_product_rejection_retains_real_candidates_before_any_write(self):
        value = {'success': False, 'effect_state': 'not_started', 'error': '请明确产品记录',
                 'product_code': self.args['product_code'], 'requires_product_selection': True,
                 'product_candidates': [{'id': 'product-fixture', 'name': '原产品', 'status': '量产'},
                                        {'id': 'product-ti', 'name': '原产品（东拓）', 'status': None}]}
        self.mocks[-2].side_effect = None
        self.mocks[-2].return_value = value
        with self.assertRaises(tools.SubitemProblem) as error:
            tools.submit(self.args, self.context)
        self.assertTrue(error.exception.details['requires_product_selection'])
        self.assertEqual(error.exception.details['product_candidates'], value['product_candidates'])
        self.assertFalse(self.mutations)

    def test_real_business_executor_and_worker_keep_duplicate_review_details(self):
        import worker
        problem = {'success': False, 'effect_state': 'not_started', 'error': '核对旧版规格',
                   'requires_duplicate_review': True, 'candidates': [{'candidate_id': 'application:old-45cm'}],
                   'request_key': 'a' * 64}
        self.mocks[-1].side_effect = None
        self.mocks[-1].return_value = problem
        request = {'operation': 'execute', 'name': 'submit_subitem_application', 'arguments': self.args,
                   'binding': self.binding, 'source_message': self.args['source_quote'],
                   'source_session_id': 'session-fixture', 'operation_id': 'fixture-operation'}
        result = worker.execute(request)
        self.assertFalse(result['ok'])
        self.assertEqual(result['effect_state'], 'not_started')
        self.assertTrue(result['details']['requires_duplicate_review'])
        self.assertEqual(result['details']['candidates'][0]['candidate_id'], 'application:old-45cm')
        self.assertEqual(result['details']['request_key'], 'a' * 64)
        self.assertEqual(self.mocks[-1].call_count, 1)


if __name__ == '__main__':
    unittest.main()
