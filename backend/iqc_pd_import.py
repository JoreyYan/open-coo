"""Import authenticated instrument PD evidence into one matching IQC item."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
import uuid

from iqc_standard_snapshot import conditional_update, fingerprint
from pdtest_api import MAX_UNIT_RUNS, META

MANIFEST_KIND = 'soai.iqc.pd-import'
MANIFEST_VERSION = 1
MANIFEST_BUCKET = 'tech-docs'
MAX_MANIFEST_BYTES = 8 * 1024 * 1024


class PdImportError(ValueError):
    """An actionable PD selection or inspection conflict."""

    def __init__(self, message, status=400, **details):
        super().__init__(message)
        self.status = status
        self.details = details


def find_pd_item(checks):
    """Require one explicitly named PD item; do not infer HiPot or IR equivalence."""
    matches = [(i, c) for i, c in enumerate(checks or [])
               if re.search(r'局部\s*放电|(?<![A-Za-z])PD(?![A-Za-z])', str(c.get('item') or ''), re.I)]
    if len(matches) != 1:
        raise PdImportError('本单须有且仅有一个明确的PD局部放电项目，不能将PD数据填入耐压或绝缘电阻项目')
    index, item = matches[0]
    if item.get('judge') not in ('计量', '计数'):
        raise PdImportError('请先在PD检验标准中明确选择计量或计数')
    if item.get('judge') == '计量':
        if str(item.get('unit') or '').strip().lower() != 'pc':
            raise PdImportError('PD计量导入仅支持本单单位为pC的项目，请先核对单位')
        limits = [item.get(key) for key in ('lower', 'upper') if item.get(key) is not None]
        if not limits or any(not _finite(v) for v in limits):
            raise PdImportError('PD计量项目须先配置有效的规格上下限')
        if item.get('lower') is not None and item.get('upper') is not None and item['lower'] > item['upper']:
            raise PdImportError('PD计量项目下限不能高于上限')
    return index, item


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _normalized(value):
    return re.sub(r'\s+', '', str(value or '')).casefold()


def product_association(sb, inspection):
    """Resolve registered product codes and names through the inspected material's BOM links."""
    code = str(inspection.get('material_code') or '').strip()
    projects = sb.table('product_project').select('part_no,product_name').execute().data or []
    direct = [p for p in projects if p.get('part_no') == code]
    links = (sb.table('bom_position_subitem').select('position_id')
             .eq('subitem_code', code).execute().data or []) if code else []
    positions = list({r['position_id'] for r in links if r.get('position_id')})
    names = set()
    if positions:
        rows = sb.table('bom_position').select('id,product_name').in_('id', positions).execute().data or []
        names.update(r['product_name'] for r in rows if r.get('product_name'))
    linked = direct + [p for p in projects if p.get('product_name') in names]
    expected = {(p.get('part_no') or '', p.get('product_name') or '') for p in linked}
    expected.update(('', n) for n in names if not any(p.get('product_name') == n for p in linked))
    products = [{'code': c, 'name': n} for c, n in sorted(expected)]
    return {'status': 'known' if products else 'unknown', 'material_code': code,
            'expected_products': products,
            'message': ('按ERP产品及BOM关联核对型号' if products else
                        'ERP未确认该物料对应的PD产品型号，导入前须明确确认所选序号属于本批物料')}


def _product_match(row, association):
    product = _normalized(row.get('product_code'))
    aliases = {_normalized(p[key]) for p in association['expected_products'] for key in ('code', 'name') if p.get(key)}
    if not product or not aliases:
        return 'unknown'
    return 'match' if product in aliases else 'mismatch'


def _read_runs(sb, q='', serials=None):
    """Read complete histories before choosing a final run, including interrupted tests."""
    rows = []
    while True:
        query = sb.table('pdtest_runs').select(META + ',recipe:document->record->recipe').eq('demo', False)
        if serials is not None:
            query = query.in_('serial', serials)
        elif q:
            query = query.ilike('serial', '%' + q + '%')
        chunk = (query.order('started_at', desc=True).order('run_id')
                 .range(len(rows), len(rows) + 999).execute().data or [])
        rows.extend(chunk)
        if len(rows) > MAX_UNIT_RUNS:
            raise PdImportError('PD历史记录范围过大，请按序号缩小查询，不能截断历史后判断合格', 400)
        if len(chunk) < 1000:
            return rows


def _time_key(row):
    try:
        source = str(row.get('started_at') or '').replace('Z', '+00:00')
        source = re.sub(r'\.([0-9]{1,5})(?=[+-][0-9]{2}:[0-9]{2}$)',
                        lambda match: '.' + match.group(1).ljust(6, '0'), source)
        value = datetime.fromisoformat(source)
        if value.tzinfo is None:
            raise ValueError('missing timezone')
        return value.astimezone(timezone.utc).timestamp()
    except (TypeError, ValueError):
        raise PdImportError('PD历史记录时间不完整，不能选择性跳过后判断合格', 409) from None


def _group_runs(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row['serial'], []).append(row)
    for group in groups.values():
        group.sort(key=lambda r: (_time_key(r), r['run_id']), reverse=True)
    return groups


def _configured_conditions(item):
    return {k: deepcopy(item.get(k)) for k in ('condition', 'pin', 'note', 'nominal', 'lower', 'upper', 'unit')}


def _actual_conditions(row):
    recipe = row.get('recipe') or (((row.get('document') or {}).get('record') or {}).get('recipe')) or {}
    return {'method': recipe.get('method'), 'stages': deepcopy(recipe.get('stages') or [])}


def _candidate(group, association, item):
    latest = group[0]
    match = _product_match(latest, association)
    conditions = _actual_conditions(latest)
    reason = None
    if len(group) > 1 and _time_key(group[0]) == _time_key(group[1]):
        reason = '同一序号存在开始时间相同的多次测试，需先核对测试先后'
    elif latest.get('status') != 'complete':
        reason = '最新一次PD测试未正常完成，不能回退采用较早的合格结果'
    elif latest.get('judgment') not in ('PASS', 'FAIL'):
        reason = '最新一次PD测试未形成明确PASS或FAIL，不能回退采用历史结果'
    elif match == 'mismatch':
        reason = 'PD记录型号与本批物料的ERP产品归属不符'
    elif type(conditions.get('method')) is not int or conditions['method'] not in range(1, 6) or not conditions.get('stages'):
        reason = '原PD报告缺少Method或Stage测试条件，无法核对本项检验适用性'
    elif item.get('judge') == '计量' and (not _finite(latest.get('pd_max_pc')) or latest['pd_max_pc'] < 0):
        reason = '最新PD记录缺少有效的局放峰值，不能导入计量项目'
    fields = ('run_id', 'serial', 'product_code', 'company', 'line', 'station', 'started_at',
              'ended_at', 'status', 'judgment', 'pd_max_pc', 'digest', 'method')
    return {**{k: latest.get(k) for k in fields},
            'report_url': '/erp/pdtest?run=' + latest['run_id'],
            'source_api_url': '/api/erp/pdtest/run/' + latest['run_id'],
            'actual_conditions': conditions,
            'retested': len(group) > 1, 'run_count': len(group),
            'passed_then_failed': latest.get('judgment') == 'FAIL' and any(r.get('judgment') == 'PASS' for r in group[1:]),
            'importable': reason is None, 'blocked_reason': reason, 'product_match': match,
            'requires_product_confirmation': match == 'unknown'}


def candidate_payload(sb, inspection, q='', page=0, limit=100, days='all'):
    """Return one latest record per serial and explicit reasons for blocked selections."""
    index, item = find_pd_item(inspection.get('checks'))
    if page < 0 or not 1 <= limit <= 200:
        raise PdImportError('PD查询分页参数无效')
    if q and not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', q):
        raise PdImportError('PD查询请使用64字符以内的产品序号或序号片段')
    association = product_association(sb, inspection)
    groups = _group_runs(_read_runs(sb, q=q))
    items = [_candidate(group, association, item) for group in groups.values()]
    if str(days) != 'all':
        try:
            number_days = int(days)
        except (ValueError, TypeError):
            raise PdImportError('PD查询日期范围无效') from None
        if not 1 <= number_days <= 3650:
            raise PdImportError('PD查询日期范围须为1至3650天或all')
        since = (datetime.now(timezone.utc) - timedelta(days=number_days)).timestamp()
        items = [r for r in items if _time_key(r) >= since]
    items.sort(key=_time_key, reverse=True)
    total = len(items)
    return {'success': True,
            'inspection': {**{k: inspection.get(k) for k in ('id', 'iqc_no', 'material_code')},
                           'standard_fingerprint': fingerprint(inspection)},
            'pd_item': {'index': index, **{k: item.get(k) for k in ('item', 'pin', 'judge', 'unit')},
                        'configured_conditions': _configured_conditions(item)},
            'association': association, 'items': items[page * limit:(page + 1) * limit],
            'total': total, 'page': page, 'limit': limit, 'days': str(days),
            'has_more': (page + 1) * limit < total}


def _source_record(row, sample, configured, actor):
    record = (row.get('document') or {}).get('record') or {}
    return {**{k: row.get(k) for k in ('run_id', 'serial', 'digest', 'product_code', 'company', 'line',
                                      'station', 'started_at', 'ended_at', 'status', 'judgment', 'pd_max_pc')},
            'sample': sample, 'recipe': deepcopy(record.get('recipe') or {}),
            'original_serial': record.get('serial'),
            'report_url': '/erp/pdtest?run=' + row['run_id'],
            'source_api_url': '/api/erp/pdtest/run/' + row['run_id'],
            'conditions_review': {'at': datetime.now(timezone.utc).isoformat(), 'by': actor,
                                  'configured': deepcopy(configured), 'actual': _actual_conditions(row),
                                  'confirmed': True}}


def _owner_prefix(inspection):
    identity = str(inspection.get('id') or '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', identity):
        raise PdImportError('检验单标识无效，不能读取或保存PD依据文件', 409)
    return 'iqc/insp/' + identity + '/pd-import/'


def _manifest_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(',', ':')) + '\n').encode('utf-8')


def _load_manifest(sb, inspection, item):
    """Read only this inspection's storage object and verify its immutable evidence."""
    descriptor = item.get('source_manifest')
    if not isinstance(descriptor, dict):
        raise PdImportError('原PD样本没有可验证的依据文件，不能自动追加，请先核对或选择替换PD样本', 409)
    prefix = _owner_prefix(inspection)
    path = descriptor.get('path')
    count = descriptor.get('records')
    if (type(descriptor.get('schema_version')) is not int or descriptor.get('schema_version') != MANIFEST_VERSION
            or descriptor.get('kind') != MANIFEST_KIND
            or descriptor.get('bucket') != MANIFEST_BUCKET or not isinstance(path, str)
            or not path.startswith(prefix) or not re.fullmatch('[a-f0-9]{32}\\.json', path[len(prefix):])
            or not isinstance(descriptor.get('sha256'), str)
            or not re.fullmatch('[a-f0-9]{64}', descriptor['sha256'])
            or type(count) is not int or not 1 <= count <= MAX_UNIT_RUNS):
        raise PdImportError('PD依据引用的存储位置、归属或格式无效，未读取外部链接', 409)
    try:
        raw = sb.storage.from_(MANIFEST_BUCKET).download(path)
    except Exception:
        raise PdImportError('原PD依据文件暂时无法读取，未修改检验单', 503) from None
    if not isinstance(raw, bytes) or len(raw) > MAX_MANIFEST_BYTES:
        raise PdImportError('PD依据文件大小或格式无效，未修改检验单', 409)
    if hashlib.sha256(raw).hexdigest() != descriptor['sha256']:
        raise PdImportError('PD依据文件完整性校验失败，未修改检验单', 409)
    try:
        document = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        raise PdImportError('PD依据文件不是有效JSON，未修改检验单', 409) from None
    if not isinstance(document, dict):
        raise PdImportError('PD依据文件结构无效，未修改检验单', 409)
    sources = document.get('source_records')
    samples = document.get('samples')
    registered = document.get('pd_item') or {}
    if (type(document.get('schema_version')) is not int or document.get('schema_version') != MANIFEST_VERSION
            or document.get('kind') != MANIFEST_KIND
            or document.get('inspection_id') != inspection['id']
            or document.get('material_code') != inspection.get('material_code')
            or not isinstance(registered, dict)
            or registered.get('item') != item.get('item') or registered.get('pin') != item.get('pin')
            or not isinstance(sources, list) or not isinstance(samples, list)
            or len(sources) != count or len(samples) != count
            or not all(isinstance(r, dict) for r in sources)):
        raise PdImportError('PD依据文件版本、归属、项目或记录数量不一致，未修改检验单', 409)
    if ([r.get('sample') for r in sources] != samples
            or any(r.get('source_type') != 'pdtest'
                   or not isinstance(r.get('serial'), str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', r['serial'])
                   or not isinstance(r.get('run_id'), str) or not re.fullmatch('[a-f0-9]{32}', r['run_id'])
                   or not isinstance(r.get('digest'), str) or not re.fullmatch('[a-f0-9]{64}', r['digest'])
                   for r in sources)
            or len({r['serial'] for r in sources}) != count):
        raise PdImportError('PD样本与原始来源记录未逐条对应，不能自动追加，请先核对', 409)
    return document


def _save_manifest(sb, inspection, item_index, item, sources, actor, mode):
    """Upload and verify a new object before attempting the inspection's conditional update."""
    document = {
        'schema_version': MANIFEST_VERSION, 'kind': MANIFEST_KIND,
        'inspection_id': inspection['id'], 'material_code': inspection.get('material_code'),
        'pd_item': {'index': item_index, 'item': item.get('item'), 'pin': item.get('pin')},
        'standard_fingerprint': fingerprint(inspection),
        'actor': actor, 'imported_at': datetime.now(timezone.utc).isoformat(), 'mode': mode,
        'configured_conditions': _configured_conditions(item),
        'source_records': sources, 'samples': [r['sample'] for r in sources],
        'previous_manifest': deepcopy(item.get('source_manifest')),
        'previous_item': deepcopy(item),
    }
    raw = _manifest_bytes(document)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise PdImportError('PD依据文件超过大小限制，未修改检验单')
    path = _owner_prefix(inspection) + uuid.uuid4().hex + '.json'
    digest = hashlib.sha256(raw).hexdigest()
    try:
        storage = sb.storage.from_(MANIFEST_BUCKET)
        storage.upload(path, raw, {'content-type': 'application/json', 'upsert': 'false'})
        saved = storage.download(path)
    except Exception:
        raise PdImportError('PD依据文件保存未确认，原检验单未修改，请稍后重试', 503) from None
    if not isinstance(saved, bytes) or hashlib.sha256(saved).hexdigest() != digest:
        raise PdImportError('PD依据文件保存后校验失败，原检验单未修改', 503)
    return {'schema_version': MANIFEST_VERSION, 'kind': MANIFEST_KIND, 'bucket': MANIFEST_BUCKET,
            'path': path, 'sha256': digest, 'records': len(sources)}


def read_pd_evidence(sb, inspection):
    """Return the verified manifest referenced by the inspection's PD item."""
    _, item = find_pd_item(inspection.get('checks'))
    document = _load_manifest(sb, inspection, item)
    aligned = document['samples'] == (item.get('samples') or [])
    return {'success': True, 'manifest': document, 'source_manifest': item['source_manifest'],
            'samples_aligned': aligned,
            'alignment_message': (None if aligned else
                                  '当前PD样本已补填或修改，以下仍为当时保存的原始导入依据；自动追加前须先核对')}


def validate_pd_evidence(sb, inspection, checks):
    """Reject submitted PD evidence that differs from the persisted, verified import."""
    from iqc_evidence import counting_sample_verdict
    stored = inspection.get('checks') or []
    if len(checks) != len(stored) and any(item.get('source_manifest') for item in stored):
        raise PdImportError('不能省略已关联PD依据的检验项目，请重新加载核对', 409)
    for index, submitted in enumerate(checks):
        original = stored[index] if index < len(stored) else {}
        descriptor = original.get('source_manifest')
        if not descriptor:
            if original.get('source_type') == 'pdtest' or original.get('source_records'):
                raise PdImportError('原PD来源尚未归档为可验证依据，请通过PD导入重新核对后再完成检验', 409)
            if (submitted.get('source_manifest') != original.get('source_manifest')
                    or submitted.get('source_records') != original.get('source_records')
                    or (submitted.get('source_type') == 'pdtest' and original.get('source_type') != 'pdtest')):
                raise PdImportError('PD依据须通过导入操作保存，不能在完成检验时新增或替换来源引用', 409)
            continue
        if (submitted.get('source_manifest') != descriptor or submitted.get('source_type') != original.get('source_type')
                or submitted.get('evidence_status') != original.get('evidence_status')
                or submitted.get('source_records') != original.get('source_records')):
            raise PdImportError('PD来源依据已被修改，请重新加载或通过PD导入追加、替换，不得在提交时更换引用', 409)
        document = _load_manifest(sb, inspection, original)
        if original.get('sample_serials') and submitted.get('sample_serials') != [r['serial'] for r in document['source_records']]:
            raise PdImportError('PD样本序列号与原报告不一致，请重新导入核对', 409)
        if _configured_conditions(original) != document.get('configured_conditions'):
            raise PdImportError('PD检验配置与原导入时的核对条件不同，请重新核对并导入', 409)
        actual = submitted.get('samples') or []
        expected = document['samples']
        if original.get('judge') == '计数':
            actual_verdicts = [counting_sample_verdict(v) for v in actual]
            expected_verdicts = [counting_sample_verdict(v) for v in expected]
            matches = (None not in actual_verdicts and None not in expected_verdicts
                       and actual_verdicts == expected_verdicts)
        else:
            matches = actual == expected
        if not matches:
            raise PdImportError('已导入PD样本与原始依据不一致，请通过PD导入追加或替换，不能手改导入结果', 409)
        if original.get('judge') == '计数':
            source_failed = 'FAIL' in expected_verdicts
        else:
            try:
                values = [float(value) for value in expected]
            except (TypeError, ValueError):
                raise PdImportError('原PD依据的计量样本无效，请重新核对并导入', 409) from None
            source_failed = any(not math.isfinite(value)
                                or (original.get('lower') is not None and value < original['lower'])
                                or (original.get('upper') is not None and value > original['upper']) for value in values)
        if (source_failed or original.get('pass') is False) and submitted.get('pass') is not False:
            raise PdImportError('原始PD依据或本单已判定不合格，不能在提交时改为合格，请重新核对或导入', 409)
        sources = document['source_records']
        latest = _group_runs(_read_runs(sb, serials=[r['serial'] for r in sources]))
        for source in sources:
            group = latest.get(source['serial']) or []
            if (not group or (len(group) > 1 and _time_key(group[0]) == _time_key(group[1]))
                    or group[0]['run_id'] != source['run_id'] or group[0].get('status') != 'complete'
                    or group[0].get('judgment') != source.get('judgment')
                    or group[0].get('digest') != source.get('digest')):
                raise PdImportError('PD依据中的序号已有更新或异常测试，请重新导入最近一次PD记录后完成检验', 409)


def import_pd_tests(sb, inspection, body, actor='SOAI'):
    """Copy selected final PD results into one IQC item, preserving other inspection data."""
    if inspection.get('status') != '待检':
        raise PdImportError('只有待检单可以导入PD记录，已完成和已入库记录保持原样', 409)
    if body.get('confirm_test_conditions') is not True:
        raise PdImportError('请先核对原PD测试条件，并明确确认可用于本项检验，不能自动认定不同工况等价',
                            409, needs_conditions_confirmation=True)
    expected = body.get('standard_fingerprint')
    if not isinstance(expected, str) or expected != fingerprint(inspection):
        raise PdImportError('检验标准快照已变化或缺少指纹，请重新加载后导入PD记录', 409)
    ids = body.get('run_ids')
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 200
            or any(not isinstance(r, str) or not re.fullmatch('[a-f0-9]{32}', r) for r in ids)
            or len(set(ids)) != len(ids)):
        raise PdImportError('请选择1至200条不重复的有效PD记录')
    mode = body.get('mode', 'replace')
    if mode not in ('replace', 'append'):
        raise PdImportError('PD导入方式仅支持replace或append')
    index, item = find_pd_item(inspection.get('checks'))
    selected = sb.table('pdtest_runs').select('*').in_('run_id', ids).execute().data or []
    if len(selected) != len(ids) or any(r.get('demo') is not False for r in selected):
        raise PdImportError('所选PD记录不存在或包含演示数据，未导入')
    if len({r['serial'] for r in selected}) != len(selected):
        raise PdImportError('同一序号只能选择最近一次PD测试，不能重复计为多个样本')
    qty = inspection.get('qty')
    if not _finite(qty) or qty <= 0:
        raise PdImportError('本单批量数量不明确，请先核对后再导入PD样本')
    if len(selected) > qty:
        raise PdImportError('所选PD产品序号数量超过本单批量，未导入')
    sources = []
    if mode == 'append' and (item.get('source_manifest') or item.get('samples')):
        previous = _load_manifest(sb, inspection, item)
        if previous['samples'] != (item.get('samples') or []):
            raise PdImportError('当前PD样本已补填或修改，与原导入依据不再逐条对应，不能自动追加，请先核对', 409)
        if previous.get('standard_fingerprint') != fingerprint(inspection):
            raise PdImportError('原PD依据对应的标准快照已变化，请先核对或选择替换PD样本', 409)
        sources = previous['source_records']
    association = product_association(sb, inspection)
    serials = list({r['serial'] for r in selected} | {r['serial'] for r in sources})
    groups = _group_runs(_read_runs(sb, serials=serials))
    candidates = {serial: _candidate(group, association, item) for serial, group in groups.items()}
    expected_sources = {r['serial']: r['run_id'] for r in sources}
    expected_sources.update({r['serial']: r['run_id'] for r in selected})
    for serial, run_id in expected_sources.items():
        candidate = candidates.get(serial)
        if not candidate or candidate['run_id'] != run_id:
            raise PdImportError(f'{serial}已有更新的PD记录，请重新选择最近一次测试，未导入', 409)
        if not candidate['importable']:
            raise PdImportError(f'{serial}：{candidate["blocked_reason"]}，未导入', 409)
        if candidate['requires_product_confirmation'] and body.get('confirm_unmapped_product') is not True:
            raise PdImportError('部分PD记录与本批物料的型号归属尚未确认，请核对所选序号后明确确认再导入',
                                409, needs_product_confirmation=True, association=association)
    by_serial = {r['serial']: r for r in sources}
    for row in sorted(selected, key=_time_key):
        value = row['judgment'] if item['judge'] == '计数' else format(row['pd_max_pc'], '.15g')
        by_serial[row['serial']] = {'source_type': 'pdtest',
                                   **_source_record(row, value, _configured_conditions(item), actor)}
    if len(by_serial) > qty:
        raise PdImportError('追加后的PD唯一产品序号数量超过本单批量，未导入')
    merged = sorted(by_serial.values(), key=_time_key)
    samples = [r['sample'] for r in merged]
    if item['judge'] == '计数':
        passed = all(s == 'PASS' for s in samples)
    else:
        passed = all((item.get('lower') is None or float(s) >= item['lower'])
                     and (item.get('upper') is None or float(s) <= item['upper']) for s in samples)
    manifest = _save_manifest(sb, inspection, index, item, merged, actor, mode)
    checks = deepcopy(inspection.get('checks') or [])
    checks[index].pop('source_records', None)
    checks[index] = {**checks[index], 'samples': samples, 'pass': passed, 'source_manifest': manifest,
                     'sample_serials': [r['serial'] for r in merged],
                     'source_type': 'pdtest', 'evidence_status': 'measured'}
    updated = conditional_update(sb, inspection, {'checks': checks})
    if not updated:
        raise PdImportError('检验单已被其他操作修改，请重新加载后导入，原数据未覆盖', 409)
    return {'success': True, 'checks': checks, 'standard_fingerprint': fingerprint(updated),
            'summary': {'item_index': index, 'item': item['item'], 'judge': item['judge'],
                        'imported': len(selected), 'samples': len(samples), 'mode': mode,
                        'pass': sum(r['judgment'] == 'PASS' for r in merged),
                        'fail': sum(r['judgment'] == 'FAIL' for r in merged)}}
