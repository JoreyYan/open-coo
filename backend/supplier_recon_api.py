# -*- coding: utf-8 -*-
"""供应商对账:物料对账 + 财务对账。

物料对账(门户):我们发给供应商的每笔出库 → 供应商确认实收数量
  (supplier_receipt_confirm),差异一目了然,与委外台账同源。
财务对账(门户+ERP):我们确认收货的入库批次 × 采购单价(镜像行表) = 应付
  → 按付款条款算结算日:
    月结N天  = 收货当月月底 + N天
    货到付款 = 收货当月月底(按月归集展示)
    款到发货/预付款 = 发货前已清,不产生应付
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import calendar
from datetime import datetime, timezone, timedelta, date

import requests
from flask import Blueprint, request, jsonify
from master_data import reads_table

suprecon_bp = Blueprint('suprecon', __name__)
_CN = timezone(timedelta(hours=8))
_APP = site_config.get('ERP_APP_TOKEN')
_OUT_MASTER = site_config.get('OUTBOUND_MASTER_ID')
_OUT_DETAIL = site_config.get('OUTBOUND_DETAIL_ID')
_WAREHOUSE = site_config.get('WAREHOUSE_TABLE_ID')
_REVOKED = '[已撤销]'


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _token():
    r = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                      json={'app_id': os.getenv('FEISHU_APP_ID'),
                            'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


@reads_table('table')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _list(table, token):
    out, pt = [], None
    while True:
        p = {'page_size': 500}
        if pt:
            p['page_token'] = pt
        d = requests.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{table}/records',
                         headers={'Authorization': f'Bearer {token}'}, params=p, timeout=60).json().get('data') or {}
        out.extend(d.get('items') or [])
        if not d.get('has_more'):
            break
        pt = d.get('page_token')
        if not pt:
            break
    return out


def _txt(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return ''.join((x.get('text') or x.get('name') or '') if isinstance(x, dict) else str(x) for x in v)
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


def _links(v):
    out = []
    if isinstance(v, list):
        for x in v:
            if isinstance(x, dict):
                out.extend(x.get('record_ids') or [])
    return out


def _num(v):
    try:
        return float(v) if v not in (None, '') else 0.0
    except (ValueError, TypeError):
        import re
        try:
            return float(re.sub(r'[^\d.\-]', '', str(v)))
        except ValueError:
            return 0.0


def _month_end(ms):
    d = datetime.fromtimestamp(ms / 1000, _CN).date()
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def _supplier_match(mf, sid, sname):
    """出库主表是否属于该供应商:只认[供应商]link(仓库发料时挂的),不做名称模糊"""
    return bool(sid and sid in _links(mf.get('供应商')))


# ================= 物料对账(门户) =================

def _shipments_for(sid, sname, token, ctx=None):
    # 出库主表/明细整表只在 ctx 里拉一次;没有 ctx(单家调用)才现拉
    out_masters = (ctx or {}).get('out_masters')
    out_details = (ctx or {}).get('out_details')
    if out_masters is None:
        out_masters = _list(_OUT_MASTER, token)
    if out_details is None:
        out_details = _list(_OUT_DETAIL, token)
    masters = {}
    for m in out_masters:
        mf = m.get('fields') or {}
        if _REVOKED in _txt(mf.get('备注')):
            continue
        if _supplier_match(mf, sid, sname):
            masters[m['record_id']] = mf
    master_nos = {rid: _txt(mf.get('出库单号')) for rid, mf in masters.items()}
    rows = []
    for d in out_details:
        f = d.get('fields') or {}
        if _REVOKED in _txt(f.get('备注')):
            continue
        mrid = next((x for x in _links(f.get('出库单头表')) if x in masters), None)
        if not mrid:
            no = _txt(f.get('关联出库单号')) or _txt(f.get('出库编号'))
            mrid = next((rid for rid, n in master_nos.items() if n and n == no), None)
        if not mrid:
            continue
        mf = masters[mrid]
        _mids = _links(f.get('物料'))
        rows.append({
            'out_detail_record_id': d['record_id'],
            'out_no': _txt(f.get('关联出库单号')) or _txt(f.get('出库编号')) or master_nos.get(mrid, ''),
            'date_ms': mf.get('出库日期') or f.get('出库日期'),
            'material': _txt(f.get('物料')),
            'material_key': (_mids[0] if _mids else '') or _txt(f.get('物料')),
            'zb_code': _txt(f.get('我们的料号')).strip(),
            # 委外对账按这个文本归集供应商,退回记录必须写同一字符串才能扣到同一家
            'supplier_text': _txt(mf.get('供应商')),
            'qty': _num(f.get('出库数量')),
            'purpose': _txt(mf.get('用途分类')) or _txt(f.get('用途分类')),
        })
    return rows


def _gen_return_no(sb):
    """RTN-20260903-001"""
    prefix = 'RTN-' + datetime.now(_CN).strftime('%Y%m%d') + '-'
    rows = (sb.table('subcontract_return').select('return_no')
            .like('return_no', prefix + '%').execute().data or [])
    n = 0
    for r in rows:
        try:
            n = max(n, int(str(r['return_no']).rsplit('-', 1)[-1]))
        except (ValueError, IndexError):
            continue
    return '%s%03d' % (prefix, n + 1)


def _returns_by_detail():
    """各出库明细的退回申报累计(未取消的都算,申报即占额度,不等我方接收)。

    门户「已退回」列和退回上限校验都用它。数据源是退回预告表 subcontract_return,
    不良仓流水只是接收后的结果,不再反推。
    """
    out = {}
    try:
        rows = (_sb().table('subcontract_return').select('*')
                .neq('status', '已取消').order('created_at').execute().data or [])
    except Exception:
        rows = []
    for r in rows:
        did = str(r.get('out_detail_record_id') or '')
        if not did:
            continue
        g = out.setdefault(did, {'qty': 0.0, 'items': []})
        g['qty'] = round(g['qty'] + _num(r.get('declared_qty')), 3)
        g['items'].append(r)
    return out


@suprecon_bp.route('/api/supplier/recon/shipments', methods=['GET'])
def supplier_recon_shipments():
    """门户:我方发给该供应商的出库明细 + 确认状态"""
    from supplier_portal_api import _auth_supplier, require_role
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'finance')
    if _deny:
        return _deny
    try:
        token = _token()
        rows = _shipments_for(ident.get('sid'), ident.get('name') or '', token)
        confirms = {c['out_detail_record_id']: c for c in
                    _sb().table('supplier_receipt_confirm').select('*').execute().data or []}
        rets = _returns_by_detail()
        for r in rows:
            c = confirms.get(r['out_detail_record_id'])
            r['confirmed_qty'] = c['confirmed_qty'] if c else None
            r['confirmed_at'] = c['confirmed_at'] if c else None
            r['confirm_note'] = (c or {}).get('note')
            r['diff'] = round((c['confirmed_qty'] or 0) - r['qty'], 3) if c else None
            r['returned_qty'] = (rets.get(r['out_detail_record_id']) or {}).get('qty', 0.0)
        rows.sort(key=lambda x: x.get('date_ms') or 0, reverse=True)
        return jsonify({'success': True, 'items': rows,
                        'unconfirmed': sum(1 for r in rows if r['confirmed_qty'] is None)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@suprecon_bp.route('/api/supplier/recon/confirm', methods=['POST'])
def supplier_recon_confirm():
    """门户:确认某笔发料的实收数量。body: {out_detail_record_id, confirmed_qty, note}"""
    from supplier_portal_api import _auth_supplier, require_role
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'finance')
    if _deny:
        return _deny
    d = request.get_json() or {}
    rid = str(d.get('out_detail_record_id') or '').strip()
    try:
        qty = float(d.get('confirmed_qty'))
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': '实收数量必须是数字'}), 400
    if not rid or qty < 0:
        return jsonify({'success': False, 'error': '参数不完整'}), 400
    try:
        token = _token()
        rows = _shipments_for(ident.get('sid'), ident.get('name') or '', token)
        if not any(r['out_detail_record_id'] == rid for r in rows):
            return jsonify({'success': False, 'error': '该出库记录不属于贵司'}), 403
        _sb().table('supplier_receipt_confirm').upsert({
            'out_detail_record_id': rid,
            'supplier_record_id': ident.get('sid'),
            'confirmed_qty': qty,
            'confirmed_by': ident.get('name'),
            'confirmed_at': datetime.now(_CN).isoformat(),
            'note': str(d.get('note') or '')[:500] or None,
        }, on_conflict='out_detail_record_id').execute()
        return jsonify({'success': True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@suprecon_bp.route('/api/supplier/recon/return', methods=['POST'])
def supplier_recon_return():
    """门户:代工厂申报退回——和发货申报一样先预告,我方接收时才入不良仓。

    body: {out_detail_record_id, qty, boxes, return_date, reason, note, tracking_no, return_to}
    return_to = '智子'(退到我方不良仓) 或 原厂名(如磁芯厂:料直接退原厂,不经我方仓;
    我方接收时会同时写不良入库+退供应商出库,委外结存照扣,不良仓结存为 0)。
    退回的料永远只进不良仓(ng_stock_txn, source=委外返回),不碰飞书仓库表。
    """
    from supplier_portal_api import _auth_supplier, require_role
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'finance')
    if _deny:
        return _deny
    d = request.get_json() or {}
    rid = str(d.get('out_detail_record_id') or '').strip()
    try:
        qty = float(d.get('qty'))
        boxes = int(d.get('boxes') or 0)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': '退回数量/箱数必须是数字'}), 400
    reason = str(d.get('reason') or '').strip()
    if not rid or qty <= 0:
        return jsonify({'success': False, 'error': '参数不完整'}), 400
    if not reason:
        return jsonify({'success': False, 'error': '请填写退回原因(不良现象)'}), 400
    rdate = str(d.get('return_date') or '').strip()[:10] or datetime.now(_CN).strftime('%Y-%m-%d')
    try:
        datetime.strptime(rdate, '%Y-%m-%d')
    except ValueError:
        return jsonify({'success': False, 'error': '退回日期格式应为 YYYY-MM-DD'}), 400
    return_to = str(d.get('return_to') or '').strip() or '智子'
    try:
        token = _token()
        rows = _shipments_for(ident.get('sid'), ident.get('name') or '', token)
        ship = next((r for r in rows if r['out_detail_record_id'] == rid), None)
        if not ship:
            return jsonify({'success': False, 'error': '该出库记录不属于贵司'}), 403
        already = (_returns_by_detail().get(rid) or {})
        done = float(already.get('qty') or 0)
        if done + qty > ship['qty'] + 1e-9:
            return jsonify({'success': False,
                            'error': '该笔发出 %g,已申报退回 %g,最多还能退 %g'
                                     % (ship['qty'], done, ship['qty'] - done)}), 400
        sb = _sb()
        row = {
            'return_no': _gen_return_no(sb),
            'supplier_record_id': ident.get('sid'), 'supplier_name': ident.get('name'),
            'supplier_text': ship['supplier_text'] or ident.get('name'),
            'out_detail_record_id': rid, 'out_no': ship['out_no'],
            'material': ship['material'],
            'material_key': ship['zb_code'] or ship['material_key'] or ship['material'],
            'zb_code': ship['zb_code'] or None,
            'declared_qty': qty, 'boxes': boxes or None,
            'return_date': rdate, 'reason': reason[:1000],
            'note': (str(d.get('note') or '').strip()[:1000] or None),
            'tracking_no': (str(d.get('tracking_no') or '').strip()[:100] or None),
            'return_to': return_to[:100],
            'status': '已申报',
        }
        res = sb.table('subcontract_return').insert(row).execute().data
        return jsonify({'success': True, 'return_no': row['return_no'],
                        'id': (res or [{}])[0].get('id'),
                        'returned_total': round(done + qty, 3), 'shipped': ship['qty']})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@suprecon_bp.route('/api/supplier/recon/returns', methods=['GET'])
def supplier_recon_returns():
    """门户:贵司退回申报记录及处理状态"""
    from supplier_portal_api import _auth_supplier, require_role
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'finance')
    if _deny:
        return _deny
    try:
        rows = (_sb().table('subcontract_return').select('*')
                .eq('supplier_record_id', ident.get('sid'))
                .order('created_at', desc=True).limit(200).execute().data or [])
        live = [r for r in rows if r.get('status') != '已取消']
        return jsonify({'success': True, 'items': rows,
                        'total_qty': round(sum(_num(x.get('declared_qty')) for x in live), 3)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@suprecon_bp.route('/api/supplier/recon/return/<rid>/cancel', methods=['POST'])
def supplier_recon_return_cancel(rid):
    """门户:撤销自己的退回申报,仅限我方尚未接收"""
    from supplier_portal_api import _auth_supplier, require_role
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'finance')
    if _deny:
        return _deny
    try:
        sb = _sb()
        rows = sb.table('subcontract_return').select('supplier_record_id,status').eq('id', rid).execute().data or []
        if not rows or rows[0].get('supplier_record_id') != ident.get('sid'):
            return jsonify({'success': False, 'error': '无权访问'}), 403
        if rows[0].get('status') != '已申报':
            return jsonify({'success': False, 'error': '状态[%s]已进入我方流程,不能撤销,请联系我方处理' % rows[0].get('status')}), 400
        sb.table('subcontract_return').update({'status': '已取消', 'cancel_note': '供应商撤销'}).eq('id', rid).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------- 内部端(ERP):退回预告接收 ----------

@suprecon_bp.route('/api/erp/subcontract-return/list', methods=['GET'])
def erp_subcontract_return_list():
    try:
        sb = _sb()
        rows = (sb.table('subcontract_return').select('*')
                .order('created_at', desc=True).limit(300).execute().data or [])
        # 退给原厂的:原厂修好后按「返修回货」ASN 发回来,这里算已回/欠回
        back = {}
        try:
            for a in (sb.table('supplier_asn').select('return_id,total_pcs,status,asn_no')
                      .eq('kind', '返修回货').neq('status', '已取消').execute().data or []):
                if a.get('return_id'):
                    g = back.setdefault(a['return_id'], {'qty': 0.0, 'asns': []})
                    g['qty'] += float(a.get('total_pcs') or 0)
                    g['asns'].append({'asn_no': a.get('asn_no'), 'qty': _num(a.get('total_pcs')),
                                      'status': a.get('status')})
        except Exception:
            pass
        for r in rows:
            to = (r.get('return_to') or '').strip()
            if r.get('status') == '已入不良仓' and to and to != '智子':
                q = float(r.get('received_qty') or r.get('declared_qty') or 0)
                g = back.get(r['id']) or {'qty': 0.0, 'asns': []}
                r['back_qty'] = round(g['qty'], 3)
                r['owed_qty'] = round(max(q - g['qty'], 0), 3)
                r['back_asns'] = g['asns']
        return jsonify({'success': True, 'items': rows,
                        'pending': len([r for r in rows if r.get('status') == '已申报']),
                        'owed_total': round(sum(r.get('owed_qty') or 0 for r in rows), 3)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def receive_subcontract_return(rid_or_no, d):
    """把一条退回预告收进不良仓。d: {received_qty?, location?, txn_date?, operator?, note?}

    返回 (row, err)。写不良入库(source=委外返回, ref_no=退回单号)——委外对账就是按这条扣;
    去向不是智子(直退原厂)时再补一笔「退供应商」出库,料不经我方仓,不良仓结存归零。
    """
    from ng_stock_api import _save as _ng_save
    sb = _sb()
    q = sb.table('subcontract_return').select('*')
    q = q.eq('return_no', rid_or_no) if str(rid_or_no).startswith('RTN-') else q.eq('id', rid_or_no)
    rows = q.execute().data or []
    if not rows:
        return None, '退回预告不存在'
    row = rows[0]
    if row.get('status') != '已申报':
        return None, '当前状态[%s]不能接收' % row.get('status')
    qty = _num(d.get('received_qty')) or _num(row.get('declared_qty'))
    if qty <= 0:
        return None, '接收数量必须大于 0'
    loc = str(d.get('location') or 'NG-A-1').strip().upper()
    note = str(d.get('note') or '').strip()
    base = {
        'material_key': row.get('material_key') or row.get('zb_code') or row.get('material'),
        'material_name': row.get('material'), 'zb_code': row.get('zb_code'),
        'qty': qty, 'location': loc,
        'txn_date': str(d.get('txn_date') or row.get('return_date') or '')[:10] or None,
        'operator': str(d.get('operator') or '').strip() or None,
    }
    rec, err = _ng_save('in', {**base,
        'source': '委外返回', 'ref_type': '委外退回', 'ref_no': row['return_no'],
        'supplier': row.get('supplier_text') or row.get('supplier_name'),
        'defect_desc': row.get('reason'),
        'note': ('退回预告 %s · 出库单 %s · 申报 %g%s · 去向 %s%s' % (
            row['return_no'], row.get('out_no') or '—', _num(row.get('declared_qty')),
            (' / %s箱' % row['boxes']) if row.get('boxes') else '', row.get('return_to') or '智子',
            ('; ' + note) if note else ''))[:1000]})
    if err:
        return None, err
    patch = {'status': '已入不良仓', 'received_qty': qty,
             'received_at': datetime.now(_CN).isoformat(),
             'ng_txn_no': rec.get('txn_no'), 'ng_location': loc}
    to = str(row.get('return_to') or '智子').strip()
    warn = None
    if to and to != '智子':
        rec2, err2 = _ng_save('out', {**base,
            'disposal': '退供应商', 'supplier': to,
            'note': ('退回预告 %s:代工厂直退原厂 %s,料不经智子仓' % (row['return_no'], to))[:1000]})
        if err2:
            warn = '不良入库已记(%s),但直退原厂的出库没写成:%s' % (rec.get('txn_no'), err2)
        else:
            patch['ng_out_txn_no'] = rec2.get('txn_no')
    sb.table('subcontract_return').update(patch).eq('id', row['id']).execute()
    row.update(patch)
    row['warning'] = warn
    return row, None


@suprecon_bp.route('/api/erp/subcontract-return/<rid>/receive', methods=['POST'])
def erp_subcontract_return_receive(rid):
    """ERP:接收退回预告 → 不良入库(+直退原厂时的退供应商出库),委外结存同步扣减"""
    try:
        row, err = receive_subcontract_return(rid, request.get_json() or {})
        if err:
            return jsonify({'success': False, 'error': err}), 400
        return jsonify({'success': True, 'item': row})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@suprecon_bp.route('/api/erp/subcontract-return/<rid>/cancel', methods=['POST'])
def erp_subcontract_return_cancel(rid):
    """ERP:取消一条尚未接收的退回预告(退回没发生/申报错了)"""
    d = request.get_json() or {}
    try:
        sb = _sb()
        rows = sb.table('subcontract_return').select('status').eq('id', rid).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '退回预告不存在'}), 404
        if rows[0].get('status') != '已申报':
            return jsonify({'success': False, 'error': '状态[%s]不能取消;已入不良仓的请到不良品库存撤销那笔流水' % rows[0].get('status')}), 400
        sb.table('subcontract_return').update({'status': '已取消',
                                               'cancel_note': str(d.get('note') or '我方取消')[:500]}).eq('id', rid).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ================= 财务对账 =================

def _build_ctx(token):
    """overview复用:仓库流水 + 子件ZB映射 + 产品料号映射,只拉一次"""
    wh = _list(_WAREHOUSE, token)
    sub = {}
    for r in _list(site_config.get('SUBITEM_TABLE_ID'), token):
        f = r.get('fields') or {}
        sub[r['record_id']] = {'zb': _txt(f.get('物料编号')).strip(),
                               'name': _txt(f.get('产品名称')).strip()}
    prod = {}
    for r in _list(site_config.get('PRODUCT_TABLE_ID'), token):
        f = r.get('fields') or {}
        nm = _txt(f.get('产品名称')).strip()
        if nm:
            prod[nm] = _txt(f.get('产品料号')).strip() or _txt(f.get('手动料号')).strip()
    return {'wh': wh, 'sub': sub, 'prod': prod,
            'out_masters': _list(_OUT_MASTER, token),
            'out_details': _list(_OUT_DETAIL, token)}


def _aging_of(monthly, today=None):
    """按应结日算账龄桶。未到期单列;已到期按逾期天数分档"""
    today = today or datetime.now(_CN).date()
    b = {'not_due': 0.0, 'd0_30': 0.0, 'd31_60': 0.0, 'd61_90': 0.0, 'd90p': 0.0,
         'due_total': 0.0, 'settled': 0.0, 'no_terms': 0.0, 'max_overdue': 0}
    for m in monthly:
        amt = m.get('amount') or 0
        if not amt:
            continue
        st = m.get('status')
        if st == '未到期':
            b['not_due'] += amt
            continue
        if st != '已到期' or not m.get('due_date'):
            # 款到发货/预付款:发货前钱已付清,不构成应付;其余归"条款未设置"
            b['settled' if st == '发货前已结清' else 'no_terms'] += amt
            continue
        od = (today - date.fromisoformat(m['due_date'])).days
        b['due_total'] += amt
        b['max_overdue'] = max(b['max_overdue'], od)
        if od <= 30:
            b['d0_30'] += amt
        elif od <= 60:
            b['d31_60'] += amt
        elif od <= 90:
            b['d61_90'] += amt
        else:
            b['d90p'] += amt
    for k in ('not_due', 'd0_30', 'd31_60', 'd61_90', 'd90p', 'due_total', 'settled', 'no_terms'):
        b[k] = round(b[k], 2)
    return b


def _statement_for(sid, sname, token, ctx=None):
    """该供应商:我方确认收货(入库批次)——数量/单价都以入库记录为准
    (入库单价缺失才退回采购镜像行单价);带ZB/产品料号"""
    sb = _sb()
    if ctx is None:
        ctx = _build_ctx(token)
    if ctx and ctx.get('profiles') is not None:
        prof = ctx['profiles'].get(sid) or {}
    else:
        prof_rows = sb.table('supplier_profile').select('*').eq('feishu_record_id', sid).execute().data or []
        prof = prof_rows[0] if prof_rows else {}
    method = prof.get('payment_method') or '未设置'
    mdays = prof.get('monthly_days')

    pos = sb.table('purchase_order').select('*, purchase_order_item(*)')         .eq('supplier', prof.get('name') or sname).eq('cancelled', False).execute().data or []
    po_by_rid = {p['feishu_record_id']: p for p in pos}

    lines = []
    for b in ctx['wh']:
        f = b.get('fields') or {}
        if _REVOKED in _txt(f.get('批次备注')):
            continue
        prid = next((x for x in _links(f.get('关联采购订单')) if x in po_by_rid), None)
        if not prid:
            continue
        po = po_by_rid[prid]
        qty = _num(f.get('入库数量'))
        if qty <= 0:
            continue
        mat_ids = _links(f.get('物料'))
        subinfo = next((ctx['sub'][m] for m in mat_ids if m in ctx['sub']), None) or {}
        # 单价:入库记录的[入库单价]为准;没填才退回采购镜像行单价
        price = _num(_txt(f.get('入库单价'))) or None
        price_src = '入库' if price else ''
        if price is None:
            items = po.get('purchase_order_item') or []
            item = next((it for it in items if it.get('subitem_record_id') in mat_ids), None)                 or (items[0] if items else None)
            price = (item or {}).get('unit_price')
            price_src = '采购单' if price is not None else ''
        raw = po.get('raw') or {}
        prod_name = (_txt(f.get('服务项目')) or _txt(raw.get('服务项目')) or '').strip()
        part_no = ctx['prod'].get(prod_name, '') if prod_name else ''
        ims = f.get('入库时间')
        lines.append({
            'date_ms': ims,
            'batch_code': _txt(f.get('库存编码')),
            'order_no': po.get('order_no'),
            'zb_code': subinfo.get('zb') or '',
            'material': subinfo.get('name') or _txt(f.get('物料')),
            'product': prod_name,
            'part_no': part_no,
            'qty': qty,
            'unit_price': price,
            'price_src': price_src,
            'amount': round(qty * price, 2) if price is not None else None,
            'priced': price is not None,
        })
    lines.sort(key=lambda x: x.get('date_ms') or 0, reverse=True)

    # 按月汇总 + 结算日
    months = {}
    today = datetime.now(_CN).date()
    for ln in lines:
        if not ln.get('date_ms'):
            continue
        mk = datetime.fromtimestamp(ln['date_ms'] / 1000, _CN).strftime('%Y-%m')
        g = months.setdefault(mk, {'month': mk, 'amount': 0.0, 'qty': 0.0,
                                   'unpriced': 0, 'due_date': None, 'status': ''})
        g['qty'] += ln['qty']
        if ln['amount'] is not None:
            g['amount'] = round(g['amount'] + ln['amount'], 2)
        else:
            g['unpriced'] += 1
    for mk, g in months.items():
        y, m = int(mk[:4]), int(mk[5:7])
        me = date(y, m, calendar.monthrange(y, m)[1])
        if method == '月结' and mdays:
            g['due_date'] = str(me + timedelta(days=int(mdays)))
            g['status'] = '已到期' if date.fromisoformat(g['due_date']) <= today else '未到期'
        elif method == '货到付款':
            g['due_date'] = str(me)
            g['status'] = '已到期' if me <= today else '未到期'
        else:
            g['due_date'] = None
            g['status'] = '发货前已结清' if method in ('款到发货', '预付款') else '条款未设置'
    monthly = sorted(months.values(), key=lambda x: x['month'], reverse=True)
    return {'payment_method': method, 'monthly_days': mdays,
            'supplier_name': prof.get('name') or sname,
            'lines': lines, 'monthly': monthly,
            'total_amount': round(sum(x['amount'] for x in monthly), 2),
            'due_amount': round(sum(x['amount'] for x in monthly if x['status'] == '已到期'), 2)}


@suprecon_bp.route('/api/supplier/recon/statement', methods=['GET'])
def supplier_recon_statement():
    from supplier_portal_api import _auth_supplier, require_role
    from supplier_statement_view import quantity_statement
    ident = _auth_supplier()
    if not ident:
        return jsonify({'success': False, 'error': '请先登录'}), 401
    _deny = require_role(ident, 'finance')
    if _deny:
        return _deny
    try:
        token = _token()
        return jsonify({'success': True,
                        **quantity_statement(_statement_for(ident.get('sid'), ident.get('name') or '', token))})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@suprecon_bp.route('/api/erp/recon/statement', methods=['GET'])
def erp_recon_statement():
    """ERP侧:某供应商的应付明细账(逐笔入库,按日期升序带余额)。?sid=飞书记录ID"""
    sid = (request.args.get('sid') or '').strip()
    if not sid:
        return jsonify({'success': False, 'error': '缺 sid'}), 400
    try:
        sb = _sb()
        rows = sb.table('supplier_profile').select('*').eq('feishu_record_id', sid).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '供应商不存在'}), 404
        prof = rows[0]
        token = _token()
        st = _statement_for(sid, prof.get('name') or '', token)
        # 明细账按日期升序,累计余额(无收款记录,余额=累计应付)
        lines = sorted(st['lines'], key=lambda x: (x.get('date_ms') or 0))
        bal = 0.0
        for ln in lines:
            if ln.get('amount') is not None:
                bal = round(bal + ln['amount'], 2)
            ln['balance'] = bal
            ln['date'] = (datetime.fromtimestamp(ln['date_ms'] / 1000, _CN).strftime('%Y-%m-%d')
                          if ln.get('date_ms') else None)
        st['lines'] = lines
        st['aging'] = _aging_of(st['monthly'])
        st['code'] = prof.get('code')
        return jsonify({'success': True, **st})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@suprecon_bp.route('/api/erp/recon/overview', methods=['GET'])
def erp_recon_overview():
    """ERP对账中心:各供应商 应付/到期/未确认发料 总览(只算有采购镜像记录的供应商)"""
    try:
        sb = _sb()
        token = _token()
        profs = sb.table('supplier_profile').select('*').execute().data or []
        active_sup = {r['supplier'] for r in
                      sb.table('purchase_order').select('supplier').eq('cancelled', False).execute().data or []
                      if r.get('supplier')}
        confirms = sb.table('supplier_receipt_confirm').select('out_detail_record_id').execute().data or []
        confirmed_ids = {c['out_detail_record_id'] for c in confirms}
        out = []
        ctx = _build_ctx(token)
        ctx['profiles'] = {p['feishu_record_id']: p for p in profs if p.get('feishu_record_id')}
        for p in profs:
            if p.get('name') not in active_sup:
                continue
            st = _statement_for(p['feishu_record_id'], p['name'], token, ctx)
            ships = _shipments_for(p['feishu_record_id'], p['name'], token, ctx)
            # 没有任何往来的不列:既没收过货也没发过料
            if not st['lines'] and not ships:
                continue
            unconfirmed = sum(1 for s in ships if s['out_detail_record_id'] not in confirmed_ids)
            last_ms = max((l.get('date_ms') or 0) for l in st['lines']) if st['lines'] else 0
            out.append({
                'feishu_record_id': p['feishu_record_id'],
                'name': p['name'], 'code': p.get('code'),
                'payment_method': st['payment_method'], 'monthly_days': st['monthly_days'],
                'total_amount': st['total_amount'], 'due_amount': st['due_amount'],
                'next_due': next((m['due_date'] for m in reversed(st['monthly'])
                                  if m['status'] == '未到期' and m['due_date']), None),
                'shipments': len(ships), 'unconfirmed_shipments': unconfirmed,
                'entries': len(st['lines']),
                'unpriced': sum(1 for l in st['lines'] if not l.get('priced')),
                'last_date': (datetime.fromtimestamp(last_ms / 1000, _CN).strftime('%Y-%m-%d')
                              if last_ms else None),
                'aging': _aging_of(st['monthly']),
                'monthly': st['monthly'][:6],
            })
        out.sort(key=lambda x: -(x['total_amount'] or 0))
        return jsonify({'success': True, 'items': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
