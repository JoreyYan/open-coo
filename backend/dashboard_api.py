# -*- coding: utf-8 -*-
"""ERP 每日看板

/api/erp/dashboard/summary    产线良率 + 订单 + 交付 + 出货 的当日/3日/7日汇总
/api/erp/dashboard/ai-report  AI 日报(GET 读当天缓存, POST 强制重算)

数据源：产线走 Supabase test_records，订单/交付/出货走飞书。
飞书那几张表拉一次要几秒，故整包结果做 5 分钟内存缓存。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import json
import time
import requests
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from flask import Blueprint, request, jsonify
from master_data import reads_table

dashboard_bp = Blueprint('dashboard', __name__)

CN = timezone(timedelta(hours=8))

_ERP_APP = site_config.get('ERP_APP_TOKEN')
_ORDER_T = site_config.get('ORDER_TABLE_ID')
_DELIV_T = site_config.get('DELIVERY_TABLE_ID')
_INV_M_T = site_config.get('INVOICE_MASTER_ID')
_INV_D_T = site_config.get('INVOICE_DETAIL_ID')
_REVOKED = '[已撤销]'


# ---------------- 工具 ----------------

def _token():
    r = requests.post(
        'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
        json={'app_id': os.getenv('FEISHU_APP_ID'), 'app_secret': os.getenv('FEISHU_APP_SECRET')},
        timeout=15)
    return r.json().get('tenant_access_token')


def _txt(v):
    if isinstance(v, list):
        return ''.join(str(x.get('text', x) if isinstance(x, dict) else x) for x in v)
    if isinstance(v, dict):
        return str(v.get('text') or v.get('name') or '')
    return '' if v is None else str(v)


def _num(v):
    try:
        s = _txt(v).replace(',', '').strip()
        return float(s) if s else 0.0
    except (ValueError, TypeError):
        return 0.0


def _links(v):
    out = []
    if isinstance(v, list):
        for x in v:
            if isinstance(x, dict):
                out.extend(x.get('record_ids') or [])
    return out


@reads_table('table')  # 出货链的表:查看类请求读 Supabase 副本(W2-1);主数据交给 master_data
def _list(table, token):
    out, pt = [], None
    while True:
        p = {'page_size': 500}
        if pt:
            p['page_token'] = pt
        d = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP}/tables/{table}/records',
            headers={'Authorization': f'Bearer {token}'}, params=p, timeout=60).json().get('data', {})
        out += d.get('items') or []
        if d.get('has_more'):
            pt = d.get('page_token')
        else:
            break
    return out


def _day(ms):
    """ms → 中国时区日期"""
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, CN).date()
    except (ValueError, TypeError, OSError):
        return None


def _parse_date_text(s):
    """下单日期是文本字段，格式不统一：2026/07/03、2026-07-03…"""
    s = _txt(s).strip()
    m = re.search(r'(\d{4})\D(\d{1,2})\D(\d{1,2})', s)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=CN).date()
    except ValueError:
        return None


# ---------------- 产线（Supabase） ----------------

def _production_block(today):
    from infrastructure.supabase_client import SupabaseManager
    sb = SupabaseManager()
    since = (today - timedelta(days=6))
    # PostgREST 单次响应封顶1000行(limit(20000)不生效),必须分页拉全量,
    # 否则近7天数据被随机截断 → 今日产出/良率算成0
    from production_sync import _fetch_all
    rows = _fetch_all(lambda: sb.client.table('test_records')
                      .select('product_code, serial_code, record_number, core_number, overall, timestamp, items')
                      .gte('timestamp', since.isoformat())
                      .order('timestamp'))

    def bucket(days):
        """返回 {product: {tested, units, qualified, fpy, yield}}"""
        start = today - timedelta(days=days - 1)
        by_prod = defaultdict(lambda: defaultdict(list))
        for r in rows:
            d = _day_iso(r.get('timestamp'))
            if not d or d < start or d > today:
                continue
            # 识别号口径与产线数据一致:磁芯编号 > 序号 > 序列码(磁芯检只有磁芯编号)
            uid = (r.get('core_number') or r.get('record_number')
                   or r.get('serial_code') or '').strip()
            if not uid:
                continue
            by_prod[r.get('product_code') or '?'][uid].append(r)
        out = {}
        for prod, units in by_prod.items():
            recs = sum(len(v) for v in units.values())
            ok = sum(1 for v in units.values() if any(x.get('overall') == 'PASS' for x in v))
            first_ok = 0
            for v in units.values():
                v2 = sorted(v, key=lambda x: x.get('timestamp') or '')
                if v2 and v2[0].get('overall') == 'PASS':
                    first_ok += 1
            n = len(units)
            out[prod] = {
                'tested_records': recs, 'units': n, 'qualified': ok, 'failed': n - ok,
                'fpy_pct': round(first_ok / n * 100, 1) if n else 0.0,
                'yield_pct': round(ok / n * 100, 1) if n else 0.0,
            }
        return out

    # 不良分析：7日内始终 FAIL 的件，看哪些测试项最常越界
    defects = defaultdict(int)
    by_unit = defaultdict(list)
    for r in rows:
        uid = (r.get('serial_code') or r.get('record_number') or '').strip()
        if uid:
            by_unit[uid].append(r)
    fail_units = 0
    for uid, v in by_unit.items():
        if any(x.get('overall') == 'PASS' for x in v):
            continue
        fail_units += 1
        last = sorted(v, key=lambda x: x.get('timestamp') or '')[-1]
        items = last.get('items') or {}
        if isinstance(items, str):
            try:
                items = json.loads(items)
            except (ValueError, TypeError):
                items = {}
        for k, val in (items or {}).items():
            try:
                fv = float(val)
            except (ValueError, TypeError):
                continue
            # 明显异常：负值或数量级离谱（如 -45844 的电感）
            if fv < 0 or abs(fv) > 1e4:
                defects[f'{k} 数值异常'] += 1
    top_defects = sorted(defects.items(), key=lambda x: -x[1])[:8]

    return {
        'today': bucket(1), 'd3': bucket(3), 'd7': bucket(7),
        'fail_units_7d': fail_units,
        'top_defects_7d': [{'item': k, 'count': v} for k, v in top_defects],
    }


def _day_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00')).astimezone(CN).date()
    except (ValueError, TypeError):
        return None


# ---------------- 订单 / 交付 / 出货（飞书） ----------------

def _erp_block(token, today):
    orders = _list(_ORDER_T, token)
    d7 = today - timedelta(days=6)

    new_7d, new_7d_amt = 0, 0.0
    tot_amt = undelivered_amt = 0.0
    open_orders = 0
    for o in orders:
        f = o.get('fields', {})
        qty = _num(f.get('下单数量（QTY）'))
        price = _num(f.get('单价（RMB）'))
        shipped = _num(f.get('已出数量'))
        amt = qty * price
        tot_amt += amt
        remain = max(qty - shipped, 0)
        if _txt(f.get('是否完结')) != '订单完结' and remain > 0:
            open_orders += 1
            undelivered_amt += remain * price
        od = _parse_date_text(f.get('下单日期'))
        if od and od >= d7:
            new_7d += 1
            new_7d_amt += amt

    # 交付计划
    deliv = _list(_DELIV_T, token)
    overdue, due7 = [], []
    for r in deliv:
        f = r.get('fields', {})
        oq = _num(f.get('订单数量'))
        if oq <= 0:            # 计划批次子行不算
            continue
        gap = max(oq - _num(f.get('实际交付数量')), 0)
        if gap <= 0 or _txt(f.get('交付状态')) == '已交付':
            continue
        due = _day(f.get('客户需求日')) or _day(f.get('计划交付日期'))
        item = {
            'order_no': _txt(f.get('客户订单号')), 'line_no': _txt(f.get('项次')),
            'model_no': _txt(f.get('智子料号')), 'gap': gap,
            'due': due.isoformat() if due else None,
        }
        if due and due < today:
            item['overdue_days'] = (today - due).days
            overdue.append(item)
        elif due and due <= today + timedelta(days=7):
            item['in_days'] = (due - today).days
            due7.append(item)
    overdue.sort(key=lambda x: -x.get('overdue_days', 0))
    due7.sort(key=lambda x: x.get('in_days', 99))

    # 出货：过去7天 INV（排除撤销）
    masters = _list(_INV_M_T, token)
    alive = {}
    for m in masters:
        f = m.get('fields', {})
        if _REVOKED in _txt(f.get('备注', '')):
            continue
        d = _day(f.get('出货日期'))
        if d and d >= d7:
            alive[m['record_id']] = {'no': _txt(f.get('INVOICE号')), 'date': d.isoformat(),
                                     'qty': 0.0, 'amount': 0.0}
    if alive:
        for dt in _list(_INV_D_T, token):
            df = dt.get('fields', {})
            if _REVOKED in _txt(df.get('备注', '')):
                continue
            for mid in _links(df.get('关联出货单')):
                if mid in alive:
                    q = _num(df.get('数量'))
                    alive[mid]['qty'] += q
                    alive[mid]['amount'] += q * _num(df.get('单价_RMB'))
    ships = sorted(alive.values(), key=lambda x: x['date'], reverse=True)

    return {
        'orders': {
            'new_7d': new_7d, 'new_7d_amount': round(new_7d_amt, 2),
            'open_count': open_orders, 'total_amount': round(tot_amt, 2),
            'undelivered_amount': round(undelivered_amt, 2),
        },
        'delivery': {
            'overdue_count': len(overdue), 'overdue': overdue[:15],
            'due_7d_count': len(due7), 'due_7d': due7[:15],
        },
        'shipments_7d': {
            'count': len(ships),
            'qty': round(sum(s['qty'] for s in ships), 2),
            'amount': round(sum(s['amount'] for s in ships), 2),
            'items': ships[:15],
        },
    }


# ---------------- summary ----------------

_cache = {'at': 0, 'data': None}
_TTL = 300  # 5 分钟


def build_summary(force=False):
    if not force and _cache['data'] and (time.time() - _cache['at']) < _TTL:
        return _cache['data']
    today = datetime.now(CN).date()
    token = _token()
    data = {'date': today.isoformat(), 'generated_at': datetime.now(CN).isoformat()}
    try:
        data['production'] = _production_block(today)
    except Exception as e:
        import traceback; traceback.print_exc()
        data['production'] = {'error': str(e)}
    try:
        data.update(_erp_block(token, today))
    except Exception as e:
        import traceback; traceback.print_exc()
        data['erp_error'] = str(e)
    _cache['at'] = time.time()
    _cache['data'] = data
    return data


@dashboard_bp.route('/api/erp/dashboard/summary', methods=['GET'])
def summary():
    try:
        return jsonify({'success': True, 'data': build_summary(force=request.args.get('force') == '1')})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ---------------- AI 日报 ----------------
# 缓存优先落 Supabase 表 ai_daily_report(建表SQL见 docs)；表不存在时退回内存，
# 保证功能可用，只是重启后当天会重算一次。
_ai_mem = {}   # date -> report dict


def _ai_cache_get(day):
    try:
        from infrastructure.supabase_client import SupabaseManager
        r = (SupabaseManager().client.table('ai_daily_report')
             .select('*').eq('report_date', day).limit(1).execute().data) or []
        if r:
            return {'date': day, 'report': r[0].get('content'), 'generated_at': r[0].get('created_at')}
    except Exception:
        pass
    return _ai_mem.get(day)


def _ai_cache_put(day, report):
    rec = {'date': day, 'report': report, 'generated_at': datetime.now(CN).isoformat()}
    _ai_mem[day] = rec
    try:
        from infrastructure.supabase_client import SupabaseManager
        SupabaseManager().client.table('ai_daily_report').upsert(
            {'report_date': day, 'content': report}, on_conflict='report_date').execute()
    except Exception:
        pass   # 没建表就只用内存
    return rec


def generate_ai_report(force=False):
    """生成 AI 日报。已有当天缓存且非 force 时直接返回。"""
    day = datetime.now(CN).date().isoformat()
    if not force:
        hit = _ai_cache_get(day)
        if hit:
            return hit

    import llm
    if not llm.configured():
        raise RuntimeError('DEEPSEEK_API_KEY 未配置')

    data = build_summary(force=True)
    prompt = f"""你是{site_config.get('COMPANY_SHORT')}(磁性元件制造)的运营分析师。下面是 ERP 今天({day})的实时数据(JSON)。

请写一份简短的中文日报，直接给结论和可执行动作，不要复述数据。要求：
1. **产线质量**：今日/3日/7日良率趋势，异常的产品点名。注意负值或数量级离谱的测量值(如负电感)是测试异常/夹具问题，应建议复测而非判废。
2. **交付风险**：逾期最严重的几项，点名订单+项次+缺口。
3. **订单与出货**：新增订单、未交付金额、近7天出货节奏。
4. **今日建议**：3条以内，具体到做什么。

格式要求(重要)：
- 用 markdown，从「## 产线质量」这样的二级标题直接开始。
- **不要**写文档大标题(如「# 运营日报」)，**不要**单独写日期行，**不要**结尾写"数据生成时间"——页面已经显示了。
- 不要用 --- 分隔线。控制在 400 字内。

数据里 units=物件数, fpy_pct=一次良率, yield_pct=最终良率。

```json
{json.dumps(data, ensure_ascii=False, default=str)[:12000]}
```"""
    text = llm.complete(prompt, max_tokens=1500)
    if not text.strip():
        raise RuntimeError('DeepSeek 返回了空日报')
    # 日报里带上今天派给采购/品质的任务(确定性规则,不是模型编的;失败只是没这一段)
    try:
        from harness_api import tasks_markdown
        extra = tasks_markdown()
        if extra:
            text = text.rstrip() + '\n\n' + extra
    except Exception:
        pass
    return _ai_cache_put(day, text)


def _ai_cache_latest():
    """最近一期日报(任意日期),只读不生成。"""
    try:
        from infrastructure.supabase_client import SupabaseManager
        r = (SupabaseManager().client.table('ai_daily_report')
             .select('*').order('report_date', desc=True).limit(1).execute().data) or []
        if r:
            return {'date': r[0].get('report_date'), 'report': r[0].get('content'),
                    'generated_at': r[0].get('created_at')}
    except Exception:
        pass
    if _ai_mem:
        return _ai_mem[max(_ai_mem.keys())]
    return None


@dashboard_bp.route('/api/erp/dashboard/ai-report', methods=['GET', 'POST'])
def ai_report():
    """GET=只读缓存(当天没有就给最近一期,绝不现场生成——生成交给每天08:00定时任务)；
    POST=强制重新生成"""
    try:
        if request.method == 'GET':
            day = datetime.now(CN).date().isoformat()
            rec = _ai_cache_get(day) or _ai_cache_latest()
            if not rec:
                return jsonify({'success': True, 'report': None, 'date': day})
            return jsonify({'success': True, **rec})
        rec = generate_ai_report(force=True)
        return jsonify({'success': True, **rec})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
