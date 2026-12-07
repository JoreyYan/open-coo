"""IQC standard snapshots, evidence protection and conditional row updates."""
import hashlib
import json
import math
from copy import deepcopy

from iqc_evidence import counting_sample_verdict


DEFINITION_FIELDS = (
    'category', 'item', 'standard', 'unit', 'condition', 'pin', 'nominal',
    'tol_type', 'tol_val', 'lower', 'upper', 'vl', 'judge', 'note',
)
_GUARD_FIELDS = (
    'status', 'checks', 'standard_version', 'sampling', 'spec_refs', 'qty',
    'material_code', 'result', 'inspector', 'completed_at', 'accepted_qty',
    'rejected_qty', 'photos', 'files', 'issue_no', 'note',
)


def definitions(checks):
    """Return ordered specification fields, excluding measurements and verdicts."""
    return [{key: item.get(key) for key in DEFINITION_FIELDS} for item in checks or []]


def fingerprint(snapshot):
    """Hash the stored criteria and sampling plan without including evidence."""
    payload = {
        'version': snapshot.get('standard_version') or '',
        'items': definitions(snapshot.get('checks')),
        'sampling': snapshot.get('sampling') or {},
        'spec_refs': snapshot.get('spec_refs') or [],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _entered(value):
    """Treat zero and explicit false as entered values while ignoring blank cells."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return any(_entered(v) for v in (value.values() if isinstance(value, dict) else value))
    return True


def has_evidence(inspection):
    """Protect entered inspection results, attachments and explicit evidence states."""
    for field in ('result', 'inspector', 'completed_at', 'accepted_qty', 'rejected_qty', 'photos', 'files'):
        if _entered(inspection.get(field)):
            return True
    for item in inspection.get('checks') or []:
        if any(_entered(item.get(key)) for key in ('samples', 'value', 'pass', 'evidence_status', 'evidence_note', 'src_key')):
            return True
    return False


def update_info(inspection, latest_snapshot):
    """Describe the latest standard without changing an inspection's historical snapshot."""
    current = fingerprint(inspection)
    latest = fingerprint(latest_snapshot) if latest_snapshot else None
    changed = latest is not None and current != latest
    evidence = has_evidence(inspection)
    return {
        'current': inspection.get('standard_version'),
        'latest': latest_snapshot.get('standard_version') if latest_snapshot else None,
        'changed': changed,
        'can_reapply': bool(changed and inspection.get('status') == '待检'),
        'fingerprint': current,
        'latest_fingerprint': latest,
        'has_evidence': evidence,
    }


def _item_identity(item):
    return tuple('' if item.get(key) is None else item[key] for key in ('category', 'item', 'pin'))


def _unique_items(checks, label):
    if not isinstance(checks, list) or any(not isinstance(item, dict) for item in checks):
        raise ValueError(label + '检验项目格式无效，未对齐标准')
    indexed = {}
    for index, item in enumerate(checks):
        key = _item_identity(item)
        if any(not isinstance(value, str) for value in key) or not key[1].strip():
            raise ValueError(label + '检验项目身份不完整，未对齐标准')
        if key in indexed:
            raise ValueError(label + '存在重复的类别、检验项目和测试端，须核对后再对齐标准')
        indexed[key] = (index, item)
    return indexed


def _definition(item):
    return {key: deepcopy(item[key]) for key in DEFINITION_FIELDS if key in item}


def _empty_check(item):
    return {**_definition(item), 'samples': [], 'pass': None}


def _sampling_rule(item, sampling):
    key = f"{item.get('vl') or 'II'}|{item.get('judge') or '计量'}"
    return (sampling or {}).get(key) or {}


def _recalculate(item, sampling):
    """Judge retained samples under current limits; incomplete evidence has no verdict."""
    if not item.get('category') or item.get('tol_type') == '目视':
        return None
    count = _sampling_rule(item, sampling).get('n')
    samples = item.get('samples') or []
    if (not isinstance(count, int) or isinstance(count, bool) or count <= 0
            or not isinstance(samples, list) or len(samples) < count):
        return None
    if item.get('judge') == '计数':
        values = [counting_sample_verdict(value) for value in samples]
        return None if None in values else item.get('pass') is not False and all(value == 'PASS' for value in values)
    values = []
    for sample in samples:
        try:
            if isinstance(sample, bool) or not math.isfinite(float(sample)):
                return None
            values.append(float(sample))
        except (ValueError, TypeError, OverflowError):
            return None
    lower, upper = item.get('lower'), item.get('upper')
    limits = [value for value in (lower, upper) if value is not None]
    if not limits or any(isinstance(value, bool) or not isinstance(value, (int, float))
                         or not math.isfinite(value) for value in limits):
        return None
    if lower is not None and upper is not None and lower > upper:
        return None
    return all((lower is None or value >= lower) and (upper is None or value <= upper)
               for value in values)


def merge_pending_standard(inspection, latest_snapshot):
    """Align a pending lot while returning the complete previous evidence for atomic archival.

    Only a unique category/item/pin match can retain measurements. Changed test
    conditions or measurement units require new evidence; changed numeric limits
    and sampling plans reuse compatible measurements and recalculate their verdict.
    PD evidence whose own definition or sampling changes must be imported again.
    Callers persist patch and summary history in the same conditional row update.
    """
    if inspection.get('status') != '待检':
        raise ValueError('只有待检单可以对齐标准，已完成和已入库记录保持原样')
    if not isinstance(latest_snapshot, dict) or not latest_snapshot.get('checks'):
        raise ValueError('现行标准没有有效检验项目，未对齐标准')
    previous = _unique_items(inspection.get('checks') or [], '本单')
    current = _unique_items(latest_snapshot['checks'], '现行标准')
    before_hash, after_hash = fingerprint(inspection), fingerprint(latest_snapshot)
    if before_hash == after_hash:
        return {'changed': False, 'patch': {}, 'summary': {}}
    sampling = latest_snapshot.get('sampling') or {}
    if not isinstance(sampling, dict):
        raise ValueError('现行抽样方案格式无效，未对齐标准')
    counts = {name: 0 for name in ('preserved', 'added', 'removed', 'recalculated', 'reset')}
    checks, details = [], []
    for identity, (index, target) in current.items():
        old_index, old = previous.get(identity, (None, None))
        changed_fields, sampling_changed = [], False
        if old is None:
            value, action, reason = _empty_check(target), 'added', '现行标准新增项目，等待检验'
        else:
            changed_fields = [key for key in DEFINITION_FIELDS if old.get(key) != target.get(key)]
            sampling_changed = _sampling_rule(old, inspection.get('sampling')) != _sampling_rule(target, sampling)
            if not changed_fields and not sampling_changed:
                value = deepcopy(old)
                for key in DEFINITION_FIELDS:
                    value.pop(key, None)
                value.update(_definition(target))
                action, reason = 'preserved', '检验定义和抽样规则未变，保留原始证据'
            else:
                method_changed = any(key in changed_fields for key in ('condition', 'unit', 'judge', 'standard', 'note'))
                visual_changed = old.get('tol_type') == '目视' or target.get('tol_type') == '目视'
                counting_criteria_changed = target.get('judge') == '计数' and bool(changed_fields)
                protected_evidence = old.get('evidence_status') in ('not_applicable', 'historical_confirmation', 'supplier_report')
                pd_evidence = bool(old.get('source_manifest') or old.get('source_records') or old.get('source_type') == 'pdtest')
                if method_changed or visual_changed or counting_criteria_changed or protected_evidence or pd_evidence:
                    value, action = _empty_check(target), 'reset'
                    reason = ('PD标准或抽样规则变化，原依据保留在历史并等待重新导入' if pd_evidence else
                              '检验条件、判定依据或人工结论变化，原证据保留在历史并等待重新检验')
                else:
                    value = deepcopy(old)
                    for key in DEFINITION_FIELDS:
                        value.pop(key, None)
                    value.update(_definition(target))
                    if value.get('evidence_status') == 'pending_spec':
                        value.pop('evidence_status', None)
                        value.pop('evidence_note', None)
                    value['pass'] = _recalculate(value, sampling)
                    action, reason = 'recalculated', '按现行规格和抽样规则重新判定兼容的实测样本'
        checks.append(value)
        counts[action] += 1
        details.append({'identity': list(identity), 'before_index': old_index, 'after_index': index,
                        'action': action, 'reason': reason, 'changed_fields': changed_fields,
                        'sampling_changed': sampling_changed})
    for identity, (index, old) in previous.items():
        if identity not in current:
            counts['removed'] += 1
            details.append({'identity': list(identity), 'before_index': index, 'after_index': None,
                            'action': 'removed', 'reason': '现行标准已删除，原始项目及证据保留在历史'})
    patch = {key: deepcopy(latest_snapshot.get(key)) for key in ('standard_version', 'sampling', 'spec_refs')}
    patch['checks'] = checks
    summary = {'schema_version': 1, 'kind': 'soai.iqc.standard-alignment',
               'before_fingerprint': before_hash, 'after_fingerprint': after_hash,
               'before_snapshot': {key: deepcopy(inspection.get(key)) for key in
                                   ('checks', 'standard_version', 'sampling', 'spec_refs')},
               'counts': counts, 'items': details}
    return {'changed': True, 'patch': patch, 'summary': summary}


def conditional_update(sb, inspection, changes):
    """Compare the captured row and update atomically using a JSON request body.

    The RPC locks the row, compares every supplied guarded field, and returns zero
    rows on conflict. Missing RPC support fails explicitly; large evidence arrays
    never fall back to URL filters or an unconditional record update.
    """
    if not inspection.get('id') or any(key not in inspection for key in ('status', 'checks')):
        raise ValueError('并发校验缺少检验单身份、状态或检验项目，未更新记录')
    if not isinstance(changes, dict) or not changes or set(changes) - set(_GUARD_FIELDS):
        raise ValueError('检验单更新字段无效，未更新记录')
    expected = {key: deepcopy(inspection[key]) for key in _GUARD_FIELDS if key in inspection}
    rows = sb.rpc('iqc_update_if_unchanged', {
        'p_id': inspection['id'], 'p_expected': expected, 'p_changes': deepcopy(changes),
    }).execute().data or []
    if not isinstance(rows, list) or len(rows) > 1 or (rows and rows[0].get('id') != inspection['id']):
        raise ValueError('检验单原子更新回执不匹配，请重新核对记录')
    return rows[0] if rows else None
