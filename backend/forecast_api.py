# -*- coding: utf-8 -*-
"""客户 Forecast(预订单) → 物料需求与采购建议(第一期)。

两件事:
  1. Forecast 录入:表 forecast_order(SQL 见 sql/forecast_order.sql,负责人执行)。
     一条 = 某产品某月的预测量。客户每发一版新 Forecast,同客户同产品同月份直接覆盖旧值。
  2. GET /api/erp/delivery/material-requirements?months=6:按月算物料需求。

需求口径
  - 真实订单:和 /api/erp/delivery/planning 同一份未交量和交期(delivery_plan_api._planning_inputs),
    交期早于本月(逾期)或没交期的放第一个月,晚于规划期的不计。
  - Forecast:只算状态「预测」的。「已转正式」= 已经变成订单表里的真订单,需求由订单带,
    再算就是双算(订单交完后它还会冒出来);「取消」不算。早于本月的视为过期,单列不计。
  - 预测消耗:同一产品同一月份,交期落在该月的真实订单先抵掉该月 Forecast,
    只把 Forecast 超出订单的部分(forecast_open)当新增需求。逾期/无交期的订单不抵消本月预测。
  - 成品在库先抵产品需求(按月份先后,同月先抵订单再抵 Forecast)。
    加工单在途(给代工厂的成品单)不另算供给:它用的料已经在「已发工厂」结存里,再算就重复了。
  - 剩下的按 BOM 有效单耗(单耗×(1+损耗))展开到位置,**按子件跨产品汇总后再扣供给**
    (planning() 是每个产品各拿整池算可做套数,同一颗料被几个产品共用时会重复计,这里不能那样)。
  - 厂供位(self_procured=False)和服务位(生产制造/组合加工)单列,不算采购量。

供给口径(同 planning):材料在库(研发/未验证不算) + 已发工厂结存(负结存=数据缺失,不算、标出)
  + 在途采购(按交期落月;没交期/已逾期的放第一个月并标注;交期晚于规划期的不计、标出)。
  未承认子件只认「特采」额度内的量。

按月滚动:每个月先把到货加进各子件的池子,再让各需求行取料(单一来源的行先取,替代位后取),
  取不到的记欠量,后面月份到货可以补(=到货晚了,要催交期)。规划期末还欠的就是净缺口,
  第一期建议采购量 = 净缺口(不取整、不考虑采购周期和起订量,那是第二期)。
"""
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from middleware.auth_middleware import require_auth
from po_qty import po_lines
from subcontract_api import is_service_category

forecast_bp = Blueprint('forecast', __name__)

_CN = timezone(timedelta(hours=8))
_TABLE = 'forecast_order'
STATUSES = ('预测', '已转正式', '取消')
ACTIVE = '预测'
_MISSING_MSG = ('Forecast 表 forecast_order 还没建:请让仓库负责人在 Supabase 执行 '
                'backend/sql/forecast_order.sql')
_EPS = 1e-6
_RND_PURPOSE = '研发样品'


# ==================== 小工具 ====================

def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _now_cn():
    return datetime.now(_CN)


def _iso_now():
    return _now_cn().isoformat()


def _is_uuid(s):
    from services.session_service import is_uuid
    return is_uuid(s)


def _table_missing(e):
    s = str(e)
    return (_TABLE in s and ('PGRST205' in s or 'Could not find the table' in s
                             or '42P01' in s or 'does not exist' in s))


def _write_drop_missing(write_fn, row):
    """Supabase 列不存在(PGRST204,迁移 SQL 还没跑)时去掉该列重试——新字段缺列不挡保存"""
    for _ in range(6):
        try:
            return write_fn(dict(row))
        except Exception as e:
            m = re.search(r"Could not find the '(\w+)' column", str(e))
            if m and m.group(1) in row:
                row.pop(m.group(1))
                continue
            raise


def _who():
    u = getattr(request, 'user', None) or {}
    return (u.get('display_name') or u.get('email') or '').strip()


def _r(x, n=3):
    v = round(float(x or 0), n)
    return 0.0 if abs(v) < _EPS else v


def _txt(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return ''.join((it.get('text') or it.get('name') or '') if isinstance(it, dict) else str(it) for it in v)
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


# ==================== 月份 ====================

def ym_of_ms(ms):
    d = datetime.fromtimestamp(float(ms) / 1000.0, _CN)
    return f'{d.year:04d}-{d.month:02d}'


def add_months(ym, k):
    y, m = int(ym[:4]), int(ym[5:7])
    t = y * 12 + (m - 1) + k
    return f'{t // 12:04d}-{t % 12 + 1:02d}'


def month_start_ms(ym):
    return int(datetime(int(ym[:4]), int(ym[5:7]), 1, tzinfo=_CN).timestamp() * 1000)


def horizon(n, now=None):
    now = now or _now_cn()
    start = f'{now.year:04d}-{now.month:02d}'
    return [add_months(start, i) for i in range(n)]


_EN_MONTH = {m: i + 1 for i, m in enumerate(
    ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}
_YM_RE = re.compile(r'^(\d{4})\s*[-/.年]\s*(\d{1,2})\s*(?:月)?(?:\s*[-/.]\s*\d{1,2}\s*日?)?(?:\s+.*)?$')


def parse_month(s, now=None):
    """客户 Forecast 里常见的月份写法 → 'YYYY-MM';认不出返回 None。
    2026-11 / 2026/11 / 2026.11 / 2026-11-01 / 2026年11月 / 202611 / 11月 / Nov-26 / Nov 2026 / November"""
    t = str(s or '').strip()
    if not t:
        return None
    now = now or _now_cn()
    y = mo = None
    m = _YM_RE.match(t)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
    elif re.fullmatch(r'\d{6}', t):
        y, mo = int(t[:4]), int(t[4:])
    elif re.fullmatch(r'\d{1,2}\s*月(份)?', t):
        mo = int(re.match(r'\d{1,2}', t).group(0))
        y = now.year if mo >= now.month else now.year + 1     # 没写年:取最近的将来那个月
    else:
        m = re.fullmatch(r"([A-Za-z]{3})[A-Za-z]*\.?[\s\-/'’.]*(\d{4}|\d{2})?", t)
        if m and m.group(1).lower() in _EN_MONTH:
            mo = _EN_MONTH[m.group(1).lower()]
            if m.group(2):
                y = int(m.group(2)) + (2000 if len(m.group(2)) == 2 else 0)
            else:
                y = now.year if mo >= now.month else now.year + 1
    if y is None or mo is None or not (1 <= mo <= 12) or not (2000 <= y <= 2100):
        return None
    return f'{y:04d}-{mo:02d}'


def parse_qty(s):
    t = re.sub(r'[,\s，]', '', str(s if s is not None else ''))
    if t in ('', '-', '—', '/'):
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v >= 0 else None


# ==================== 核心计算(纯函数,不读外部) ====================

def _euq(p):
    uq = float(p.get('unit_qty') or 1) or 1
    loss = float(p.get('loss_rate') or 0)
    return uq, loss, uq * (1 + loss)


def _self_procured(p):
    sp = p.get('self_procured')
    return True if sp is None else bool(sp)


def last_suppliers(purchases, rid2zb):
    """每颗料最近一次是跟谁买的(默认供应商)。量产单优先,只有研发样品单才退回用研发单。
    已取消/已驳回的不算;日期取 采购时间,没有就用交货日期,再并列按单号。"""
    best = {}

    def _put(zb, cand):
        if not zb:
            return
        k = (0 if cand['rnd'] else 1, cand['date'] or 0, cand['po_no'])
        if zb not in best or k > best[zb][0]:
            best[zb] = (k, cand)

    for r in purchases or []:
        f = r.get('fields', {})
        if '[已取消' in _txt(f.get('备注', '')) or _txt(f.get('草单状态', '')) == '已驳回':
            continue
        sup = _txt(f.get('供应商', '')).strip()
        if not sup:
            continue
        date = f.get('采购时间') or f.get('交货日期') or 0
        try:
            date = int(float(date))
        except (TypeError, ValueError):
            date = 0
        cand = {'supplier': sup, 'po_no': _txt(f.get('订单号', '')).strip(), 'date': date or None,
                'rnd': _txt(f.get('采购目的', '')) == _RND_PURPOSE}
        if f.get('_erp_po'):
            for z in f.get('_zb_codes') or []:
                _put(z, cand)
        else:
            for rid, _q in po_lines(f):
                _put(rid2zb.get(rid) if rid else None, cand)
    return {zb: {k: v for k, v in c.items() if k != 'rnd'} for zb, (_k, c) in best.items()}


def _bucket(due, months, idx, start_ms, end_ms):
    """交期 → (月份下标 或 None=晚于规划期, 标记)"""
    if not due:
        return 0, 'no_due'
    try:
        due = float(due)
    except (TypeError, ValueError):
        return 0, 'no_due'
    if due < start_ms:
        return 0, 'overdue'
    if due >= end_ms:
        return None, 'after'
    return idx[ym_of_ms(due)], 'ok'


def build_requirements(ctx, forecasts, months):
    """ctx = delivery_plan_api._planning_inputs() 的返回;forecasts = forecast_order 行;months = ['YYYY-MM',...]"""
    M = len(months)
    idx = {m: i for i, m in enumerate(months)}
    start_ms = month_start_ms(months[0])
    end_ms = month_start_ms(add_months(months[-1], 1))
    Z = lambda: [0.0] * M  # noqa: E731

    pos_by_product = ctx.get('pos_by_product') or {}
    subs_by_pos = ctx.get('subs_by_pos') or {}
    demand_by_product = ctx.get('demand_by_product') or {}
    orders_by_product = ctx.get('orders_by_product') or {}
    covered = ctx.get('covered_orders') or {}
    finished = ctx.get('finished') or {}
    partno_by_product = dict(ctx.get('partno_by_product') or {})
    stock = ctx.get('stock') or {}
    factory = ctx.get('factory') or {}
    factory_missing = ctx.get('factory_missing') or {}
    stock_rnd = ctx.get('stock_rnd') or {}
    intransit_pos = ctx.get('intransit_pos') or {}
    conc_arrived = ctx.get('conc_arrived') or {}
    suppliers = last_suppliers(ctx.get('purchases'), ctx.get('rid2zb') or {})

    # ---------- A. 真实订单(与 planning 同口径:交付计划优先,订单表兜底) ----------
    real = defaultdict(Z)          # 产品 → 各月未交量
    real_in_month = defaultdict(Z)  # 其中交期确实落在该月的(只有它们抵消该月 Forecast)
    prod_info = defaultdict(lambda: {'overdue': 0.0, 'no_due': 0.0, 'beyond': 0.0, 'orders': []})
    for prod in sorted(set(demand_by_product) | set(orders_by_product)):
        rows = [r for r in demand_by_product.get(prod, []) if (r.get('remain') or 0) > 0]
        rows += [o for o in orders_by_product.get(prod, [])
                 if o['order_no'] not in covered.get(prod, set()) and (o.get('remain') or 0) > 0]
        for r in rows:
            q = float(r['remain'])
            i, kind = _bucket(r.get('due'), months, idx, start_ms, end_ms)
            info = prod_info[prod]
            info['orders'].append({'order_no': r.get('order_no'), 'line_no': r.get('line_no'),
                                   'batch_no': r.get('batch_no'), 'qty': _r(q), 'due': r.get('due'),
                                   'month': months[i] if i is not None else None, 'kind': kind})
            if i is None:
                info['beyond'] += q
                continue
            real[prod][i] += q
            if kind == 'ok':
                real_in_month[prod][i] += q
            elif kind in ('overdue', 'no_due'):
                info[kind] += q

    # ---------- B. Forecast ----------
    fc = defaultdict(Z)
    fc_rows = defaultdict(list)
    fstat = {'counted': 0, 'stale': [], 'beyond': [], 'unresolved': [], 'inactive': 0}
    by_partno = {v: k for k, v in partno_by_product.items() if v}
    for f in forecasts or []:
        if (f.get('status') or ACTIVE) != ACTIVE:
            fstat['inactive'] += 1
            continue
        prod = (f.get('product_name') or '').strip() or by_partno.get((f.get('part_no') or '').strip())
        brief = {'id': f.get('id'), 'product_name': prod or f.get('product_name'), 'part_no': f.get('part_no'),
                 'customer': f.get('customer'), 'month': f.get('month'), 'qty': _r(f.get('qty'))}
        if not prod:
            fstat['unresolved'].append(brief)
            continue
        if f.get('part_no') and prod not in partno_by_product:
            partno_by_product[prod] = f['part_no']
        m = f.get('month') or ''
        if m < months[0]:
            fstat['stale'].append(brief)
            continue
        if m not in idx:
            fstat['beyond'].append(brief)
            continue
        fc[prod][idx[m]] += float(f.get('qty') or 0)
        fc_rows[prod].append(brief)
        fstat['counted'] += 1

    # ---------- C. 产品层:预测消耗 + 成品先抵 ----------
    net_o, net_f, products = {}, {}, []
    for prod in sorted(set(real) | set(fc)):
        R, C, F = real[prod], real_in_month[prod], fc[prod]
        consumed = [min(C[i], F[i]) for i in range(M)]
        f_open = [F[i] - consumed[i] for i in range(M)]
        no, nf = list(R), list(f_open)
        fin = float(finished.get(prod, 0) or 0)
        left, fin_used = fin, Z()
        for i in range(M):
            for arr in (no, nf):
                t = min(left, arr[i])
                arr[i] -= t
                left -= t
                fin_used[i] += t
        net_o[prod], net_f[prod] = no, nf
        info = prod_info[prod]
        products.append({
            'product': prod, 'part_no': partno_by_product.get(prod, ''),
            'has_bom': prod in pos_by_product,
            'finished': _r(fin), 'finished_used': _r(fin - left),
            'months': [{'month': months[i], 'order': _r(R[i]), 'forecast': _r(F[i]),
                        'consumed': _r(consumed[i]), 'forecast_open': _r(f_open[i]),
                        'finished_used': _r(fin_used[i]),
                        'net_order': _r(no[i]), 'net_forecast': _r(nf[i])} for i in range(M)],
            'order_total': _r(sum(R)), 'forecast_total': _r(sum(F)),
            'forecast_open_total': _r(sum(f_open)),
            'net_total': _r(sum(no) + sum(nf)),
            'overdue_qty': _r(info['overdue']), 'no_due_qty': _r(info['no_due']),
            'beyond_qty': _r(info['beyond']),
            'orders': sorted(info['orders'], key=lambda x: (x['due'] or 9e15)),
            'forecasts': sorted(fc_rows.get(prod, []), key=lambda x: x['month'] or ''),
        })

    # ---------- D. BOM 展开 → 需求行(按子件集合跨产品汇总) ----------
    groups = {}
    excluded, no_source = [], []
    sub_name = {}
    for prod, poss in pos_by_product.items():
        if prod not in net_o:
            continue
        for p in poss:
            uq, loss, euq = _euq(p)
            o_req = [net_o[prod][i] * euq for i in range(M)]
            f_req = [net_f[prod][i] * euq for i in range(M)]
            if sum(o_req) + sum(f_req) <= _EPS:
                continue
            subs_all = subs_by_pos.get(p['id'], [])
            for sb in subs_all:
                sub_name.setdefault(sb['subitem_code'], sb.get('subitem_name') or '')
            ok = sorted({sb['subitem_code'] for sb in subs_all
                         if sb.get('is_active') and sb.get('approval_status') == '已承认'})
            un = sorted({sb['subitem_code'] for sb in subs_all} - set(ok))
            conc = [z for z in un if conc_arrived.get(z, 0) > 0
                    or any(d.get('concession') for d in intransit_pos.get(z, []))]
            use = {'product': prod, 'position_name': p.get('position_name'),
                   'position_code': p.get('position_code'), 'category': p.get('category'),
                   'unit_qty': uq, 'loss_rate': loss, 'euq': _r(euq, 6),
                   'order_qty': _r(sum(o_req)), 'forecast_qty': _r(sum(f_req))}
            service = is_service_category(p.get('category'))
            if service or not _self_procured(p):
                excluded.append({**use, 'reason': '服务位' if service else '厂供',
                                 'codes': [sb['subitem_code'] for sb in subs_all],
                                 'names': [sb.get('subitem_name') or '' for sb in subs_all],
                                 'months': [{'month': months[i], 'order': _r(o_req[i]),
                                             'forecast': _r(f_req[i])} for i in range(M)]})
                continue
            if not ok and not conc:
                no_source.append({**use, 'codes': un,
                                  'months': [{'month': months[i], 'order': _r(o_req[i]),
                                              'forecast': _r(f_req[i])} for i in range(M)]})
                continue
            key = (tuple(ok), tuple(conc))
            g = groups.get(key)
            if g is None:
                g = groups[key] = {'codes': list(ok), 'conc': list(conc), 'order': Z(), 'forecast': Z(),
                                   'used_in': [], 'categories': []}
            for i in range(M):
                g['order'][i] += o_req[i]
                g['forecast'][i] += f_req[i]
            g['used_in'].append(use)
            if p.get('category') and p['category'] not in g['categories']:
                g['categories'].append(p['category'])

    # ---------- E. 供给按月(每颗料一个池) ----------
    all_codes = sorted({z for g in groups.values() for z in g['codes'] + g['conc']})
    arrive, c_arrive = {}, {}
    sup_info = {}
    for z in all_codes:
        a, ca = Z(), Z()
        on = float(stock.get(z, 0) or 0) + float(factory.get(z, 0) or 0)
        a[0] += on
        allow = float(conc_arrived.get(z, 0) or 0)
        cf = min(float(factory.get(z, 0) or 0), allow)
        cs = min(float(stock.get(z, 0) or 0), allow - cf)
        ca[0] += cf + cs
        inh = after = no_eta = overdue_po = 0.0
        pos_list = []
        for d in intransit_pos.get(z, []):
            rem = float(d.get('remain') or 0)
            if rem <= 0:
                continue
            i, kind = _bucket(d.get('due'), months, idx, start_ms, end_ms)
            pos_list.append({'po_no': d.get('po_no'), 'supplier': d.get('supplier'), 'remain': _r(rem),
                             'due': d.get('due'), 'month': months[i] if i is not None else None,
                             'kind': kind, 'concession': bool(d.get('concession'))})
            if i is None:
                after += rem
                continue
            a[i] += rem
            inh += rem
            if d.get('concession'):
                ca[i] += rem
            if kind == 'no_due':
                no_eta += rem
            elif kind == 'overdue':
                overdue_po += rem
        arrive[z], c_arrive[z] = a, ca
        sup_info[z] = {'code': z, 'name': sub_name.get(z, ''),
                       'stock': _r(stock.get(z, 0)), 'factory': _r(factory.get(z, 0)),
                       'intransit': _r(inh), 'intransit_after': _r(after),
                       'no_eta': _r(no_eta), 'overdue_po': _r(overdue_po),
                       'stock_rnd': _r(stock_rnd.get(z, 0)),
                       'factory_missing': factory_missing.get(z, []),
                       'pos': sorted(pos_list, key=lambda x: (x['due'] or 9e15)),
                       'supplier': suppliers.get(z)}

    # ---------- F. 逐月滚动取料 ----------
    # 单一来源的行先取(它没别的料可用),替代位/特采行后取;同类按 key 排序保证结果稳定
    order_keys = sorted(groups, key=lambda k: (0 if (len(k[0]) == 1 and not k[1]) else 1, k))
    avail = {z: 0.0 for z in all_codes}
    cbud = {z: 0.0 for z in all_codes}
    backlog = {k: 0.0 for k in groups}
    drawn = {k: Z() for k in groups}
    drawn_by = {k: defaultdict(float) for k in groups}
    short_end = {k: Z() for k in groups}
    for i in range(M):
        for z in all_codes:
            avail[z] += arrive[z][i]
            cbud[z] += c_arrive[z][i]
        for k in order_keys:
            g = groups[k]
            need = backlog[k] + g['order'][i] + g['forecast'][i]
            for z in sorted(g['codes'], key=lambda c: (-avail[c], c)):
                if need <= _EPS:
                    break
                t = min(avail[z], need)
                if t > 0:
                    avail[z] -= t
                    need -= t
                    drawn[k][i] += t
                    drawn_by[k][z] += t
            for z in g['conc']:
                if need <= _EPS:
                    break
                t = min(avail[z], cbud[z], need)
                if t > 0:
                    avail[z] -= t
                    cbud[z] -= t
                    need -= t
                    drawn[k][i] += t
                    drawn_by[k][z] += t
            backlog[k] = need if need > _EPS else 0.0
            short_end[k][i] = backlog[k]

    # ---------- G. 组装需求行 ----------
    materials = []
    for k in order_keys:
        g = groups[k]
        codes, conc = g['codes'], g['conc']
        gross = [g['order'][i] + g['forecast'][i] for i in range(M)]
        s_total = sum(drawn[k])
        cum_d, buy_prev, month_rows = 0.0, 0.0, []
        for i in range(M):
            cum_d += gross[i]
            buy_cum = max(cum_d - s_total, 0.0)
            month_rows.append({'month': months[i], 'order': _r(g['order'][i]), 'forecast': _r(g['forecast'][i]),
                               'gross': _r(gross[i]), 'used': _r(drawn[k][i]), 'short': _r(short_end[k][i]),
                               'need_buy': _r(buy_cum - buy_prev),
                               'expedite': _r(max(short_end[k][i] - buy_cum, 0.0))})
            buy_prev = buy_cum
        net = backlog[k]
        kind = 'unapproved' if not codes else ('single' if len(codes) == 1 else 'alternate')
        # 要买哪一颗:单一来源就是它;替代位挑最近买过的那颗;只有未承认料的不能直接买
        buy_code = None
        if codes:
            dated = [(suppliers[z].get('date') or 0, z) for z in codes if z in suppliers]
            buy_code = max(dated)[1] if dated else codes[0]
        subitems = [{**sup_info[z], 'approved': z in codes, 'allocated': _r(drawn_by[k].get(z, 0)),
                     'left': _r(avail[z])} for z in codes + conc]
        flags = []
        if any(s['factory_missing'] for s in subitems):
            flags.append('代工厂结存为负(数据缺失),未计入供给')
        if any(s['no_eta'] > 0 for s in subitems):
            flags.append('有在途没填交期,按第一个月到货算')
        if any(s['overdue_po'] > 0 for s in subitems):
            flags.append('有在途交期已过仍未到,按第一个月到货算')
        if any(s['intransit_after'] > 0 for s in subitems):
            flags.append('有在途交期晚于规划期,未计入')
        if kind == 'unapproved':
            flags.append('没有已承认子件,只能用特采额度,缺口不能直接下单')
        sup = suppliers.get(buy_code) if buy_code else None
        if net > _EPS and kind != 'unapproved' and not sup:
            flags.append('没有历史采购单,默认供应商未知')
        names = [sub_name.get(z, '') for z in codes + conc]
        materials.append({
            'key': '+'.join(x for x in ('|'.join(codes), ('特采:' + '|'.join(conc)) if conc else '') if x),
            'kind': kind, 'codes': codes, 'conc_codes': conc,
            'name': ' / '.join(n for n in names if n) or (g['used_in'][0]['position_name'] or ''),
            'category': ' / '.join(g['categories']),
            'buy_code': buy_code, 'buy_name': sub_name.get(buy_code, '') if buy_code else '',
            'supplier': sup,
            'used_in': g['used_in'],
            'months': month_rows,
            'order_total': _r(sum(g['order'])), 'forecast_total': _r(sum(g['forecast'])),
            'gross_total': _r(sum(gross)),
            'supply': {
                'stock': _r(sum(sup_info[z]['stock'] for z in codes)),
                'factory': _r(sum(sup_info[z]['factory'] for z in codes)),
                'intransit': _r(sum(sup_info[z]['intransit'] for z in codes)),
                'concession': _r(sum(drawn_by[k].get(z, 0) for z in conc)),
                'intransit_after': _r(sum(sup_info[z]['intransit_after'] for z in codes + conc)),
                'stock_rnd': _r(sum(sup_info[z]['stock_rnd'] for z in codes + conc)),
            },
            'allocated': _r(s_total),
            'net_shortage': _r(net),
            'suggest_qty': _r(net),
            'expedite_max': _r(max((r['expedite'] for r in month_rows), default=0.0)),
            'subitems': subitems,
            'flags': flags,
        })
    materials.sort(key=lambda x: (-x['suggest_qty'], -x['expedite_max'], x['key']))

    # ---------- H. 按供应商汇总(能直接下单的行;毛需求和净需求都给,前端选导哪种) ----------
    # 供应商 = 这颗料最近一次采购单的供应商。催交期的事看需求表里各张在途单自己的供应商,不在这里。
    by_sup = {}
    for m in materials:
        if m['kind'] == 'unapproved' or m['gross_total'] <= 0:
            continue
        name = (m['supplier'] or {}).get('supplier') or '未知供应商'
        s = by_sup.setdefault(name, {'supplier': name, 'items': [], 'suggest_total': 0.0, 'gross_total': 0.0})
        s['items'].append({'key': m['key'], 'code': m['buy_code'], 'name': m['buy_name'] or m['name'],
                           'kind': m['kind'], 'alternates': [z for z in m['codes'] if z != m['buy_code']],
                           'need_by': [r['need_buy'] for r in m['months']],
                           'gross': [r['gross'] for r in m['months']],
                           'suggest_qty': m['suggest_qty'], 'gross_total': m['gross_total'],
                           'last_po': (m['supplier'] or {}).get('po_no')})
        s['suggest_total'] += m['suggest_qty']
        s['gross_total'] += m['gross_total']
    sup_rows = sorted(by_sup.values(), key=lambda s: (s['supplier'] == '未知供应商', -s['suggest_total'], s['supplier']))
    for s in sup_rows:
        s['suggest_total'] = _r(s['suggest_total'])
        s['gross_total'] = _r(s['gross_total'])
        s['items'].sort(key=lambda x: (-x['suggest_qty'], x['code'] or ''))

    unbound = sorted(p['product'] for p in products if not p['has_bom'] and p['net_total'] > 0)
    return {
        'months': months,
        'products': products,
        'materials': materials,
        'excluded': excluded,
        'no_source': no_source,
        'suppliers': sup_rows,
        'unbound_products': unbound,
        'forecasts': fstat,
        'totals': {
            'order': _r(sum(p['order_total'] for p in products)),
            'forecast': _r(sum(p['forecast_total'] for p in products)),
            'forecast_open': _r(sum(p['forecast_open_total'] for p in products)),
            'materials_short': sum(1 for m in materials if m['suggest_qty'] > 0),
            'materials_expedite': sum(1 for m in materials if m['expedite_max'] > 0),
        },
    }


# ==================== 物料需求接口 ====================

def _read_forecasts():
    """→ (行, 表是否缺失)"""
    try:
        return (_sb().table(_TABLE).select('*').execute().data or []), False
    except Exception as e:
        if _table_missing(e):
            return [], True
        raise


@forecast_bp.route('/api/erp/delivery/material-requirements', methods=['GET'])
@require_auth
def material_requirements():
    import delivery_plan_api as dp
    try:
        n = int(request.args.get('months') or 6)
    except ValueError:
        n = 6
    n = max(1, min(n, 18))
    token = dp._token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        forecasts, missing = _read_forecasts()
        ctx = dp._planning_inputs(token)
        out = build_requirements(ctx, forecasts, horizon(n))
        out['forecast_table_missing'] = missing
        if missing:
            out['warning'] = _MISSING_MSG + '。下面只按真实订单算。'
        return jsonify({'success': True, 'generated_at': _iso_now(), **out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== Forecast 录入 ====================

_FIELDS = ('product_name', 'part_no', 'customer', 'month', 'qty', 'status', 'note')


def _missing_resp():
    return jsonify({'success': False, 'error': _MISSING_MSG, 'table_missing': True}), 503


_CATALOG_CACHE = {'at': 0.0, 'val': None}
_CATALOG_TTL = 300


def _catalog():
    """产品目录(5 分钟缓存,要读三张飞书表)"""
    import time as _t
    if _CATALOG_CACHE['val'] is not None and _t.time() - _CATALOG_CACHE['at'] < _CATALOG_TTL:
        return _CATALOG_CACHE['val']
    val = _build_catalog()
    _CATALOG_CACHE.update(at=_t.time(), val=val)
    return val


def _build_catalog():
    """产品目录:[{product_name, part_no, customer, has_bom}] + 解析用的索引。
    来源:飞书产品型号表、订单表(产品↔智子料号)、交付计划(客户料号↔智子料号)、BOM 绑定。"""
    import delivery_plan_api as dp
    from bom_binding_api import _PRODUCT
    token = dp._token()
    items = {}

    def put(name, part='', cust=''):
        name = (name or '').strip()
        if not name:
            return
        it = items.setdefault(name, {'product_name': name, 'part_no': '', 'customer': '', 'has_bom': False})
        if part and not it['part_no']:
            it['part_no'] = part.strip()
        if cust and not it['customer']:
            it['customer'] = cust.strip()

    cust2model = {}
    if token:
        for r in dp._list_records(_PRODUCT, token):
            f = r.get('fields', {})
            put(_txt(f.get('产品名称', '')), _txt(f.get('产品料号', '')) or _txt(f.get('手动料号', '')),
                _txt(f.get('客户', '')))
        for r in dp._list_records(dp._ORDER, token):
            f = r.get('fields', {})
            put(_txt(f.get('产品', '')), _txt(f.get('智子料号', '')), _txt(f.get('客户', '')))
        for r in dp._list_records(dp._DELIV, token):
            f = r.get('fields', {})
            c, m = _txt(f.get('客户料号', '')).strip(), _txt(f.get('智子料号', '')).strip()
            if c and m:
                cust2model.setdefault(c.lower(), m)
    try:
        bom_names = {p['product_name'] for p in
                     (_sb().table('bom_position').select('product_name').execute().data or [])}
    except Exception:
        bom_names = set()
    for n in bom_names:
        put(n)
        items[n.strip()]['has_bom'] = True
    by_name = {k.lower(): v for k, v in items.items()}
    by_part = {}
    for v in items.values():
        if v['part_no']:
            by_part.setdefault(v['part_no'].lower(), v)
    return sorted(items.values(), key=lambda x: (not x['has_bom'], x['product_name'])), by_name, by_part, cust2model


def resolve_product(text, by_name, by_part, cust2model):
    t = (text or '').strip().lower()
    if not t:
        return None
    hit = by_name.get(t) or by_part.get(t)
    if not hit and t in cust2model:
        hit = by_part.get(cust2model[t].lower())
    return hit


def _clean(d, partial=False):
    """校验 → (row, error)"""
    row = {}
    for k in ('product_name', 'part_no', 'customer', 'note'):
        if k in d:
            row[k] = (str(d[k]).strip() if d[k] is not None else '') or None
    if 'month' in d or not partial:
        m = parse_month(d.get('month'))
        if not m:
            return None, '月份格式不对,应为 YYYY-MM'
        row['month'] = m
    if 'qty' in d or not partial:
        q = parse_qty(d.get('qty'))
        if q is None:
            return None, '数量必须是不小于 0 的数字'
        row['qty'] = q
    if 'status' in d or not partial:
        s = (d.get('status') or ACTIVE).strip()
        if s not in STATUSES:
            return None, f'状态只能是 {"/".join(STATUSES)}'
        row['status'] = s
    if not partial and not (row.get('product_name') or row.get('part_no')):
        return None, '产品或料号至少填一个'
    return row, None


def _same_key(rows, product_name, month, customer, exclude_id=None):
    cu = (customer or '').strip()
    for r in rows:
        if r.get('id') == exclude_id or (r.get('status') or ACTIVE) != ACTIVE:
            continue
        if ((r.get('product_name') or '').strip() == (product_name or '').strip()
                and r.get('month') == month and (r.get('customer') or '').strip() == cu):
            return r
    return None


@forecast_bp.route('/api/erp/forecast-orders', methods=['GET'])
@require_auth
def forecast_list():
    try:
        rows = _sb().table(_TABLE).select('*').execute().data or []
    except Exception as e:
        if _table_missing(e):
            return _missing_resp()
        return jsonify({'success': False, 'error': str(e)}), 500
    rows.sort(key=lambda r: (r.get('month') or '', r.get('product_name') or '', r.get('customer') or ''))
    return jsonify({'success': True, 'items': rows})


@forecast_bp.route('/api/erp/forecast-orders/catalog', methods=['GET'])
@require_auth
def forecast_catalog():
    try:
        items, *_ = _catalog()
        return jsonify({'success': True, 'items': items})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _fill_product(row, idx=None):
    """只给了料号就按目录补产品名;认不出的料号报错(否则这条永远不进计算)。
    已带产品名的(页面从目录下拉选的)直接用,不再读飞书。"""
    if row.get('product_name'):
        return None
    _items, by_name, by_part, cust2model = idx or _catalog()
    hit = resolve_product(row.get('product_name') or '', by_name, by_part, cust2model) or \
        resolve_product(row.get('part_no') or '', by_name, by_part, cust2model)
    if hit:
        row['product_name'] = hit['product_name']
        row['part_no'] = row.get('part_no') or hit['part_no'] or None
        return None
    if not row.get('product_name'):
        return f'料号 {row.get("part_no")} 对不上任何产品(产品型号表/订单表里都没有)'
    return None


@forecast_bp.route('/api/erp/forecast-orders', methods=['POST'])
@require_auth
def forecast_create():
    row, err = _clean(request.get_json() or {})
    if err:
        return jsonify({'success': False, 'error': err}), 400
    try:
        err = _fill_product(row)
        if err:
            return jsonify({'success': False, 'error': err}), 400
        if not row.get('customer'):
            # 同导入:没写客户用产品的默认客户,保证「同客户同产品同月份只有一条」这把锁锁得住
            hit = next((x for x in _catalog()[0] if x['product_name'] == row['product_name']), None)
            row['customer'] = (hit or {}).get('customer') or None
        sb = _sb()
        rows = sb.table(_TABLE).select('*').eq('month', row['month']).execute().data or []
        dup = _same_key(rows, row['product_name'], row['month'], row.get('customer')) if row['status'] == ACTIVE else None
        if dup:
            return jsonify({'success': False, 'error': '同客户同产品同月份已有一条 Forecast,请直接改那一条',
                            'existing': dup}), 409
        now = _iso_now()
        row.update(created_by=_who() or None, created_at=now, updated_at=now)
        res = _write_drop_missing(lambda x: sb.table(_TABLE).insert(x).execute(), row)
        return jsonify({'success': True, 'item': (res.data or [row])[0]})
    except Exception as e:
        if _table_missing(e):
            return _missing_resp()
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@forecast_bp.route('/api/erp/forecast-orders/<fid>', methods=['PUT'])
@require_auth
def forecast_update(fid):
    if not _is_uuid(fid):
        return jsonify({'success': False, 'error': 'id 不对'}), 400
    d = request.get_json() or {}
    row, err = _clean({k: d[k] for k in _FIELDS if k in d}, partial=True)
    if err:
        return jsonify({'success': False, 'error': err}), 400
    if not row:
        return jsonify({'success': False, 'error': '没有要改的字段'}), 400
    try:
        sb = _sb()
        cur = (sb.table(_TABLE).select('*').eq('id', fid).execute().data or [])
        if not cur:
            return jsonify({'success': False, 'error': '这条 Forecast 不存在'}), 404
        merged = {**cur[0], **row}
        if 'part_no' in row and 'product_name' not in row:
            merged['product_name'] = None          # 只改了料号:按新料号重新对产品
        if 'product_name' in row or 'part_no' in row:
            err = _fill_product(merged)
            if err:
                return jsonify({'success': False, 'error': err}), 400
            row['product_name'], row['part_no'] = merged.get('product_name'), merged.get('part_no')
        if (merged.get('status') or ACTIVE) == ACTIVE:
            rows = sb.table(_TABLE).select('*').eq('month', merged['month']).execute().data or []
            if _same_key(rows, merged.get('product_name'), merged['month'], merged.get('customer'), exclude_id=fid):
                return jsonify({'success': False, 'error': '同客户同产品同月份已有一条 Forecast'}), 409
        row['updated_at'] = _iso_now()
        res = _write_drop_missing(lambda x: sb.table(_TABLE).update(x).eq('id', fid).execute(), row)
        return jsonify({'success': True, 'item': (res.data or [merged])[0]})
    except Exception as e:
        if _table_missing(e):
            return _missing_resp()
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@forecast_bp.route('/api/erp/forecast-orders/<fid>', methods=['DELETE'])
@require_auth
def forecast_delete(fid):
    if not _is_uuid(fid):
        return jsonify({'success': False, 'error': 'id 不对'}), 400
    try:
        _sb().table(_TABLE).delete().eq('id', fid).execute()
        return jsonify({'success': True})
    except Exception as e:
        if _table_missing(e):
            return _missing_resp()
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------- 粘贴导入 ----------

def _cells(line):
    if '\t' in line:
        return [c.strip() for c in line.split('\t')]
    if ',' in line or '，' in line:
        return [c.strip() for c in re.split(r'[,，]', line)]
    return [c.strip() for c in re.split(r'\s+', line.strip())]


def parse_forecast_text(text, now=None):
    """粘贴内容 → [{line, product, month, qty, customer, note}] , [错误]。两种格式自动识别:
      矩阵(客户 Forecast 常见):首行 = 料号/产品 + 若干月份列,下面每行一个料号,格子里是数量;
        首行里认不出月份的列(品名、合计…)忽略。空格子跳过,0 照写(表示该月预测清零)。
      逐行:料号或产品、月份、数量[、客户][、备注],可带表头。"""
    lines = [ln for ln in (text or '').replace('\r', '').split('\n') if ln.strip()]
    out, errors = [], []
    if not lines:
        return out, errors
    head = _cells(lines[0])
    month_cols = {j: parse_month(c, now) for j, c in enumerate(head) if j > 0}
    month_cols = {j: m for j, m in month_cols.items() if m}
    # 首行本身就是一条逐行数据(料号 / 月份 / 数量)时不是矩阵表头
    first_is_row = len(head) > 2 and parse_month(head[1], now) and parse_qty(head[2]) is not None
    if len(month_cols) >= 2 or (len(month_cols) == 1 and not first_is_row):
        for n, ln in enumerate(lines[1:], start=2):
            cs = _cells(ln)
            prod = cs[0] if cs else ''
            if not prod:
                continue
            for j, m in sorted(month_cols.items()):
                raw = cs[j] if j < len(cs) else ''
                if not raw.strip():
                    continue
                q = parse_qty(raw)
                if q is None:
                    errors.append({'line': n, 'text': ln, 'error': f'{m} 的数量 "{raw}" 不是数字'})
                    continue
                out.append({'line': n, 'product': prod, 'month': m, 'qty': q, 'customer': None, 'note': None})
        return out, errors
    for n, ln in enumerate(lines, start=1):
        cs = _cells(ln)
        m = parse_month(cs[1], now) if len(cs) > 1 else None
        q = parse_qty(cs[2]) if len(cs) > 2 else None
        if m is None or q is None:
            if n == 1:
                continue        # 表头
            errors.append({'line': n, 'text': ln,
                           'error': '应为:料号或产品 / 月份(YYYY-MM) / 数量 [/ 客户 / 备注]'})
            continue
        out.append({'line': n, 'product': cs[0], 'month': m, 'qty': q,
                    'customer': (cs[3] if len(cs) > 3 else '') or None,
                    'note': (cs[4] if len(cs) > 4 else '') or None})
    return out, errors


@forecast_bp.route('/api/erp/forecast-orders/import', methods=['POST'])
@require_auth
def forecast_import():
    """body: {text, customer?, note?, dry_run?}。同客户同产品同月份已有「预测」的直接覆盖数量(客户新一版
    Forecast 顶掉旧版),没有的新增。按这个键 upsert,重复提交不会多出行。dry_run 只返回预览。"""
    d = request.get_json() or {}
    text = d.get('text') or ''
    if not text.strip():
        return jsonify({'success': False, 'error': '没有内容'}), 400
    dry = bool(d.get('dry_run'))
    default_cust = (d.get('customer') or '').strip() or None
    note = (d.get('note') or '').strip() or None
    entries, errors = parse_forecast_text(text)
    try:
        _items, by_name, by_part, cust2model = _catalog()
        sb = _sb()
        existing = sb.table(_TABLE).select('*').execute().data or []
    except Exception as e:
        if _table_missing(e):
            return _missing_resp()
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
    # 同一次粘贴里同键出现多次:以最后一次为准
    plan, bad_lines = {}, set()
    for e in entries:
        hit = resolve_product(e['product'], by_name, by_part, cust2model)
        if not hit:
            if e['line'] not in bad_lines:          # 矩阵一行多个月,只报一次
                bad_lines.add(e['line'])
                errors.append({'line': e['line'], 'text': e['product'], 'error': f'"{e["product"]}" 对不上任何产品/料号'})
            continue
        # 没写客户就用产品型号表里该产品的客户:否则和已有的(带客户的)同月记录对不上键,会重复计入
        cust = e['customer'] or default_cust or hit.get('customer') or None
        key = (hit['product_name'], e['month'], cust or '')
        plan[key] = {**e, 'product_name': hit['product_name'], 'part_no': hit['part_no'] or None,
                     'customer': cust, 'has_bom': hit['has_bom'], 'note': e['note'] or note}
    rows = []
    for (prod, month, cust), e in sorted(plan.items()):
        old = _same_key(existing, prod, month, cust)
        act = 'create' if not old else ('same' if abs(float(old.get('qty') or 0) - e['qty']) < _EPS else 'update')
        rows.append({'product_name': prod, 'part_no': e['part_no'], 'customer': cust, 'month': month,
                     'qty': e['qty'], 'old_qty': (float(old['qty']) if old else None), 'action': act,
                     'id': old.get('id') if old else None, 'has_bom': e['has_bom'], 'note': e['note'],
                     'line': e['line']})
    summary = {a: sum(1 for r in rows if r['action'] == a) for a in ('create', 'update', 'same')}
    if dry:
        return jsonify({'success': True, 'dry_run': True, 'rows': rows, 'errors': errors, 'summary': summary})
    now, who, done, failed = _iso_now(), _who() or None, 0, []
    for r in rows:
        try:
            if r['action'] == 'update':
                upd = {'qty': r['qty'], 'updated_at': now}
                if r['note']:
                    upd['note'] = r['note']
                _write_drop_missing(lambda x, _id=r['id']: sb.table(_TABLE).update(x).eq('id', _id).execute(), upd)
            elif r['action'] == 'create':
                _write_drop_missing(lambda x: sb.table(_TABLE).insert(x).execute(), {
                    'product_name': r['product_name'], 'part_no': r['part_no'], 'customer': r['customer'],
                    'month': r['month'], 'qty': r['qty'], 'status': ACTIVE, 'note': r['note'],
                    'created_by': who, 'created_at': now, 'updated_at': now})
            else:
                continue
            done += 1
        except Exception as e:
            failed.append({'product_name': r['product_name'], 'month': r['month'], 'error': str(e)})
    return jsonify({'success': not failed, 'written': done, 'rows': rows, 'errors': errors,
                    'failed': failed, 'summary': summary})
