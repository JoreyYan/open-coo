# -*- coding: utf-8 -*-
"""IQC 来料检验 + 品质异常
流程: ASN到货 → 转IQC(待检) → 在线填检(按品绑定检验要求) →
      结论(完全合格/允收但产品有瑕疵/部分不合格/不合格)+允收/拒收数量+资料 →
      非完全合格自动开品质异常单 → 从IQC入库(自动填,只补货架编码) → ASN闭环
结果回写 supplier_asn,供应商门户可见允收/拒收/意见/议题。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re as _re
import math as _math
import uuid
import mimetypes
from copy import deepcopy
import requests as _rq
from iqc_evidence import inspection_item_state, inspection_missing_items
from iqc_report_waiver import WAIVER_RESULT, eligible as report_waiver_eligible, validate_release
from iqc_standard_snapshot import (
    conditional_update as _conditional_iqc_update,
    definitions as _standard_definitions,
    fingerprint as _standard_fingerprint,
    update_info as _standard_update_info,
)
from iqc_standard_history import align_pending_inspection
from datetime import datetime, timezone, timedelta
from flask import Blueprint, request, jsonify

iqc_bp = Blueprint('iqc', __name__)
_CN = timezone(timedelta(hours=8))
_BUCKET = 'tech-docs'

RESULTS = [WAIVER_RESULT, '完全合格', '允收但产品有瑕疵', '部分不合格', '不合格']
# 线上只判外观;数量/标签在「到货·转IQC」时核对;尺寸/性能测试记录走IQC资料附件
DEFAULT_ITEMS = [
    {'item': '外观', 'standard': '无划伤/破损/污渍/氧化/变形'},
]


@iqc_bp.before_request
def protect_full_inspection():
    """Full inspections use their own quantity, serial and completion validation on every write."""
    key = (request.view_args or {}).get('iqc_id')
    if key and request.method not in ('GET', 'HEAD', 'OPTIONS'):
        if request.endpoint == 'iqc.iqc_import_pd_tests':
            from pdtest_api import _reader_auth
            if not _reader_auth():
                return None  # The PD endpoint returns its original authentication response before any data read.
        try:
            key = str(uuid.UUID(str(key)))
        except ValueError:
            return None  # A non-UUID cannot address a full-inspection row; the original endpoint validates it.
        rows = _sb().table('iqc_inspection').select('inspection_kind').eq('id', key).execute().data or []
        if rows and rows[0].get('inspection_kind') == 'full':
            return jsonify(success=False, error='请从生产→全检办理，该单需要逐颗核对后完成'), 409


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _gen_issue_no(sb):
    today = datetime.now(_CN).strftime('%Y%m%d')
    prefix = f'QI-{today}-'
    rows = sb.table('quality_issue').select('issue_no').like('issue_no', prefix + '%').execute().data or []
    seq = 0
    for r in rows:
        try:
            seq = max(seq, int(r['issue_no'].rsplit('-', 1)[-1]))
        except (ValueError, IndexError):
            pass
    return f'{prefix}{seq + 1:03d}'


def _quality_issue_exists(sb, issue_no):
    """Confirm a quality issue number before recovering an interrupted completion."""
    return bool(sb.table('quality_issue').select('issue_no').eq('issue_no', issue_no).execute().data)


def _gen_iqc_no(sb):
    """检验单号 IQC-YYYYMMDD-NNN(当天流水)"""
    today = datetime.now(_CN).strftime('%Y%m%d')
    prefix = f'IQC-{today}-'
    try:
        rows = sb.table('iqc_inspection').select('iqc_no').like('iqc_no', prefix + '%').execute().data or []
    except Exception:
        return None          # iqc_no 列还没建
    seq = 0
    for r in rows:
        try:
            seq = max(seq, int(str(r['iqc_no']).rsplit('-', 1)[-1]))
        except (ValueError, IndexError, TypeError):
            pass
    return f'{prefix}{seq + 1:03d}'


def _with_iqc_no(sb, row):
    """给新检验单挂单号;列不存在时静默跳过"""
    no = _gen_iqc_no(sb)
    if no:
        row['iqc_no'] = no
    return row


_SPEC_SPLIT = _re.compile(r'[,;、，；\n]+')


def _spec_doc_no(ref):
    """'SOAI-QS-001 §8.1' → 'SOAI-QS-001'。与 project_api 反查口径一致。

    统一转大写再做匹配:规范号本身大小写不敏感,但登记表里存的是大写,
    照抄小写的引用会误报"未登记"。显示仍用原样(见 ref)。
    """
    return _re.split(r'[§#\s]', str(ref or '').strip())[0].strip().upper()


def norm_spec_refs(raw):
    """规范引用归一化:list / 顿号逗号分号分隔串 → ['SOAI-QS-001 §8.1']。去重、去空白。"""
    if raw is None:
        return None
    if isinstance(raw, str):
        parts = _SPEC_SPLIT.split(raw)
    elif isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        return None
    out, seen = [], set()
    for p in parts:
        s = _re.sub(r'\s+', ' ', str(p or '').replace('　', ' ')).strip()
        if not s:
            continue
        k = s.upper()
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
    return out


def _company_spec_index(sb):
    """公司级规范登记表 → {文件编号: 行}。同编号有多个版本时取"有效"那版。

    key 统一大写,与 _spec_doc_no 的匹配口径对齐。
    """
    try:
        rows = (sb.table('tech_doc')
                .select('owner_key,title,doc_type,rev,status,link_url')
                .eq('owner_type', 'company').execute().data or [])
    except Exception:
        return {}
    idx = {}
    for r in rows:
        k = str(r.get('owner_key') or '').strip().upper()
        if not k:
            continue
        cur = idx.get(k)
        if cur is None or (r.get('status') == '有效' and cur.get('status') != '有效'):
            idx[k] = r
    return idx


def _snapshot_from_standard(std, lot):
    """Build criteria and sampling for this lot from an already loaded standard."""
    if not std or not std.get('items'):
        return None
    lot = float(lot or 1)
    sampling = {}
    for it in std['items']:
        key = f"{it.get('vl','II')}|{it.get('judge','计量')}"
        if key not in sampling:
            sampling[key] = mil1916_sampling(lot, it.get('vl'), it.get('judge'))
    return {'checks': [{**it, 'samples': []} for it in std['items']],
            'standard_version': std.get('version'),
            'spec_refs': std.get('spec_refs') or [],
            'sampling': sampling}


def _current_standard(sb, zb):
    """Read the currently synchronized material standard, if one is configured."""
    rows = (sb.table('iqc_standard').select('*').eq('scope_type', 'material')
            .eq('scope_key', zb).execute().data or []) if zb else []
    return rows[0] if rows else None


def _std_snapshot(sb, zb, lot):
    """按物料ZB取已同步的检验标准 → 快照检验项+MIL-1916抽样数+版本+规范依据。没有标准返回None"""
    try:
        return _snapshot_from_standard(_current_standard(sb, zb), lot)
    except Exception:
        import traceback; traceback.print_exc()
        return None


def _pending_standard_changed(sb, inspection):
    """Reject a stale pending snapshot even if a concurrent publication could not refresh it."""
    if inspection.get('status') != '待检':
        return False
    std = _current_standard(sb, inspection.get('material_code') or '')
    latest = _snapshot_from_standard(std, inspection.get('qty'))
    return _standard_update_info(inspection, latest)['changed']


def _refresh_pending_inspections(sb, standards, *, actor='system', reason='standard-sync'):
    """Align every pending lot to its material standard while archiving previous evidence."""
    by_code = {s['scope_key']: s for s in standards if s.get('scope_type') == 'material'}
    stats = {'refreshed': 0, 'archived': 0, 'preserved': 0, 'unchanged': 0, 'conflicts': 0, 'items': []}
    if not by_code:
        return stats
    pending, offset = [], 0
    while True:
        page = (sb.table('iqc_inspection').select('*').eq('status', '待检')
                .in_('material_code', list(by_code)).order('id').range(offset, offset + 499)
                .execute().data or [])
        pending.extend(page)
        if len(page) < 500:
            break
        offset += 500
    for row in pending:
        snap = _snapshot_from_standard(by_code[row['material_code']], row.get('qty'))
        info = _standard_update_info(row, snap)
        error = None
        if not info['changed']:
            action = 'unchanged'
        elif not info['can_reapply']:
            action = 'preserved'
        else:
            try:
                updated = align_pending_inspection(sb, row, snap, actor=actor, reason=reason)
            except Exception as exc:
                # Each lot stays untouched when its archive or alignment fails; other lots can proceed.
                action, error = 'conflicts', str(exc)
            else:
                action = 'refreshed' if updated else 'conflicts'
                if updated:
                    stats['archived'] += 1
                else:
                    error = '检验单已被其他操作修改，请重新同步'
        stats[action] += 1
        entry = {'id': row['id'], 'iqc_no': row.get('iqc_no'), 'action': action}
        if error:
            entry['error'] = error
        stats['items'].append(entry)
    return stats


@iqc_bp.route('/api/erp/asn/<asn_id>/to-iqc', methods=['POST'])
def asn_to_iqc(asn_id):
    """到货→转IQC:建检验单(待检),ASN状态=待检"""
    try:
        sb = _sb()
        rows = sb.table('supplier_asn').select('*').eq('id', asn_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': 'ASN不存在'}), 404
        a = rows[0]
        exist = sb.table('iqc_inspection').select('id').eq('asn_id', asn_id).execute().data or []
        if exist:
            return jsonify({'success': False, 'error': '该ASN已有检验单'}), 400
        # 出厂检验报告必传:没有报告不允许转IQC(供应商门户可补传)
        if not a.get('report_url'):
            return jsonify({'success': False,
                            'error': '该申报缺少出厂检验报告,请通知供应商在门户「补传报告」后再转IQC'}), 400
        d = request.get_json(silent=True) or {}
        recv_note = '到货核对:数量与申报一致✓ 外箱标签完整✓' if d.get('receiving_ok') else ''
        row = {
            'asn_id': asn_id, 'asn_no': a['asn_no'], 'po_no': a['po_no'],
            'po_record_id': a.get('po_record_id'),
            'supplier_name': a['supplier_name'], 'material': a.get('material'),
            'material_code': a.get('material_code'), 'qty': a.get('total_pcs'),
            'note': recv_note,
        }
        # 有检验标准 → 快照检验项 + 按批量算MIL-1916抽样数(标准版本一并锁定)
        snap = _std_snapshot(sb, a.get('material_code') or '', a.get('total_pcs'))
        if snap:
            row.update(snap)
        _with_iqc_no(sb, row)
        try:
            res = sb.table('iqc_inspection').insert(row).execute()
        except Exception:                      # spec_refs / iqc_no 列还没建 → 逐级降级重试
            row.pop('spec_refs', None)
            try:
                res = sb.table('iqc_inspection').insert(row).execute()
            except Exception:
                row.pop('iqc_no', None)
                res = sb.table('iqc_inspection').insert(row).execute()
        sb.table('supplier_asn').update({'status': '待检'}).eq('id', asn_id).execute()
        return jsonify({'success': True, 'inspection': (res.data or [{}])[0]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/pending-count', methods=['GET'])
def iqc_pending_count():
    """待检数——导航品质红色角标"""
    try:
        rows = _sb().table('iqc_inspection').select('id').eq('status', '待检').execute().data or []
        return jsonify({'success': True, 'count': len(rows)})
    except Exception as e:
        return jsonify({'success': False, 'count': 0, 'error': str(e)}), 200


@iqc_bp.route('/api/erp/iqc/done-count', methods=['GET'])
def iqc_done_count():
    """已完成IQC待入库数(允收>0才需要入库)——导航仓库系统红色角标"""
    try:
        try:
            rows = _sb().table('iqc_inspection').select('accepted_qty,inbounded_qty')                 .eq('status', '已完成').execute().data or []
        except Exception:
            rows = _sb().table('iqc_inspection').select('accepted_qty')                 .eq('status', '已完成').execute().data or []
        n = sum(1 for r in rows
                if float(r.get('accepted_qty') or 0) - float(r.get('inbounded_qty') or 0) > 0)
        return jsonify({'success': True, 'count': n})
    except Exception as e:
        return jsonify({'success': False, 'count': 0, 'error': str(e)}), 200


@iqc_bp.route('/api/erp/quality-issues/open-count', methods=['GET'])
def quality_issues_open_count():
    """未关闭品质异常:开启(新问题,红) / 处理中(黄) 分开计——导航品质角标"""
    try:
        rows = _sb().table('quality_issue').select('status').neq('status', '关闭').execute().data or []
        n_open = sum(1 for r in rows if r.get('status') == '开启')
        n_proc = sum(1 for r in rows if r.get('status') == '处理中')
        return jsonify({'success': True, 'count': len(rows), 'open': n_open, 'processing': n_proc})
    except Exception as e:
        return jsonify({'success': False, 'count': 0, 'open': 0, 'processing': 0, 'error': str(e)}), 200


@iqc_bp.route('/api/erp/iqc/list', methods=['GET'])
def iqc_list():
    status = (request.args.get('status') or '').strip()
    try:
        sb = _sb()
        q = sb.table('iqc_inspection').select('*')
        if request.args.get('kind') == 'iqc':
            q = q.eq('inspection_kind', 'iqc')
        if status:
            q = q.eq('status', status)
        rows = q.order('created_at', desc=True).limit(500).execute().data or []
        codes = list({r['material_code'] for r in rows if r.get('material_code')})
        standards = ((sb.table('iqc_standard').select('*').eq('scope_type', 'material')
                      .in_('scope_key', codes).execute().data or []) if codes else [])
        by_code = {s['scope_key']: s for s in standards}
        for row in rows:
            latest = _snapshot_from_standard(by_code.get(row.get('material_code')), row.get('qty'))
            row['standard_update'] = _standard_update_info(row, latest)
            row['standard_fingerprint'] = row['standard_update']['fingerprint']
            row['evidence_gaps'] = [c.get('item') for c in row.get('checks') or []
                                    if inspection_item_state(c, row.get('sampling')) not in ('PASS', 'FAIL', '不适用')]
        return jsonify({'success': True, 'items': rows, 'results': RESULTS})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/detail', methods=['GET'])
def iqc_detail(iqc_id):
    """检验单 + 该品绑定的检验要求(物料ZB优先,其次分类,兜底默认模板)"""
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        insp = rows[0]
        zb = insp.get('material_code') or ''
        std_info = _current_standard(sb, zb)
        snap = _snapshot_from_standard(std_info, insp.get('qty'))
        info = _standard_update_info(insp, snap)
        if info['can_reapply']:
            updated = align_pending_inspection(sb, insp, snap, actor='system', reason='pending-detail')
            if updated:
                insp = updated
            else:
                current = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
                if not current:
                    return jsonify({'success': False, 'error': '检验单不存在'}), 404
                insp = current[0]
        info = _standard_update_info(insp, _snapshot_from_standard(std_info, insp.get('qty')))
        insp['standard_update'] = info
        insp['standard_fingerprint'] = info['fingerprint']
        insp['report_waiver_allowed'] = report_waiver_eligible(insp) and insp.get('status') == '待检' and not insp.get('result') and not insp.get('issue_no')
        missing_items = inspection_missing_items(insp.get('checks'), insp.get('sampling'))
        insp['missing_items'] = missing_items
        # 供应商申报时上传的检验报告,从IQC入库自动带入资料
        try:
            if insp.get('asn_id'):
                a_ = sb.table('supplier_asn').select('*').eq('id', insp['asn_id']).execute().data or []
                if a_ and a_[0].get('report_url'):
                    insp['supplier_report_url'] = a_[0]['report_url']
                if a_:
                    # 返修回货:从IQC入库时前端据此走「不连采购单」的入库
                    insp['asn_kind'] = a_[0].get('kind') or '采购发货'
                    insp['return_no'] = a_[0].get('return_no')
                    insp['return_id'] = a_[0].get('return_id')
        except Exception:
            pass
        items, req_src = [], '默认模板'
        if zb:
            r = sb.table('iqc_requirement').select('*') \
                .eq('scope_type', 'material').eq('scope_key', zb).execute().data or []
            if r and r[0].get('items'):
                items, req_src = r[0]['items'], f'物料要求({zb})'
        if not items and zb:
            prof = sb.table('subitem_profile').select('category').eq('zb_code', zb).execute().data or []
            cat = (prof[0].get('category') if prof else '') or ''
            if cat:
                r = sb.table('iqc_requirement').select('*') \
                    .eq('scope_type', 'category').eq('scope_key', cat).execute().data or []
                if r and r[0].get('items'):
                    items, req_src = r[0]['items'], f'分类要求({cat})'
        if not items:
            items = DEFAULT_ITEMS
        return jsonify({'success': True, 'inspection': insp,
                        'requirement_items': items, 'requirement_source': req_src,
                        'standard': std_info, 'standard_update': info,
                        'missing_items': missing_items, 'results': [r for r in RESULTS if r != WAIVER_RESULT]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/reapply-standard', methods=['POST'])
def iqc_reapply_standard(iqc_id):
    """Align a pending inspection, retaining applicable measurements and archived evidence."""
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        insp = rows[0]
        expected = (request.get_json(silent=True) or {}).get('standard_fingerprint')
        if expected is not None and expected != _standard_fingerprint(insp):
            return jsonify({'success': False, 'error': '检验标准快照已变化，请重新加载后操作'}), 409
        if insp.get('status') != '待检':
            return jsonify({'success': False,
                            'error': f"只有待检单能重套标准,当前状态「{insp.get('status')}」"}), 409
        snap = _std_snapshot(sb, insp.get('material_code') or '', insp.get('qty'))
        if not snap:
            return jsonify({'success': False, 'error': '该物料还没有已同步的检验标准'}), 400
        updated = align_pending_inspection(sb, insp, snap, actor='system', reason='reapply-standard')
        if not updated:
            return jsonify({'success': False, 'error': '检验单已被其他操作修改，请重新加载'}), 409
        return jsonify({'success': True, 'item_count': len(snap.get('checks') or []),
                        'standard_version': snap.get('standard_version'),
                        'standard_fingerprint': _standard_fingerprint(updated),
                        'standard_update': _standard_update_info(updated, snap)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/upload', methods=['POST'])
def iqc_upload(iqc_id):
    """上传我方IQC资料(multipart 'file'),追加进检验单files"""
    fl = request.files.get('file')
    if not fl:
        return jsonify({'success': False, 'error': '缺少文件'}), 400
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        ext = os.path.splitext(fl.filename or '')[1][:10] or '.bin'
        path = f"iqc/insp/{iqc_id}/{uuid.uuid4().hex[:8]}{ext}"
        mime = fl.mimetype or mimetypes.guess_type(fl.filename or '')[0] or 'application/octet-stream'
        sb.storage.from_(_BUCKET).upload(path, fl.read(), {'content-type': mime})
        url = sb.storage.from_(_BUCKET).get_public_url(path)
        files = list(rows[0].get('files') or []) + [{'title': fl.filename, 'file_url': url}]
        if not _conditional_iqc_update(sb, rows[0], {'files': files}):
            return jsonify({'success': False, 'error': '检验单已更新，请重新加载后上传附件'}), 409
        return jsonify({'success': True, 'files': files})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/complete', methods=['POST'])
def iqc_complete(iqc_id):
    """完成检验。body: {inspector, result, accepted_qty, rejected_qty, note, checks:[{item,standard,value,pass}]}
    非完全合格 → 自动开品质异常单;结果回写ASN(供应商门户可见)"""
    d = request.get_json() or {}
    result = d.get('result')
    waiver = d.get('report_waiver') is True
    if waiver != (result == WAIVER_RESULT):
        return jsonify({'success': False, 'error': '免报告放行请使用指定入口'}), 400
    if result not in RESULTS:
        return jsonify({'success': False, 'error': f'result须为{RESULTS}'}), 400
    inspector = str(d.get('inspector') or '').strip()
    if not inspector:
        return jsonify({'success': False, 'error': '缺少检验人(请先登录)'}), 400
    try:
        acc = float(d.get('accepted_qty') or 0)
        rej = float(d.get('rejected_qty') or 0)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': '数量格式不对'}), 400
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        insp = rows[0]
        if insp.get('status') == '已入库':
            return jsonify({'success': False, 'error': '已结案入库的检验单不能改'}), 400
        if not waiver and _pending_standard_changed(sb, insp):
            return jsonify({'success': False, 'error': '现行标准已更新，请重新加载检验单；已保存的测量数据保留'}), 409
        expected = d.get('standard_fingerprint')
        if expected is not None and expected != _standard_fingerprint(insp):
            return jsonify({'success': False, 'error': '检验标准快照已变化，请重新加载后核对，原输入未提交'}), 409
        waiver_note = None
        if waiver:
            try:
                waiver_note = validate_release(insp, acc, rej, d.get('waiver_reason'))
            except ValueError as exc:
                return jsonify(success=False, error=str(exc)), 400
            if expected is None:
                return jsonify(success=False, error='请重新载入检验单后再确认放行'), 409
        checks = (insp.get('checks') or []) if waiver else (d.get('checks') or [])
        if not waiver and not checks:
            return jsonify({'success': False, 'error': '检验项目不能为空'}), 400
        def item_key(c):
            return c.get('category'), c.get('item'), c.get('pin')
        submitted = {item_key(c) for c in checks}
        if any(item_key(c) not in submitted for c in insp.get('checks') or []):
            return jsonify({'success': False, 'error': '不能省略原检验项目'}), 400
        if insp.get('checks') and _standard_definitions(checks) != _standard_definitions(insp['checks']):
            return jsonify({'success': False, 'error': '提交的检验规格与本单快照不一致，请重新加载后核对'}), 409
        for original, submitted_check in zip(insp.get('checks') or [], checks):
            if original.get('sample_serials') and submitted_check.get('sample_serials') != original['sample_serials']:
                return jsonify(success=False, error='导入样本的产品序列号不能在完成时修改，请重新导入或核对来源'), 409
        from iqc_pd_import import PdImportError, validate_pd_evidence
        try:
            if not waiver:
                validate_pd_evidence(sb, insp, checks)
        except PdImportError as exc:
            return jsonify({'success': False, 'error': str(exc), **exc.details}), exc.status
        missing_items = inspection_missing_items(checks, insp.get('sampling'))
        if missing_items and not waiver:
            return jsonify({'success': False,
                            'error': '检验资料未完整：' + '、'.join(c['item'] for c in missing_items),
                            'missing_items': missing_items}), 400
        if result == '完全合格' and any(inspection_item_state(c, insp.get('sampling')) == 'FAIL' for c in checks):
            return jsonify({'success': False, 'error': '有检验项目 FAIL，不能判完全合格'}), 400
        now = datetime.now(_CN).isoformat()
        issue_no = insp.get('issue_no')
        create_issue = False
        if result not in ('完全合格', WAIVER_RESULT):
            try:
                create_issue = not issue_no or not _quality_issue_exists(sb, issue_no)
            except Exception:
                return jsonify({'success': False, 'error': '无法核对已有品质议题，请稍后按原编号恢复，检验未提交',
                                'issue_no': issue_no, 'recovery_required': True}), 500
        if create_issue and not issue_no:
            issue_no = _gen_issue_no(sb)
        completion = {
            'result': result, 'accepted_qty': acc, 'rejected_qty': rej,
            'note': waiver_note if waiver else str(d.get('note') or ''), 'checks': checks,
            'inspector': inspector, 'status': '已完成',
            'issue_no': issue_no, 'completed_at': now,
        }
        updated = _conditional_iqc_update(sb, insp, completion)
        if not updated:
            return jsonify({'success': False, 'error': '检验单已被其他操作修改，请重新加载后核对，原输入未提交'}), 409
        if create_issue:
            issue = {
                'issue_no': issue_no, 'source': 'IQC',
                'asn_no': insp.get('asn_no'), 'po_no': insp.get('po_no'),
                'supplier_name': insp.get('supplier_name'),
                'material': insp.get('material'), 'material_code': insp.get('material_code'),
                # IQC 议题挂的是 ZB 子件,经 BOM 反查归属产品(反查不到就留空)
                'product_code': _infer_product_code(sb, insp.get('material_code')),
                'severity': result,
                'description': str(d.get('note') or '') or f'IQC判定[{result}] 拒收{rej:g}',
                'qty_involved': rej or insp.get('qty'),
                'handler': inspector,
                'opened_by': inspector, 'opened_by_name': inspector,
            }
            try:
                _insert_drop_missing(sb, 'quality_issue', issue)
            except Exception:
                try:
                    created = _quality_issue_exists(sb, issue_no)
                except Exception:
                    return jsonify({'success': False,
                                    'error': '品质开单响应异常且暂时无法确认结果，检验记录待恢复，请刷新后按原议题号重试',
                                    'issue_no': issue_no, 'recovery_required': True}), 500
                if not created:
                    rollback = {key: insp.get(key) for key in completion}
                    try:
                        restored = _conditional_iqc_update(sb, updated, rollback)
                    except Exception:
                        return jsonify({'success': False,
                                        'error': '品质议题未创建，检验回滚结果未确认，请先刷新核对并按原议题号恢复',
                                        'issue_no': issue_no, 'recovery_required': True}), 500
                    if not restored:
                        return jsonify({'success': False,
                                        'error': '品质议题未创建，检验单已有其他修改而未回滚，请刷新核对后恢复',
                                        'issue_no': issue_no, 'recovery_required': True}), 409
                    return jsonify({'success': False,
                                    'error': '品质议题创建失败，本次检验完成已撤回，原检验数据已保留，请重试',
                                    'issue_no': issue_no, 'inspection_rolled_back': True}), 500
            # 开单即建固定格式文档并发品质群;失败不影响检验单提交
            from quality_issue_doc import ensure_doc_safe
            ensure_doc_safe(issue_no, inspector, inspector)
        # 回写ASN → 供应商门户可见。分批检验时汇总该ASN全部检验单,避免后一张覆盖前一张
        if insp.get('asn_id'):
            sibs = sb.table('iqc_inspection').select('accepted_qty,rejected_qty,result,note,issue_no,status')                 .eq('asn_id', insp['asn_id']).execute().data or []
            t_acc = sum(float(x.get('accepted_qty') or 0) for x in sibs)
            t_rej = sum(float(x.get('rejected_qty') or 0) for x in sibs)
            done = [x for x in sibs if x.get('result')]
            # 结论取最严的一档(RESULTS 越靠后越严重)
            worst = max((x['result'] for x in done if x.get('result') in RESULTS),
                        key=lambda r: RESULTS.index(r), default=result)
            notes = ' | '.join(x['note'] for x in done if x.get('note'))
            issues = ','.join(sorted({x['issue_no'] for x in done if x.get('issue_no')}))
            sb.table('supplier_asn').update({
                'accepted_qty': t_acc, 'rejected_qty': t_rej,
                'iqc_result': worst, 'iqc_note': notes[:900],
                'issue_no': issues or issue_no,
                'status': '待入库' if t_acc > 0 else '拒收',
            }).eq('id', insp['asn_id']).execute()
        # 本批判定数 < 申报数 → 自动把剩余拆成待检单,直接出现在「待检」里
        split_id = split_qty = None
        try:
            fresh = (sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or [{}])[0]
            split_id, split_qty = _split_remaining(sb, fresh)
        except Exception:
            import traceback; traceback.print_exc()
        return jsonify({'success': True, 'issue_no': issue_no,
                        'split_id': split_id, 'split_qty': split_qty})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _split_remaining(sb, o):
    """把未检数量拆成一张新的待检单;原单数量收敛。返回 (new_id, rest) 或 (None, 0)"""
    total = float(o.get('qty') or 0)
    acc = float(o.get('accepted_qty') or 0)
    rej = float(o.get('rejected_qty') or 0)
    rest = total - acc - rej
    if rest <= 0:
        return None, 0
    row = {
        'asn_id': o.get('asn_id'), 'asn_no': o.get('asn_no'), 'po_no': o.get('po_no'),
        'po_record_id': o.get('po_record_id'), 'supplier_name': o.get('supplier_name'),
        'material': o.get('material'), 'material_code': o.get('material_code'),
        'qty': rest, 'status': '待检',
        'note': f"续检单:承接 {o.get('asn_no')} 剩余 {rest:g} pcs(首批已判定 {acc + rej:g})",
    }
    snap = _std_snapshot(sb, o.get('material_code') or '', rest)
    if snap:
        row.update(snap)
    _with_iqc_no(sb, row)
    try:
        res = sb.table('iqc_inspection').insert(row).execute()
    except Exception:
        row.pop('iqc_no', None)
        res = sb.table('iqc_inspection').insert(row).execute()
    new_id = (res.data or [{}])[0].get('id')
    sb.table('iqc_inspection').update({
        'qty': acc + rej,
        'note': ((o.get('note') or '') + f" | 分批检验:本单{acc + rej:g}pcs,余{rest:g}pcs转续检单").strip(' |'),
    }).eq('id', o['id']).execute()
    return new_id, rest


# ---------- 从产线数据导入 ----------
# 检验项名(客户报告式: "L(uH) 2-3" / "Q值 6-5" / "DCR(mΩ) 2-3" / "电容 P+ - S+")
# ↔ 工位软件测试项名("Lx_2-3(uH)" / "Q_6-5" / "Dcr_2-3(mOhm)" / "Cx_2-6(nF)")
# 都归一成 (类型, 引脚) 再对。
_IMP_TYPE = {'L': 'L', 'LX': 'L', 'Q': 'Q', 'Q值': 'Q', 'LK': 'LK', 'DCR': 'DCR', 'RDC': 'DCR',
             'CX': 'CX', 'C': 'CX', '电容': 'CX', 'TURN': 'TURN', 'N': 'TURN',
             'NTC': 'DCR',      # NTC 7-8 在工位上按直流电阻测(Dcr_7-8(kOhm))
             '等效N': 'EQN', 'EQN': 'EQN', '等效': 'EQN'}
# 22KW 引脚定义:P+/S+ = 2/6, P-/S- = 3/5(按产品引脚推定,检验人可核)
_IMP_PINS = {'P+ - S+': '2-6', 'P+-S+': '2-6', 'P- - S-': '3-5', 'P--S-': '3-5'}
# TR(mV) 是 1 V 激励下次级 6-5 的感应电压。工位只测匝比 Turn_6-5(以 2-3 为 1),
# 所以 TR(mV) = Turn_6-5 × 1000;规格 730 mV ±15% 对应匝比约 0.73。
_IMP_TR_PINS = '6-5'
# 单位换算:只认写明了的单位(区分大小写:m=毫,M=兆)。工位测试项名没写单位的照原值导入,
# 不去猜——例如代工厂的 Dcr_7-8 没写单位、实际是 Ω。
_IMP_UNIT = {'mOhm': 1e-3, 'mΩ': 1e-3, 'Ohm': 1.0, 'Ω': 1.0, 'kOhm': 1e3, 'KOhm': 1e3,
             'kΩ': 1e3, 'KΩ': 1e3, 'MOhm': 1e6, 'MΩ': 1e6}


@iqc_bp.route('/api/erp/iqc/<iqc_id>/pd-candidates', methods=['GET'])
def iqc_pd_candidates(iqc_id):
    """Read authenticated final PD candidates without changing the inspection."""
    from pdtest_api import _reader_auth
    from iqc_pd_import import PdImportError, candidate_payload
    if not _reader_auth():
        return jsonify({'success': False, 'error': '请登录ERP后读取PD记录'}), 401
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        try:
            page, limit = int(request.args.get('page', '0')), int(request.args.get('limit', '100'))
        except (TypeError, ValueError):
            raise PdImportError('PD查询分页参数无效') from None
        return jsonify(candidate_payload(sb, rows[0], request.args.get('q', '').strip(), page, limit,
                                         request.args.get('days', 'all')))
    except PdImportError as exc:
        return jsonify({'success': False, 'error': str(exc), **exc.details}), exc.status
    except Exception:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': 'PD记录暂时无法读取，请稍后重试'}), 503


def _pd_import_actor():
    """Resolve review attribution from verified credentials, never from request-body names."""
    from erp_write_context import delegated_actor
    delegated = delegated_actor()
    if delegated:
        return delegated['email']
    import hmac
    agent = os.getenv('AI_ACCESS_TOKEN', '')
    if agent and hmac.compare_digest(request.headers.get('X-SOAI-Token', ''), agent):
        return 'SOAI'
    auth = request.headers.get('Authorization', '')
    if not auth.lower().startswith('bearer '):
        return None
    from services.auth_service import AuthService
    user = AuthService().get_user_from_token(auth.split(' ', 1)[1])
    return user.get('email') if user else None


@iqc_bp.route('/api/erp/iqc/<iqc_id>/import-pd-tests', methods=['POST'])
def iqc_import_pd_tests(iqc_id):
    """Import PD evidence into its matching item using the same reader authorization."""
    from pdtest_api import _reader_auth
    from iqc_pd_import import PdImportError, import_pd_tests
    if not _reader_auth():
        return jsonify({'success': False, 'error': '请登录ERP后导入PD记录'}), 401
    try:
        actor = _pd_import_actor()
        if not actor:
            return jsonify({'success': False, 'error': '无法确认PD条件核对人的登录身份，请重新登录'}), 401
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise PdImportError('PD导入请求须为JSON对象')
        if _pending_standard_changed(sb, rows[0]):
            raise PdImportError('现行标准已更新，请重新加载检验单后再导入', status=409)
        return jsonify(import_pd_tests(sb, rows[0], body, actor=actor))
    except PdImportError as exc:
        return jsonify({'success': False, 'error': str(exc), **exc.details}), exc.status
    except Exception:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': 'PD导入未确认，请刷新检验单核对后重试'}), 503


@iqc_bp.route('/api/erp/iqc/<iqc_id>/pd-evidence', methods=['GET'])
def iqc_pd_evidence(iqc_id):
    """Read the current PD import's verified evidence manifest with ERP authorization."""
    from pdtest_api import _reader_auth
    from iqc_pd_import import PdImportError, read_pd_evidence
    if not _reader_auth():
        return jsonify({'success': False, 'error': '请登录ERP后读取PD导入依据'}), 401
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        return jsonify(read_pd_evidence(sb, rows[0]))
    except PdImportError as exc:
        return jsonify({'success': False, 'error': str(exc), **exc.details}), exc.status
    except Exception:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': 'PD导入依据暂时无法读取'}), 503


def _imp_key(name):
    import re as _re
    s = str(name or '').strip()
    if not s:
        return None
    pins = None
    m = _re.search(r'(\d+)\s*[-~]\s*(\d+)', s)
    if m:
        pins = f'{m.group(1)}-{m.group(2)}'
    else:
        for k, v in _IMP_PINS.items():
            if k.replace(' ', '') in s.replace(' ', ''):
                pins = v
                break
    t = _re.match(r'^([A-Za-z\u4e00-\u9fff]+)', s)
    typ = (t.group(1) if t else '').upper()
    if typ == 'TR':                          # 「TR(mv) p-~s-」:按匝比 6-5 对
        return ('TURN', pins if m else _IMP_TR_PINS)
    typ = _IMP_TYPE.get(typ) or _IMP_TYPE.get(typ.rstrip('值'))
    if not typ:
        return None
    if typ == 'EQN':
        return ('EQN', '')
    if not pins:
        return None
    return (typ, pins)


# 新版模板(2026-10 起)用中文项名 + 「测试端」列写引脚,如
#   电感（L(1)=L(k)+L(m)） / PIN2—PIN3、品质因数（Q） / PIN6—PIN5、热敏电阻测试(R(ntc)) / PIN7—PIN8。
# 项名只定类型(按顺序找,漏感 要排在 电感 前面),引脚从测试端读。
_IMP_CN_TYPE = (('漏感', 'LK'), ('电感', 'L'), ('品质因数', 'Q'), ('谐振电容', 'CX'), ('寄生电容', 'CX'),
                ('热敏电阻', 'DCR'), ('直流电阻', 'DCR'), ('匝比', 'TURN'))


def _imp_pins(text):
    """测试端文字 → 'a-b'。认不出返回 None。
    PIN2—PIN3、PIN6—PIN5（PIN2,3短接）、PIN1-PIN2 → 第一对引脚;
    PIN2,3—PIN6,5(绕组对绕组,匝比用)→ 次级绕组 '6-5',与工位 Turn_6-5(以 2-3 为 1)同口径;
    (2或3)TO (6或5)(原副边寄生电容)→ 各取第一个 '2-6',对工位 Cx_2-6。"""
    s = str(text or '')
    m = _re.search(r'PIN\s*(\d+)\s*[—–\-~]+\s*PIN\s*(\d+)', s, _re.I)
    if m:
        return f'{m.group(1)}-{m.group(2)}'
    m = _re.search(r'PIN\s*\d+\s*[,，]\s*\d+\s*[—–\-~]+\s*PIN\s*(\d+)\s*[,，]\s*(\d+)', s, _re.I)
    if m:
        return f'{m.group(1)}-{m.group(2)}'
    m = _re.search(r'(\d+)\s*或\s*\d+\s*\)?\s*TO\s*\(?\s*(\d+)\s*或', s, _re.I)
    if m:
        return f'{m.group(1)}-{m.group(2)}'
    return None


def _imp_check_key(check):
    """检验项 → (类型, 引脚)。老模板(L(uH) 2-3 这类)看项名;新模板中文项名再看测试端。"""
    k = _imp_key(check.get('item'))
    if k:
        return k
    name = str(check.get('item') or '')
    typ = next((t for word, t in _IMP_CN_TYPE if word in name), None)
    if not typ:
        return None
    pins = _imp_pins(check.get('pin')) or _imp_pins(check.get('condition'))
    return (typ, pins) if pins else None


def _imp_scale(check, test_key):
    """工位测试值 × 这个系数 = 检验项单位下的值。对不上单位就是 1(原值导入)。"""
    import re as _re
    unit = str(check.get('unit') or '').strip()
    ck = _imp_check_key(check)
    if ck and ck[0] == 'TURN' and unit.lower() == 'mv':
        return 1000.0                        # 匝比 → 1 V 激励下的 mV
    m = _re.search(r'\(([^()]*)\)\s*$', str(test_key or ''))
    src = _IMP_UNIT.get(m.group(1).strip()) if m else None
    dst = _IMP_UNIT.get(unit)
    return src / dst if src and dst else 1.0


@iqc_bp.route('/api/erp/iqc/<iqc_id>/import-tests', methods=['POST'])
def iqc_import_tests(iqc_id):
    """把选中的工位测试记录灌进检验项样本。body: {record_ids:[...], mode: replace|append}
    只动能对上名字的计量项(電氣),其它项不碰;样本按记录时间顺序,一条记录=一个样本。"""
    d = request.get_json() or {}
    ids = [str(x) for x in (d.get('record_ids') or []) if x]
    mode = d.get('mode') or 'replace'
    # 前端按物件选时带上分类:{record_id: qualified|warning|unqualified},用于预填允收/拒收与备注
    cats = d.get('categories') or {}
    if not ids:
        return jsonify({'success': False, 'error': '没有选中记录'}), 400
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        insp = rows[0]
        if insp.get('status') not in ('待检',):
            return jsonify({'success': False, 'error': f"状态[{insp.get('status')}]不能导入"}), 400
        if _pending_standard_changed(sb, insp):
            return jsonify({'success': False, 'error': '现行标准已更新，请重新加载检验单后再导入；已保存的测量数据保留'}), 409
        expected = d.get('standard_fingerprint')
        if expected is not None and expected != _standard_fingerprint(insp):
            return jsonify({'success': False, 'error': '检验标准快照已变化，请重新加载后再导入'}), 409
        checks = deepcopy(insp.get('checks') or [])
        if not any(c.get('category') for c in checks):
            return jsonify({'success': False, 'error': '该检验单没有结构化检验标准,先到检验标准配置绑定'}), 400
        recs = []
        for i in range(0, len(ids), 200):
            recs += (sb.table('test_records').select('id,timestamp,record_number,serial_code,core_number,overall,items,station,company')
                     .in_('id', ids[i:i + 200]).execute().data or [])
        if not recs:
            return jsonify({'success': False, 'error': '选中的记录不存在'}), 404
        recs.sort(key=lambda r: str(r.get('timestamp') or ''))
        selected_serials = [r.get('record_number') or r.get('core_number') or r.get('serial_code') for r in recs]
        known_serials = [s for s in selected_serials if s]
        if len(set(known_serials)) != len(known_serials):
            return jsonify(success=False, error='同一产品序列号选择了多条记录，请每颗只选一条最新记录'), 400
        # 测试项名 → 归一键
        tkeys = {}
        for r in recs:
            for k in (r.get('items') or {}).keys():
                if k not in tkeys:
                    tkeys[k] = _imp_key(k)
        matched, unmatched = [], []
        for c in checks:
            if c.get('tol_type') == '目视' or c.get('judge') == '计数':
                continue
            ck = _imp_check_key(c)
            tk = next((k for k, v in tkeys.items() if v and ck and v == ck), None)
            if not tk:
                unmatched.append(c.get('item'))
                continue
            vals, sample_serials = [], []
            scale = _imp_scale(c, tk)
            for r in recs:
                v = (r.get('items') or {}).get(tk)
                try:
                    if v is not None:
                        vals.append(str(round(float(v) * scale, 6)))
                        sample_serials.append(str(r.get('record_number') or r.get('core_number') or r.get('serial_code') or ''))
                except (TypeError, ValueError):
                    pass
            if not vals:
                unmatched.append(c.get('item'))
                continue
            if mode == 'append':
                combined = list(c.get('samples') or [])
                codes = list(c.get('sample_serials') or [])
                codes += [''] * (len(combined) - len(codes))
                for value, code in zip(vals, sample_serials):
                    if code and code in codes:
                        combined[codes.index(code)] = value
                    else:
                        combined.append(value); codes.append(code)
                c['samples'], c['sample_serials'] = combined, codes
            else:
                c['samples'], c['sample_serials'] = vals, sample_serials
            c['src_key'] = tk
            lo, up = c.get('lower'), c.get('upper')
            ok = True
            for sv in c['samples']:
                try:
                    fv = float(sv)
                except (TypeError, ValueError):
                    continue
                if (lo is not None and fv < lo) or (up is not None and fv > up):
                    ok = False
                    break
            c['pass'] = ok
            matched.append({'item': c.get('item'), 'key': tk, 'n': len(vals)})
        if cats:
            n_q = sum(1 for r in recs if cats.get(r['id']) == 'qualified')
            n_w = sum(1 for r in recs if cats.get(r['id']) == 'warning')
            n_u = sum(1 for r in recs if cats.get(r['id']) == 'unqualified')
            n_pass, n_fail = n_q + n_w, n_u          # ERP 口径:最终合格 = 合格 + 异常待复测
        else:
            n_q = n_w = n_u = 0
            n_pass = sum(1 for r in recs if str(r.get('overall') or '').upper() == 'PASS')
            n_fail = len(recs) - n_pass
        idents = [r.get('record_number') or r.get('core_number') or r.get('serial_code') or '' for r in recs]
        stations = sorted({f"{r.get('company') or ''}/{r.get('station') or ''}" for r in recs})
        note_tag = (f"[产线数据导入 {len(recs)}颗 {','.join(stations)} {datetime.now(_CN).strftime('%m-%d %H:%M')}"
                    + (f" 合格{n_q}/警告{n_w}/不合格{n_u}" if cats else '') + ']')
        updated = _conditional_iqc_update(sb, insp, {'checks': checks})
        if not updated:
            return jsonify({'success': False, 'error': '检验单已被其他操作修改，请重新加载后再导入'}), 409
        return jsonify({'success': True, 'checks': checks,
                        'standard_fingerprint': _standard_fingerprint(updated),
                        'summary': {'n': len(recs), 'pass': n_pass, 'fail': n_fail,
                                    'qualified': n_q, 'warning': n_w, 'unqualified': n_u,
                                    'matched': matched, 'unmatched': unmatched,
                                    'identifiers': idents, 'stations': stations, 'tag': note_tag},
                        'suggested': {'accepted': n_pass, 'rejected': n_fail}})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/continue', methods=['POST'])
def iqc_continue(iqc_id):
    """分批检验:把本单未检的数量拆成一张新的待检单(重新填报,独立抽样/结论/报告)。
    原单数量收敛为「已判定数(允收+拒收)」,两张单加起来仍等于ASN申报数。"""
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        o = rows[0]
        total = float(o.get('qty') or 0)
        acc = float(o.get('accepted_qty') or 0)
        rej = float(o.get('rejected_qty') or 0)
        rest = total - acc - rej
        if rest <= 0:
            return jsonify({'success': False, 'error': '该单没有未检数量'}), 400
        row = {
            'asn_id': o.get('asn_id'), 'asn_no': o.get('asn_no'), 'po_no': o.get('po_no'),
            'po_record_id': o.get('po_record_id'), 'supplier_name': o.get('supplier_name'),
            'material': o.get('material'), 'material_code': o.get('material_code'),
            'qty': rest, 'status': '待检',
            'note': f"续检单:承接 {o.get('asn_no')} 剩余 {rest:g} pcs(首批已判定 {acc + rej:g})",
        }
        if o.get('receiving_context'):
            row['receiving_context'] = {**o['receiving_context'], 'batch_number': ''}
        # 续检批次需要新的入库批号，其他收货信息沿用。
        # 按新批量重算抽样数,标准版本重新快照
        snap = _std_snapshot(sb, o.get('material_code') or '', rest)
        if snap:
            row.update(snap)
        _with_iqc_no(sb, row)
        try:
            res = sb.table('iqc_inspection').insert(row).execute()
        except Exception:
            row.pop('iqc_no', None)
            res = sb.table('iqc_inspection').insert(row).execute()
        new_id = (res.data or [{}])[0].get('id')
        # 原单数量收敛,未检归零
        sb.table('iqc_inspection').update({
            'qty': acc + rej,
            'note': ((o.get('note') or '') + f" | 分批检验:本单{acc + rej:g}pcs,余{rest:g}pcs转续检单").strip(' |'),
        }).eq('id', iqc_id).execute()
        return jsonify({'success': True, 'id': new_id, 'qty': rest})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/mark-inbound', methods=['POST'])
def iqc_mark_inbound(iqc_id):
    """从IQC入库完成后调用。支持分批收货:
       body {qty: 本次入库数, close: 是否结案}
       累计入库 < 申报总数 且未结案 → 保持「已完成」,继续留在从IQC入库列表里收剩下的;
       收满或显式结案 → 「已入库」+ ASN 已收货。"""
    d = request.get_json(silent=True) or {}
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        insp = rows[0]
        if insp.get('receiving_context'):
            if not d.get('close') or float(d.get('qty') or 0) != 0:
                return jsonify({'success': False, 'error': '仓库送检单由入库接口自动回写数量，请勿重复标记'}), 400
            if insp.get('status') != '已完成':
                return jsonify({'success': False, 'error': '该检验单当前不能结案'}), 409
        total = float(insp.get('qty') or 0)                    # ASN 申报总数(如42)
        prev = float(insp.get('inbounded_qty') or 0)
        try:
            this = float(d.get('qty') or 0)
        except (TypeError, ValueError):
            this = 0
        if this <= 0 and not insp.get('receiving_context'):      # 没传数量(老前端/全拒收完结) → 视为一次性收完
            this = max(float(insp.get('accepted_qty') or 0) - prev, 0)
        done_qty = prev + this
        rejected = float(insp.get('rejected_qty') or 0)
        # 闭环条件:已入库 + 已拒收 覆盖了申报总数(剩余全部有归属),或人工结案
        close = bool(d.get('close')) or done_qty + rejected >= total - 1e-6 or total <= 0

        upd = {'inbounded_qty': done_qty}
        if close:
            upd['status'] = '已入库'
        try:
            sb.table('iqc_inspection').update(upd).eq('id', iqc_id).execute()
        except Exception:                                       # inbounded_qty 列还没建
            if close:
                sb.table('iqc_inspection').update({'status': '已入库'}).eq('id', iqc_id).execute()
            close = True
        if close and insp.get('asn_id'):
            # 分批检验时一个ASN有多张检验单,全部闭环才算已收货
            sibs = sb.table('iqc_inspection').select('id,status')                 .eq('asn_id', insp['asn_id']).execute().data or []
            all_done = all(x['id'] == iqc_id or x.get('status') == '已入库' for x in sibs)
            if all_done:
                sb.table('supplier_asn').update({
                    'status': '已收货',
                    'received_at': datetime.now(_CN).isoformat(),
                }).eq('id', insp['asn_id']).execute()
        return jsonify({'success': True, 'inbounded_qty': done_qty,
                        'remaining': max(total - done_qty, 0), 'closed': close})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------- 检验要求模板 ----------

@iqc_bp.route('/api/erp/iqc/requirements', methods=['GET', 'POST'])
def iqc_requirements():
    """GET ?scope_type=&scope_key= 查; POST {scope_type, scope_key, items} 建/改(品质角色)"""
    sb = _sb()
    if request.method == 'GET':
        try:
            q = sb.table('iqc_requirement').select('*')
            st, sk = request.args.get('scope_type'), request.args.get('scope_key')
            if st:
                q = q.eq('scope_type', st)
            if sk:
                q = q.eq('scope_key', sk)
            return jsonify({'success': True, 'items': q.execute().data or []})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500
    d = request.get_json() or {}
    st, sk = d.get('scope_type'), str(d.get('scope_key') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    if st not in ('material', 'category') or not sk:
        return jsonify({'success': False, 'error': 'scope_type须为material/category且scope_key必填'}), 400
    from role_api import get_role
    if by not in set(get_role('quality')) | set(get_role('admin')):
        return jsonify({'success': False, 'error': '仅品质角色可维护检验要求'}), 403
    try:
        sb.table('iqc_requirement').upsert(
            {'scope_type': st, 'scope_key': sk, 'items': d.get('items') or [],
             'updated_at': datetime.now(_CN).isoformat()},
            on_conflict='scope_type,scope_key').execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------- 品质异常 ----------

def _infer_product_code(sb, material_code, explicit=''):
    """议题挂的成品料号(= 项目标识)。前端显式给了就用;没给才推断:
      ① material_code 本身就是成品料号(product_project.part_no)→ 用它
         ——开单弹窗那两个框都能自由输入,实测有 7 条把成品料号填进了 ZB 框
      ② 是 ZB 子件 → 经 BOM 反查产品,**只有唯一归属才认**
    推不出来返回空,不硬猜:挂错产品比不挂更麻烦。
    """
    ex = str(explicit or '').strip()
    if ex:
        return ex
    code = str(material_code or '').strip()
    if not code:
        return ''
    try:
        projs = sb.table('product_project').select('part_no,product_name').execute().data or []
        parts = {str(p.get('part_no') or '').strip() for p in projs if p.get('part_no')}
        if code in parts:
            return code
        if not code.upper().startswith('ZB-'):
            return ''
        name2part = {str(p.get('product_name') or '').strip(): str(p.get('part_no') or '').strip()
                     for p in projs if p.get('product_name') and p.get('part_no')}
        links = (sb.table('bom_position_subitem').select('position_id')
                 .eq('subitem_code', code).execute().data or [])
        pids = [l.get('position_id') for l in links if l.get('position_id')]
        if not pids:
            return ''
        pos = sb.table('bom_position').select('id,product_name').in_('id', pids).execute().data or []
        hits = {name2part.get(str(p.get('product_name') or '').strip()) for p in pos}
        hits.discard(None)
        hits.discard('')
        return next(iter(hits)) if len(hits) == 1 else ''
    except Exception:
        import traceback; traceback.print_exc()
        return ''


def _insert_drop_missing(sb, table, row):
    """列还没加(迁移 SQL 没跑)时自动去掉该列重试——新字段绝不能挡住开单"""
    import re as _re
    r = dict(row)
    for _ in range(4):
        try:
            return sb.table(table).insert(r).execute()
        except Exception as e:
            m = _re.search(r"Could not find the '(\w+)' column", str(e))
            if m and m.group(1) in r:
                r.pop(m.group(1))
                continue
            raise


@iqc_bp.route('/api/erp/quality-issues/create', methods=['POST'])
def quality_issue_create():
    """手工新增品质议题(过程问题,非IQC来源)。可挂订单/ZB/料号,具体内容走飞书文档。
    body:{description*, severity?, order_no?, material_code?, material?, supplier_name?, qty_involved?, doc_url?, by}
    失败时返回 {success:false, error:'<哪一步>失败：<报错>', effect_state} 并把堆栈打进日志(以前只回给调用方,日志里查不到)。
    写议题表之前失败 effect_state='not_started'(确定没开单,SOAI 不必暂停其他写入);
    写表那一步及之后失败是 'unknown'(可能已落库,调用方要先按来源核实)。"""
    d = request.get_json() or {}
    desc = str(d.get('description') or '').strip()
    if not desc:
        return jsonify({'success': False, 'error': '请填问题简述', 'effect_state': 'not_started'}), 400
    evidence = d.get('source_evidence')
    if evidence is not None:
        from harness_api import _coo_key_ok
        if not _coo_key_ok():
            return jsonify(success=False, error='Source evidence requires COO authentication', effect_state='not_started'), 403
        from quality_source import validate
        try:
            evidence = validate(evidence)
        except ValueError as error:
            return jsonify(success=False, error=str(error), effect_state='not_started'), 400
    stage = '连接数据库'
    try:
        sb = _sb()
        stage = '生成议题号'
        issue_no = _gen_issue_no(sb)
        stage = '整理议题字段'
        row = {
            'issue_no': issue_no,
            'source': str(d.get('source') or '过程'),
            'po_no': str(d.get('order_no') or '').strip(),
            'material_code': str(d.get('material_code') or '').strip(),
            'material': str(d.get('material') or '').strip(),
            'product_code': _infer_product_code(sb, d.get('material_code'), d.get('product_code')),
            'supplier_name': str(d.get('supplier_name') or '').strip(),
            'severity': str(d.get('severity') or '过程异常'),
            'description': desc,
            'doc_url': str(d.get('doc_url') or '').strip(),
            'handler': str(d.get('by') or ''),
            'opened_by': str(d.get('by') or ''),
            'opened_by_name': str(d.get('by_name') or d.get('by') or ''),
        }
        if evidence is not None:
            from quality_source import save
            stage = '按来源消息查重'
            # files 是 jsonb 数组:包含查询要传 JSON 字符串。直接传 Python 列表会被拼成数组字面量
            # (线上报 22P02 invalid input syntax for type json),带来源开单从 10-19 起每次都卡在这一步。
            import json as _json
            existing = sb.table('quality_issue').select('issue_no').contains('files', _json.dumps(
                [{'source_message_id': evidence['message_id']}])).execute().data or []
            if existing:
                return jsonify(success=True, issue_no=existing[0]['issue_no'], reused=True)
            stage = '保存群内原始反馈'
            row['files'] = [save(sb, evidence, row['opened_by'])]
        try:
            q = float(d.get('qty_involved') or 0)
            if q > 0:
                row['qty_involved'] = q
        except (TypeError, ValueError):
            pass
        stage = '写入品质议题表'
        _insert_drop_missing(sb, 'quality_issue', row)
        stage = '开单后建议题文档'
        # 开单即建固定格式文档并发品质群;失败不影响开单
        from quality_issue_doc import ensure_doc_safe
        ensure_doc_safe(issue_no, row.get('opened_by') or '', row.get('opened_by_name') or '')
        return jsonify({'success': True, 'issue_no': issue_no})
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f'[quality-issues/create] {stage}失败: {type(e).__name__}: {e}', flush=True)
        written = stage in ('写入品质议题表', '开单后建议题文档')
        return jsonify({'success': False, 'error': f'{stage}失败：{type(e).__name__}: {e}',
                        'effect_state': 'unknown' if written else 'not_started'}), 500


@iqc_bp.route('/api/erp/asn/<asn_id>/void', methods=['POST'])
def erp_asn_void(asn_id):
    """ERP侧作废ASN(测试单/误报废弃)。status→已取消"""
    try:
        sb = _sb()
        rows = sb.table('supplier_asn').select('id,asn_no,status').eq('id', asn_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': 'ASN不存在'}), 404
        sb.table('supplier_asn').update({'status': '已取消'}).eq('id', asn_id).execute()
        return jsonify({'success': True, 'asn_no': rows[0].get('asn_no')})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/void', methods=['POST'])
def iqc_void(iqc_id):
    """作废检验单(测试/误建)。status→已作废,不再计入任何角标"""
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('id').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        sb.table('iqc_inspection').update({'status': '已作废'}).eq('id', iqc_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/quality-issues/<issue_id>/delete', methods=['POST'])
def quality_issue_delete(issue_id):
    """删除议题(测试数据清理用;正常议题请走关闭留痕)"""
    try:
        sb = _sb()
        rows = sb.table('quality_issue').select('issue_no').eq('id', issue_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '议题不存在'}), 404
        sb.table('quality_issue').delete().eq('id', issue_id).execute()
        return jsonify({'success': True, 'issue_no': rows[0].get('issue_no')})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/quality-issues/<issue_id>/upload-file', methods=['POST'])
def quality_issue_upload(issue_id):
    """议题附件上传(如供应商8D报告)。multipart 'file'(可多个) + form: by"""
    try:
        sb = _sb()
        rows = sb.table('quality_issue').select('files').eq('id', issue_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '议题不存在'}), 404
        files = list(rows[0].get('files') or [])
        by = str(request.form.get('by') or '')
        added = 0
        for fl in request.files.getlist('file'):
            if not fl or not fl.filename:
                continue
            ext = os.path.splitext(fl.filename or '')[1][:10] or '.bin'
            path = f"quality-issue/{issue_id}/{uuid.uuid4().hex[:8]}{ext}"
            mime = fl.mimetype or mimetypes.guess_type(fl.filename or '')[0] or 'application/octet-stream'
            sb.storage.from_(_BUCKET).upload(path, fl.read(), {'content-type': mime})
            files.append({'title': fl.filename, 'file_url': sb.storage.from_(_BUCKET).get_public_url(path),
                          'uploaded_by': by, 'at': datetime.now(_CN).isoformat()})
            added += 1
        if added:
            sb.table('quality_issue').update({'files': files}).eq('id', issue_id).execute()
        return jsonify({'success': True, 'added': added, 'files': files})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/quality-issues/<issue_id>/remove-file', methods=['POST'])
def quality_issue_remove_file(issue_id):
    """删议题附件。body: {file_url}"""
    d = request.get_json() or {}
    url = str(d.get('file_url') or '').strip()
    try:
        sb = _sb()
        rows = sb.table('quality_issue').select('files,status').eq('id', issue_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '议题不存在'}), 404
        if rows[0].get('status') == '关闭':
            return jsonify({'success': False, 'error': '已关闭的议题不能删附件'}), 400
        files = [x for x in (rows[0].get('files') or []) if x.get('file_url') != url]
        sb.table('quality_issue').update({'files': files}).eq('id', issue_id).execute()
        return jsonify({'success': True, 'files': files})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/quality-issues', methods=['GET'])
def quality_issues():
    status = (request.args.get('status') or '').strip()
    try:
        q = _sb().table('quality_issue').select('*')
        if status:
            q = q.eq('status', status)
        # 按成品料号筛:项目/产品维度聚合议题靠这个(product_code = product_project.part_no)
        prod = (request.args.get('product') or '').strip()
        if prod:
            q = q.eq('product_code', prod)
        rows = q.order('created_at', desc=True).limit(500).execute().data or []
        return jsonify({'success': True, 'items': rows})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/quality-issues/<issue_id>/update', methods=['POST'])
def quality_issue_update(issue_id):
    """改状态/处理人/处理结果。body: {status?, handler?, resolution?, by}"""
    d = request.get_json() or {}
    upd = {}
    by = str(d.get('by') or '').strip()
    if d.get('status') in ('开启', '处理中', '关闭'):
        upd['status'] = d['status']
        if d['status'] == '关闭':
            upd['closed_at'] = datetime.now(_CN).isoformat()
            # 闭单人:谁拍板关的要留痕,否则闭环这一步事后查不出人
            if by:
                upd['closed_by'] = by
                upd['closed_by_name'] = str(d.get('by_name') or by)
    for k in ('handler', 'resolution'):
        if k in d:
            upd[k] = str(d.get(k) or '')
    if 'doc_url' in d:
        upd['doc_url'] = str(d.get('doc_url') or '').strip()
    if not upd:
        return jsonify({'success': False, 'error': '没有可改字段'}), 400
    try:
        sb = _sb()
        # 关闭必须有处理文档链接或处理结果:异常单只做简述,具体处理过程沉淀在飞书文档
        if upd.get('status') == '关闭':
            cur = (sb.table('quality_issue').select('doc_url,resolution')
                   .eq('id', issue_id).execute().data or [{}])[0]
            doc = upd.get('doc_url', cur.get('doc_url') or '')
            res = upd.get('resolution', cur.get('resolution') or '')
            if not doc and not res:
                return jsonify({'success': False,
                                'error': '关闭前请贴处理文档链接(飞书)或填写处理结果'}), 400
        sb.table('quality_issue').update(upd).eq('id', issue_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 检验标准配置(飞书模板→解析) + MIL-STD-1916 抽样 ====================
_ERP_APP = site_config.get('ERP_APP_TOKEN')

# MIL-STD-1916 查表(取自客户报告内建表)
_CL_ROWS = [
    (2, 170, 'AAAAAAA'), (171, 288, 'AAAAAAB'), (289, 544, 'AAAAABC'),
    (545, 960, 'AAAABCD'), (961, 1632, 'AAABCDE'), (1633, 3072, 'AABCDEE'),
    (3073, 5440, 'ABCDEEE'), (5441, 9216, 'BCDEEEE'), (9217, 17408, 'CDEEEEE'),
    (17409, 30720, 'DEEEEEE'), (30721, 10**10, 'EEEEEEE'),
]
_VLS = ['VII', 'VI', 'V', 'IV', 'III', 'II', 'I']
_ATTR_N = {
    'A': [1280, 512, 192, 80, 32, 12, 5],
    'B': [1536, 640, 256, 96, 40, 16, 6],
    'C': [2048, 768, 320, 128, 48, 20, 8],
    'D': [2560, 1024, 384, 160, 64, 24, 10],
    'E': [3072, 1280, 512, 192, 80, 32, 12],
}
_VAR_N = {
    'A': [87, 64, 44, 29, 18, 9, 4],
    'B': [92, 69, 49, 32, 20, 11, 5],
    'C': [100, 74, 54, 37, 23, 13, 7],
    'D': [107, 81, 58, 41, 26, 15, 8],
    'E': [113, 87, 64, 44, 29, 18, 9],
}
_VAR_K = {
    'A': [3.27, 3.00, 2.69, 2.40, 2.05, 1.64, 1.21],
    'B': [3.32, 3.07, 2.79, 2.46, 2.14, 1.77, 1.33],
    'C': [3.40, 3.12, 2.86, 2.56, 2.21, 1.86, 1.45],
    'D': [3.46, 3.21, 2.91, 2.63, 2.32, 1.93, 1.56],
    'E': [3.51, 3.27, 3.00, 2.69, 2.40, 2.05, 1.64],
}
_ROMAN = {'Ⅰ': 'I', 'Ⅱ': 'II', 'Ⅲ': 'III', 'Ⅳ': 'IV', 'Ⅴ': 'V', 'Ⅵ': 'VI', 'Ⅶ': 'VII'}


def _norm_vl(v):
    v = str(v or 'II').strip().upper()
    for k, val in _ROMAN.items():
        v = v.replace(k, val)
    return v if v in _VLS else 'II'


def mil1916_sampling(lot, vl, judge):
    """批量+VL+判定方式 → {cl, n, k}。批量<样本数则100%检。"""
    lot = int(max(lot or 1, 1))
    vl = _norm_vl(vl)
    cl = 'A'
    for lo, hi, letters in _CL_ROWS:
        if lo <= lot <= hi:
            cl = letters[_VLS.index(vl)]
            break
    idx = _VLS.index(vl)
    if judge == '计量':
        n, k = _VAR_N[cl][idx], _VAR_K[cl][idx]
    else:
        n, k = _ATTR_N[cl][idx], None
    return {'cl': cl, 'n': min(n, lot), 'k': k, 'full': n >= lot}


def _nominal_num(nominal):
    """标称值转数字。匝比写成「1:0.73」的,取 次级/初级 = 0.73(工位 Turn_6-5 也是这个口径)。"""
    s = str(nominal if nominal is not None else '').strip()
    m = _re.fullmatch(r'(\d+(?:\.\d+)?)\s*[:：]\s*(\d+(?:\.\d+)?)', s)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        if a <= 0:
            raise ValueError(s)
        return b / a
    return float(s)


def _tol_bounds(nominal, tol_type, tol_val):
    """数值+误差方式+误差值 → (lower, upper);目视/解析失败 → (None,None)"""
    try:
        n = _nominal_num(nominal)
    except (ValueError, TypeError):
        return None, None
    t = str(tol_type or '').strip()
    try:
        v = float(tol_val) if str(tol_val).strip() != '' else None
    except (ValueError, TypeError):
        v = None
    if t in ('±%', '+/-%', '±％'):
        return (n * (1 - v / 100), n * (1 + v / 100)) if v is not None else (None, None)
    if t in ('±值', '+/-值', '±'):
        return (n - v, n + v) if v is not None else (None, None)
    if t == 'MAX':
        return None, n
    if t == 'MIN':
        return n, None
    if t == '范围':
        return (n, v) if v is not None else (None, None)
    return None, None


# 等效n 的公差带(±%)。表里 L1/L2/L3 各自 ±6%,这条是独立更严的功能闸门。
_EQ_N_TOL_PCT = 1.0


def _derive_eq_n(items):
    """表里给了 原边电感 / 副边电感 / 原边漏感 三项时,派生一条「等效n」检验项。

    n = √((Lp − Lk)/Ls) —— 与 /tools/n-calc 的 calcNFromValues 同式:磁集成下原边实测
    电感里混着漏感,先扣掉才是励磁分量,不扣会偏大约 7%。
    表里已有「等效n」行则不覆盖;三项缺一、名字有歧义、数值非正,一律返回 None(不猜)。
    """
    if any(str(it.get('item') or '').strip() == '等效n' for it in items):
        return None

    def _one(*must, not_any=()):
        """恰好命中一行的才认;0 行或 >1 行都当没找到。"""
        hit = [it for it in items
               if all(k in str(it.get('item') or '') for k in must)
               and not any(k in str(it.get('item') or '') for k in not_any)]
        return hit[0] if len(hit) == 1 else None

    lp = _one('电感', '原边', not_any=('漏感',)) or _one('电感', '初级', not_any=('漏感',))
    ls = _one('电感', '副边') or _one('电感', '次级')
    lk = _one('漏感')
    if not (lp and ls and lk):
        return None
    try:
        vp, vs, vk = float(lp.get('nominal')), float(ls.get('nominal')), float(lk.get('nominal'))
    except (ValueError, TypeError):
        return None
    if vs <= 0 or vp - vk <= 0:
        return None
    val = round(_math.sqrt((vp - vk) / vs), 4)
    lo, hi = _tol_bounds(val, '±%', f'{_EQ_N_TOL_PCT:g}')
    return {'category': lp.get('category'), 'item': '等效n', 'unit': '',
            'condition': '√((Lp−Lk)/Ls) 计算',
            'nominal': f'{val:.4f}', 'tol_type': '±%', 'tol_val': f'{_EQ_N_TOL_PCT:g}',
            'lower': lo, 'upper': hi,
            'vl': 'II', 'judge': '计量',
            'note': f'派生自 √(({vp:g}−{vk:g})/{vs:g}),±{_EQ_N_TOL_PCT:g}%'}


def _feishu_tok():
    r = _rq.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                 json={'app_id': os.getenv('FEISHU_APP_ID'),
                       'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


@iqc_bp.route('/api/erp/iqc/standards', methods=['GET'])
def iqc_standards():
    """配置列表:只列 自采+已承认 的ZB子件 和 量产成品;合并已配置的标准信息

    带 spec_refs(这条标准依据哪份品质规范)+ specs(公司规范登记表,给前端做选择器)。
    每个品都该有标准、每条标准都该挂在某份规范下——没挂的这里照实显示,不隐身。
    """
    try:
        sb = _sb()
        std = {(r['scope_type'], r['scope_key']): r for r in
               sb.table('iqc_standard').select('*').execute().data or []}
        spec_idx = _company_spec_index(sb)
        out = []
        pos = {p['id']: p for p in sb.table('bom_position').select('*').execute().data or []}
        seen = set()
        for s in sb.table('bom_position_subitem').select('*').eq('approval_status', '已承认').execute().data or []:
            p = pos.get(s['position_id']) or {}
            if p.get('self_procured') is False:
                continue
            zb = s['subitem_code']
            if zb in seen:
                continue
            seen.add(zb)
            r = std.get(('material', zb)) or {}
            out.append({'scope_type': 'material', 'scope_key': zb,
                        'name': s.get('subitem_name'), 'tag': '自采子件',
                        'product': p.get('product_name'),
                        'doc_url': r.get('doc_url'), 'sheet_url': r.get('sheet_url'),
                        'version': r.get('version'), 'synced_at': r.get('synced_at'),
                        'spec_refs': r.get('spec_refs') or [],
                        'item_count': len(r.get('items') or []), 'items': r.get('items') or []})
        for pr in sb.table('product_project').select('*').eq('stage', '量产').execute().data or []:
            key = pr['product_name']
            r = std.get(('product', key)) or {}
            out.append({'scope_type': 'product', 'scope_key': key,
                        'name': key, 'tag': '量产成品',
                        'part_no': pr.get('part_no'), 'customer_part_no': pr.get('customer_part_no'),
                        'doc_url': r.get('doc_url'), 'sheet_url': r.get('sheet_url'),
                        'version': r.get('version'), 'synced_at': r.get('synced_at'),
                        'spec_refs': r.get('spec_refs') or [],
                        'item_count': len(r.get('items') or []), 'items': r.get('items') or []})
        # 组合加工件:客供料交外协厂加工(如 ZB-000083 67KW变压器),不写进自家BOM,
        # 于是上面按 bom_position_subitem 建的列表必然漏掉它们——但它们照样有收货、有IQC检验单,
        # 标准只能手工挂库。这里补一路,让它们在配置页可见、可绑。
        # 名字从 subitem_application 取(subitem_profile 无 name 列),优先已批准、其次最新。
        nm_by_zb = {}
        for a in sb.table('subitem_application').select('zb_code,name,status,reviewed_at').execute().data or []:
            zb_ = str(a.get('zb_code') or '').strip()
            if not zb_:
                continue
            score = (a.get('status') == '已批准', str(a.get('reviewed_at') or ''))
            if zb_ not in nm_by_zb or score > nm_by_zb[zb_][0]:
                nm_by_zb[zb_] = (score, a.get('name'))
        for pr in sb.table('subitem_profile').select('zb_code,category,grade,maker').execute().data or []:
            if str(pr.get('category') or '').strip() != '组合加工':
                continue
            zb_ = str(pr.get('zb_code') or '').strip()
            if not zb_ or zb_ in seen:      # 已在BOM里的(如 ZB-000069)不重复列
                continue
            seen.add(zb_)
            r = std.get(('material', zb_)) or {}
            out.append({'scope_type': 'material', 'scope_key': zb_,
                        'name': (nm_by_zb.get(zb_) or (None, None))[1] or pr.get('maker') or zb_,
                        'tag': '组合加工件',
                        'product': None, 'maker': pr.get('maker'),
                        'doc_url': r.get('doc_url'), 'sheet_url': r.get('sheet_url'),
                        'version': r.get('version'), 'synced_at': r.get('synced_at'),
                        'spec_refs': r.get('spec_refs') or [],
                        'item_count': len(r.get('items') or []), 'items': r.get('items') or []})
        # 已配置但不在清单的(比如后来被驳回/还在待审):也要显示,不能隐身
        listed = {(x['scope_type'], x['scope_key']) for x in out}
        for (st_, sk_), r in std.items():
            if (st_, sk_) in listed:
                continue
            out.append({'scope_type': st_, 'scope_key': sk_,
                        'name': r.get('scope_name') or sk_, 'tag': '已配置·未承认',
                        'product': None,
                        'doc_url': r.get('doc_url'), 'sheet_url': r.get('sheet_url'),
                        'version': r.get('version'), 'synced_at': r.get('synced_at'),
                        'spec_refs': r.get('spec_refs') or [],
                        'item_count': len(r.get('items') or []), 'items': r.get('items') or []})
        out.sort(key=lambda x: (0 if x['tag'] == '量产成品' else 1, -(x['item_count'] or 0)))
        specs = [{'owner_key': k, 'title': (v.get('title') or ''),
                  'doc_type': v.get('doc_type'), 'rev': v.get('rev'),
                  'status': v.get('status'), 'link_url': v.get('link_url')}
                 for k, v in sorted(spec_idx.items())]
        return jsonify({'success': True, 'items': out, 'specs': specs})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/standards/bind', methods=['POST'])
def iqc_standards_bind():
    """绑定 说明文档/模板表格 链接 + 规范依据。

    body: {scope_type,scope_key,scope_name,doc_url,sheet_url,spec_refs,by}
      spec_refs 可写 'SOAI-QS-001 §8.1' 或数组/顿号分隔多条;不传该字段则不动已挂的规范。
    规范号不在公司登记表里只提示、不拦截——登记表本身会滞后,不该卡住绑定。
    """
    d = request.get_json() or {}
    st, sk = d.get('scope_type'), str(d.get('scope_key') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    if st not in ('material', 'product') or not sk:
        return jsonify({'success': False, 'error': '缺少 scope_type/scope_key'}), 400
    from role_api import get_role
    if by not in set(get_role('quality')) | set(get_role('admin')):
        return jsonify({'success': False, 'error': '仅品质角色可配置'}), 403
    sheet_url = str(d.get('sheet_url') or '').strip()
    token_m = _re.search(r'/sheets/([A-Za-z0-9]+)', sheet_url)
    sheet_token = token_m.group(1) if token_m else None
    # 知识库链接(/wiki/xxx):解出背后真实对象;是电子表格才可绑定
    if not sheet_token and sheet_url:
        wiki_m = _re.search(r'/wiki/([A-Za-z0-9]+)', sheet_url)
        if wiki_m:
            try:
                w = _rq.get('https://open.feishu.cn/open-apis/wiki/v2/spaces/get_node',
                            headers={'Authorization': f'Bearer {_feishu_tok()}'},
                            params={'token': wiki_m.group(1)}, timeout=15).json()
                node = ((w.get('data') or {}).get('node') or {})
                if node.get('obj_type') == 'sheet':
                    sheet_token = node.get('obj_token')
                elif node.get('obj_type'):
                    return jsonify({'success': False,
                                    'error': f"该知识库链接背后是{node.get('obj_type')}文档,检验模板必须是电子表格(sheet)"}), 400
            except Exception:
                pass
    if sheet_url and not sheet_token:
        return jsonify({'success': False,
                        'error': '无法从链接解析出电子表格:请粘贴飞书电子表格链接(/sheets/...)或指向表格的知识库链接(/wiki/...)'}), 400
    try:
        sb = _sb()
        row = {'scope_type': st, 'scope_key': sk,
               'scope_name': str(d.get('scope_name') or ''),
               'doc_url': str(d.get('doc_url') or '').strip(),
               'sheet_url': sheet_url,
               'sheet_token': sheet_token,
               'updated_at': datetime.now(_CN).isoformat()}
        refs, unknown = None, []
        if 'spec_refs' in d:                   # 没传就不动:upsert 只更新给出的列
            refs = norm_spec_refs(d.get('spec_refs')) or []
            spec_idx = _company_spec_index(sb)
            unknown = [r for r in refs if _spec_doc_no(r) and _spec_doc_no(r) not in spec_idx]
            row['spec_refs'] = refs
        sb.table('iqc_standard').upsert(row, on_conflict='scope_type,scope_key').execute()
        return jsonify({'success': True, 'spec_refs': refs, 'unknown_specs': unknown})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/standards/by-spec', methods=['GET'])
def iqc_standards_by_spec():
    """反查:一份品质规范(可到条款)牵着哪些品的检验标准。

    ?doc=SOAI-QS-001 → 只列引用了它的标准,用于"规范要改版,先看影响面"
    不带 doc       → 全部规范的覆盖情况 + 谁都没挂的统计
    """
    doc = str(request.args.get('doc') or '').strip()
    try:
        sb = _sb()
        stds = sb.table('iqc_standard').select(
            'scope_type,scope_key,scope_name,version,synced_at,items,spec_refs') \
            .execute().data or []
        spec_idx = _company_spec_index(sb)
        by_doc = {}
        for s in stds:
            for ref in (s.get('spec_refs') or []):
                no = _spec_doc_no(ref)
                if not no:
                    continue
                by_doc.setdefault(no, []).append({
                    'scope_type': s.get('scope_type'), 'scope_key': s.get('scope_key'),
                    'name': s.get('scope_name') or s.get('scope_key'),
                    'version': s.get('version'),
                    'item_count': len(s.get('items') or []),
                    'ref': ref})
        if doc:
            key = _spec_doc_no(doc)
            hit = by_doc.get(key, [])
            cur = spec_idx.get(key) or {}
            return jsonify({'success': True, 'doc': key, 'registered': key in spec_idx,
                            'title': cur.get('title'), 'status': cur.get('status'),
                            'link_url': cur.get('link_url'),
                            'items': hit, 'count': len(hit)})
        items = [{'owner_key': k, 'title': v.get('title'), 'doc_type': v.get('doc_type'),
                  'rev': v.get('rev'), 'status': v.get('status'),
                  'standards': by_doc.get(k, []), 'count': len(by_doc.get(k, []))}
                 for k, v in sorted(spec_idx.items())]
        orphans = [{'doc': k, 'count': len(v), 'standards': v}
                   for k, v in sorted(by_doc.items()) if k not in spec_idx]
        linked = len([s for s in stds if s.get('spec_refs')])
        return jsonify({'success': True, 'items': items, 'orphans': orphans,
                        'total_standards': len(stds), 'linked': linked,
                        'unlinked': len(stds) - linked})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/standards/sync', methods=['POST'])
def iqc_standards_sync():
    """读取飞书模板表格→解析检验项→存快照。body:{scope_type,scope_key,by}"""
    d = request.get_json() or {}
    st, sk = d.get('scope_type'), str(d.get('scope_key') or '').strip()
    try:
        sb = _sb()
        rows = sb.table('iqc_standard').select('*') \
            .eq('scope_type', st).eq('scope_key', sk).execute().data or []
        if not rows or not rows[0].get('sheet_token'):
            return jsonify({'success': False, 'error': '先绑定模板表格链接'}), 400
        rec = rows[0]
        tok = _feishu_tok()
        H = {'Authorization': f'Bearer {tok}'}
        q = _rq.get(f'https://open.feishu.cn/open-apis/sheets/v3/spreadsheets/{rec["sheet_token"]}/sheets/query',
                    headers=H, timeout=30).json()
        if q.get('code') != 0:
            return jsonify({'success': False, 'error': f"读表失败: {q.get('msg')}"}), 500
        sid = (((q.get('data') or {}).get('sheets') or [{}])[0]).get('sheet_id')
        # 读表宽度必须 >= 下面表头扫描的 range(12) 列(A..L):以前只读 A..J 十列,
        # 表头写在第 11 列的模板(如某款 67kw 变压器的「备注」在 K 列)会被静默丢掉。
        rng = f'{sid}!A1:L120'
        r = _rq.get(f'https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{rec["sheet_token"]}/values/{rng}',
                    headers=H, params={'valueRenderOption': 'ToString'}, timeout=30).json()
        if r.get('code') != 0:
            return jsonify({'success': False, 'error': f"读值失败: {r.get('msg')}"}), 500
        vals = ((r.get('data') or {}).get('valueRange') or {}).get('values') or []

        def cell(i, j):
            try:
                v = vals[i][j]
                return str(v).strip() if v is not None else ''
            except IndexError:
                return ''
        version = ''
        for j in range(len(vals[0]) if vals else 0):
            if cell(0, j) == '版本':
                version = cell(0, j + 1)
                break
        header = {}
        for i in (1, 2, 3):
            j = 0
            while j + 1 < 10:
                k, v = cell(i, j), cell(i, j + 1)
                if k:
                    header[k] = v
                j += 2
        hrow = None
        for i in range(len(vals)):
            if cell(i, 0) == '类别' and cell(i, 1) in ('检验项', '检验项目', '测试项目', '项目'):
                hrow = i
                break
        if hrow is None:
            return jsonify({'success': False, 'error': '找不到表头行(A列「类别」,B列「检验项/检验项目/测试项目」)'}), 400
        # 按表头名动态认列:兼容不同模板叫法与列序(如 检验项目/测试条件/数值/方式,多出的测试端并入条件)
        col = {}
        for j in range(12):
            nm = cell(hrow, j)
            if nm and nm not in col:
                col[nm] = j

        def pick(*names, default=None):
            for nm in names:
                if nm in col:
                    return col[nm]
            return default

        def cv(i, j):
            return cell(i, j) if j is not None else ''
        c_item = pick('检验项', '检验项目', '测试项目', '项目', default=1)
        c_unit = pick('单位', default=2)
        c_cond = pick('条件', '测试条件', default=3)
        c_pin = pick('测试端', '引脚', '端子')
        c_nom = pick('标称', '标称值', '数值', default=4)
        c_ttype = pick('误差类型', '误差方式', '方式', default=5)
        c_tval = pick('误差值', '误差', default=6)
        c_vl = pick('VL', '抽样等级', '检验水平')
        c_judge = pick('判定', '判定方式')
        c_note = pick('备注', '说明')
        # 老模板固定列序(没有具名VL/判定/备注表头时退回原位置)
        if c_vl is None and '误差值' not in col and '方式' not in col:
            c_vl, c_judge, c_note = 7, 8, 9

        items, errors = [], []
        for i in range(hrow + 1, len(vals)):
            cat, item = cell(i, 0), cv(i, c_item)
            if not cat and not item:
                break
            if cat == '填写说明':
                break
            if not cat:
                continue
            nominal, tol_type, tol_val = cv(i, c_nom), cv(i, c_ttype), cv(i, c_tval)
            cond = cv(i, c_cond)
            pin = cv(i, c_pin)
            if pin:
                cond = f'{pin} {cond}'.strip()
            judge = cv(i, c_judge)
            if judge and judge not in ('计量', '计数'):
                errors.append(f'第{i+1}行[{item}]: 判定方式只能填写计量或计数')
                continue
            judge = judge or ('计数' if cat in ('外觀', '外观', '耐压') else '计量')
            lower = upper = None
            # 误差方式留空或"目视" = 仅展示/人工判定项(如匝比15:8),不解析上下限、不报错
            if tol_type and tol_type != '目视':
                lower, upper = _tol_bounds(nominal, tol_type, tol_val)
                if lower is None and upper is None:
                    errors.append(f'第{i+1}行[{item}]: 数值/误差解析失败({nominal}|{tol_type}|{tol_val})')
            items.append({'category': cat, 'item': item, 'unit': cv(i, c_unit),
                          'condition': cond, 'pin': pin, 'nominal': nominal,
                          'tol_type': tol_type, 'tol_val': tol_val,
                          'lower': lower, 'upper': upper,
                          'vl': _norm_vl(cv(i, c_vl)), 'judge': judge,
                          'note': cv(i, c_note)})
        # 等效n 不由表里手填:上面若解析到 原边电感/副边电感/原边漏感 三项,这里算出来补一条。
        _eqn = _derive_eq_n(items)
        if _eqn:
            items.append(_eqn)
        if errors:
            return jsonify({'success': False, 'error': ' ; '.join(errors[:5])}), 400
        if not items:
            return jsonify({'success': False, 'error': '没有解析到检验项'}), 400
        # 同一张模板表格可以绑多个品(如 差共模电感PCB / (hx)返修):按sheet_token联动更新,版本永不漂移
        upd = {'version': version, 'header': header, 'items': items, 'sheet_id': sid,
               'synced_at': datetime.now(_CN).isoformat()}
        res = sb.table('iqc_standard').update(upd) \
            .eq('sheet_token', rec['sheet_token']).execute()
        scopes = [{'scope_type': r['scope_type'], 'scope_key': r['scope_key']}
                  for r in (res.data or [])]
        inspections = _refresh_pending_inspections(sb, res.data or [], actor=str(d.get('by') or 'system'),
                                                  reason='standard-sync')
        return jsonify({'success': True, 'version': version, 'item_count': len(items),
                        'updated_scopes': scopes, 'items': items, 'inspections': inspections})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@iqc_bp.route('/api/erp/iqc/<iqc_id>/photo', methods=['POST'])
def iqc_photo(iqc_id):
    """外观照片上传(multipart 'file')"""
    fl = request.files.get('file')
    if not fl:
        return jsonify({'success': False, 'error': '缺少文件'}), 400
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('photos').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        ext = os.path.splitext(fl.filename or '')[1][:10] or '.jpg'
        path = f"iqc/photos/{iqc_id}/{uuid.uuid4().hex[:8]}{ext}"
        sb.storage.from_(_BUCKET).upload(path, fl.read(), {'content-type': fl.mimetype or 'image/jpeg'})
        url = sb.storage.from_(_BUCKET).get_public_url(path)
        photos = list(rows[0].get('photos') or []) + [{'title': fl.filename, 'url': url}]
        sb.table('iqc_inspection').update({'photos': photos}).eq('id', iqc_id).execute()
        return jsonify({'success': True, 'photos': photos})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 导出:客户式检验报告 xlsx ====================

@iqc_bp.route('/api/erp/iqc/<iqc_id>/export', methods=['GET'])
def iqc_export(iqc_id):
    """把已完成的IQC导出为客户式检验报告xlsx(按类别分sheet,全字段填好)"""
    from flask import send_file
    import io as _io
    try:
        sb = _sb()
        rows = sb.table('iqc_inspection').select('*').eq('id', iqc_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '检验单不存在'}), 404
        insp = rows[0]
        from full_inspection_report import serial_appendix, build_report
        if insp.get('inspection_kind') == 'full':
            return send_file(build_report(insp), as_attachment=True, download_name=f'{insp.get("iqc_no") or iqc_id}-全检报告.xlsx',
                             mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        if insp.get('material_code') == 'ZB-000010':
            from iqc_general_report import general_iqc_report
            return send_file(serial_appendix(general_iqc_report(insp), insp), as_attachment=True,
                             download_name=f"IQC检验报告_{insp.get('iqc_no') or iqc_id}.xlsx",
                             mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        checks = insp.get('checks') or []
        sampling = insp.get('sampling') or {}
        from openpyxl import Workbook
        from openpyxl.comments import Comment
        from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
        wb = Workbook()
        wb.remove(wb.active)
        thin = Border(*[Side(style='thin')] * 4)
        H = Font(bold=True, size=11)
        C = Alignment(horizontal='center', vertical='center', wrap_text=True)
        FILLH = PatternFill('solid', fgColor='DDEBF7')

        def spec_text(it):
            t, n, v = it.get('tol_type'), it.get('nominal'), it.get('tol_val')
            if t == '±%':
                return f"{n}+/-{v}%"
            if t == '±值':
                return f"{n}+/-{v}"
            if t == 'MAX':
                return f"{n}MAX"
            if t == 'MIN':
                return f"{n}MIN"
            if t == '范围':
                return f"{n}-{v}"
            return str(it.get('standard') or it.get('note') or t or '')

        cats = []
        for it in checks:
            c = it.get('category') or '其他'
            if c not in cats:
                cats.append(c)
        if not cats:
            return jsonify({'success': False, 'error': '该检验单没有结构化检验数据'}), 400
        for cat in cats:
            items = [it for it in checks if (it.get('category') or '其他') == cat]
            ws = wb.create_sheet(cat[:28])
            ws.merge_cells('A1:H1')
            ws['A1'] = f'{site_config.get("COMPANY_SHORT")} IQC 检验报告 INSPECTION REPORT · {cat}'
            ws['A1'].font = Font(bold=True, size=13)
            ws['A1'].alignment = C
            hdr = [
                ('检验单号 IQC No.', insp.get('iqc_no') or '-'), ('P/O', insp.get('po_no')),
                ('ASN/LOT No.', insp.get('asn_no')),
                ('SUPPLIER', insp.get('supplier_name')), ('PART', f"{insp.get('material')}({insp.get('material_code')})"),
                ('LOT QTY', insp.get('qty')), ('INSPECTION DATE', str(insp.get('completed_at') or '')[:10]),
                ('标准版本', insp.get('standard_version') or '-'), ('抽样标准', 'MIL-STD-1916'),
                # 这批货判定所依据的品质规范(建单时随标准一起快照,后期改标准不影响历史报告)
                ('规范依据', ' / '.join(insp.get('spec_refs') or []) or '-'),
            ]
            r0 = 2
            for i, (k, v) in enumerate(hdr):
                rr, cc = r0 + i // 4, (i % 4) * 2 + 1
                ws.cell(row=rr, column=cc, value=k).font = H
                ws.cell(row=rr, column=cc + 1, value=str(v if v is not None else ''))
            vlk = {}
            for it in items:
                key = f"{it.get('vl','II')}|{it.get('judge','计量')}"
                if key in sampling and key not in vlk:
                    vlk[key] = sampling[key]
            srow = r0 + (len(hdr) + 3) // 4
            stxt = ' ; '.join(
                f"VL {k.split('|')[0]} {k.split('|')[1]}: n={v.get('n')}"
                + (f" k={v.get('k')}" if v.get('k') else ' Ac=0') for k, v in vlk.items())
            ws.cell(row=srow, column=1, value='抽样').font = H
            ws.merge_cells(start_row=srow, start_column=2, end_row=srow, end_column=8)
            ws.cell(row=srow, column=2, value=stxt or '-')
            base = srow + 2
            heads = ['TEST ITEM', '单位', '测试条件', 'SPEC', '下限', '上限', 'VL', '判定']
            maxn = 0
            for j, it in enumerate(items):
                col = 2 + j
                ws.cell(row=base, column=col, value=it.get('item')).font = H
                ws.cell(row=base, column=col).fill = FILLH
                if it.get('note') or it.get('source_url'):
                    ws.cell(row=base, column=col).comment = Comment('\n'.join(filter(None, [it.get('note'), it.get('source_url')])), '资料来源')
                ws.cell(row=base + 1, column=col, value=it.get('unit'))
                ws.cell(row=base + 2, column=col, value=it.get('condition'))
                ws.cell(row=base + 3, column=col, value=spec_text(it))
                ws.cell(row=base + 4, column=col, value=it.get('lower'))
                ws.cell(row=base + 5, column=col, value=it.get('upper'))
                ws.cell(row=base + 6, column=col, value=it.get('vl'))
                ws.cell(row=base + 7, column=col, value=it.get('judge'))
                key = f"{it.get('vl') or 'II'}|{it.get('judge') or '计量'}"
                required = (sampling.get(key) or {}).get('n') or 0
                if it.get('evidence_status') == 'not_applicable':
                    required = 0
                maxn = max(maxn, len(it.get('samples') or []), required)
            labels = ['项目', '单位', '测试条件', 'SPEC', '下限', '上限', 'VL', '判定方式']
            for i, lab in enumerate(labels):
                ws.cell(row=base + i, column=1, value=lab).font = H
                ws.cell(row=base + i, column=1).fill = FILLH
            drow = base + 8
            for si in range(maxn):
                ws.cell(row=drow + si, column=1, value=si + 1).font = H
                for j, it in enumerate(items):
                    samples = it.get('samples') or []
                    if si < len(samples):
                        v = samples[si]
                        try:
                            v = float(v)
                        except (TypeError, ValueError):
                            pass
                        ws.cell(row=drow + si, column=2 + j, value=v)
            # 统计块(照客户的供應商出貨檢驗報告 77-87行口径)
            import statistics as _st
            srow0 = drow + max(maxn, 1)
            labels2 = ['样本最小值', '样本最大值', '样本均值', '样本标准差', 'K值',
                       '(U-Xbar)/δ', '(Xbar-L)/δ', 'Ppk', 'NG数量', '檢驗结果']
            for i2, lab in enumerate(labels2):
                c0 = ws.cell(row=srow0 + i2, column=1, value=lab)
                c0.font = H
                c0.fill = FILLH
            for j, it in enumerate(items):
                col = 2 + j
                samples = it.get('samples') or []
                judge = it.get('judge') or '计量'
                kv = (sampling.get(f"{it.get('vl','II')}|{judge}") or {}).get('k')
                vals = []
                for s in samples:
                    try:
                        vals.append(float(s))
                    except (TypeError, ValueError):
                        pass
                ng = sum(1 for s in samples if s == 'NG')
                mn = mx = mean = sd = qu = ql = ppk = None
                if judge != '计数' and it.get('tol_type') != '目视' and vals:
                    mn, mx, mean = min(vals), max(vals), sum(vals) / len(vals)
                    sd = _st.stdev(vals) if len(vals) >= 2 else None
                    up, lo = it.get('upper'), it.get('lower')
                    if sd:
                        qu = (up - mean) / sd if up is not None else None
                        ql = (mean - lo) / sd if lo is not None else None
                        qs = [q for q in (qu, ql) if q is not None]
                        ppk = min(qs) / 3 if qs else None

                def w(idx, v):
                    if v is not None:
                        ws.cell(row=srow0 + idx, column=col,
                                value=round(v, 4) if isinstance(v, float) else v)
                w(0, mn); w(1, mx); w(2, mean); w(3, sd)
                if judge != '计数' and it.get('tol_type') != '目视':
                    w(4, kv)
                w(5, qu); w(6, ql); w(7, ppk)
                if judge == '计数' and it.get('tol_type') != '目视' and any(s in ('OK', 'NG') for s in samples):
                    w(8, ng)
                state = inspection_item_state(it, sampling)
                pc = ws.cell(row=srow0 + 9, column=col, value=state)
                pc.font = Font(bold=True, color={'PASS': '008000', 'FAIL': 'CC0000'}.get(state, '996600'))
            prow = srow0 + 9
            for rr in ws.iter_rows(min_row=base, max_row=prow, min_col=1, max_col=1 + len(items)):
                for cell_ in rr:
                    cell_.border = thin
                    cell_.alignment = C
            ws.column_dimensions['A'].width = 12
            for j in range(len(items)):
                ws.column_dimensions[ws.cell(row=base, column=2 + j).column_letter].width = 14
        # 结论页
        ws = wb.create_sheet('结论')
        concl = [
            ('IQC结论', insp.get('result')), ('允收数量', insp.get('accepted_qty')),
            ('拒收数量', insp.get('rejected_qty')), ('品质异常单', insp.get('issue_no') or '无'),
            ('IQC意见', insp.get('note')), ('检验员', insp.get('inspector')),
            ('完成时间', str(insp.get('completed_at') or '')[:16].replace('T', ' ')),
            ('到货核对', '数量/标签已在转IQC时核对'),
        ]
        for i, (k, v) in enumerate(concl, start=1):
            ws.cell(row=i, column=1, value=k).font = H
            ws.cell(row=i, column=2, value=str(v if v is not None else ''))
        gaps = [it.get('item') for it in checks
                if inspection_item_state(it, sampling) not in ('PASS', 'FAIL', '不适用')]
        ws.cell(row=len(concl) + 1, column=1, value='资料完整性').font = H
        ws.cell(row=len(concl) + 1, column=2,
                value=('待补：' + '、'.join(gaps)) if gaps else '已记录各项判定')
        prow = len(concl) + 3
        ws.cell(row=prow, column=1, value='外观照片').font = H
        for i, p in enumerate(insp.get('photos') or []):
            ws.cell(row=prow + 1 + i, column=1, value=p.get('title'))
            ws.cell(row=prow + 1 + i, column=2, value=p.get('url'))
        ws.column_dimensions['A'].width = 14
        ws.column_dimensions['B'].width = 80
        buf = _io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        buf = serial_appendix(buf, insp)
        buf.seek(0)
        fname = f"IQC检验报告_{insp.get('iqc_no') or insp.get('asn_no') or iqc_id}.xlsx"
        return send_file(buf, as_attachment=True, download_name=fname,
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
