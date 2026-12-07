"""Master-data operations stay usable with every Feishu request unavailable."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import copy
import uuid
import sys

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.tests.test_md_write import env, md_mode, md_row  # noqa: E402, F401
import master_data as md
import md_model as mm
import md_write as mw


def test_all_six_native_creates_keep_links_and_do_not_contact_feishu(md_mode, monkeypatch):
    state = md_mode
    state.fs.fail = 'Feishu is unavailable'
    monkeypatch.setattr(md.fm, '_token', lambda: pytest.fail('native operation requested a Feishu token'))
    created = [
        mw.create('customer', {'short_name': 'Native customer'}),
        mw.create('address', {'customer_id': 'c1', 'consignee': 'Native receiver'}),
        mw.create('seller', {'short_name': 'Native seller'}),
        mw.create('supplier', {'name': 'Native supplier', 'category': 'PCB'}),
        mw.create('product', {'name': 'Native product', 'form': '变压器', 'winding': 'PCB磁件',
                              'customer_ids': ['c1'], 'register_date': '2026-11-10'}),
        mw.create('subitem', {'name': 'Native subitem', 'maker_ids': ['p1'], 'product_ids': ['pr1']},
                  allow_subitem=True),
    ]
    assert len({item['id'] for item in created}) == 6
    assert all(item['id'].startswith('recM') and item['row']['feishu_record_id'] is None for item in created)
    assert not state.fs.calls and not state.sb.db.get('md_outbox')
    assert created[0]['row']['code'] == 'CUS-003'
    assert created[4]['row']['part_no'] == 'ZZ-T260002A'
    assert created[5]['row']['zb_code'] == 'ZB-000003'
    subitem = md.native_records(mm.TABLE_ID['子件建档'], created[5]['id'])[0]['fields']
    assert subitem['生产厂商list'][0]['record_ids'] == ['p1']
    assert subitem['关联产品'][0]['record_ids'] == ['pr1']
    assert subitem['关联产品'][0]['text_arr'] == ['谐振电源']


def test_native_reads_do_not_depend_on_mirror_even_for_empty_or_missing_records(md_mode, monkeypatch):
    state = md_mode
    original_table = state.sb.table

    def table(name):
        assert not name.startswith('feishu_'), 'native reader consulted the old mirror'
        return original_table(name)

    monkeypatch.setattr(state.sb, 'table', table)
    monkeypatch.setattr(md.fm, '_token', lambda: pytest.fail('native operation requested a Feishu token'))
    monkeypatch.setenv('MASTER_READ', 'feishu')
    monkeypatch.setenv('MASTER_SOURCE', 'mirror')
    tid = mm.TABLE_ID['供应商建档']
    fallback = lambda: pytest.fail('native read fell back to Feishu')
    assert md.mode() == 'supabase' and md.source() == 'md'
    assert len(md.list_records(tid, fallback)) == 2
    assert md.get_record(tid, 'not-there', fallback) is None
    state.sb.db['md_supplier'] = []
    assert md.list_records(tid, fallback) == []
    assert md.refresh(tid, 'p1') == 'native'
    md.refresh_async(tid, 'p1')


def test_native_storage_error_is_not_hidden_by_a_remote_fallback(md_mode):
    state = md_mode
    state.sb.missing.add('md_supplier')
    with pytest.raises(RuntimeError, match='md_supplier'):
        md.list_records(mm.TABLE_ID['供应商建档'], lambda: pytest.fail('must fail locally'))


def test_native_atomic_counter_advances_above_inactive_imports_without_reusing_numbers(md_mode):
    state = md_mode
    state.sb.db['md_product'].append({'id': 'retired', 'serial_no': 5000, 'active': False})
    state.sb.db['erp_seq'] = [{'table_id': mm.TABLE_ID['产品型号'], 'field_name': 'serial_no', 'last_value': 1}]
    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda _: mw._next_native_number(state.sb, '产品型号'), range(32)))
    assert len(set(values)) == 32
    assert min(values) == 5001 and max(values) == 5032
    assert state.sb.db['erp_seq'][0]['last_value'] == 5032


def test_native_number_failure_does_not_create_a_record_or_try_feishu(md_mode, monkeypatch):
    state = md_mode
    before = len(state.sb.db['md_customer'])

    original_rpc = state.sb.rpc

    def unavailable(name, params):
        if name == 'erp_next_seq':
            raise RuntimeError('erp_next_seq unavailable')
        return original_rpc(name, params)

    monkeypatch.setattr(state.sb, 'rpc', unavailable)
    with pytest.raises(mw.MdWriteError, match='发号失败') as failure:
        mw.create('customer', {'short_name': 'Numbering failed'})
    assert failure.value.status == 503
    assert len(state.sb.db['md_customer']) == before and not state.fs.calls


def test_native_update_does_not_require_the_old_outbox(md_mode):
    state = md_mode
    state.sb.missing.add('md_outbox')
    mw.update('customer', 'c1', {'full_name': 'Native full name'})
    assert md_row(state, '客户列表', 'c1')['full_name'] == 'Native full name'
    assert not state.fs.calls


def test_native_status_does_not_require_mirror_runs_or_outbox(md_mode, monkeypatch):
    state = md_mode
    state.sb.missing.update({'feishu_mirror_run', 'feishu_mirror', 'md_outbox'})
    app = Flask(__name__)
    app.register_blueprint(md.master_bp)
    result = app.test_client().get('/api/erp/master-data/status').json
    assert result['success'] is True and result['authority'] == 'md'
    assert result['tables']['客户列表']['record_count'] == 2
    assert result['writes']['replication'] == 'disabled'


def test_native_writes_do_not_refresh_frozen_mirrors(md_mode, monkeypatch):
    import erp_local
    refreshed = []
    monkeypatch.setattr(md.fm, 'refresh_soon', lambda *names: refreshed.extend(names))
    monkeypatch.setattr(erp_local, 'is_local', lambda table: table not in md.TABLES)

    @md.writes_tables('订单', '客户列表', '仓库')
    def save():
        return {'success': True}

    save()
    assert refreshed == []


def test_local_purchase_get_is_not_intercepted_by_the_old_raw_copy(md_mode, monkeypatch):
    import erp_local
    monkeypatch.setenv('FEISHU_TABLES_READ', 'mirror')
    monkeypatch.setattr(erp_local, 'mode', lambda: 'local')
    app = Flask(__name__)
    with app.test_request_context(method='GET'):
        assert md._use_copy(md.PURCHASE_TABLE) is False


def test_native_address_defaults_is_default_to_false(md_mode):
    result = mw.create('address', {'customer_id': 'c1'})
    assert result['row']['is_default'] is False


def test_native_audit_failure_rolls_back_business_and_supplier_projection(md_mode):
    state = md_mode
    state.sb.db.setdefault('md_change_log', [])
    before = copy.deepcopy(state.sb.db)
    state.sb.fail[('md_change_log', 'insert')] = 'audit storage failed'
    with pytest.raises(mw.MdWriteError, match='结果尚未确认'):
        mw.create('supplier', {'name': 'Atomic supplier', 'contact': 'New contact'})
    assert state.sb.db == before
    assert not state.fs.calls


def test_native_update_uses_database_cas_and_keeps_the_other_writers_value(md_mode):
    state = md_mode

    def concurrent_write():
        md_row(state, '客户列表', 'c1').update(full_name='Other writer', updated_at='new-version')

    state.sb.before_md_commit = concurrent_write
    before_logs = copy.deepcopy(state.sb.db.get('md_change_log', []))
    with pytest.raises(mw.MdWriteError, match='其他操作修改') as failure:
        mw.update('customer', 'c1', {'full_name': 'Stale request'})
    assert failure.value.status == 409
    assert md_row(state, '客户列表', 'c1')['full_name'] == 'Other writer'
    assert state.sb.db.get('md_change_log', []) == before_logs


def test_native_create_replay_does_not_allocate_or_duplicate_and_rejects_changed_intent(md_mode):
    state = md_mode
    operation = str(uuid.uuid4())
    first = mw.create('customer', {'short_name': 'Replay customer'}, operation_id=operation)
    counter = copy.deepcopy(state.sb.db['erp_seq'])
    again = mw.create('customer', {'short_name': 'Replay customer'}, operation_id=operation)
    assert again['id'] == first['id'] and again['reused'] is True
    assert state.sb.db['erp_seq'] == counter
    receipts = [r for r in state.sb.db['md_change_log'] if r.get('operation_id') == operation]
    assert len(receipts) == 1 and receipts[0]['record_id'] == first['id']
    with pytest.raises(mw.MdWriteError, match='不能用于不同请求'):
        mw.create('customer', {'short_name': 'Different customer'}, operation_id=operation)
    assert state.sb.db['erp_seq'] == counter


def test_native_lost_transport_after_commit_replays_one_transaction(md_mode, monkeypatch):
    state = md_mode
    original = state.sb.rpc
    attempts = []

    def rpc(name, params):
        call = original(name, params)
        if name != mw.NATIVE_RPC or params['p_action'] == 'probe':
            return call

        def execute():
            result = call.execute()
            attempts.append(copy.deepcopy(params))
            if len(attempts) == 1:
                raise OSError('connection lost after commit')
            return result
        from types import SimpleNamespace
        return SimpleNamespace(execute=execute)

    monkeypatch.setattr(state.sb, 'rpc', rpc)
    result = mw.create('seller', {'short_name': 'Lost response'})
    assert result['reused'] is True and attempts[0] == attempts[1]
    assert len([r for r in state.sb.db['md_seller'] if r['id'] == result['id']]) == 1
    assert len(state.sb.db['md_change_log']) == 1


@pytest.mark.parametrize('disabled', [True, False])
def test_native_disable_is_atomic_and_invalidates_cached_picker_state(md_mode, monkeypatch, disabled):
    state = md_mode
    md_row(state, '客户列表', 'c1')['disabled'] = not disabled
    invalidated = []
    monkeypatch.setattr(md, 'forget_disabled', lambda tid: invalidated.append(tid))
    state.sb.fail[('md_change_log', 'insert')] = 'audit failed'
    with pytest.raises(mw.MdWriteError):
        mw.set_disabled('customer', 'c1', disabled, actor='owner@example.com', reason='Review')
    assert md_row(state, '客户列表', 'c1')['disabled'] is not disabled
    assert invalidated == []
    state.sb.fail.clear()
    result = mw.set_disabled('customer', 'c1', disabled, actor='owner@example.com', reason='Review')
    assert result['row']['disabled'] is disabled
    assert invalidated == [mm.TABLE_ID['客户列表']]
    assert state.sb.db['md_change_log'][-1]['actor'] == 'owner@example.com'


@pytest.mark.parametrize('action', ['update', 'disable'])
def test_native_noop_has_an_idempotent_receipt_and_cannot_override_a_later_request(md_mode, action):
    state = md_mode
    operation = str(uuid.uuid4())
    if action == 'update':
        original = md_row(state, '客户列表', 'c1')['full_name']
        first = mw.update('customer', 'c1', {'full_name': original}, operation_id=operation)
        mw.update('customer', 'c1', {'full_name': 'Later value'})
        replay = mw.update('customer', 'c1', {'full_name': original}, operation_id=operation)
        assert md_row(state, '客户列表', 'c1')['full_name'] == 'Later value'
    else:
        first = mw.set_disabled('customer', 'c1', False, operation_id=operation)
        mw.set_disabled('customer', 'c1', True)
        replay = mw.set_disabled('customer', 'c1', False, operation_id=operation)
        assert md_row(state, '客户列表', 'c1')['disabled'] is True
    assert first['changed'] == {} and replay['reused'] is True
    assert len([r for r in state.sb.db['md_change_log'] if r.get('operation_id') == operation]) == 1
