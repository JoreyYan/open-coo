"""Offline business-data cutover with private files and atomic record batches.

All storage, RPC and network responses are local fixtures; no live ERP writes.
"""
import copy
import json
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_erp_local import (APP, BASE, NOW, PURCHASE, T_CUST, T_DELIV, T_INVD, T_ORDER,
                            T_PROD, T_PUR, T_WH, call, env, rows, turn_on)
import erp_local as L
import erp_local_model as M
import erp_local_files as F
import master_data as md


def test_native_master_reads_and_queries_never_request_feishu(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    monkeypatch.setattr(md, 'native_records', lambda tid, record_id=None: [
        {'id': 'recMnew', 'record_id': 'recMnew', 'fields': {'简称': '新客户'}}] if tid == T_CUST else [])
    out = call('post', f'{T_CUST}/records/search', {'filter': {'conjunction': 'and', 'conditions': [
        {'field_name': '简称', 'operator': 'is', 'value': ['新客户']}]}, 'field_names': ['简称']})
    assert out['data']['items'][0]['record_id'] == 'recMnew'
    assert call('get', f'{T_CUST}/records/recMnew')['data']['record']['fields'] == {'简称': '新客户'}
    assert call('post', f'{T_CUST}/records/batch_get', {'record_ids': ['recMnew']})['data']['records']
    assert call('post', f'{T_CUST}/records', {'fields': {'简称': '不得绕过'}})['code'] == M.E_UNSUPPORTED
    assert not env.fs.calls


def test_history_reads_require_active_registration_preserve_cancelled_and_exclude_deleted(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    env.sb.db['purchase_order'][0]['cancelled'] = True
    gone = next(r for r in env.sb.db['erp_record'] if r['table_id'] == T_PUR and r['record_id'] == 'rec2z')
    gone['deleted_at'] = '2026-11-10T00:00:00+00:00'
    items = call('get', f'{T_PUR}/records', params={'page_size': 500})['data']['items']
    assert {r['record_id'] for r in items} == {'rec27b', 'rec1a'}
    assert call('post', f'{T_PUR}/records/search', {'filter': {'conditions': [
        {'field_name': '订单号', 'operator': 'is', 'value': ['00000232-PO']}],
        'conjunction': 'and'}})['data']['total'] == 1
    env.sb.db['purchase_order'].append({'feishu_record_id': 'recUnregistered', 'raw': {'订单号': 'new'}})
    out = call('get', f'{T_PUR}/records')
    assert out['code'] == M.E_UNSUPPORTED and '清单' in out['msg']
    assert not env.fs.calls


def test_native_po_lookup_uses_existing_identity_but_history_http_list_does_not_duplicate_it(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    env.sb.db['erp_po'] = [{'id': 'poUUID', 'order_no': '00000999-PO', 'supplier_name': '实际供应商'}]
    env.sb.db['erp_po_item'] = [{'id': 'lineUUID', 'po_id': 'poUUID', 'line_no': 1,
        'item_name': '62.5kw磁芯', 'qty': 20, 'unit_price': 12.5, 'amount': 250, 'zb_code': 'ZB-001'}]
    native = next(r for r in env.eng.external.rows(T_PUR) if r['record_id'] == 'erp:00000999-PO')
    assert native['fields']['_erp_po_id'] == 'poUUID' and native['fields']['供应商'] == '实际供应商'
    warehouse = call('post', f'{T_WH}/records', {'fields': {'物料': ['sub1'],
        '关联采购订单': ['erp:00000999-PO']}})['data']['record']['fields']
    assert warehouse['入库单价'] == [{'text': '12.5', 'type': 'text'}]
    assert '00000999-PO' in warehouse['关联采购订单'][0]['text']
    assert all(not r['record_id'].startswith('erp:') for r in call('get', f'{T_PUR}/records')['data']['items'])
    assert not env.fs.calls


def test_history_wire_update_uses_explicit_service_and_never_transmits_to_feishu(env, monkeypatch):
    import purchase_history
    turn_on(monkeypatch, 'local')
    captured = []
    monkeypatch.setattr(purchase_history, 'update_record', lambda rid, fields, **kwargs:
        captured.append((rid, fields)) or {'id': rid, 'record_id': rid, 'fields': fields})
    assert call('put', f'{T_PUR}/records/rec27b', {'fields': {'交货日期': NOW}})['code'] == 0
    assert captured == [('rec27b', {'交货日期': NOW})]
    assert call('post', f'{T_PUR}/records', {'fields': {'订单号': '绕过审批'}})['code'] == M.E_UNSUPPORTED
    assert call('delete', f'{T_PUR}/records/rec27b')['code'] == M.E_UNSUPPORTED
    assert not env.fs.calls


def test_list_search_filter_sort_projection_pagination_and_empty_table_validation(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    out = call('post', f'{T_ORDER}/records/search', {'filter': {'conditions': [
        {'field_name': '下单日期', 'operator': 'unknown', 'value': ['x']}], 'conjunction': 'and'}})
    assert out['code'] == M.E_UNSUPPORTED
    call('post', f'{T_ORDER}/records/batch_create', {'records': [
        {'fields': {'下单日期': 'B', '下单数量（QTY）': 2}},
        {'fields': {'下单日期': 'A', '下单数量（QTY）': 3}}]})
    out = call('post', f'{T_ORDER}/records/search', {'filter': {'conditions': [
        {'field_name': '下单数量（QTY）', 'operator': 'isGreater', 'value': ['1']}], 'conjunction': 'and'},
        'sort': [{'field_name': '下单数量（QTY）', 'desc': True}], 'field_names': ['下单日期'], 'page_size': 1})
    assert out['data']['items'][0]['fields'] == {'下单日期': 'A'}
    assert out['data']['has_more'] is True and out['data']['total'] == 2
    assert not env.fs.calls


def test_legacy_and_native_private_files_work_offline_and_unknown_erp_file_is_explicit(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    env.sb.files[('feishu-mirror', 'legacy/original.pdf')] = b'%PDF-original'
    env.store.save_file({'file_token': 'boxLegacy', 'name': '原件.pdf', 'size': 13,
        'mime': 'application/pdf', 'bucket': 'feishu-mirror', 'storage_path': 'legacy/original.pdf'})
    extra = json.dumps({'bitablePerm': {'tableId': T_ORDER}})
    url = 'https://open.feishu.cn/open-apis/drive/v1/medias/boxLegacy/download'
    assert requests.get(url, params={'extra': extra}).content == b'%PDF-original'
    response = requests.get('https://open.feishu.cn/open-apis/drive/v1/medias/boxUnmigrated/download',
                            params={'extra': extra})
    assert response.status_code == 404 and '迁移' in response.json()['msg']
    native = F.save_attachment(env.store, 'new.pdf', b'%PDF-new', 'application/pdf')
    assert F.download_attachment(env.store, native['file_token'])[0] == b'%PDF-new'
    location = env.store.files([native['file_token']])[native['file_token']]
    env.sb.files[('erp-files', location['storage_path'])] = b'%PDF-bad'
    with pytest.raises(F.AttachmentError, match='完整性'):
        F.download_attachment(env.store, native['file_token'])
    assert not env.fs.calls


def test_attachment_public_bucket_or_upload_failure_creates_no_reference(env, monkeypatch):
    monkeypatch.setattr(env.sb.storage, 'get_bucket', lambda bucket: {'public': True})
    with pytest.raises(F.AttachmentError, match='私有'):
        F.save_attachment(env.store, 'x.pdf', b'%PDF', 'application/pdf')
    assert not env.sb.db.get('erp_file') and not env.sb.files
    monkeypatch.setattr(env.sb.storage, 'get_bucket', lambda bucket: {'public': False})
    monkeypatch.setattr(env.store, 'upload', lambda *args: (_ for _ in ()).throw(OSError('storage down')))
    with pytest.raises(OSError):
        F.save_attachment(env.store, 'x.pdf', b'%PDF', 'application/pdf')
    assert not env.sb.db.get('erp_file')


@pytest.mark.parametrize('failure', ['bucket', 'download', 'signed_url'])
def test_registered_legacy_file_without_extra_never_falls_back_after_storage_error(env, monkeypatch, failure):
    turn_on(monkeypatch, 'local')
    env.store.save_file({'file_token': 'boxOldERP', 'name': 'original.pdf', 'size': 4,
                        'mime': 'application/pdf', 'bucket': 'erp-files', 'storage_path': 'legacy/original.pdf'})
    def unavailable(*args, **kwargs):
        raise RuntimeError('private storage temporarily unavailable')
    if failure == 'bucket':
        monkeypatch.setattr(env.sb.storage, 'get_bucket', unavailable)
    else:
        monkeypatch.setattr(env.store, failure, unavailable)
    if failure == 'signed_url':
        response = requests.get('https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
                                params={'file_tokens': 'boxOldERP'})
    else:
        response = requests.get('https://open.feishu.cn/open-apis/drive/v1/medias/boxOldERP/download')
    assert response.status_code == 503 and response.json()['code'] == M.E_ATTACH
    assert not env.fs.calls


def test_missing_atomic_rpc_blocks_before_creating_rows_or_allocating_sequences(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    env.sb.atomic_missing = True
    response = requests.post(f'{BASE}/{T_INVD}/records', json={'fields': {'数量': 1}})
    assert response.status_code == 503 and 'erp_record_atomic.sql' in response.json()['msg']
    assert not rows(env, T_INVD) and not env.sb.db.get('erp_seq')


def test_atomic_conflict_reloads_and_keeps_another_fields_concurrent_change(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    rid = call('post', f'{T_ORDER}/records', {'fields': {'下单日期': 'original'}})['data']['record']['record_id']
    original_commit = env.store.atomic_apply
    calls = []
    def race(operation_id, changes):
        if changes and not calls:
            current = next(r for r in env.sb.db['erp_record'] if r['record_id'] == rid)
            current['fields']['下单日期'] = 'concurrent'
            current['last_modified_time'] += 1
            calls.append(operation_id)
            return False
        return original_commit(operation_id, changes)
    monkeypatch.setattr(env.store, 'atomic_apply', race)
    assert call('put', f'{T_ORDER}/records/{rid}', {'fields': {'已出数量': '7'}})['code'] == 0
    row = rows(env, T_ORDER)[rid]
    assert row['fields']['下单日期'] == 'concurrent' and row['fields']['已出数量'] == '7'
    assert row['last_modified_time'] > NOW + 1


def test_failed_reverse_link_batch_commits_no_forward_row(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    delivery = call('post', f'{T_DELIV}/records', {'fields': {'项次': '10'}})['data']['record']['record_id']
    original = copy.deepcopy(env.sb.db['erp_record'])
    monkeypatch.setattr(env.store, 'atomic_apply', lambda operation_id, changes: False)
    response = call('post', f'{T_INVD}/records/batch_create', {'records': [
        {'fields': {'数量': 1, '关联交付批次': [delivery]}}, {'fields': {'数量': 2}}]})
    assert response['code'] == 1254090
    assert env.sb.db['erp_record'] == original and not rows(env, T_INVD)


def test_concurrent_reverse_link_commit_is_preserved_when_transaction_retries(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    delivery = call('post', f'{T_DELIV}/records', {'fields': {'项次': '10'}})['data']['record']['record_id']
    invoices = call('post', f'{T_INVD}/records/batch_create', {'records': [
        {'fields': {'数量': 1}}, {'fields': {'数量': 2}}]})['data']['records']
    first, second = [row['record_id'] for row in invoices]
    original = env.store.atomic_apply
    injected = []
    def race(operation_id, changes):
        if changes and not injected:
            injected.append(True)
            env.eng.update(T_INVD, second, {'关联交付批次': [delivery]})
            return False
        return original(operation_id, changes)
    monkeypatch.setattr(env.store, 'atomic_apply', race)
    monkeypatch.setattr(env.store, 'patch', lambda *args: (_ for _ in ()).throw(AssertionError('non-atomic patch')))
    assert call('put', f'{T_INVD}/records/{first}', {'fields': {'关联交付批次': [delivery]}})['code'] == 0
    assert rows(env, T_DELIV)[delivery]['fields']['出货明细'] == [second, first]
    assert rows(env, T_INVD)[first]['fields']['关联交付批次'] == [delivery]
    assert rows(env, T_INVD)[second]['fields']['关联交付批次'] == [delivery]


def test_atomic_commit_retry_reuses_operation_without_duplicate_records(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    original = env.sb._atomic
    attempts = []
    def committed_but_reply_lost(args):
        result = original(args)
        if args['p_changes']:
            attempts.append(args['p_operation_id'])
            if len(attempts) == 1:
                raise requests.ConnectionError('reply lost after commit')
        return result
    monkeypatch.setattr(env.sb, '_atomic', committed_but_reply_lost)
    monkeypatch.setattr(L.fm.time, 'sleep', lambda *args: None)
    result = call('post', f'{T_ORDER}/records', {'fields': {'下单日期': 'one operation'}})
    assert result['code'] == 0 and len(rows(env, T_ORDER)) == 1
    assert len(attempts) == 2 and attempts[0] == attempts[1]


def test_select_and_date_lookup_projection_preserves_source_wire_types():
    selected = {'field_name': '到货状态', 'type': M.T_SELECT, 'property': {'options': [
        {'id': 'optArrival', 'name': '部分到货'}]}}
    assert M._combine(selected, ['部分到货']) == ['optArrival']
    assert M._combine({'field_name': '采购时间', 'type': 1001}, [NOW]) == [NOW]
    with pytest.raises(M.FieldError):
        M._combine(selected, ['未登记的新选项'])


def test_other_apps_and_messages_are_not_intercepted(env, monkeypatch):
    turn_on(monkeypatch, 'local')
    requests.post('https://open.feishu.cn/open-apis/im/v1/messages', json={'msg_type': 'text'})
    requests.get(BASE.replace(APP, 'otherApp') + f'/{T_ORDER}/records')
    assert len(env.fs.calls) == 2
