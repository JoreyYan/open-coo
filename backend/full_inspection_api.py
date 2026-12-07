"""Authenticated receiving, claiming, serial-based imports and reports for production full inspection."""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
from datetime import datetime
from io import BytesIO, StringIO
from uuid import UUID
import csv
import hashlib
from itertools import islice
import os
import re

from flask import Blueprint, g, jsonify, request, send_file
from full_inspection import InspectionError, digest, matrix, merge_cells, quantity, realign, serial, snapshot
from iqc_standard_snapshot import fingerprint
from iqc_pd_import import PdImportError

full_inspection_bp = Blueprint('full_inspection', __name__)


def _sb():
    from iqc_api import _sb as client
    return client()


@full_inspection_bp.before_request
def authenticate():
    if request.method == 'OPTIONS':
        return None
    from iqc_api import _pd_import_actor
    g.full_actor = _pd_import_actor()
    if not g.full_actor:
        return jsonify(success=False, error='请登录ERP后办理全检'), 401
    data = request.get_json(silent=True) if request.is_json else None
    if request.method == 'POST' and isinstance(data, dict) and data.get('operation_id'):
        return _receipt(data)


def _receipt(data):
    rows = (_sb().table('full_inspection_operation').select('request,result')
            .eq('operation_id', _uuid(data['operation_id'])).execute().data or [])
    if rows:
        previous = rows[0]
        if previous['request'].get('actor') != g.full_actor or previous['request'].get('request') != {'path': request.path, 'body': data}:
            raise InspectionError('操作编号已用于其他内容，请刷新核对', 409)
        if previous.get('result'):
            return jsonify(previous['result'])
    return None


@full_inspection_bp.errorhandler(InspectionError)
@full_inspection_bp.errorhandler(PdImportError)
def invalid(error):
    return jsonify(success=False, error=str(error)), error.status


@full_inspection_bp.errorhandler(Exception)
def unavailable(error):
    code = str(getattr(error, 'code', ''))
    if code == '40001':
        return jsonify(success=False, error='作业单或到货状态已变化，请重新载入核对；原记录保留'), 409
    if code in ('22023', '23505'):
        return jsonify(success=False, error='请求重复或内容不一致，请刷新核对后再提交'), 409
    import logging
    logging.getLogger(__name__).exception('Full inspection operation failed')
    return jsonify(success=False, error='全检服务暂不可用或数据库变更尚未安装，请稍后核对后重试'), 503


def _uuid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise InspectionError('作业编号或操作编号无效') from None


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise InspectionError('请求须为JSON对象')
    return data


def _inspection(key):
    rows = _sb().table('iqc_inspection').select('*').eq('id', _uuid(key)).eq('inspection_kind', 'full').execute().data or []
    if not rows:
        raise InspectionError('全检作业单不存在', 404)
    return rows[0]


def _latest(row):
    from iqc_api import _current_standard, _snapshot_from_standard
    return snapshot(_snapshot_from_standard(_current_standard(_sb(), row['material_code']), row['qty']), row['qty'])


def _current(row):
    if fingerprint(_latest(row)) != fingerprint(row):
        raise InspectionError('该物料的现行标准已更新，请先更新本单标准；原测量数据保留', 409)


def _apply(row, data, action, values):
    from iqc_api import _current_standard, _snapshot_from_standard
    code = values.get('material_code') if action == 'create' else row['material_code']
    qty = values.get('qty') if action == 'create' else row['qty']
    standard = _current_standard(_sb(), code)
    latest = snapshot(_snapshot_from_standard(standard, qty), qty)
    if fingerprint(values if action in ('create', 'standard') else row) != fingerprint(latest):
        raise InspectionError('提交期间标准已变化，请重新载入后核对', 409)
    values = {**values, 'standard_guard': {k: standard.get(k) for k in ('id', 'version', 'items', 'spec_refs')}}
    revision = data.get('revision', 0)
    if type(revision) is not int or revision < 0:
        raise InspectionError('请重新载入作业单后操作')
    response = _sb().rpc('apply_full_inspection', {
        'p_operation_id': _uuid(data.get('operation_id')), 'p_actor': g.full_actor,
        'p_id': row['id'], 'p_revision': revision, 'p_action': action,
        'p_request': {'path': request.path, 'body': data}, 'p_values': values}).execute().data
    if not isinstance(response, dict) or not response.get('success'):
        raise InspectionError('本次操作未取得保存回执，请保持原操作编号刷新核对', 503)
    return response


def _view(row):
    result = matrix(row)
    latest = _latest(row) if row['status'] in ('全检待领取', '全检中') else row
    return {**row, 'progress': result, 'standard_changed': fingerprint(latest) != fingerprint(row),
            'latest_version': latest.get('standard_version'), 'last_result_at': max(
                (s['at'] for c in row.get('checks') or [] for s in c.get('sample_sources') or [] if s and s.get('at')),
                default=None)}


@full_inspection_bp.get('/api/erp/full-inspections')
def listing():
    rows = (_sb().table('iqc_inspection').select('*').eq('inspection_kind', 'full')
            .order('created_at', desc=True).limit(200).execute().data or [])
    items = []
    fields = ('id', 'iqc_no', 'asn_no', 'po_no', 'material', 'material_code', 'supplier_name',
              'qty', 'status', 'claim_info', 'created_at')
    for row in rows:
        progress = matrix(row); progress.pop('rows')
        items.append({**{k: row.get(k) for k in fields}, 'progress': progress})
    return jsonify(success=True, items=items)


@full_inspection_bp.post('/api/erp/asn/<key>/to-full-inspection')
def create(key):
    from iqc_api import _current_standard, _snapshot_from_standard
    data = _body()
    if data.get('receiving_ok') is not True:
        raise InspectionError('请先确认到货数量及外箱标签')
    rows = _sb().table('supplier_asn').select('*').eq('id', _uuid(key)).execute().data or []
    if not rows:
        raise InspectionError('到货单不存在', 404)
    asn = rows[0]
    qty = quantity(asn['total_pcs'])
    standard = snapshot(_snapshot_from_standard(_current_standard(_sb(), asn.get('material_code')), qty), qty)
    result = _apply({'id': _uuid(data.get('inspection_id'))}, data, 'create', {'asn_id': asn['id'], 'material_code': asn.get('material_code'), 'qty': qty, **standard})
    return jsonify(result)


@full_inspection_bp.get('/api/erp/full-inspections/<key>')
def detail(key):
    return jsonify(success=True, inspection=_view(_inspection(key)))


@full_inspection_bp.post('/api/erp/full-inspections/<key>/claim')
def claim(key):
    row, data = _inspection(key), _body()
    _current(row)
    qty = quantity(data.get('quantity'))
    if qty != quantity(row['qty']):
        raise InspectionError('领取数量与本批到货数量不一致，请先核对并更正到货数量，不能直接改写来源数量')
    return jsonify(_apply(row, data, 'claim', {'quantity': qty}))


@full_inspection_bp.post('/api/erp/full-inspections/<key>/standard')
def align_standard(key):
    row, data = _inspection(key), _body()
    latest = realign(row, _latest(row))
    return jsonify(_apply(row, data, 'standard', {**latest, 'serial_numbers': row.get('serial_numbers') or []}))


@full_inspection_bp.post('/api/erp/full-inspections/<key>/cells')
def save_cells(key):
    row, data = _inspection(key), _body()
    _current(row)
    return jsonify(_apply(row, data, 'save', merge_cells(row, data.get('cells'), g.full_actor)))


def _identifier(record):
    return serial(record.get('record_number') or record.get('core_number') or record.get('serial_code'))


def _time(value):
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if moment.tzinfo is None:
            raise ValueError()
        return moment.timestamp()
    except ValueError:
        raise InspectionError('测试时间不完整，无法确认最近一次记录', 409) from None


def _record_scope(record):
    return (_identifier(record), record.get('company'), record.get('line'), record.get('station'))


def _electrical_latest_map(sb, records):
    """Read complete scoped histories in batches rather than issuing requests for each unit."""
    scopes, histories = {}, {}
    for record in records:
        key = _record_scope(record)
        scopes.setdefault(key[1:], set()).add(key[0])
        histories[key] = {}
    read = 0
    for scope, codes in scopes.items():
        codes = sorted(codes)
        for start in range(0, len(codes), 200):
            for field in ('record_number', 'core_number', 'serial_code'):
                offset = 0
                while True:
                    query = sb.table('test_records').select('*').in_(field, codes[start:start + 200])
                    for name, value in zip(('company', 'line', 'station'), scope):
                        query = query.eq(name, value) if value is not None else query.is_(name, 'null')
                    chunk = query.order('timestamp', desc=True).order('id').range(offset, offset + 999).execute().data or []
                    read += len(chunk)
                    if read > 50000:
                        raise InspectionError('本批电性复测历史过多，请分批导入，不能截断后判定', 409)
                    for record in chunk:
                        key = _record_scope(record)
                        if key in histories:
                            histories[key][record['id']] = record
                    if len(chunk) < 1000:
                        break
                    offset += len(chunk)
    latest = {}
    for key, rows in histories.items():
        ordered = sorted(rows.values(), key=lambda r: _time(r.get('timestamp')), reverse=True)
        if not ordered or (len(ordered) > 1 and _time(ordered[0]['timestamp']) == _time(ordered[1]['timestamp'])):
            raise InspectionError(f'{key[0]}：无法唯一确定最新一次电性测试', 409)
        latest[key] = ordered[0]
    return latest


def _electrical_digest(record):
    return digest({k: record.get(k) for k in ('id', 'record_number', 'core_number', 'serial_code',
        'product_code', 'company', 'line', 'station', 'timestamp', 'overall', 'items')})


def _electrical_cells(sb, row, ids):
    from iqc_api import _imp_key, _imp_check_key, _imp_scale
    from iqc_pd_import import product_association
    association = product_association(sb, row)
    aliases = {str(p[k]).strip().casefold() for p in association['expected_products'] for k in ('code', 'name') if p.get(k)}
    product_codes = {str(p['code']).strip().casefold() for p in association['expected_products'] if p.get('code')}
    records = sb.table('test_records').select('*').in_('id', ids).execute().data or []
    if len(records) != len(ids):
        raise InspectionError('部分选中记录已不存在，未导入', 409)
    latest_records = _electrical_latest_map(sb, records)
    cells, seen = [], set()
    for record in records:
        code = _identifier(record)
        if code in seen:
            raise InspectionError('同一产品序列号请选择一条最新电性记录')
        seen.add(code)
        if record.get('overall') not in ('PASS', 'FAIL'):
            raise InspectionError(f'{code}的电性测试尚无明确结果，不能导入', 409)
        product = str(record.get('product_code') or '').strip().casefold()
        # Production tables name process variants as a registered product code
        # followed by a hyphen (for example ZZ-H2500011-磁芯检).
        matches = product in aliases or any(product.startswith(code + '-') for code in product_codes)
        if aliases and not matches:
            raise InspectionError(f'{code}的测试型号与本批物料不符，未导入', 409)
        latest = latest_records[_record_scope(record)]
        if latest['id'] != record['id']:
            raise InspectionError(f'{code}已有更新测试，请选择最新记录，不能回退采用历史PASS', 409)
        for index, check in enumerate(row.get('checks') or []):
            if check.get('judge') == '计数' or check.get('tol_type') == '目视':
                continue
            target = _imp_check_key(check)
            matches = [k for k in (record.get('items') or {}) if target and _imp_key(k) == target]
            if len(matches) > 1:
                raise InspectionError(f'{code}的{check["item"]}有多个匹配通道，请先核对')
            if not matches:
                continue
            name = matches[0]
            try:
                value = float(record['items'][name]) * _imp_scale(check, name)
            except (TypeError, ValueError):
                raise InspectionError(f'{code}的{name}不是有效测量值') from None
            cells.append({'serial': code, 'item_index': index, 'value': format(value, '.12g'), 'evidence': {
                'record_id': record['id'], 'record_digest': _electrical_digest(record), 'timestamp': record.get('timestamp'),
                'company': record.get('company'), 'station': record.get('station'), 'instrument_result': record.get('overall'),
                'test_key': name}})
    if not cells:
        raise InspectionError('所选数据没有与本单标准匹配的电性项目')
    return cells


@full_inspection_bp.get('/api/erp/full-inspections/<key>/electrical-candidates')
def electrical_candidates(key):
    row = _inspection(key)
    q = request.args.get('q', '').strip()
    if q and not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', q):
        raise InspectionError('请使用产品序列号或其片段查询')
    query = _sb().table('test_records').select('id,record_number,core_number,serial_code,product_code,company,line,station,timestamp,overall')
    if q:
        query = query.or_(f'record_number.ilike.%{q}%,core_number.ilike.%{q}%,serial_code.ilike.%{q}%')
    records = query.order('timestamp', desc=True).limit(200).execute().data or []
    items, seen = [], set()
    for record in records:
        try:
            code = _identifier(record)
        except InspectionError:
            continue
        scope = (code, record.get('company'), record.get('line'), record.get('station'))
        if scope in seen:
            continue
        seen.add(scope)
        items.append({**record, 'serial': code})
    return jsonify(success=True, items=items, truncated=len(records) == 200,
                   message='最近200条记录，请按序列号缩小范围；导入时再次核对完整历史及型号归属')


@full_inspection_bp.post('/api/erp/full-inspections/<key>/import-electrical')
def electrical(key):
    row, data = _inspection(key), _body()
    _current(row)
    ids = data.get('record_ids')
    if not isinstance(ids, list) or not 1 <= len(ids) <= 200 or any(not isinstance(i, str) or not 1 <= len(i) <= 150 for i in ids) or len(set(ids)) != len(ids):
        raise InspectionError('请选择1至200条不同测试记录')
    if data.get('confirm_batch') is not True:
        raise InspectionError('请核对所选产品属于本批领取物料后确认导入')
    cells = _electrical_cells(_sb(), row, ids)
    return jsonify(_apply(row, data, 'save', merge_cells(row, cells, g.full_actor, 'electrical')))


@full_inspection_bp.get('/api/erp/full-inspections/<key>/pd-candidates')
def pd_candidates(key):
    from iqc_pd_import import candidate_payload
    row = _inspection(key)
    return jsonify(candidate_payload(_sb(), row, request.args.get('q', ''), 0, 200, 'all'))


def _pd_cells(sb, row, data):
    from iqc_pd_import import find_pd_item, _read_runs, _group_runs, _candidate, product_association
    index, item = find_pd_item(row['checks'])
    ids = data.get('run_ids')
    if not isinstance(ids, list) or not 1 <= len(ids) <= 200 or any(not isinstance(i, str) or not re.fullmatch(r'[a-f0-9]{32}', i) for i in ids) or len(set(ids)) != len(ids):
        raise InspectionError('请选择1至200条PD记录')
    selected = sb.table('pdtest_runs').select('*').in_('run_id', ids).execute().data or []
    if len(selected) != len(set(ids)) or len({r['serial'] for r in selected}) != len(selected):
        raise InspectionError('PD记录不存在或同一序号重复选择')
    if data.get('confirm_test_conditions') is not True or data.get('confirm_batch') is not True:
        raise InspectionError('请核对原PD报告的测试条件及本批归属后确认')
    groups = _group_runs(_read_runs(sb, serials=[r['serial'] for r in selected]))
    association = product_association(sb, row)
    cells = []
    for record in selected:
        candidate = _candidate(groups[record['serial']], association, item)
        if not candidate['importable'] or candidate['run_id'] != record['run_id']:
            raise InspectionError(f'{record["serial"]}：请选择最近且条件完整的PD记录', 409)
        cells.append({'serial': record['serial'], 'item_index': index,
            'value': record['judgment'] if item.get('judge') == '计数' else record['pd_max_pc'],
            'evidence': {'record_id': record['run_id'], 'record_digest': record['digest'],
                'instrument_result': record['judgment'], 'conditions': candidate['actual_conditions'],
                'conditions_confirmed_by': g.full_actor}})
    return cells


@full_inspection_bp.post('/api/erp/full-inspections/<key>/import-pd')
def pd_import(key):
    row, data = _inspection(key), _body()
    _current(row)
    return jsonify(_apply(row, data, 'save', merge_cells(row, _pd_cells(_sb(), row, data), g.full_actor, 'pd')))


def _latest_evidence(row):
    sb = _sb()
    evidence_by_kind = {'electrical': {}, 'pd': {}}
    for check in row.get('checks') or []:
        for evidence in check.get('sample_sources') or []:
            if not evidence or evidence.get('kind') not in ('electrical', 'pd'):
                continue
            evidence_by_kind[evidence['kind']][evidence['record_id']] = evidence
    for kind, evidence in evidence_by_kind.items():
        ids = list(evidence)
        for start in range(0, len(ids), 200):
            selected = ids[start:start + 200]
            table, key = ('test_records', 'id') if kind == 'electrical' else ('pdtest_runs', 'run_id')
            records = sb.table(table).select('*').in_(key, selected).execute().data or []
            if len(records) != len(selected):
                raise InspectionError('部分原始测试记录已不可用，不能完成全检', 409)
            if kind == 'electrical':
                latest = _electrical_latest_map(sb, records)
                for record in records:
                    if _electrical_digest(record) != evidence[record['id']]['record_digest'] or latest[_record_scope(record)]['id'] != record['id']:
                        raise InspectionError('电性数据已有更新或来源变化，请重新导入后完成', 409)
            else:
                from iqc_pd_import import _read_runs, _group_runs
                latest = _group_runs(_read_runs(sb, serials=[r['serial'] for r in records]))
                for record in records:
                    if record['digest'] != evidence[record['run_id']]['record_digest'] or latest[record['serial']][0]['run_id'] != record['run_id']:
                        raise InspectionError('PD数据已有更新或来源变化，请重新导入后完成', 409)


@full_inspection_bp.post('/api/erp/full-inspections/<key>/complete')
def complete(key):
    from iqc_api import _gen_issue_no
    row, data = _inspection(key), _body()
    _current(row)
    progress = matrix(row)
    if progress['unregistered'] or progress['pending']:
        raise InspectionError(f'还有{progress["unregistered"]}颗未登记、{progress["pending"]}颗项目未完成，不能完成全检')
    _latest_evidence(row)
    values = {'accepted_qty': progress['accepted'], 'rejected_qty': progress['rejected'],
        'issue_no': _gen_issue_no(_sb()) if progress['rejected'] else None,
        'quality_owner': site_config.get('QUALITY_OWNER'),
        'rejected_serials': ','.join(r['serial'] for r in progress['rows'] if r['state'] == 'FAIL')}
    return jsonify(_apply(row, data, 'complete', values))


@full_inspection_bp.get('/api/erp/full-inspections/<key>/report')
def report(key):
    from full_inspection_report import build_report
    row = _inspection(key)
    return send_file(build_report(row), as_attachment=True, download_name=f'{row.get("iqc_no") or key}-全检报告.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@full_inspection_bp.get('/api/erp/full-inspections/<key>/template')
def template(key):
    from full_inspection_report import build_template
    return send_file(build_template(_inspection(key)), as_attachment=True, download_name='全检数据导入模板.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@full_inspection_bp.post('/api/erp/full-inspections/<key>/import-file')
def import_file(key):
    from openpyxl import load_workbook
    row = _inspection(key)
    upload = request.files.get('file')
    if not upload:
        raise InspectionError('请选择CSV或XLSX文件')
    raw = upload.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise InspectionError('导入文件不能超过8MB')
    file_hash = hashlib.sha256(raw).hexdigest()
    try:
        revision = int(request.form.get('revision', '-1'))
    except ValueError:
        raise InspectionError('请重新载入作业单后导入') from None
    data = {'operation_id': _uuid(request.form.get('operation_id')), 'revision': revision,
            'file_sha256': file_hash, 'file_name': upload.filename}
    receipt = _receipt(data)
    if receipt is not None:
        return receipt
    _current(row)
    if upload.filename.lower().endswith('.xlsx'):
        book = load_workbook(BytesIO(raw), read_only=True, data_only=False)
        try:
            if book.active.max_column > len(row['checks']) + 1:
                raise InspectionError('文件列数超过本单检验项目数，请使用本单模板')
            rows = list(islice(book.active.iter_rows(values_only=True), 10002))
        finally:
            book.close()
    elif upload.filename.lower().endswith('.csv'):
        try:
            rows = list(islice(csv.reader(StringIO(raw.decode('utf-8-sig'))), 10002))
        except UnicodeError:
            raise InspectionError('CSV文件须保存为UTF-8编码，请使用本单模板') from None
    else:
        raise InspectionError('仅支持CSV或XLSX，请下载模板填入序列号和测试结果')
    if len(rows) > 10001:
        raise InspectionError('单次文件最多10000颗，请按到货批次导入')
    if not rows or str(rows[0][0] if rows[0] else '').strip() not in ('产品序列号', '序列号', 'SN'):
        raise InspectionError('首列必须是产品序列号；不能用行号代替，请使用本单模板')
    columns = {}
    for col, heading in enumerate(rows[0][1:], 1):
        if heading is None or str(heading).strip() == '':
            continue
        match = re.fullmatch(r'(\d+)\..*', str(heading))
        if not match or not 1 <= int(match[1]) <= len(row['checks']):
            raise InspectionError('文件项目列与本单标准不符，请重新下载模板')
        index = int(match[1]) - 1
        expected = f'{index + 1}.{row["checks"][index]["item"]} [{row["checks"][index].get("pin") or ""}]'
        if heading != expected or index in columns.values():
            raise InspectionError('文件项目列重复或与本单标准不同，未导入')
        columns[col] = index
    cells = []
    for values in rows[1:]:
        if not any(v is not None and str(v).strip() for v in values):
            continue
        code = serial(values[0])
        for col, index in columns.items():
            value = values[col] if col < len(values) else None
            if value is not None and str(value).strip():
                cells.append({'serial': code, 'item_index': index, 'value': value,
                              'evidence': {'file_name': upload.filename, 'file_sha256': file_hash,
                                           'file_operation_id': data['operation_id']}})
    values = merge_cells(row, cells, g.full_actor, 'file')
    # Immutable, deterministic object name: an ambiguous upload can be read back
    # and retried without producing another file or replacing existing evidence.
    path = f'full-inspection/{row["id"]}/offline/{data["operation_id"]}.bin'
    bucket = _sb().storage.from_('tech-docs')
    try:
        bucket.upload(path, raw, {'content-type': 'application/octet-stream', 'upsert': 'false'})
    except Exception:
        pass  # A duplicate or lost upload response is accepted only after the following exact readback.
    try:
        saved = bucket.download(path)
    except Exception:
        raise InspectionError('离线原文件保存未确认，检验记录未修改，请用原文件重试', 503) from None
    if not isinstance(saved, bytes) or hashlib.sha256(saved).hexdigest() != file_hash:
        raise InspectionError('离线原文件完整性校验失败，检验记录未修改', 503)
    return jsonify(_apply(row, data, 'save', values))


@full_inspection_bp.get('/api/erp/full-inspections/<key>/offline-evidence/<operation>')
def offline_evidence(key, operation):
    row = _inspection(key)
    rows = (_sb().table('full_inspection_operation').select('request,result')
            .eq('operation_id', _uuid(operation)).eq('inspection_id', row['id']).execute().data or [])
    if not rows or not rows[0].get('result'):
        raise InspectionError('未找到该作业单已确认的原文件', 404)
    body = rows[0]['request']['request']['body']
    if not body.get('file_sha256'):
        raise InspectionError('该操作不是离线文件导入', 404)
    raw = _sb().storage.from_('tech-docs').download(f'full-inspection/{row["id"]}/offline/{_uuid(operation)}.bin')
    if hashlib.sha256(raw).hexdigest() != body['file_sha256']:
        raise InspectionError('原文件完整性校验失败', 503)
    return send_file(BytesIO(raw), as_attachment=True, download_name=os.path.basename(body['file_name']))
