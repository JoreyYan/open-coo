"""SOAI creates pending child-part applications with authoritative identity and durable receipts."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json
import sys
import uuid

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import subitem_ai_api as api
import master_data
import role_api

ACTOR = {'email': 'designer@example.invalid', 'name': 'Designer', 'surface': 'feishu'}
FIELDS = {'product_code': 'ZZ-H2500011', 'name': '22kW NTC端子线', 'category': '線材Wire',
          'maker': '', 'maker_part_no': 'A1251-H03', 'apply_type': '量产',
          'specification': 'V2.0 UL4413 28AWG*2P BLK；出线距铝壳边缘35±1cm；C380±5/D340±5 mm',
          'source': {'surface': 'feishu', 'message_id': 'om_real', 'chat_id': 'oc_real',
                     'quote': '请按照V2.0新建子件申请，出线距铝壳边缘35±1cm', 'task_no': 'T-20261112-004'}}
ATTACHMENT = {'source_message_id': 'om_pdf', 'chat_id': 'oc_real', 'file_key': 'file_real',
              'file_name': 'A1251-H03 V2.0.pdf', 'doc_type': '图纸'}


class Query:
    def __init__(self, sb, table):
        self.sb, self.table_name = sb, table
        self.conditions, self.window, self.new = [], None, None

    def select(self, *_a, **_kw):
        return self

    def eq(self, field, value):
        self.conditions.append((field, value))
        return self

    def order(self, *_a, **_kw):
        return self

    def range(self, start, end):
        self.window = (start, end + 1)
        return self

    def insert(self, row):
        self.new = deepcopy(row)
        return self

    def execute(self):
        rows = self.sb.tables[self.table_name]
        if self.new is not None:
            self.sb.insert_attempts += 1
            if self.sb.fail_insert_before:
                raise RuntimeError('not written')
            if self.sb.before_insert:
                hook, self.sb.before_insert = self.sb.before_insert, None
                hook(rows, self.new)
            if any(r['id'] == self.new['id'] for r in rows):
                raise RuntimeError('23505 duplicate')
            rows.append(deepcopy(self.new))
            if self.sb.lose_insert_response:
                raise TimeoutError('response lost')
        elif self.sb.fail_read_after_insert and self.sb.insert_attempts:
            raise TimeoutError('read unavailable')
        data = [deepcopy(r) for r in rows if all(r.get(k) == v for k, v in self.conditions)]
        if self.window:
            data = data[slice(*self.window)]
        return SimpleNamespace(data=data)


class Bucket:
    def __init__(self, storage, bucket):
        self.storage, self.bucket = storage, bucket

    def upload(self, path, raw, options):
        assert options['upsert'] == 'false'
        if self.storage.fail_upload:
            raise RuntimeError('storage unavailable')
        assert (self.bucket, path) not in self.storage.files
        self.storage.files[(self.bucket, path)] = bytes(raw)

    def download(self, path):
        if self.storage.fail_read:
            raise RuntimeError('storage unavailable')
        value = self.storage.files[(self.bucket, path)]
        return value + b'corrupt' if self.storage.corrupt else value

    def get_public_url(self, path):
        return 'https://storage.example.invalid/' + self.bucket + '/' + path


class Storage:
    def __init__(self):
        self.files = {}
        self.fail_upload = self.fail_read = self.corrupt = False

    def from_(self, bucket):
        return Bucket(self, bucket)


class DB:
    def __init__(self):
        self.tables = {'md_product': [{'id': 'product', 'part_no': 'ZZ-H2500011', 'name': '22kW变压器', 'active': True}],
                       'md_subitem': [], 'subitem_application': []}
        self.storage = Storage()
        self.insert_attempts = 0
        self.fail_insert_before = self.lose_insert_response = self.fail_read_after_insert = False
        self.before_insert = None

    def table(self, table):
        return Query(self, table)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv('MASTER_AUTHORITY', 'md')
    return DB()


def submit(db, **updates):
    return api.submit(db, {**deepcopy(FIELDS), **updates}, ACTOR)


def test_create_retains_exact_specifications_and_waits_for_existing_review(db):
    result = submit(db)
    row = result['application']
    assert result['verified'] and result['submitted'] and not result['reused']
    assert result['state'] == result['effect_state'] == 'confirmed'
    assert row['status'] == '待审' and row['applicant'] == ACTOR['email']
    assert not row.get('zb_code') and not row.get('reviewer')
    assert result['identity']['specification'] == FIELDS['specification']
    assert FIELDS['specification'] in row['note']
    assert list(db.tables) == ['md_product', 'md_subitem', 'subitem_application']
    entry = row['files'][0]
    assert entry['doc_type'] == '其他' and entry['title'] and entry['file_url'].startswith('https://')
    saved = json.loads(db.storage.files[(api.BUCKET, entry['path'])])
    assert saved['source'] == FIELDS['source'] and saved['actor'] == ACTOR
    assert saved['identity']['specification'] == FIELDS['specification']


def test_identical_material_reuses_one_application_across_repeated_source_messages(db):
    first = submit(db)
    second = submit(db, source={**FIELDS['source'], 'message_id': 'om_new'})
    assert second['reused'] and second['application']['id'] == first['application']['id']
    assert second['source']['message_id'] == 'om_real'
    assert db.insert_attempts == 1 and len(db.storage.files) == 1


def test_same_identity_used_by_another_product_returns_original_ownership_explicitly(db):
    first = submit(db)
    db.tables['md_product'].append({'id': 'other', 'part_no': 'P-OTHER', 'name': 'Other', 'active': True})
    second = submit(db, product_code='P-OTHER')
    assert second['reused'] and second['original_product_code'] == FIELDS['product_code']
    assert second['requested_product_code'] == 'P-OTHER'
    assert second['product_association_changed'] is False and second['requested_product_is_original'] is False
    assert second['application']['id'] == first['application']['id'] and db.insert_attempts == 1


def test_duplicate_product_codes_are_discovered_without_selecting_by_status_or_order(db):
    db.tables['md_product'][0]['status'] = '量产'
    db.tables['md_product'].append({'id': 'product-ti', 'part_no': FIELDS['product_code'],
                                    'name': '22kW变压器（东拓）', 'status': None, 'active': True})
    options = api.options(db, FIELDS['product_code'], 'NTC')
    assert options['product'] is None and options['requires_product_selection'] is True
    assert options['product_candidates'] == [
        {'id': 'product', 'code': FIELDS['product_code'], 'name': '22kW变压器', 'status': '量产'},
        {'id': 'product-ti', 'code': FIELDS['product_code'], 'name': '22kW变压器（东拓）', 'status': None}]
    for call in (lambda: submit(db), lambda: api.receipt(db, FIELDS)):
        with pytest.raises(api.ApplicationError) as error:
            call()
        assert error.value.status == 409 and error.value.details['requires_product_selection'] is True
        assert error.value.details['product_candidates'] == options['product_candidates']
    assert not db.insert_attempts and not db.storage.files


def test_explicit_product_record_survives_options_submit_receipt_and_same_code_reuse(db):
    db.tables['md_product'].append({'id': 'product-ti', 'part_no': FIELDS['product_code'],
                                    'name': '22kW变压器（东拓）', 'status': None, 'active': True})
    selected = api.options(db, FIELDS['product_code'], product_id='product')
    assert selected['product']['id'] == 'product' and selected['requires_product_selection'] is False
    first = submit(db, product_id='product')
    assert first['original_product_id'] == first['requested_product_id'] == 'product'
    assert first['requested_product_is_original'] is True
    assert first['application']['files'][0]['product_id'] == 'product'
    proof = api._proof(db, first['application'])
    assert proof['product']['id'] == 'product'
    lookup = {**FIELDS, 'product_id': 'product'}
    assert api.receipt(db, lookup)['requested_product_id'] == 'product'
    assert api.receipt(db, {'application_id': first['application']['id']})['original_product_id'] == 'product'
    reused = submit(db, product_id='product-ti')
    assert reused['application']['id'] == first['application']['id'] and db.insert_attempts == 1
    assert reused['request_key'] == first['request_key'] == api.identity(FIELDS)[1]
    assert reused['requested_product_code'] == reused['original_product_code']
    assert reused['original_product']['id'] == 'product'
    assert reused['requested_product']['id'] == 'product-ti'
    assert reused['requested_product_is_original'] is False and reused['product_association_changed'] is False
    assert api._proof(db, reused['application'])['product']['id'] == 'product'


@pytest.mark.parametrize('record', [
    {'id': 'wrong-code', 'part_no': 'ZZ-OTHER', 'active': True},
    {'id': 'inactive', 'part_no': FIELDS['product_code'], 'active': False},
    {'id': 'disabled', 'part_no': FIELDS['product_code'], 'active': True, 'disabled': True},
    {'id': 'missing', 'part_no': FIELDS['product_code'], 'active': True, 'name': ''}])
def test_explicit_product_must_match_both_code_and_an_effective_record(db, record):
    db.tables['md_product'].append({'name': 'Other product', **record})
    for call in (lambda: submit(db, product_id=record['id']),
                 lambda: api.options(db, FIELDS['product_code'], product_id=record['id']),
                 lambda: api.receipt(db, {**FIELDS, 'product_id': record['id']})):
        with pytest.raises(api.ApplicationError) as error:
            call()
        assert error.value.status == 409
        assert error.value.details['product_candidates'][0]['id'] == 'product'
    assert not db.insert_attempts and not db.storage.files


def test_product_id_without_code_is_not_ignored_and_metadata_id_changes_are_rejected(db):
    for call in (lambda: api.options(db, product_id='product'),
                 lambda: api.receipt(db, {'request_key': 'a' * 64, 'product_id': 'product'})):
        with pytest.raises(api.ApplicationError, match='product_code'):
            call()
    first = submit(db)
    db.tables['subitem_application'][0]['files'][0]['product_id'] = 'another-record'
    with pytest.raises(api.ApplicationError, match='产品记录'):
        api.receipt(db, {'application_id': first['application']['id']})


def test_case_whitespace_and_fullwidth_identity_changes_do_not_duplicate(db):
    first = submit(db)
    second = submit(db, maker_part_no=' ａ１２５１-H０３ ')
    assert second['application']['id'] == first['application']['id'] and second['reused']


def test_lookup_identity_recovers_a_receipt_when_the_client_did_not_receive_the_request_key(db):
    first = submit(db)
    lookup = {k: v for k, v in FIELDS.items() if k != 'source'}
    assert api.receipt(db, lookup)['application']['id'] == first['application']['id']
    assert api.receipt(db, {'request_key': first['request_key']})['verified']
    assert api.receipt(db, {'application_id': first['application']['id']})['verified']
    assert db.insert_attempts == 1


def test_no_receipt_is_a_read_only_absent_result(db):
    result = api.receipt(db, FIELDS)
    assert result['found'] is False and result['state'] == 'absent'
    assert not db.insert_attempts and not db.storage.files


@pytest.mark.parametrize('status,submitted,zb', [('待审', True, None), ('已批准', True, 'ZB-001'),
                                               ('已驳回', False, None), ('已删除', False, None)])
def test_replay_reports_the_actual_lifecycle_without_reopening_or_approving(db, status, submitted, zb):
    result = submit(db)
    db.tables['subitem_application'][0].update(status=status, zb_code=zb)
    replay = submit(db)
    assert replay['application']['status'] == status and replay['submitted'] is submitted
    assert replay['application']['zb_code'] == zb and replay['reused']
    assert db.insert_attempts == 1


@pytest.mark.parametrize('update', [{'name': ''}, {'specification': ''}, {'apply_type': '批准'},
                                   {'category': 'unknown'}, {'request_key': '0' * 64}])
def test_invalid_or_changed_identity_does_not_write(db, update):
    with pytest.raises(api.ApplicationError):
        submit(db, **update)
    assert db.insert_attempts == 0 and not db.storage.files


@pytest.mark.parametrize('field', ['applicant', 'reviewer', 'status', 'roles', 'zb_code', 'files'])
def test_model_cannot_assign_identity_approval_or_artificial_files(db, field):
    with pytest.raises(api.ApplicationError):
        submit(db, **{field: 'forged'})
    assert db.insert_attempts == 0 and not db.storage.files


@pytest.mark.parametrize('change', [{'product_code': 'absent'}, {'source': {}},
                                   {'source': {**FIELDS['source'], 'surface': 'erp'}},
                                   {'source': {**FIELDS['source'], 'message_id': 'fake'}},
                                   {'source': {**FIELDS['source'], 'task_no': 'fake'}}])
def test_invalid_product_and_source_do_not_write(db, change):
    with pytest.raises(api.ApplicationError):
        submit(db, **change)
    assert not db.storage.files and db.insert_attempts == 0


@pytest.mark.parametrize('change', [{'active': False}, {'disabled': True}])
def test_disabled_or_inactive_product_cannot_receive_a_new_application(db, change):
    db.tables['md_product'][0].update(change)
    with pytest.raises(api.ApplicationError):
        submit(db)
    assert not db.insert_attempts


def test_old_same_name_requires_an_explicit_revision_difference_and_candidate_acknowledgment(db):
    old = {'id': str(uuid.uuid4()), 'name': FIELDS['name'], 'maker_part_no': FIELDS['maker_part_no'],
           'status': '已批准', 'zb_code': 'ZB-000037', 'note': '旧装配体45cm'}
    db.tables['subitem_application'].append(old)
    with pytest.raises(api.ApplicationError) as error:
        submit(db)
    assert error.value.status == 409 and error.value.details['requires_duplicate_review']
    candidates = error.value.details['candidates']
    assert not db.insert_attempts and not db.storage.files
    result = submit(db, acknowledge_candidate_ids=[c['candidate_id'] for c in candidates],
                    difference_note='旧档为45cm装配体；本次V2.0的35±1cm参考铝壳边缘，不是同一规格')
    assert result['application']['id'] != old['id'] and len(db.tables['subitem_application']) == 2
    assert db.tables['subitem_application'][0] == old


def test_existing_master_part_is_shown_without_modifying_or_reusing_it_as_new_material(db):
    db.tables['md_subitem'].append({'id': 'md-old', 'name': FIELDS['name'], 'zb_code': 'ZB-000037', 'active': True})
    with pytest.raises(api.ApplicationError) as error:
        submit(db)
    assert error.value.details['candidates'][0]['candidate_id'] == 'master:md-old'
    assert not db.insert_attempts and db.tables['md_subitem'][0]['zb_code'] == 'ZB-000037'


def test_concurrent_duplicate_primary_key_conflict_reads_the_one_persisted_application(db):
    db.before_insert = lambda rows, incoming: rows.append(deepcopy(incoming))
    result = submit(db)
    assert result['reused'] and len(db.tables['subitem_application']) == 1


def test_lost_write_response_reconciles_without_another_insert(db):
    db.lose_insert_response = True
    result = submit(db)
    assert result['verified'] and result['reused'] and db.insert_attempts == 1


def test_uncertain_write_reports_stable_keys_and_no_blind_second_insert(db):
    db.lose_insert_response = db.fail_read_after_insert = True
    with pytest.raises(api.ApplicationError) as error:
        submit(db)
    assert error.value.effect_state == 'unknown'
    assert error.value.details['request_key'] and error.value.details['application_id']
    assert db.insert_attempts == 1 and len(db.tables['subitem_application']) == 1
    db.fail_read_after_insert = False
    assert api.receipt(db, {'request_key': error.value.details['request_key']})['verified']


@pytest.mark.parametrize('attribute', ['fail_upload', 'fail_read', 'corrupt'])
def test_storage_failure_is_not_a_confirmed_application(db, attribute):
    setattr(db.storage, attribute, True)
    with pytest.raises(api.ApplicationError) as error:
        submit(db)
    assert error.value.effect_state == 'not_started' and not db.insert_attempts


def test_receipt_rejects_corrupt_evidence_but_keeps_the_original_application(db):
    result = submit(db)
    db.storage.corrupt = True
    with pytest.raises(api.ApplicationError):
        api.receipt(db, {'application_id': result['application']['id']})
    assert db.insert_attempts == 1 and len(db.tables['subitem_application']) == 1


def test_receipt_rejects_cross_application_storage_references_without_downloading_them(db):
    result = submit(db)
    db.tables['subitem_application'][0]['files'][0]['path'] = 'application/other/soai-source/' + 'a' * 32 + '.json'
    with pytest.raises(api.ApplicationError):
        api.receipt(db, {'application_id': result['application']['id']})


def test_receipt_rejects_manually_changed_display_specification_instead_of_claiming_the_old_specification(db):
    result = submit(db)
    db.tables['subitem_application'][0]['note'] = '人工变更为其它尺寸'
    with pytest.raises(api.ApplicationError, match='备注已变更'):
        api.receipt(db, {'application_id': result['application']['id']})
    assert db.insert_attempts == 1


def test_oversized_source_proof_is_rejected_before_storage_or_database_writes(db, monkeypatch):
    monkeypatch.setattr(api, 'MAX_PROOF_BYTES', 20)
    with pytest.raises(api.ApplicationError, match='超过文件上限'):
        submit(db)
    assert not db.storage.files and not db.insert_attempts


def test_erp_source_uses_a_trusted_session_reference(db):
    result = api.submit(db, {**FIELDS, 'source': {'surface': 'erp', 'session_id': 'trusted-session',
                                               'quote': '提交35±1cm新规格'}}, {**ACTOR, 'surface': 'erp'})
    assert result['source']['session_id'] == 'trusted-session'


@pytest.fixture
def endpoint(db, monkeypatch):
    monkeypatch.setenv('COO_KEY', 'service-secret')
    monkeypatch.setattr(api, '_sb', lambda: db)
    monkeypatch.setattr(role_api, 'authoritative_name', lambda email: ACTOR['name'] if email == ACTOR['email'] else '')
    monkeypatch.setattr(role_api, 'get_role', lambda _role: [])
    app = Flask(__name__)
    app.register_blueprint(api.subitem_ai_bp)
    headers = {'X-COO-Key': 'service-secret', 'X-Actor-Surface': 'feishu', 'X-Actor-Email': ACTOR['email']}
    return app.test_client(), headers, db


def test_staff_can_submit_pending_applications_without_holding_approval_roles(endpoint):
    client, headers, db = endpoint
    result = client.post('/api/erp/ai/subitem-applications', json=FIELDS, headers=headers)
    assert result.status_code == 200 and result.json['application']['applicant'] == ACTOR['email']
    key = result.json['request_key']
    read = client.get('/api/erp/ai/subitem-applications/receipt', query_string={'request_key': key}, headers=headers)
    assert read.status_code == 200 and read.json['application']['id'] == result.json['application']['id']


@pytest.mark.parametrize('headers', [{}, {'X-COO-Key': 'wrong'}, {'X-COO-Key': 'service-secret'},
    {'X-COO-Key': 'service-secret', 'X-Actor-Surface': 'system', 'X-Actor-Email': ACTOR['email']},
    {'X-COO-Key': 'service-secret', 'X-Actor-Surface': 'feishu', 'X-Actor-Email': 'unknown@example.invalid', 'X-Actor-Roles': 'admin'}])
def test_unverified_and_system_identities_cannot_submit(endpoint, headers):
    client, _headers, db = endpoint
    result = client.post('/api/erp/ai/subitem-applications', json=FIELDS, headers=headers)
    assert result.status_code in (401, 403) and result.json['effect_state'] == 'not_started'
    assert not db.insert_attempts and not db.storage.files


def test_options_are_read_only_and_do_not_claim_zb_assignment(endpoint):
    client, headers, db = endpoint
    response = client.get('/api/erp/ai/subitem-applications/options',
                          query_string={'product_code': FIELDS['product_code'], 'query': 'NTC'}, headers=headers)
    assert response.status_code == 200 and response.json['categories']
    assert response.json['zb_assigned_after_approval'] and not response.json['writes_approval']
    assert not db.insert_attempts and not db.storage.files


def test_three_routes_expose_and_validate_explicit_product_selection(endpoint):
    client, headers, db = endpoint
    db.tables['md_product'].append({'id': 'product-ti', 'part_no': FIELDS['product_code'],
                                    'name': '22kW变压器（东拓）', 'active': True, 'status': None})
    discovery = client.get('/api/erp/ai/subitem-applications/options',
                           query_string={'product_code': FIELDS['product_code']}, headers=headers)
    assert discovery.status_code == 200 and discovery.json['requires_product_selection']
    assert {r['id'] for r in discovery.json['product_candidates']} == {'product', 'product-ti'}
    for route in ('/api/erp/ai/subitem-applications', '/api/erp/ai/subitem-applications/receipt'):
        rejected = client.post(route, json=FIELDS, headers=headers)
        assert rejected.status_code == 409 and rejected.json['effect_state'] == 'not_started'
        assert rejected.json['requires_product_selection'] and len(rejected.json['product_candidates']) == 2
    selected = {**FIELDS, 'product_id': 'product'}
    created = client.post('/api/erp/ai/subitem-applications', json=selected, headers=headers)
    assert created.status_code == 200 and created.json['original_product_id'] == 'product'
    read = client.post('/api/erp/ai/subitem-applications/receipt', json=selected, headers=headers)
    assert read.status_code == 200 and read.json['requested_product_id'] == 'product'
    assert read.json['application']['id'] == created.json['application']['id'] and db.insert_attempts == 1


def test_forged_browser_actor_headers_without_service_key_cannot_read_receipts(endpoint):
    client, headers, _db = endpoint
    headers.pop('X-COO-Key')
    result = client.get('/api/erp/ai/subitem-applications/receipt', query_string=FIELDS, headers=headers)
    assert result.status_code == 401


def test_master_authority_failure_does_not_fall_back_to_a_different_database(db, monkeypatch):
    monkeypatch.setenv('MASTER_AUTHORITY', 'feishu')
    with pytest.raises(api.ApplicationError) as error:
        submit(db)
    assert error.value.status == 503 and not db.insert_attempts


@pytest.fixture
def attachment_http(monkeypatch):
    import tech_docs_api
    monkeypatch.setattr(tech_docs_api, '_feishu_token', lambda: 'fixture-token')
    message = {'message_id': 'om_pdf', 'chat_id': 'oc_real', 'msg_type': 'file',
               'body': {'content': json.dumps({'file_key': 'file_real', 'file_name': ATTACHMENT['file_name']})}}
    meta = Mock(status_code=200)
    meta.json.return_value = {'code': 0, 'data': {'items': [message]}}
    resource = Mock(status_code=200, headers={})
    resource.iter_content.return_value = [b'%PDF-original\x00bytes']
    resource.__enter__ = Mock(return_value=resource)
    resource.__exit__ = Mock(return_value=False)
    get = Mock(side_effect=[meta, resource])
    monkeypatch.setattr(api.requests, 'get', get)
    return get, message, resource, meta


def test_original_pdf_is_verified_archived_and_replay_does_not_download_or_upload_again(db, attachment_http):
    get, _message, _resource, _meta = attachment_http
    result = submit(db, attachments=[ATTACHMENT])
    assert result['attachment_count'] == 1 and result['attachments_verified'] is True
    row = result['application']
    entries = [entry for entry in row['files'] if entry['kind'] == api.ATTACHMENT_KIND]
    assert len(entries) == 1
    entry = entries[0]
    assert entry['doc_type'] == '图纸' and entry['title'] == ATTACHMENT['file_name']
    assert entry['source_message_id'] == 'om_pdf' and entry['source_chat_id'] == 'oc_real'
    assert db.storage.files[(api.BUCKET, entry['path'])] == b'%PDF-original\x00bytes'
    assert get.call_args_list[0].args[0] == api.FEISHU_BASE + '/im/v1/messages/om_pdf'
    assert get.call_args_list[1].args[0] == api.FEISHU_BASE + '/im/v1/messages/om_pdf/resources/file_real'
    assert all(call.kwargs['allow_redirects'] is False for call in get.call_args_list)
    stored_before = deepcopy(db.storage.files)
    replay = submit(db, attachments=[ATTACHMENT])
    assert replay['reused'] and replay['attachment_count'] == 1
    assert db.storage.files == stored_before and get.call_count == 2 and db.insert_attempts == 1


@pytest.mark.parametrize('mutation', [
    lambda message: message.update(chat_id='oc_other'),
    lambda message: message.update(message_id='om_other'),
    lambda message: message.update(deleted=True),
    lambda message: message['body'].update(content=json.dumps({'file_key': 'file_other', 'file_name': ATTACHMENT['file_name']})),
    lambda message: message['body'].update(content=json.dumps({'file_key': 'file_real', 'file_name': 'other.pdf'})),
])
def test_message_chat_resource_key_and_full_name_must_all_match(db, attachment_http, mutation):
    get, message, _resource, _meta = attachment_http
    mutation(message)
    with pytest.raises(api.ApplicationError):
        submit(db, attachments=[ATTACHMENT])
    assert get.call_count == 1 and not db.storage.files and not db.insert_attempts


def test_post_message_resource_is_resolved_from_actual_structured_content(db, attachment_http):
    _get, message, _resource, _meta = attachment_http
    message['msg_type'] = 'post'
    message['body']['content'] = json.dumps({'zh_cn': {'content': [[{
        'tag': 'file', 'file_key': 'file_real', 'file_name': ATTACHMENT['file_name']}]]}})
    assert submit(db, attachments=[ATTACHMENT])['attachments_verified']


@pytest.mark.parametrize('part', ['message', 'resource'])
def test_provider_redirects_are_rejected_without_following_external_locations(db, attachment_http, part):
    _get, _message, resource, meta = attachment_http
    (meta if part == 'message' else resource).status_code = 302
    with pytest.raises(api.ApplicationError):
        submit(db, attachments=[ATTACHMENT])
    assert not db.storage.files and not db.insert_attempts


@pytest.mark.parametrize('mode', ['declared_too_large', 'stream_too_large', 'empty', 'length_mismatch'])
def test_attachment_download_is_bounded_and_rejects_incomplete_content(db, attachment_http, monkeypatch, mode):
    _get, _message, resource, _meta = attachment_http
    monkeypatch.setenv('COO_ATTACHMENT_MAX_BYTES', '10')
    if mode == 'declared_too_large':
        resource.headers = {'Content-Length': '11'}
    elif mode == 'stream_too_large':
        resource.iter_content.return_value = [b'123456', b'78901']
    elif mode == 'empty':
        resource.iter_content.return_value = []
    else:
        resource.headers = {'Content-Length': '5'}
        resource.iter_content.return_value = [b'1234']
    with pytest.raises(api.ApplicationError):
        submit(db, attachments=[ATTACHMENT])
    assert not db.storage.files and not db.insert_attempts


@pytest.mark.parametrize('attachment', [
    {**ATTACHMENT, 'url': 'https://untrusted.invalid/file.pdf'},
    {**ATTACHMENT, 'file_key': 'https://untrusted.invalid/file.pdf'},
    {**ATTACHMENT, 'file_name': 'C:\\secret.pdf'},
    {**ATTACHMENT, 'doc_type': '其他'},
    {**ATTACHMENT, 'source_message_id': '../secret'},
])
def test_attachment_request_cannot_supply_urls_local_paths_or_unsupported_types(db, attachment_http, attachment):
    get, _message, _resource, _meta = attachment_http
    with pytest.raises(api.ApplicationError):
        submit(db, attachments=[attachment])
    assert not get.called and not db.storage.files and not db.insert_attempts


def test_duplicate_attachment_reference_is_rejected(db, attachment_http):
    get, _message, _resource, _meta = attachment_http
    with pytest.raises(api.ApplicationError):
        submit(db, attachments=[ATTACHMENT, ATTACHMENT])
    assert not get.called and not db.insert_attempts


def test_same_resource_cannot_be_uploaded_twice_under_different_document_types(db, attachment_http):
    get, _message, _resource, _meta = attachment_http
    with pytest.raises(api.ApplicationError):
        submit(db, attachments=[ATTACHMENT, {**ATTACHMENT, 'doc_type': 'DataSheet'}])
    assert not get.called and not db.insert_attempts


def test_existing_application_without_requested_original_returns_needs_attachment_without_new_upload(db, attachment_http):
    get, _message, _resource, _meta = attachment_http
    first = submit(db)
    files_before = deepcopy(db.storage.files)
    with pytest.raises(api.ApplicationError) as error:
        submit(db, attachments=[ATTACHMENT])
    assert error.value.status == 409 and error.value.details['needs_attachment'] is True
    assert error.value.details['application_id'] == first['application']['id']
    assert error.value.details['missing_attachments'] == [ATTACHMENT]
    assert not get.called and db.insert_attempts == 1 and db.storage.files == files_before


@pytest.mark.parametrize('change', ['remove', 'corrupt', 'storage_missing'])
def test_receipt_verifies_the_original_pdf_not_only_its_metadata(db, attachment_http, change):
    result = submit(db, attachments=[ATTACHMENT])
    current = db.tables['subitem_application'][0]
    file = next(f for f in current['files'] if f['kind'] == api.ATTACHMENT_KIND)
    if change == 'remove':
        current['files'].remove(file)
    elif change == 'storage_missing':
        del db.storage.files[(api.BUCKET, file['path'])]
    else:
        db.storage.files[(api.BUCKET, file['path'])] += b'changed'
    with pytest.raises(api.ApplicationError) as error:
        api.receipt(db, {'application_id': result['application']['id']})
    assert error.value.details['needs_attachment'] is True and db.insert_attempts == 1


def test_post_receipt_accepts_long_specification_without_query_url_or_business_writes(endpoint):
    client, headers, db = endpoint
    body = {**FIELDS, 'specification': '中文规格' * 1400}
    created = client.post('/api/erp/ai/subitem-applications', json=body, headers=headers)
    assert created.status_code == 200
    before = deepcopy(db.storage.files)
    lookup = {key: value for key, value in body.items() if key != 'source'}
    result = client.post('/api/erp/ai/subitem-applications/receipt', json=lookup, headers=headers)
    assert result.status_code == 200 and result.json['application']['id'] == created.json['application']['id']
    assert db.insert_attempts == 1 and db.storage.files == before
