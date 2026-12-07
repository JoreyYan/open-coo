"""Pending lots follow current standards without losing prior inspection evidence."""
import copy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iqc_evidence import inspection_item_state
from iqc_standard_snapshot import conditional_update, fingerprint, merge_pending_standard, update_info


ITEM = {'category': '电气', 'item': '电感', 'pin': 'PIN2—PIN3', 'unit': 'uH',
        'condition': '200kHz 1V', 'nominal': '10', 'tol_type': '±值', 'tol_val': '1',
        'lower': 9.0, 'upper': 11.0, 'vl': 'II', 'judge': '计量', 'note': ''}
PLAN = {'II|计量': {'n': 2, 'k': 1.0}, 'II|计数': {'n': 2}}


def lot(checks=None, **changes):
    return {'id': 'iqc-fixture', 'status': '待检', 'standard_version': '1.3',
            'checks': copy.deepcopy(checks if checks is not None else
                                    [{**ITEM, 'samples': ['10', '10.5'], 'pass': True, 'src_key': 'Lx_2-3(uH)'}]),
            'sampling': copy.deepcopy(PLAN), 'spec_refs': ['SOAI-QS-001'], **changes}


def latest(items=None, **changes):
    return {'standard_version': '1.3', 'checks': copy.deepcopy(items if items is not None else [ITEM]),
            'sampling': copy.deepcopy(PLAN), 'spec_refs': ['SOAI-QS-001'], **changes}


def apply(row, standard):
    result = merge_pending_standard(row, standard)
    return result, {**copy.deepcopy(row), **result['patch']}


def test_same_version_alignment_removes_area_adds_items_and_preserves_measured_checks():
    area = {**ITEM, 'item': '单匝截面积', 'unit': 'mm²', 'samples': [], 'pass': None}
    measured = lot()['checks'][0]
    row = lot([measured, area])
    target = latest([ITEM, {**ITEM, 'item': '原副边匝比'}, {**ITEM, 'item': '原边谐振电容'}])
    result, updated = apply(row, target)
    assert result['changed']
    assert updated['checks'][0] == measured
    assert [item['item'] for item in updated['checks']] == ['电感', '原副边匝比', '原边谐振电容']
    assert all(item['samples'] == [] and item['pass'] is None for item in updated['checks'][1:])
    assert result['summary']['counts'] == {'preserved': 1, 'added': 2, 'removed': 1, 'recalculated': 0, 'reset': 0}
    assert result['summary']['before_snapshot']['checks'][1] == area
    assert fingerprint(updated) == fingerprint(target)


def test_removed_measured_or_failed_item_is_kept_in_complete_before_snapshot():
    old = {**ITEM, 'item': '删除项目', 'samples': ['0', '8'], 'pass': False,
           'source_manifest': {'path': 'immutable/source.json', 'sha256': 'original'}, 'evidence_note': '原始记录'}
    row = lot([old])
    result, updated = apply(row, latest())
    assert result['summary']['before_snapshot']['checks'] == [old]
    assert updated['checks'][0]['samples'] == []
    assert 'source_manifest' not in updated['checks'][0]
    assert result['summary']['counts']['removed'] == 1


def test_inputs_and_returned_archive_do_not_share_mutable_evidence():
    row, target = lot(), latest([ITEM, {**ITEM, 'item': '新增'}])
    before, before_target = copy.deepcopy(row), copy.deepcopy(target)
    result = merge_pending_standard(row, target)
    result['patch']['checks'][0]['samples'].append('999')
    result['summary']['before_snapshot']['checks'][0]['samples'].append('888')
    assert row == before
    assert target == before_target


def test_current_definition_is_idempotent_even_with_measurements_and_a_manifest():
    row = lot()
    row['checks'][0].update(source_manifest={'path': 'original.json'}, source_type='pdtest')
    assert merge_pending_standard(row, latest()) == {'changed': False, 'patch': {}, 'summary': {}}


def test_repeat_alignment_does_not_create_another_migration_history():
    result, updated = apply(lot(), latest([ITEM, {**ITEM, 'item': '新增'}]))
    assert result['changed']
    assert merge_pending_standard(updated, latest([ITEM, {**ITEM, 'item': '新增'}]))['changed'] is False


def test_version_and_spec_references_alone_keep_measurement_and_source_evidence():
    row = lot()
    row['checks'][0].update(source_manifest={'path': 'original.json'}, source_type='pdtest',
                            evidence_status='measured', source_records=[{'run': 'original'}])
    result, updated = apply(row, latest(standard_version='1.4', spec_refs=['SOAI-QS-002']))
    assert updated['checks'] == row['checks']
    assert result['summary']['counts']['preserved'] == 1


def test_reordering_uses_full_item_identity_without_reassigning_samples():
    first = {**ITEM, 'samples': ['10', '10.5'], 'pass': True}
    second = {**ITEM, 'pin': 'PIN6—PIN5', 'samples': ['20', '20.5'], 'pass': False}
    result, updated = apply(lot([first, second]), latest([{**ITEM, 'pin': 'PIN6—PIN5'}, ITEM]))
    assert updated['checks'] == [second, first]
    assert [item['before_index'] for item in result['summary']['items']] == [1, 0]


@pytest.mark.parametrize('side', ['old', 'new'])
def test_duplicate_identity_is_rejected_instead_of_guessing_measurement_ownership(side):
    row, target = lot(), latest(standard_version='1.4')
    (row if side == 'old' else target)['checks'].append(copy.deepcopy(ITEM))
    with pytest.raises(ValueError, match='重复'):
        merge_pending_standard(row, target)


@pytest.mark.parametrize('status', ['已完成', '已入库', '作废'])
def test_completed_or_closed_lots_are_not_rewritten(status):
    with pytest.raises(ValueError, match='只有待检'):
        merge_pending_standard(lot(status=status), latest(standard_version='1.4'))


@pytest.mark.parametrize('limit,expected', [(10.25, False), (12, True)])
def test_changed_numeric_limits_recalculate_compatible_measurements(limit, expected):
    row = lot()
    row['checks'][0]['pass'] = not expected
    result, updated = apply(row, latest([{**ITEM, 'upper': limit}]))
    assert updated['checks'][0]['samples'] == ['10', '10.5']
    assert updated['checks'][0]['src_key'] == 'Lx_2-3(uH)'
    assert updated['checks'][0]['pass'] is expected
    assert result['summary']['counts']['recalculated'] == 1


@pytest.mark.parametrize('samples', [[], ['10'], ['10', ''], ['10', 'nan'], ['10', 'inf'], ['10', True]])
def test_changed_specs_cannot_produce_pass_from_incomplete_or_invalid_samples(samples):
    row = lot([{**ITEM, 'samples': samples, 'pass': True}])
    _, updated = apply(row, latest([{**ITEM, 'upper': 12}]))
    assert updated['checks'][0]['pass'] is None


@pytest.mark.parametrize('limits', [{'lower': None, 'upper': None}, {'lower': 12, 'upper': 11},
                                   {'lower': float('nan'), 'upper': 11}])
def test_invalid_new_limits_never_retain_a_previous_pass(limits):
    _, updated = apply(lot(), latest([{**ITEM, **limits}]))
    assert updated['checks'][0]['pass'] is None


def test_increased_sampling_retains_values_but_requires_remaining_samples():
    target = latest(sampling={**PLAN, 'II|计量': {'n': 3, 'k': 1.2}})
    _, updated = apply(lot(), target)
    assert updated['checks'][0]['samples'] == ['10', '10.5']
    assert updated['checks'][0]['pass'] is None
    assert inspection_item_state(updated['checks'][0], updated['sampling']) == '待补实测'


@pytest.mark.parametrize('field,value', [('condition', '100kHz 1V'), ('unit', 'mH'), ('judge', '计数'),
                                       ('standard', '新判定依据'), ('note', '安装电容板后测量')])
def test_changed_measurement_conditions_archive_old_values_and_require_new_evidence(field, value):
    row = lot()
    result, updated = apply(row, latest([{**ITEM, field: value}]))
    assert updated['checks'][0]['samples'] == []
    assert updated['checks'][0]['pass'] is None
    assert 'src_key' not in updated['checks'][0]
    assert result['summary']['before_snapshot']['checks'] == row['checks']
    assert result['summary']['counts']['reset'] == 1


def test_changed_pin_is_a_new_identity_and_cannot_inherit_samples():
    result, updated = apply(lot(), latest([{**ITEM, 'pin': 'PIN6—PIN5'}]))
    assert updated['checks'][0]['samples'] == []
    assert result['summary']['counts']['added'] == result['summary']['counts']['removed'] == 1


def test_visual_criteria_change_does_not_preserve_a_manual_pass():
    item = {**ITEM, 'category': '外观', 'item': '表面', 'tol_type': '目视', 'samples': [], 'pass': True}
    _, updated = apply(lot([item]), latest([{**item, 'nominal': '新的目视要求'}]))
    assert updated['checks'][0]['pass'] is None


@pytest.mark.parametrize('status', ['not_applicable', 'historical_confirmation', 'supplier_report'])
def test_changed_spec_does_not_turn_old_exemption_or_supplier_evidence_into_pass(status):
    row = lot()
    row['checks'][0].update(evidence_status=status, evidence_note='原依据', **{'pass': True})
    _, updated = apply(row, latest([{**ITEM, 'upper': 12}]))
    assert updated['checks'][0]['samples'] == []
    assert updated['checks'][0]['pass'] is None
    assert 'evidence_status' not in updated['checks'][0]


def test_new_limits_can_resolve_pending_spec_only_with_real_complete_measurements():
    row = lot()
    row['checks'][0].update(lower=None, upper=None, evidence_status='pending_spec', evidence_note='待补')
    _, updated = apply(row, latest())
    assert updated['checks'][0]['pass'] is True
    assert 'evidence_status' not in updated['checks'][0]


@pytest.mark.parametrize('samples,expected', [(['OK', 'PASS'], True), (['OK', 'NG'], False), (['OK', ''], None)])
def test_counting_samples_are_recalculated_when_only_the_sampling_rule_changes(samples, expected):
    item = {**ITEM, 'judge': '计数', 'samples': samples, 'pass': True}
    target = latest([{**ITEM, 'judge': '计数'}], sampling={**PLAN, 'II|计数': {'n': 2, 'full': True}})
    _, updated = apply(lot([item]), target)
    assert updated['checks'][0]['pass'] is expected


def test_counting_acceptance_criteria_change_requires_new_verdict_samples():
    item = {**ITEM, 'judge': '计数', 'samples': ['PASS', 'PASS'], 'pass': True}
    _, updated = apply(lot([item]), latest([{**ITEM, 'judge': '计数', 'nominal': '新判定标准'}]))
    assert updated['checks'][0]['samples'] == []
    assert inspection_item_state(updated['checks'][0], updated['sampling']) == '待补实测'


def test_sampling_change_cannot_erase_an_existing_explicit_counting_failure():
    item = {**ITEM, 'judge': '计数', 'samples': ['PASS', 'PASS'], 'pass': False}
    target = latest([{**ITEM, 'judge': '计数'}], sampling={**PLAN, 'II|计数': {'n': 2, 'full': True}})
    _, updated = apply(lot([item]), target)
    assert updated['checks'][0]['pass'] is False
    assert inspection_item_state(updated['checks'][0], updated['sampling']) == 'FAIL'


@pytest.mark.parametrize('checks', [{'item': 'bad'}, ['bad'], [{'item': ''}], [{'item': 'bad', 'pin': []}]])
def test_invalid_item_lists_fail_before_creating_a_migration(checks):
    with pytest.raises(ValueError, match='检验项目'):
        merge_pending_standard(lot(), latest(checks, standard_version='1.4'))


def test_pd_unchanged_item_keeps_manifest_when_an_unrelated_item_is_deleted():
    pd = {**ITEM, 'item': 'PD', 'samples': ['3', '4'], 'pass': True,
          'source_manifest': {'path': 'immutable/pd.json'}, 'source_type': 'pdtest', 'evidence_status': 'measured'}
    _, updated = apply(lot([ITEM, pd]), latest([{**ITEM, 'item': 'PD'}]))
    assert updated['checks'] == [pd]


def test_pd_definition_change_archives_the_manifest_and_requires_reimport():
    pd = {**ITEM, 'item': 'PD', 'samples': ['3', '4'], 'pass': True,
          'source_manifest': {'path': 'immutable/pd.json'}, 'source_type': 'pdtest', 'evidence_status': 'measured'}
    result, updated = apply(lot([pd]), latest([{**ITEM, 'item': 'PD', 'upper': 12}]))
    assert updated['checks'][0]['samples'] == []
    assert 'source_manifest' not in updated['checks'][0]
    assert result['summary']['before_snapshot']['checks'][0]['source_manifest'] == pd['source_manifest']


def test_new_standard_never_injects_template_measurements_or_verdicts():
    target = latest([{**ITEM, 'item': '新增', 'samples': ['10', '10'], 'pass': True,
                     'source_manifest': {'path': 'not-real'}}])
    _, updated = apply(lot(), target)
    assert updated['checks'][0]['samples'] == []
    assert updated['checks'][0]['pass'] is None
    assert 'source_manifest' not in updated['checks'][0]


def test_current_standard_can_align_a_pending_lot_with_saved_evidence():
    info = update_info(lot(), latest([{**ITEM, 'upper': 12}]))
    assert info['changed'] and info['has_evidence'] and info['can_reapply']


class AtomicRpc:
    """A body-only row comparison; table updates would fail this fixture."""
    def __init__(self, row):
        self.row, self.calls = copy.deepcopy(row), []
        self.before_update = None

    def table(self, _):
        raise AssertionError('CAS must use the RPC body, not URL filters')

    def rpc(self, name, params):
        assert name == 'iqc_update_if_unchanged'
        self.calls.append(copy.deepcopy(params))
        owner = self

        class Call:
            def execute(self):
                if owner.before_update:
                    owner.before_update(owner.row)
                expected = params['p_expected']
                if owner.row['id'] != params['p_id'] or any(owner.row.get(key) != value for key, value in expected.items()):
                    data = []
                else:
                    owner.row.update(copy.deepcopy(params['p_changes']))
                    data = [copy.deepcopy(owner.row)]
                return type('Result', (), {'data': data})()
        return Call()


def test_large_inspection_cas_uses_native_json_in_rpc_body():
    row = lot([{**ITEM, 'item': f'检验{index}', 'samples': [str(index + sample / 100) for sample in range(400)],
                'pass': True} for index in range(19)], files=[{'file_url': 'immutable.json'}],
              accepted_qty=0, rejected_qty=None, completed_at=None, note='原始记录', photos=[])
    row['unrelated'] = 'not a comparison field'
    db = AtomicRpc(row)
    checks = copy.deepcopy(row['checks'])
    checks[0]['samples'].append('8.5')
    updated = conditional_update(db, row, {'checks': checks})
    assert updated['checks'] == checks
    payload = db.calls[0]
    assert len(json.dumps(payload, ensure_ascii=False).encode('utf-8')) > 28000
    assert payload['p_expected']['checks'] == row['checks']
    assert isinstance(payload['p_expected']['checks'], list)
    assert isinstance(payload['p_expected']['sampling'], dict)
    assert payload['p_expected']['spec_refs'] == ['SOAI-QS-001']
    assert payload['p_expected']['accepted_qty'] == 0
    assert payload['p_expected']['rejected_qty'] is None
    assert payload['p_expected']['checks'][0]['pass'] is True
    assert 'unrelated' not in payload['p_expected']


@pytest.mark.parametrize('field,value', [('status', '已完成'), ('checks', [{**ITEM, 'samples': ['12']}]),
                                       ('files', [{'file_url': 'concurrent.pdf'}]), ('qty', 99),
                                       ('accepted_qty', 0), ('note', '另一个操作'), ('sampling', {})])
def test_rpc_conflict_preserves_concurrent_row_changes(field, value):
    row = lot(files=[], qty=36, accepted_qty=None, note='')
    db = AtomicRpc(row)
    db.before_update = lambda actual: actual.update({field: copy.deepcopy(value)})
    assert conditional_update(db, row, {'note': 'stale overwrite'}) is None
    assert db.row[field] == value
    if field != 'note':
        assert db.row['note'] == ''


def test_rpc_expected_captures_every_present_guard_field_without_stringifying_arrays():
    row = lot(material_code='ZB-TEST', result=None, inspector=None, completed_at=None,
              accepted_qty=0, rejected_qty=0, photos=[], files=[], issue_no=None, note='', qty=36)
    db = AtomicRpc(row)
    assert conditional_update(db, row, {'note': 'updated'})['note'] == 'updated'
    assert set(db.calls[0]['p_expected']) == set(row) - {'id'}
    assert db.calls[0]['p_changes'] == {'note': 'updated'}


@pytest.mark.parametrize('missing', ['id', 'status', 'checks'])
def test_rpc_requires_identity_status_and_checks_before_any_request(missing):
    row = lot()
    del row[missing]
    db = AtomicRpc(lot())
    with pytest.raises(ValueError, match='并发校验缺少'):
        conditional_update(db, row, {'note': 'not written'})
    assert db.calls == []


@pytest.mark.parametrize('changes', [{}, {'id': 'another'}, {'unknown': 'ignored'}])
def test_rpc_rejects_empty_or_unrecognized_patch_fields(changes):
    db = AtomicRpc(lot())
    with pytest.raises(ValueError, match='更新字段无效'):
        conditional_update(db, lot(), changes)
    assert db.calls == []


def test_missing_rpc_is_not_replaced_by_an_unsafe_url_or_table_update():
    class Missing(AtomicRpc):
        def rpc(self, name, params):
            raise RuntimeError('PGRST202 function unavailable')
    db = Missing(lot())
    with pytest.raises(RuntimeError, match='PGRST202'):
        conditional_update(db, lot(), {'note': 'not written'})
    assert db.row == lot()
