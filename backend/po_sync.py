# -*- coding: utf-8 -*-
"""采购镜像同步:飞书为准时同步 purchase_order/purchase_order_item。

  - 一张采购单买多个东西:飞书是一行多值(采购标的/数量/单价逗号分隔),
    镜像拆成 行表,每行一个物品,带ZB编码,结构灵活可join。
  - 撤销([已取消])/到货状态/入库量 一并同步。
  - 触发:每30分钟定时全量 + 采购相关写操作后即时踢一次(线程异步)。
  - ERP_TABLES_WRITE=local 后只读核实本地权威，不再清空重建采购行；
    历史单修订由 purchase_history 原子维护 raw、规范化头字段和行数据。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import json
import threading
import traceback
from datetime import datetime, timezone, timedelta

import requests
from flask import Blueprint, request, jsonify

posync_bp = Blueprint('posync', __name__)
_CN = timezone(timedelta(hours=8))

_APP = site_config.get('ERP_APP_TOKEN')
_PURCHASE = site_config.get('PURCHASE_TABLE_ID')
_SUBITEM = site_config.get('SUBITEM_TABLE_ID')
_WAREHOUSE = site_config.get('WAREHOUSE_TABLE_ID')

_last = {'at': None, 'ok': None, 'detail': ''}
_lock = threading.Lock()


def _local_authority():
    return os.getenv('ERP_TABLES_WRITE', '').strip().lower() == 'local'


def _local_orders():
    """Read active historical PO records through the same source as ERP lookups."""
    from erp_local import engine
    return engine().store.purchase_rows()


def _token():
    r = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                      json={'app_id': os.getenv('FEISHU_APP_ID'),
                            'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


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


def _split(v):
    """多值字段拆行: '300,300'→['300','300']; 数字→['300']"""
    s = _txt(v).strip()
    if not s:
        return []
    return [x.strip() for x in s.split(',') if x.strip()]


def _num(s):
    try:
        return float(re.sub(r'[^\d.\-]', '', str(s))) if s not in (None, '') else None
    except (ValueError, TypeError):
        return None


def sync_all():
    """全量同步。返回 (ok, detail)。"""
    if _local_authority():
        rows = _local_orders()
        return True, f'Supabase权威：{len(rows)}条有效历史采购记录；未运行飞书镜像同步'
    from infrastructure.supabase_client import SupabaseManager
    sb = SupabaseManager().client
    token = _token()
    if not token:
        return False, '飞书token失败'

    # 子件建档: rid → (name, zb)
    sub = {}
    for r in _list(_SUBITEM, token):
        f = r.get('fields') or {}
        sub[r['record_id']] = (_txt(f.get('产品名称')).strip(), _txt(f.get('物料编号')).strip())

    # 入库流水按采购单归集
    recv = {}
    for b in _list(_WAREHOUSE, token):
        f = b.get('fields') or {}
        if '[已撤销]' in _txt(f.get('批次备注')):
            continue
        q = _num(_txt(f.get('入库数量'))) or 0
        for pid in _links(f.get('关联采购订单')):
            recv[pid] = recv.get(pid, 0) + q

    pos = _list(_PURCHASE, token)
    headers, items_by_rid = [], {}
    for r in pos:
        f = r.get('fields') or {}
        rid = r['record_id']
        remark = _txt(f.get('备注'))
        ptime = f.get('采购时间')
        if isinstance(ptime, list) and ptime:
            ptime = ptime[0]
        headers.append({
            'feishu_record_id': rid,
            'order_no': _txt(f.get('订单号')).strip(),
            'supplier': _txt(f.get('供应商')).strip(),
            'purpose': _txt(f.get('采购目的')).strip(),
            'arrival_status': _txt(f.get('是否到货')).strip(),
            'payment_status': _txt(f.get('付款状态')).strip(),
            'cancelled': '[已取消' in remark or _txt(f.get('草单状态')).strip() == '已驳回',
            'remark': remark[:2000],
            'order_date_ms': int(ptime) if isinstance(ptime, (int, float)) else None,
            'received_total': recv.get(rid, 0),
            'raw': json.loads(json.dumps(f, ensure_ascii=False, default=str)),
            'synced_at': datetime.now(_CN).isoformat(),
        })
        # 行拆分:采购标的link顺序为准;数量/单价/型号按逗号对齐
        link_ids = _links(f.get('采购标的'))
        names = _split(f.get('采购标的'))
        qtys = _split(f.get('数量'))
        prices = _split(f.get('单价'))
        specs = _split(f.get('型号规格'))
        unit = _txt(f.get('单位')).strip()
        n = max(len(link_ids), len(names), len(qtys), 1)
        rows = []
        for i in range(n):
            srid = link_ids[i] if i < len(link_ids) else None
            nm, zb = sub.get(srid, ('', '')) if srid else ('', '')
            qty = _num(qtys[i]) if i < len(qtys) else (_num(qtys[0]) if len(qtys) == 1 and n == 1 else None)
            price = _num(prices[i]) if i < len(prices) else (_num(prices[0]) if prices else None)
            rows.append({
                'line_no': i + 1,
                'item_name': nm or (names[i] if i < len(names) else ''),
                'subitem_record_id': srid,
                'zb_code': zb or None,
                'model_spec': specs[i] if i < len(specs) else (specs[0] if len(specs) == 1 else None),
                'qty': qty, 'unit': unit or None, 'unit_price': price,
                'amount': round(qty * price, 2) if qty is not None and price is not None else None,
            })
        items_by_rid[rid] = rows

    # upsert 头表(分批),然后 行表整体重建(按 po_id)
    for i in range(0, len(headers), 100):
        sb.table('purchase_order').upsert(headers[i:i + 100], on_conflict='feishu_record_id').execute()
    id_map = {r['feishu_record_id']: r['id'] for r in
              sb.table('purchase_order').select('id,feishu_record_id').execute().data or []}
    all_items = []
    for rid, rows in items_by_rid.items():
        pid = id_map.get(rid)
        if not pid:
            continue
        for row in rows:
            all_items.append({**row, 'po_id': pid, 'synced_at': datetime.now(_CN).isoformat()})
    # 整体重建行表(量小,最简单且不会残留脏行)
    sb.table('purchase_order_item').delete().neq('line_no', -1).execute()
    for i in range(0, len(all_items), 200):
        sb.table('purchase_order_item').insert(all_items[i:i + 200]).execute()
    return True, f'{len(headers)}单/{len(all_items)}行'


def sync_one(record_id):
    """单条记录即时同步(飞书自动化webhook/ERP写操作用)。
    received_total 不在这里算(留给30分钟对账刷新),其余字段全量更新。"""
    if _local_authority():
        if any(r['record_id'] == record_id for r in _local_orders()):
            return True, '已核实本地历史采购记录；未运行飞书镜像同步'
        return False, '有效历史采购记录不存在，请核对是否已删除'
    from infrastructure.supabase_client import SupabaseManager
    sb = SupabaseManager().client
    token = _token()
    if not token:
        return False, '飞书token失败'
    r = requests.get(
        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PURCHASE}/records/{record_id}',
        headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
    if r.get('code') != 0:
        return False, f"读取失败: {r.get('msg')}"
    f = ((r.get('data') or {}).get('record') or {}).get('fields') or {}
    remark = _txt(f.get('备注'))
    ptime = f.get('采购时间')
    if isinstance(ptime, list) and ptime:
        ptime = ptime[0]
    header = {
        'feishu_record_id': record_id,
        'order_no': _txt(f.get('订单号')).strip(),
        'supplier': _txt(f.get('供应商')).strip(),
        'purpose': _txt(f.get('采购目的')).strip(),
        'arrival_status': _txt(f.get('是否到货')).strip(),
        'payment_status': _txt(f.get('付款状态')).strip(),
        'cancelled': '[已取消' in remark or _txt(f.get('草单状态')).strip() == '已驳回',
        'remark': remark[:2000],
        'order_date_ms': int(ptime) if isinstance(ptime, (int, float)) else None,
        'raw': json.loads(json.dumps(f, ensure_ascii=False, default=str)),
        'synced_at': datetime.now(_CN).isoformat(),
    }
    sb.table('purchase_order').upsert([header], on_conflict='feishu_record_id').execute()
    pid_rows = sb.table('purchase_order').select('id').eq('feishu_record_id', record_id).execute().data or []
    if not pid_rows:
        return False, '镜像头表未写入'
    pid = pid_rows[0]['id']
    # 行拆分(子件名称/ZB逐个取,一单最多几个link)
    link_ids = _links(f.get('采购标的'))
    names = _split(f.get('采购标的'))
    qtys = _split(f.get('数量'))
    prices = _split(f.get('单价'))
    specs = _split(f.get('型号规格'))
    unit = _txt(f.get('单位')).strip()
    sub = {}
    for srid in link_ids:
        try:
            g = requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_SUBITEM}/records/{srid}',
                headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
            gf = ((g.get('data') or {}).get('record') or {}).get('fields') or {}
            sub[srid] = (_txt(gf.get('产品名称')).strip(), _txt(gf.get('物料编号')).strip())
        except Exception:
            sub[srid] = ('', '')
    n = max(len(link_ids), len(names), len(qtys), 1)
    rows = []
    for i in range(n):
        srid = link_ids[i] if i < len(link_ids) else None
        nm, zb = sub.get(srid, ('', '')) if srid else ('', '')
        qty = _num(qtys[i]) if i < len(qtys) else None
        price = _num(prices[i]) if i < len(prices) else (_num(prices[0]) if prices else None)
        rows.append({
            'po_id': pid, 'line_no': i + 1,
            'item_name': nm or (names[i] if i < len(names) else ''),
            'subitem_record_id': srid, 'zb_code': zb or None,
            'model_spec': specs[i] if i < len(specs) else (specs[0] if len(specs) == 1 else None),
            'qty': qty, 'unit': unit or None, 'unit_price': price,
            'amount': round(qty * price, 2) if qty is not None and price is not None else None,
            'synced_at': datetime.now(_CN).isoformat(),
        })
    sb.table('purchase_order_item').delete().eq('po_id', pid).execute()
    if rows:
        sb.table('purchase_order_item').insert(rows).execute()
    return True, f"{header['order_no'] or record_id}: {len(rows)}行"


@posync_bp.route('/hooks/po-changed', methods=['POST'])
def hook_po_changed():
    """飞书自动化调用:采购表记录新增/修改时推record_id,即时单条同步。
    兼容 json/form 两种payload。"""
    data = request.get_json(silent=True) or request.form or {}
    record_id = str(data.get('record_id') or '').strip()
    if not record_id:
        return jsonify({'success': False, 'error': '缺少 record_id'}), 400
    if _local_authority():
        return jsonify(success=False, error='ERP已切为本地权威，飞书变更不能覆盖采购记录'), 409
    try:
        ok, detail = sync_one(record_id)
        print(f'[po-sync] hook {record_id} ok={ok} {detail}', flush=True)
        return jsonify({'success': ok, 'detail': detail})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def run_sync(reason='manual'):
    """带锁执行 + 记录状态。"""
    if not _lock.acquire(blocking=False):
        return False, '同步已在进行中'
    try:
        ok, detail = sync_all()
        _last.update({'at': datetime.now(_CN).isoformat(), 'ok': ok, 'detail': f'{reason}: {detail}'})
        print(f'[po-sync] {reason} ok={ok} {detail}', flush=True)
        return ok, detail
    except Exception as e:
        traceback.print_exc()
        _last.update({'at': datetime.now(_CN).isoformat(), 'ok': False, 'detail': f'{reason}: {e}'})
        return False, str(e)
    finally:
        _lock.release()


def kick(reason='mutation'):
    """写操作后异步踢一次同步,不阻塞请求。"""
    threading.Thread(target=run_sync, args=(reason,), daemon=True).start()


@posync_bp.route('/api/erp/procurement/live-count', methods=['GET'])
def po_live_count():
    """导航角标:在途正式采购单数(蓝) + 其中未回复交期数(黄)。读Supabase镜像,毫秒级。"""
    try:
        from infrastructure.supabase_client import SupabaseManager
        sb = SupabaseManager().client
        rows = sb.table('purchase_order').select('order_no,arrival_status,cancelled,raw') \
            .eq('cancelled', False).execute().data or []
        live = [r for r in rows
                if (r.get('order_no') or '').strip()
                and (r.get('arrival_status') or '') != '全部到货']
        no_due = sum(1 for r in live if not ((r.get('raw') or {}).get('交货日期')))
        return jsonify({'success': True, 'live': len(live), 'no_due': no_due})
    except Exception as e:
        return jsonify({'success': False, 'live': 0, 'no_due': 0, 'error': str(e)}), 200


def recon_mirror():
    """采购对账:飞书采购表(权威) vs Supabase镜像(备份)。
    先比差异——衡量双写管线有没有漏(kick丢了/解析漂了),记进 inv_sync_log(note带'PO对账');
    再全量同步收敛。飞书里被删的记录镜像保留(这正是备份价值),单独计数不算错。"""
    if _local_authority():
        rows = _local_orders()
        return {'authority': 'supabase', 'active_local': len(rows), 'feishu_compared': False,
                'missing': None, 'drift': None,
                'detail': '本地权威模式不再以冻结的飞书表对账或覆盖采购数据'}
    token = _token()
    fe = _list(_PURCHASE, token)
    from infrastructure.supabase_client import SupabaseManager
    sb = SupabaseManager().client
    mir = {r['feishu_record_id']: r for r in
           sb.table('purchase_order').select('feishu_record_id,order_no,cancelled,arrival_status')
           .execute().data or []}
    missing, drift, fe_rids = [], [], set()
    for rec in fe:
        rid = rec['record_id']
        fe_rids.add(rid)
        f = rec.get('fields', {})
        no = _txt(f.get('订单号')).strip()
        m = mir.get(rid)
        if not m:
            missing.append({'rid': rid, 'order_no': no})
            continue
        fe_cancel = '[已取消' in _txt(f.get('备注')) or _txt(f.get('草单状态')).strip() == '已驳回'
        fe_arr = _txt(f.get('是否到货')).strip()
        if ((m.get('order_no') or '') != no or bool(m.get('cancelled')) != fe_cancel
                or (m.get('arrival_status') or '') != fe_arr):
            drift.append({'rid': rid, 'order_no': no,
                          'feishu': {'order_no': no, 'cancelled': fe_cancel, 'arrival': fe_arr},
                          'mirror': {'order_no': m.get('order_no'), 'cancelled': m.get('cancelled'),
                                     'arrival': m.get('arrival_status')}})
    deleted = [{'rid': k, 'order_no': v.get('order_no')} for k, v in mir.items() if k not in fe_rids]
    try:
        sb.table('inv_sync_log').insert({
            'n_in': len(fe), 'n_out': len(mir), 'mismatches': len(missing) + len(drift),
            'detail': {'missing_in_mirror': missing[:30], 'field_drift': drift[:30],
                       'feishu_deleted_kept': deleted[:30]},
            'note': (f'PO对账: feishu={len(fe)} mirror={len(mir)} '
                     f'缺{len(missing)} 漂{len(drift)} 飞书已删镜像保留{len(deleted)}'),
        }).execute()
    except Exception:
        traceback.print_exc()
    run_sync('recon')   # 对完账立即收敛
    return {'feishu': len(fe), 'mirror': len(mir), 'missing': len(missing),
            'drift': len(drift), 'feishu_deleted_kept': len(deleted),
            'detail_missing': missing[:20], 'detail_drift': drift[:20],
            'detail_deleted': deleted[:20]}


@posync_bp.route('/api/erp/po-sync/recon', methods=['GET'])
def posync_recon():
    """手动触发采购对账(每日自动的那次由 inv/daily-check 顺带跑)"""
    try:
        return jsonify({'success': True, **recon_mirror()})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@posync_bp.route('/api/erp/po-sync/run', methods=['POST'])
def posync_run():
    ok, detail = run_sync('manual')
    return jsonify({'success': ok, 'detail': detail})


@posync_bp.route('/api/erp/po-sync/status', methods=['GET'])
def posync_status():
    return jsonify({'success': True, 'last': _last})


@posync_bp.route('/api/erp/po-sync/orders', methods=['GET'])
def posync_orders():
    """Supabase镜像读接口(头+行)。query: q=关键词 include_cancelled=1"""
    from infrastructure.supabase_client import SupabaseManager
    sb = SupabaseManager().client
    try:
        q = sb.table('purchase_order').select('*, purchase_order_item(*)')
        if request.args.get('include_cancelled', '0') != '1':
            q = q.eq('cancelled', False)
        kw = (request.args.get('q') or '').strip()
        if kw:
            q = q.or_(f'order_no.ilike.%{kw}%,supplier.ilike.%{kw}%')
        rows = q.order('order_no', desc=True).limit(500).execute().data or []
        return jsonify({'success': True, 'items': rows, 'count': len(rows)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
