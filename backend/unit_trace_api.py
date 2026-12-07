# -*- coding: utf-8 -*-
"""成品码查询:二维码 <PUBLIC_SITE_URL>/t/<9位码> 打开的页面用。

业主 2026-10-27 决定:要登录才能看(此前 10-23 起是扫码即看)。接口只认两种调用方——
已登录的 ERP 账号(Authorization: Bearer,注册只收本公司邮箱),以及带对 X-COO-Key
的 SOAI 助手;其他一律 401,不查库。路径里的 public 是历史名字,没改是为了不动页面以外的东西。
登录后看到这台产品绑定的全部数据——
委外单批次(组合加工单、代工厂、批次数量)、产线各工位测试记录、PD 局放测试、拉载测试记录、
拉载时录入的磁芯号及该磁芯的测试记录;另一个接口给本批发料的物料批次(入库、来料检验)。
只读,不写库,全部数据都从数据库读(不调飞书);码格式和校验位不对直接 400,不去查库。
入库备注、IQC 收货信息里有收货人姓名电话,只取解析出的字段,原文不外露。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
_SITE_HOST = site_config.get('PUBLIC_SITE_URL').split('://')[-1].removeprefix('www.')  # 二维码里的域名
import hmac
import math
import os
import re

from flask import Blueprint, jsonify, request

from ww_order_api import parse_finished_code, make_code
from production_sync import _fetch_all
from infrastructure.supabase_client import SupabaseManager
from ww_material_history import public_history, read_history

unit_trace_bp = Blueprint('unit_trace', __name__)

_TEST_COLS = ('product_code, company, line, station, overall, timestamp, is_valid, '
              'core_number, record_number, serial_code, items')
_RUN_COLS = ('id, run_key, product_code, company, line, station, status, started_at, ended_at, '
             'voltage, current, minutes, cycles, sample_count, summary, config, app_version, core_number')


def _batch(sb, code):
    """码 → 委外单。代次(第 3、4 位)全年唯一,流水落在 [seq_start, seq_start+qty-1] 才算这批的号。"""
    year, gen, seq = code[:2], code[2:4], int(code[4:8])
    rows = (sb.table('ww_order')
            .select('id, ww_no, po_no, po_line_no, supplier_name, item_name, zb_code, service_project, '
                    'year, gen, seq_start, qty, status, created_at')
            .eq('year', year).eq('gen', gen).execute().data or [])
    if not rows:
        return None
    r = rows[0]
    start, qty = int(r.get('seq_start') or 1), int(r.get('qty') or 0)
    r['first_code'] = make_code(year, gen, start)
    r['last_code'] = make_code(year, gen, start + qty - 1) if qty else ''
    r['in_range'] = start <= seq < start + qty
    r['seq'] = seq
    return r


def _clean_items(items):
    out = {}
    for k, v in (items or {}).items():
        try:
            out[k] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def _test_row(r):
    row = {
        'timestamp': r.get('timestamp'), 'product_code': r.get('product_code'),
        'company': r.get('company'), 'line': r.get('line'), 'station': r.get('station'),
        'overall': r.get('overall'), 'is_valid': r.get('is_valid'),
        'core_number': r.get('core_number'), 'items': _clean_items(r.get('items')),
        'hot': bool(r.get('hot')),
    }
    if r.get('station_overall'):
        row['station_overall'] = r['station_overall']
    return row


def _tests(sb, code):
    """产线测试记录:新码工位把码写在序号里;1.7.4 扫新码会把整条链接存成序列码,一并兜住。
    热机测试(FQC 拉载后马上测)标 hot,按热机规则改判,和产线数据页同一口径。"""
    from production_sync import _HotJudge
    rows = _fetch_all(lambda: sb.table('test_records').select(_TEST_COLS)
                      .or_(f'record_number.eq.{code},serial_code.eq.{code},'
                           f'serial_code.ilike.*{_SITE_HOST}/t/{code}*')
                      .order('timestamp'))
    judge = _HotJudge(_SbShim(sb))
    return [_test_row(judge.mark(r)) for r in rows]


def _runs(sb, code):
    """拉载软件把扫到的成品码存在 product_code、磁芯号存在 core_number,两列都查"""
    return (sb.table('loadtest_runs').select(_RUN_COLS)
            .or_(f'product_code.eq.{code},core_number.eq.{code}')
            .order('started_at').execute().data or [])


def _loadtests(sb, code, runs=None):
    """拉载测试。结局按事件判(runs.status 不可信),只算不回写。"""
    import loadtest_api as lt
    out = []
    for run in (runs if runs is not None else _runs(sb, code)):
        try:
            e = (run.get('summary') or {}).get('erp') if lt._erp_fresh(run) else None
            if e is None and run.get('status') != 'running':
                e = lt._compute_erp(_SbShim(sb), run, persist=False)
        except Exception:
            e = None
        e = e or {}
        code_ = 'running' if run.get('status') == 'running' else (e.get('outcome') or 'unknown')
        out.append({
            'run_key': run.get('run_key'),
            'started_at': run.get('started_at'), 'ended_at': run.get('ended_at'),
            'product_code': run.get('product_code'), 'core_number': run.get('core_number'),
            'company': run.get('company'), 'line': run.get('line'), 'station': run.get('station'),
            'voltage': run.get('voltage'), 'current': run.get('current'),
            'planned_min': lt._planned_min(run), 'dur_min': e.get('dur_min'),
            'outcome': code_, 'outcome_label': lt._OUTCOME_LABEL.get(code_, code_),
            'reason': e.get('reason') or '', 'valid': lt._valid(run, e) if e else False,
            'eff': e.get('eff'), 'in_w': e.get('in_w'), 'out_w': e.get('out_w'),
            't_start': e.get('t_start'), 't_max': e.get('t_max'),
        })
    return out


def _cores(sb, code, runs):
    """这台用的磁芯:目前只有拉载时手工录入的磁芯号(product_code=成品码,core_number=磁芯号)。
    手输会错,所以把对不上的情况都标出来:一台录过多个磁芯号、一个磁芯号也录在别的成品上。"""
    seen = {}
    for r in runs:
        c = (r.get('core_number') or '').strip()
        if r.get('product_code') == code and c and c != code:
            seen.setdefault(c, []).append(r.get('started_at'))
    out = []
    for c, times in seen.items():
        others = sorted({(x.get('product_code') or '').strip() for x in
                         (sb.table('loadtest_runs').select('product_code').eq('core_number', c)
                          .execute().data or [])} - {code, ''})
        recs = _fetch_all(lambda: sb.table('test_records').select(_TEST_COLS)
                          .eq('core_number', c).order('timestamp'))
        out.append({
            'core_number': c, 'source': 'loadtest',
            'entered_at': sorted(t for t in times if t),
            'other_units': others[:20],
            'tests': [_test_row(r) for r in recs],
        })
    return out


_PD_COLS = ('run_id, started_at, ended_at, status, judgment, method, pd_max_pc, sample_count, '
            'company, line, station, recipe:document->record->recipe')
_PD_STATUS = {'complete': '已完成', 'stopped': '中途停止', 'error': '测试出错',
              'stop_unknown': '停止状态不明', 'interrupted': '测试中断'}


def _num(v):
    try:
        return None if v is None or v == '' else float(v)
    except (TypeError, ValueError):
        return None


def _pd_stage(s):
    current = _num(s.get('current_high_a'))
    return {'stage': s.get('stage'), 'voltage_v': _num(s.get('voltage_v')), 'frequency_hz': _num(s.get('frequency_hz')),
            'rise_s': _num(s.get('rise_s')), 'test_s': _num(s.get('test_s')), 'fall_s': _num(s.get('fall_s')),
            'pd_limit_pc': _num(s.get('pd_max_pc')),
            'current_limit_ma': round(current * 1000, 3) if current is not None else None}


def _pd(sb, code):
    """PD 局放测试:PD 工位把扫到的成品码记在 serial;演示数据不算。
    只给判定、实测最大局放和测试条件(配方各段),采样明细和仪器原始报告不外露。"""
    rows = _fetch_all(lambda: sb.table('pdtest_runs').select(_PD_COLS)
                      .eq('serial', code).eq('demo', False).order('started_at'))
    out = []
    for r in rows:
        recipe = r.get('recipe') if isinstance(r.get('recipe'), dict) else {}
        out.append({
            'run_id': r.get('run_id'),
            'started_at': r.get('started_at'), 'ended_at': r.get('ended_at'),
            'company': r.get('company'), 'line': r.get('line'), 'station': r.get('station'),
            'status': r.get('status'), 'status_label': _PD_STATUS.get(r.get('status'), r.get('status') or ''),
            'judgment': r.get('judgment'), 'method': r.get('method'),
            'pd_max_pc': _num(r.get('pd_max_pc')), 'sample_count': r.get('sample_count'),
            'module_model': recipe.get('module_model'),
            'stages': [_pd_stage(s) for s in recipe.get('stages') or [] if isinstance(s, dict)],
        })
    return out


class _SbShim:
    """loadtest_api 的函数要 SupabaseManager(用 .client),这里手上是 client 本身"""
    def __init__(self, client):
        self.client = client


def _signed_in():
    """已登录的 ERP 账号,或带对 X-COO-Key 的 SOAI 助手。校验出任何异常都按未登录处理。"""
    coo = os.getenv('COO_KEY', '')
    if coo and hmac.compare_digest(coo, request.headers.get('X-COO-Key', '')):
        return True
    auth = request.headers.get('Authorization', '')
    if not auth.lower().startswith('bearer '):
        return False
    try:
        from services.auth_service import AuthService
        return bool(AuthService().get_user_from_token(auth.split(' ', 1)[1].strip()))
    except Exception:
        return False


def _need_login():
    resp = jsonify({'ok': False, 'login_required': True, 'error': '请先登录后查看'})
    resp.headers['Cache-Control'] = 'no-store'
    return resp, 401


def _bad_code():
    return jsonify({'ok': False, 'error': '不是有效的成品码(9 位,校验位要对)'}), 400


def _no_store(payload):
    resp = jsonify(payload)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@unit_trace_bp.route('/api/public/unit/<path:raw>', methods=['GET'])
def unit_trace(raw):
    """成品码全链路追溯：按9位成品码查委外批次、产线各工位测试、PD局放、拉载记录、拉载录入的磁芯号及该磁芯测试记录。"""
    if not _signed_in():
        return _need_login()
    code = parse_finished_code(raw)
    if not code:
        return _bad_code()
    sb = SupabaseManager().client
    out = {'ok': True, 'code': code}
    errors = {}
    try:
        b = _batch(sb, code)
        if b:
            b.pop('id', None)
        out['batch'] = b
    except Exception as e:
        out['batch'] = None
        errors['batch'] = str(e)[:200]
    try:
        out['tests'] = _tests(sb, code)
    except Exception as e:
        out['tests'] = []
        errors['tests'] = str(e)[:200]
    try:
        out['pd_tests'] = _pd(sb, code)
    except Exception as e:
        out['pd_tests'] = []
        errors['pd_tests'] = str(e)[:200]
    try:
        runs = _runs(sb, code)
    except Exception as e:
        runs = []
        errors['loadtests'] = str(e)[:200]
    out['loadtests'] = _loadtests(sb, code, runs)
    try:
        out['cores'] = _cores(sb, code, runs)
    except Exception as e:
        out['cores'] = []
        errors['cores'] = str(e)[:200]
    if errors:
        out['errors'] = errors
    return _no_store(out)


# ── 本批发料:委外单配料计划 + 仓库实际出库的物料批次 → 入库 → 来料检验 ──────────
# 出库流水 inv_movement 自 #110 起带 order_no(飞书出库主表「关联订单」,委外发料=委外单号),
# 所以直接按委外单号查库,不再整表读飞书。撤销的出库同步为 status=已冲销,要排除。
_IQC_TAG = re.compile(r'IQC[:：]\s*([^\s\]\[]+)')
_BATCH_TAG = re.compile(r'\[入库批号:([^\[\]\r\n]+)\]')
_ISSUE_COLS = ('src_key, direction, order_no, outbound_no, material, material_code, material_record_id, '
               'batch_record_id, qty, happened_at, counterparty, remark, status')


def _out_row(row):
    try:
        q = float(row.get('qty') or 0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(q) or q <= 0:
        return None
    match = _BATCH_TAG.search(row.get('remark') or '')
    return {**row, 'qty': q, 'batch_number': match.group(1).strip() if match else ''}


def _issued_lines(sb, ww_no):
    """委外单 → 仓库实际发出的明细行(按出库时间、出库单排序)"""
    rows = _fetch_all(lambda: sb.table('inv_movement')
                      .select(_ISSUE_COLS)
                      .eq('direction', 'out').eq('order_no', ww_no).neq('status', '已冲销')
                      .order('happened_at').order('src_key'))
    return [clean for row in rows if (clean := _out_row(row)) is not None]


def _linked_issues(sb, history, ww_no):
    """Resolve stored source keys against live, unrevoked ledger records.

    Associated work-order issues and historical source pools stay separate. A
    record assigned to another work order cannot be claimed by this supplement.
    """
    refs = {}
    for item in (history or {}).get('materials') or []:
        for field in ('source_movements', 'related_movements'):
            for key in item.get(field) or []:
                refs[key] = (item['material_code'], field)
    if not refs:
        return [], [], 0
    rows = []
    keys = list(refs)
    for start in range(0, len(keys), 100):
        batch = keys[start:start + 100]
        rows.extend(_fetch_all(lambda: sb.table('inv_movement').select(_ISSUE_COLS)
                               .in_('src_key', batch).order('happened_at').order('src_key')))
    associated, related, found = [], [], set()
    for row in rows:
        key = row.get('src_key')
        if key not in refs or key in found:
            continue
        material_code, field = refs[key]
        if (row.get('direction') != 'out' or row.get('status') == '已冲销'
                or row.get('material_code') != material_code
                or (row.get('order_no') or '').strip() not in ('', ww_no)):
            continue
        clean = _out_row(row)
        if clean is None:
            continue
        found.add(key)
        clean['link_kind'] = 'historical'
        (associated if field == 'source_movements' else related).append(clean)
    return associated, related, len(set(refs) - found)


def _iqc_for(sb, batch_number):
    rows = (sb.table('iqc_inspection')
            .select('iqc_no, result, status, qty, accepted_qty, rejected_qty, completed_at, created_at, '
                    'po_no, supplier_name, checks')
            .eq('receiving_context->>batch_number', batch_number).execute().data or [])
    out = []
    for r in rows:
        checks = []
        for c in (r.get('checks') or [])[:80]:
            if not isinstance(c, dict):
                continue
            checks.append({k: c.get(k) for k in ('item', 'standard', 'value', 'unit', 'pass', 'judge')
                           if c.get(k) not in (None, '')})
        out.append({
            'iqc_no': r.get('iqc_no'), 'result': r.get('result'), 'status': r.get('status'),
            'qty': r.get('qty'), 'accepted_qty': r.get('accepted_qty'), 'rejected_qty': r.get('rejected_qty'),
            'date': r.get('completed_at') or r.get('created_at'),
            'po_no': r.get('po_no'), 'supplier_name': r.get('supplier_name'), 'checks': checks,
        })
    return out


def _inbound_for(sb, batch_record_id):
    if not batch_record_id:
        return None
    rows = (sb.table('inv_stock')
            .select('material, material_code, counterparty, received_at, feishu_qty_in, ledger_qty_in, remark, revoked')
            .eq('batch_record_id', batch_record_id).execute().data or [])
    if not rows:
        return None
    r = rows[0]
    m = _IQC_TAG.search(r.get('remark') or '')
    return {
        'supplier': r.get('counterparty'), 'received_at': r.get('received_at'),
        'qty_in': r.get('feishu_qty_in') if r.get('feishu_qty_in') is not None else r.get('ledger_qty_in'),
        'iqc_tag': m.group(1) if m else None, 'revoked': bool(r.get('revoked')),
    }


def _materials(sb, code):
    import ww_kitting_api as wk
    b = _batch(sb, code)
    if not b:
        return {'ok': True, 'code': code, 'ww_no': None, 'plan': [], 'issues': []}
    if not b.get('in_range'):
        return {'ok': False, 'code': code, 'error': '成品码不在该委外批次号段内，不能关联物料批次。'}
    # The note is read only here; free text is never included in public unit data.
    notes = sb.table('ww_order').select('note').eq('id', b['id']).execute().data or []
    history, history_error = None, None
    try:
        history = read_history(notes[0].get('note') if notes else None, b['ww_no'])
    except ValueError:
        history_error = '历史物料补录格式异常，请核对委外工单。关联出库记录仍按原账显示。'
    state = wk.get_plan(sb, b['id'])   # 配料计划在 ww_kitting(Supabase),不碰飞书
    moves = _issued_lines(sb, b['ww_no'])
    linked, related, unavailable = _linked_issues(sb, history, b['ww_no'])
    direct_keys = {mv['src_key'] for mv in moves}
    moves.extend(mv for mv in linked if mv['src_key'] not in direct_keys)
    linked_keys = {mv['src_key'] for mv in moves}
    related = [mv for mv in related if mv['src_key'] not in linked_keys]
    if unavailable:
        history_error = '部分历史出库来源暂不可用，请核对原单。'

    issued = {}
    for mv in moves:
        k = mv.get('material_record_id')
        issued[k] = issued.get(k, 0) + mv['qty']
    plan = []
    for p in state.get('plan') or []:
        done = issued.get(p.get('material_record_id'), 0)
        plan.append({'material_no': p.get('material_no'), 'name': p.get('name'), 'qty': p.get('qty'),
                     'issued_qty': done, 'has_issue_records': p.get('material_record_id') in issued,
                     'related_source_count': sum(mv.get('material_code') == p.get('material_no') for mv in related),
                     'remaining_qty': max((p.get('qty') or 0) - done, 0)})

    inbound_cache, iqc_cache = {}, {}
    by_order, order_seq = {}, []
    for mv in moves:
        brid, bn = mv.get('batch_record_id'), mv['batch_number']
        if brid not in inbound_cache:
            inbound_cache[brid] = _inbound_for(sb, brid)
        if bn and bn not in iqc_cache:
            iqc_cache[bn] = _iqc_for(sb, bn)
        no = mv.get('outbound_no') or ''
        if no not in by_order:
            by_order[no] = []
            order_seq.append(no)
        by_order[no].append({
            'material': mv.get('material'), 'material_code': mv.get('material_code'),
            'qty': mv['qty'], 'batch_number': bn, 'issued_at': mv.get('happened_at'),
            'link_kind': mv.get('link_kind'), 'counterparty': mv.get('counterparty'),
            'inbound': inbound_cache[brid], 'iqc': iqc_cache.get(bn, []) if bn else [],
        })
    issues = [{'outbound_no': no, 'lines': by_order[no]} for no in order_seq]
    return {'ok': True, 'code': code, 'ww_no': b['ww_no'], 'plan': plan, 'issues': issues,
            'related_sources': [{'outbound_no': mv.get('outbound_no'), 'material': mv.get('material'),
                                 'material_code': mv.get('material_code'), 'qty': mv['qty'],
                                 'issued_at': mv.get('happened_at'), 'counterparty': mv.get('counterparty'),
                                 'batch_number': mv['batch_number']} for mv in related],
            'history': public_history(history), 'history_error': history_error}


@unit_trace_bp.route('/api/public/unit-materials/<path:raw>', methods=['GET'])
def unit_materials(raw):
    if not _signed_in():
        return _need_login()
    code = parse_finished_code(raw)
    if not code:
        return _bad_code()
    try:
        return _no_store(_materials(SupabaseManager().client, code))
    except Exception as e:
        return _no_store({'ok': False, 'code': code, 'error': '发料记录暂时查不到,稍后刷新再看',
                          'detail': str(e)[:200]})
