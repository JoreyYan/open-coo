"""委外(代工厂)对账 API

把 采购/仓库/代工厂/出货/BOM 五个环节串起来，回答三个问题：
  1. 我们发给代工厂多少料？(出库 用途=生产)
  2. 代工厂产出多少成品、按 BOM 该消耗多少料？(成品入库 × BOM 回冲)
  3. 他手上还剩多少料、还能做几套、瓶颈是什么？

结存 = 期初盘点 + 盘点日后发料 − 盘点日后回冲
  期初来自 subcontract_opening（ERP 上线晚，历史发料记不全，
  没有期初的话账面结存永远是负的）。

数据源：
  出库单/出库记录(飞书)  发料，按「我们的料号」ZB 码归集
  仓库批次(飞书)         代工厂交回的成品
  子件建档(飞书)         委外加工件 → 关联产品
  bom_position(+subitem) BOM 位置/用量/子件/承认状态(Supabase)
  subcontract_opening    期初盘点(Supabase)
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import requests
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from flask import Blueprint, request, jsonify

from infrastructure.supabase_client import SupabaseManager
from master_data import reads_table

subcontract_bp = Blueprint('subcontract', __name__)

_ERP_APP_TOKEN    = site_config.get('ERP_APP_TOKEN')
_WAREHOUSE_TABLE  = site_config.get('WAREHOUSE_TABLE_ID')
_MATERIAL_PROFILE = site_config.get('MATERIAL_PROFILE_ID')
_SUPPLIER_TABLE   = site_config.get('SUPPLIER_TABLE_ID')
_PURCHASE_TABLE   = site_config.get('PURCHASE_TABLE_ID')
_OUTBOUND_MASTER  = site_config.get('OUTBOUND_MASTER_ID')
_OUTBOUND_DETAIL  = site_config.get('OUTBOUND_DETAIL_ID')

_REVOKED_PREFIX = '[已撤销]'
_CN = timezone(timedelta(hours=8))

# 「服务位」:这个 BOM 位置买的不是料,是加工服务或整个成品件。
#   生产制造 — 纯加工费(切换式谐振电源半成品 · ZB-000069 22kw组合加工)
#   组合加工 — 交给代工厂做出来的成品件(CMCDMC · ZB-000073、67kw变压器 · ZB-000083)
# 这两位都不该进我方物料结存。成品入库回冲时会把「成品自己」当成料扣一遍:
# 实测 CMCDMC 绑上 ZB-000073 的组合加工位后,该子件结存被扣成 -2108、还能做=0。
# 它们的供给已由「成品在库 + 加工单在途」另外给了,这里再算一次就是重复且为负。
SERVICE_CATEGORIES = ('生产制造', '组合加工')


def is_service_category(cat):
    """该 BOM 位置类别是不是「买服务/买成品」,不算我方物料。"""
    return (cat or '').strip() in SERVICE_CATEGORIES


# 「代工厂交成品」的判据:只有变压器加工类供应商的入库才是成品交付。
# 料商(PCB / 磁芯 / 元器件 / 螺丝)也往同一个仓库入库,那是**卖料给我们**,
# 不是把我们的料加工回来。旧代码只看「子件挂了关联产品」就认成品并触发 BOM 回冲,
# 于是料商自己交的料被当成成品、又按 BOM 扣一遍自己:
#   实测 PCB 厂 ZB-000043 -3791,另有五家 -100 ~ -4000,
#        某磁芯厂 ZB-000128 -6904 —— 全是自己扣自己扣出来的假负数。
# 子件名带「组合加工」的照旧认(个别成品件的供应商还没归到变压器加工类)。
# 产品统筹 delivery_plan_api.planning() 用同一口径,三处必须一致。
PROCESS_SUPPLIER_CATEGORY = '变压器加工'


def is_process_supplier(cat, material_name=''):
    """这家供应商交的这件东西,算不算「代工厂交回成品」。"""
    return (cat or '').strip() == PROCESS_SUPPLIER_CATEGORY or '组合加工' in (material_name or '')


# ---------- 飞书基础 ----------
def _token():
    app_id = os.getenv('FEISHU_APP_ID')
    app_secret = os.getenv('FEISHU_APP_SECRET')
    if not app_id or not app_secret:
        return None
    r = requests.post(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        json={'app_id': app_id, 'app_secret': app_secret}, timeout=15)
    return r.json().get('tenant_access_token')


@reads_table('table_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _list_records(table_id, token):
    out, page = [], None
    while True:
        p = {'page_size': 500}
        if page:
            p['page_token'] = page
        r = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records',
            headers={'Authorization': f'Bearer {token}'}, params=p, timeout=60)
        d = r.json().get('data', {})
        out.extend(d.get('items') or [])
        if not d.get('has_more'):
            break
        page = d.get('page_token')
    return out


def _txt(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        parts = []
        for x in v:
            if isinstance(x, dict):
                t = x.get('text') or x.get('name') or x.get('value') or ''
                if t and t != ',':
                    parts.append(str(t))
            elif x is not None:
                parts.append(str(x))
        return ''.join(parts)
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


def _linked(v):
    out = []
    if isinstance(v, list):
        for x in v:
            if isinstance(x, dict):
                out.extend(x.get('record_ids') or [])
            elif isinstance(x, str) and x.startswith('rec'):
                out.append(x)
    return out


def _num(v, d=0.0):
    try:
        s = _txt(v).strip()
        return float(s) if s else d
    except (ValueError, TypeError):
        return d


def _date(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, _CN).date()
    except (ValueError, TypeError, OSError):
        return None


# ---------- 核心计算 ----------
def _compute(supplier_kw=''):
    token = _token()
    if not token:
        raise RuntimeError('无法获取飞书 Token')

    sb = SupabaseManager()

    # 1) 子件建档：ZB码 ↔ 名称 ↔ 关联产品
    sub_by_rid, code_by_name, prod_of_code = {}, {}, {}
    for r in _list_records(_MATERIAL_PROFILE, token):
        f = r.get('fields', {})
        code = _txt(f.get('物料编号')).strip()
        name = _txt(f.get('产品名称')).strip()
        if not code:
            continue
        sub_by_rid[r['record_id']] = {'code': code, 'name': name}
        if name:
            code_by_name.setdefault(name, code)
        prods = [p.strip() for p in _txt(f.get('关联产品')).split(',') if p.strip()]
        if prods:
            prod_of_code[code] = prods

    # 2) BOM：产品 → 位置(用量/策略) → 可用子件（已承认+启用）
    bom = defaultdict(list)
    try:
        positions = sb.client.table('bom_position').select('*').execute().data or []
        pids = [p['id'] for p in positions]
        subs = []
        if pids:
            subs = sb.client.table('bom_position_subitem').select('*').in_('position_id', pids).execute().data or []
        subs_by_pos = defaultdict(list)
        for s in subs:
            subs_by_pos[s['position_id']].append(s)
        for p in positions:
            usable = [s for s in subs_by_pos.get(p['id'], [])
                      if s.get('is_active') and s.get('approval_status') == '已承认']
            bom[p['product_name']].append({
                'position_id':   p['id'],
                'position_name': p['position_name'],
                # 厂供位(self_procured=False):供应商包料,不进我方结存瓶颈,也不回冲
                'self_procured': True if p.get('self_procured') is None else bool(p.get('self_procured')),
                'category':      p.get('category'),
                # 有效单耗 = 单耗×(1+损耗率):回冲与可做都按含损耗口径
                'unit_qty':      float(p.get('unit_qty') or 1) * (1 + float(p.get('loss_rate') or 0)),
                'substitution':  p.get('substitution_type') or 'interchangeable',
                'usable':        [{'code': s['subitem_code'], 'name': s['subitem_name']} for s in usable],
                'all':           [{'code': s['subitem_code'], 'name': s['subitem_name'],
                                   'version': s.get('version'),
                                   'approval_status': s.get('approval_status'),
                                   'is_active': s.get('is_active')} for s in subs_by_pos.get(p['id'], [])],
            })
    except Exception:
        import traceback; traceback.print_exc()

    # 3) 期初盘点
    # 期初改为「按物料各自的最近盘点日」:
    # 不同物料可以在不同日期盘(如7/2盘了22kw料,7/21补盘CMCDMC板/代采磁芯),
    # 各物料只滚各自盘点日之后的流水,互不覆盖。
    opening = defaultdict(dict)       # supplier -> code -> row(该物料最新盘点)
    code_date = defaultdict(dict)     # supplier -> code -> 该物料盘点日
    opening_date = {}                 # supplier -> 最近盘点日(仅展示)
    try:
        for r in (sb.client.table('subcontract_opening').select('*').execute().data or []):
            sup, code, d = r['supplier'], r['subitem_code'], r['as_of_date']
            cur = opening_date.get(sup)
            if cur is None or d > cur:
                opening_date[sup] = d
            cd = code_date[sup].get(code)
            if cd is None or d > cd:
                code_date[sup][code] = d
                opening[sup][code] = r
    except Exception:
        pass   # 表还没建时不阻塞

    # 4) 发料：出库(用途=生产)
    ob_masters = {m['record_id']: m.get('fields', {}) for m in _list_records(_OUTBOUND_MASTER, token)}
    sent = defaultdict(lambda: defaultdict(float))     # supplier -> code -> qty
    sent_rows = defaultdict(list)
    for d in _list_records(_OUTBOUND_DETAIL, token):
        f = d.get('fields', {})
        if _REVOKED_PREFIX in _txt(f.get('备注')):
            continue
        no = _txt(f.get('关联出库单号')) or _txt(f.get('出库编号'))
        mf = {}
        for mid in _linked(f.get('出库单头表')):
            if mid in ob_masters:
                mf = ob_masters[mid]; break
        if not mf:
            for x in ob_masters.values():
                if _txt(x.get('出库单号')) == no:
                    mf = x; break
        if _REVOKED_PREFIX in _txt(mf.get('备注')):
            continue
        purpose = _txt(mf.get('用途分类')) or _txt(f.get('用途分类'))
        if purpose != '生产':
            continue
        sup = _txt(mf.get('供应商'))
        if not sup or (supplier_kw and supplier_kw not in sup):
            continue
        code = _txt(f.get('我们的料号')).strip()
        name = _txt(f.get('物料')).strip()
        if not code:                       # 兜底：按物料名反查 ZB 码
            for rid in _linked(f.get('物料')):
                if rid in sub_by_rid:
                    code = sub_by_rid[rid]['code']; break
            if not code:
                code = code_by_name.get(name, '')
        if not code:
            continue
        qty = _num(f.get('出库数量'))
        dt = _date(mf.get('出库日期') or f.get('出库日期'))
        sent[sup][code] += qty
        sent_rows[sup].append({'code': code, 'name': name, 'qty': qty,
                               'date': dt.isoformat() if dt else None, 'outbound_no': no})

    # 4b) 代工厂退回:门户退回的料进了不良仓(ng_stock_txn, source=委外返回),
    #     按 (供应商文本, ZB码, 退回日) 归集,当"负发料"从结存里扣。
    #     退回的是不良品,只扣代工厂手上的账,**不会**回到我方良品库存。
    ret_rows = defaultdict(list)                        # supplier -> [{code, qty, date}]
    try:
        for r in (sb.client.table('ng_stock_txn')
                  .select('supplier,zb_code,material_key,qty,txn_date')
                  .eq('direction', 'in').eq('source', '委外返回').eq('revoked', False)
                  .execute().data or []):
            sup = _txt(r.get('supplier')).strip()
            code = (r.get('zb_code') or r.get('material_key') or '').strip()
            if not sup or not code or (supplier_kw and supplier_kw not in sup):
                continue
            rd = None
            try:
                rd = datetime.fromisoformat(str(r.get('txn_date'))).date()
            except Exception:
                pass
            ret_rows[sup].append({'code': code, 'qty': _num(r.get('qty')), 'date': rd.isoformat() if rd else None})
    except Exception:
        import traceback; traceback.print_exc()

    # 5) 代工厂产出：成品入库
    suppliers_map = {s['record_id']: s.get('fields', {}) for s in _list_records(_SUPPLIER_TABLE, token)}
    purchases = {p['record_id']: p.get('fields', {}) for p in _list_records(_PURCHASE_TABLE, token)}
    # 厂家名 → 供应商类别,用来把「代工厂交成品」和「料商卖料」分开(见 is_process_supplier)
    sup_cat = {}
    for _sf in suppliers_map.values():
        _nm = _txt(_sf.get('供应商厂家')) or _txt(_sf.get('供应商厂家名称'))
        if _nm:
            sup_cat[_nm] = _txt(_sf.get('供应商类别')).strip()
    made = defaultdict(lambda: defaultdict(float))     # supplier -> 委外子件名 -> qty
    made_rows = defaultdict(list)
    skipped_rows = []                                  # 被当成"料商卖料"跳过、不计回冲的入库
    # ERP 自有批次(自建采购单入库/返修回货)并进来:它们不在飞书仓库表里
    try:
        from inv_ledger_api import erp_virtual_batches
        _erp_bs = erp_virtual_batches()
    except Exception:
        _erp_bs = []
    for b in _list_records(_WAREHOUSE_TABLE, token) + _erp_bs:
        f = b.get('fields', {})
        if _REVOKED_PREFIX in _txt(f.get('批次备注')):
            continue
        # 供应商从关联采购单拿;ERP 批次没有采购单 link,用批次自带的供应商文本
        sup = _txt(f.get('供应商')) if f.get('_erp_batch') else ''
        po_ids = [] if sup else _linked(f.get('关联采购订单'))
        if po_ids:
            pf = purchases.get(po_ids[0], {})
            sids = _linked(pf.get('供应商'))
            if sids:
                sf = suppliers_map.get(sids[0], {})
                sup = _txt(sf.get('供应商厂家')) or _txt(sf.get('供应商厂家名称'))
        if not sup or (supplier_kw and supplier_kw not in sup):
            continue
        mat = ''
        for rid in _linked(f.get('物料')):
            if rid in sub_by_rid:
                mat = sub_by_rid[rid]['name']; break
        if not mat:
            mat = _txt(f.get('物料')).strip()
        if not mat:
            continue
        # 料商卖料不算代工厂交成品 —— 否则它交的料会被按 BOM 再扣自己一遍(见 is_process_supplier)
        cat = sup_cat.get(sup, '')
        if not is_process_supplier(cat, mat):
            skipped_rows.append({'supplier': sup, 'category': cat, 'material': mat,
                                 'qty': _num(f.get('入库数量'))})
            continue
        qty = _num(f.get('入库数量'))
        dt = _date(f.get('入库时间'))
        made[sup][mat] += qty
        made_rows[sup].append({'material': mat, 'qty': qty,
                               'date': dt.isoformat() if dt else None,
                               'batch_code': _txt(f.get('库存编码'))})

    # 6) 汇总每家代工厂
    all_sups = set(sent) | set(made) | set(opening) | set(ret_rows)
    result = []
    for sup in sorted(all_sups):
        as_of = opening_date.get(sup)
        op = opening.get(sup, {})

        # 各物料只滚自己盘点日之后的流水;没盘过的物料滚全部历史
        cdates = code_date.get(sup, {})

        def after_c(code, d):
            ad = cdates.get(code)
            return (not ad) or (d and d >= ad)

        def after(d):     # 供应商级(仅 made_since_opening 展示用)
            return (not as_of) or (d and d >= as_of)

        sent_after = defaultdict(float)
        for row in sent_rows[sup]:
            if after_c(row['code'], row['date']):
                sent_after[row['code']] += row['qty']
        returned_after = defaultdict(float)
        for row in ret_rows.get(sup, []):
            if after_c(row['code'], row['date']):
                returned_after[row['code']] += row['qty']

        products, consumed = [], defaultdict(float)
        for mat, qty_all in made[sup].items():
            qty = sum(r['qty'] for r in made_rows[sup] if r['material'] == mat and after(r['date']))
            code = code_by_name.get(mat, '')
            prod_names = prod_of_code.get(code, [])
            prod = next((p for p in prod_names if p in bom), prod_names[0] if prod_names else '')
            positions = bom.get(prod, [])
            for pos in positions:                       # 回冲：只扣「已承认+启用」的子件
                if not pos.get('self_procured', True):
                    continue   # 厂供位:料是供应商的,不回冲我方账
                if is_service_category(pos.get('category')):
                    continue   # 服务位(生产制造/组合加工):买的是加工或成品,不是发出去的料,不回冲
                usable = pos['usable']
                if not usable:
                    continue
                # 回冲量按「该子件自己的盘点日」过滤成品流水:
                # 盘点日已含此前消耗,只有盘点后回来的成品才继续扣料
                def qty_for(u_code):
                    return sum(r['qty'] for r in made_rows[sup]
                               if r['material'] == mat and after_c(u_code, r['date']))
                if len(usable) == 1:
                    consumed[usable[0]['code']] += qty_for(usable[0]['code']) * pos['unit_qty']
                else:
                    # 多个可用子件 → 先进先出:厂内旧库存(期初,按盘点日)和发料(按出库日)
                    # 排成时间队列,产出需求从最早的批次开始扣,吃完一批才动下一批。
                    # (注:若同位置多个子件的盘点日不同,以最早盘点日为需求起点——
                    #  盘点日之前的产出已含在期初里,不重复扣)
                    lots = []
                    open_dates = []
                    for u in usable:
                        c_ = u['code']
                        od = cdates.get(c_)
                        oq = float((op.get(c_) or {}).get('qty') or 0)
                        if od:
                            open_dates.append(od)
                        if oq > 0:
                            lots.append([od or '0000', c_, oq])
                        for row_ in sent_rows[sup]:
                            if row_['code'] == c_ and after_c(c_, row_['date']):
                                lots.append([row_['date'] or '9999', c_, row_['qty']])
                    lots.sort(key=lambda x: x[0])
                    baseline = min(open_dates) if open_dates else None
                    demand = sum(r_['qty'] for r_ in made_rows[sup]
                                 if r_['material'] == mat
                                 and ((not baseline) or ((r_['date'] or '9999') >= baseline))
                                 ) * pos['unit_qty']
                    for lot in lots:
                        if demand <= 0:
                            break
                        take = min(lot[2], demand)
                        consumed[lot[1]] += take
                        demand -= take
                    if demand > 0:
                        # 全部批次吃完还不够 → 差额挂最后一批的料上(结存转负=缺记录,提示补录)
                        tail = lots[-1][1] if lots else usable[0]['code']
                        consumed[tail] += demand
            products.append({
                'subcontract_item': mat, 'product': prod,
                'made_total': round(qty_all, 3), 'made_since_opening': round(qty, 3),
                'has_bom': bool(positions),
            })

        # 物料结存
        codes = set(op) | set(sent_after) | set(consumed) | set(sent[sup]) | set(returned_after)
        # ZB → BOM位置标签(产品·位置):同位置多源的料在前端二级展示(位置合计→各ZB)
        zb2pos = {}
        for _prod, _plist in bom.items():
            for _p in _plist:
                for _u in _p.get('all', []):
                    zb2pos.setdefault(_u['code'], f"{_prod}·{_p['position_name']}")
        materials = []
        bal = {}
        for c in sorted(codes):
            o = op.get(c, {})
            open_qty = float(o.get('qty') or 0)
            s = round(sent_after.get(c, 0), 3)
            rt = round(returned_after.get(c, 0), 3)
            u = round(consumed.get(c, 0), 3)
            b = round(open_qty + s - rt - u, 3)
            bal[c] = b
            nm = (o.get('subitem_name') or '')
            if not nm:
                nm = next((r['name'] for r in sent_rows[sup] if r['code'] == c and r['name']), c)
            materials.append({
                'subitem_code': c, 'subitem_name': nm,
                'position': zb2pos.get(c) or '',
                'opening': open_qty, 'sent': s, 'returned': rt, 'consumed': u, 'balance': b,
                'opening_wip': o.get('wip_qty'), 'opening_stock': o.get('stock_qty'),
                'note': o.get('note'),
            })

        # 还能做几套（按各产品 BOM）
        for p in products:
            positions = bom.get(p['product'], [])
            cap, bott = None, None
            for pos in positions:
                if not pos.get('self_procured', True):
                    continue   # 厂供位:供应商自备料,不算我方瓶颈
                if is_service_category(pos.get('category')):
                    continue   # 服务位(生产制造/组合加工):不占物料结存,不算瓶颈
                avail = sum(bal.get(u['code'], 0) for u in pos['usable'])
                n = avail / pos['unit_qty'] if pos['unit_qty'] else 0
                if cap is None or n < cap:
                    cap, bott = n, pos['position_name']
            p['can_make'] = int(max(cap, 0)) if cap is not None else None
            p['bottleneck'] = bott

        last = max((r['date'] for r in made_rows[sup] if r['date']), default=None)
        idle = None
        if last:
            idle = (datetime.now(_CN).date() - datetime.fromisoformat(last).date()).days
        result.append({
            'supplier': sup,
            'opening_date': as_of,
            'products': sorted(products, key=lambda x: -x['made_total']),
            'materials': sorted(materials, key=lambda x: -abs(x['balance'])),
            'last_delivery': last, 'idle_days': idle,
        })
    if skipped_rows:
        # 让"某家供应商怎么不见了/怎么没回冲"在日志里查得到,不用翻代码。
        # 日志本身不能把接口搞挂:控制台编码编不出中文时(Windows cp936)直接算了。
        try:
            agg = defaultdict(lambda: [0, 0.0])
            for r in skipped_rows:
                agg[(r['supplier'], r['category'])][0] += 1
                agg[(r['supplier'], r['category'])][1] += r['qty']
            print('[委外对账] 料商卖料入库,不计成品回冲: '
                  + '; '.join(f'{s}({c or "无类别"}) {n}条 {q:g}' for (s, c), (n, q) in agg.items()))
        except Exception:
            pass
    return result


@subcontract_bp.route('/api/erp/subcontract/balance', methods=['GET'])
def balance():
    """委外对账：发料/回冲/结存/还能做几套。query: supplier=供应商简称(可选,模糊)"""
    try:
        return jsonify({'success': True,
                        'suppliers': _compute((request.args.get('supplier') or '').strip())})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@subcontract_bp.route('/api/erp/subcontract/opening', methods=['GET', 'POST'])
def opening():
    """期初盘点：GET 查，POST 录入(可批量)。
    POST body: {supplier, as_of_date, rows:[{subitem_code, subitem_name, qty, wip_qty, stock_qty, note}]}"""
    sb = SupabaseManager()
    if request.method == 'GET':
        try:
            q = sb.client.table('subcontract_opening').select('*')
            sup = (request.args.get('supplier') or '').strip()
            if sup:
                q = q.ilike('supplier', f'%{sup}%')
            rows = q.order('as_of_date', desc=True).order('subitem_code').execute().data or []
            return jsonify({'success': True, 'rows': rows})
        except Exception as e:
            return jsonify({'success': False, 'error': str(e)}), 500

    d = request.get_json() or {}
    sup, as_of = (d.get('supplier') or '').strip(), (d.get('as_of_date') or '').strip()
    rows = d.get('rows') or []
    if not sup or not as_of or not rows:
        return jsonify({'success': False, 'error': '缺少 supplier / as_of_date / rows'}), 400
    try:
        payload = []
        for r in rows:
            code = (r.get('subitem_code') or '').strip()
            if not code:
                continue
            payload.append({
                'supplier': sup, 'as_of_date': as_of, 'subitem_code': code,
                'subitem_name': r.get('subitem_name'),
                'qty': float(r.get('qty') or 0),
                'wip_qty': r.get('wip_qty'), 'stock_qty': r.get('stock_qty'),
                'note': r.get('note'),
            })
        if not payload:
            return jsonify({'success': False, 'error': '没有有效行'}), 400
        sb.client.table('subcontract_opening').upsert(
            payload, on_conflict='supplier,subitem_code,as_of_date').execute()
        return jsonify({'success': True, 'saved': len(payload)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
