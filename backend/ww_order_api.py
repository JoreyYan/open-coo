# -*- coding: utf-8 -*-
"""委外生成单 + 批次条码。

委外单 = 把一张「组合加工单」(我们发给代工厂的采购单,如 HVCMC 组合加工)
按批次拆开——**不是拆客户订单**。一张委外单 = 一批成品条码 = 一个代次。

号码规则见「明码编号规范」:9 位 = 年 2 + 代次 2 字母 + 流水 4 + Damm 校验 1,
代次字母只用 ACFHKLRTWY。代次由这里统一发放,只增不减;数据库 (year, gen) 唯一约束兜底,
一个代次永远只属于一张委外单——这是防「同一个号被用两遍」的第一道硬闸。
下载文件(CSV/TXT)由前端按 (year, gen, seq_start, qty, url_prefix) 纯函数生成,
任意次重下字节一致;url_prefix 在开单时定死入库,下载端不能改。

组合加工单从两处来:飞书历史采购单(Supabase 镜像 purchase_order / purchase_order_item)
和 ERP 自建采购单(erp_po / erp_po_item,PO_TARGET=supabase 之后的新单)。
认「组合加工」的口径:行上 ZB 属于子件分类=组合加工(subitem_profile.category),
或采购标的名字带「组合加工」(兜住早期没分类的子件)。
对应页面:/erp/procurement/ww-new(开单)、/tools/batch-codes(批次条码下载)。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

ww_order_bp = Blueprint('ww_order', __name__)
_CN = timezone(timedelta(hours=8))

# 与前端 src/lib/serialCode.ts 必须逐位一致:两边要改一起改
LETTERS = 'ACFHKLRTWY'
DAMM = [
    [0, 3, 1, 7, 5, 9, 8, 6, 4, 2],
    [7, 0, 9, 2, 1, 5, 4, 8, 6, 3],
    [4, 2, 0, 6, 8, 7, 1, 3, 5, 9],
    [1, 7, 5, 0, 9, 8, 3, 4, 2, 6],
    [6, 1, 2, 3, 0, 4, 5, 9, 7, 8],
    [3, 6, 7, 4, 2, 0, 9, 5, 8, 1],
    [5, 8, 6, 9, 7, 2, 0, 1, 3, 4],
    [8, 9, 4, 5, 3, 6, 2, 0, 1, 7],
    [9, 4, 3, 8, 6, 1, 7, 2, 0, 5],
    [2, 5, 8, 1, 4, 3, 6, 7, 9, 0],
]
URL_PREFIX = site_config.get('PUBLIC_SITE_URL') + '/t/'
MAX_PER_BATCH = 9999     # 一个代次的流水上限
MAX_LINES = 20           # 一次最多拆几张
_NEED_SQL = ('委外单表结构还不对:先在 Supabase 跑 backend/sql/ww_order.sql(建表),'
             '再跑 backend/sql/ww_order_po.sql(改为挂组合加工单)')


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def check_digit(payload):
    """前 8 位算校验位;第 3、4 位是代次字母,按 LETTERS 位序换成 0-9"""
    i = 0
    for pos, ch in enumerate(payload):
        d = LETTERS.index(ch) if pos in (2, 3) else int(ch)
        i = DAMM[i][d]
    return str(i)


def make_code(year, gen, seq):
    payload = f'{year}{gen}{int(seq):04d}'
    return payload + check_digit(payload)


# 识别成品码:与 autotest backend/finished_code.py、前端 finishedCode.ts 的 parse_finished_code 行为相同
# 二维码里的域名来自 PUBLIC_SITE_URL(去掉协议和 www.),和 URL_PREFIX 同源
_FC_HOST = site_config.get('PUBLIC_SITE_URL').split('://')[-1].removeprefix('www.')
_FC_URL_RE = re.compile(r'https?://(www\.)?' + re.escape(_FC_HOST) + r'/t/([0-9A-Za-z]{9})/?', re.IGNORECASE | re.ASCII)
_FC_ALNUM9_RE = re.compile(r'[0-9A-Za-z]{9}', re.ASCII)
_FC_CODE_RE = re.compile(r'[0-9]{2}[ACFHKLRTWY]{2}[0-9]{5}', re.ASCII)
# 与 JS String.prototype.trim() 去掉的字符相同(不用 str.strip(),两端判得才一致)
_FC_TRIM = ('\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008'
            '\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff')


def parse_finished_code(text):
    """扫码/手填文字 → 9 位大写成品码;二维码链接或裸 9 位码(大小写均可),校验位不对或旧码一律 None"""
    if not isinstance(text, str):
        return None
    s = text.strip(_FC_TRIM)
    m = _FC_URL_RE.fullmatch(s)
    cand = m.group(2) if m else (s if _FC_ALNUM9_RE.fullmatch(s) else None)
    if not cand:
        return None
    cand = cand.upper()
    if not _FC_CODE_RE.fullmatch(cand) or check_digit(cand[:8]) != cand[8]:
        return None
    return cand


def _gen_of(idx):
    return LETTERS[idx // 10] + LETTERS[idx % 10]


def _idx_of(gen):
    return LETTERS.index(gen[0]) * 10 + LETTERS.index(gen[1])


def _schema_problem(e):
    """表没建,或还没跑改列 SQL(旧列名)"""
    s = str(e)
    return 'ww_order' in s and any(k in s for k in (
        'does not exist', 'Could not find', 'PGRST205', 'PGRST204', '42P01', '42703'))


def _decorate(r):
    """补首号/末号:交接单核对靠 首号、末号、数量 三元组,校验位挡不住整批拿错文件"""
    try:
        start = int(r.get('seq_start') or 1)
        qty = int(r.get('qty') or 0)
        r['first_code'] = make_code(r['year'], r['gen'], start)
        r['last_code'] = make_code(r['year'], r['gen'], start + qty - 1)
    except Exception:
        r['first_code'] = r['last_code'] = ''
    return r


def _completed_qty_by_ww(sb, orders):
    """按每张委外工单的专属成品码段，统计最新非 FQC 产线结果为 PASS 的数量。"""
    if not orders:
        return {}
    from production_sync import _fetch_all

    records = _fetch_all(lambda: sb.table('test_records')
                         .select('id,record_number,serial_code,overall,station,timestamp')
                         .order('timestamp').order('id'), require_complete=True)
    latest = {}
    for row in records:
        if 'FQC' in str(row.get('station') or '').upper():
            continue
        code = parse_finished_code(row.get('record_number')) or parse_finished_code(row.get('serial_code'))
        if not code:
            continue
        latest[code] = row.get('overall')

    by_batch = defaultdict(int)
    for order in orders:
        year_gen = f"{order.get('year') or ''}{order.get('gen') or ''}"
        start = int(order.get('seq_start') or 1)
        end = start + int(order.get('qty') or 0)
        by_batch[order['id']] = sum(
            1 for code, result in latest.items()
            if code[:4] == year_gen and start <= int(code[4:8]) < end and result == 'PASS'
        )
    return by_batch


def _proj_text(v):
    """飞书「服务项目」是 link 字段 [{text: ...}],拼成文本"""
    if isinstance(v, list):
        return ','.join(str((x or {}).get('text') or '') for x in v if isinstance(x, dict)).strip(',')
    return str(v or '')


def _declared_qty_by_ww(sb, orders):
    """关联工单的有效到货申报累计；返修回货不重复计算交货量。"""
    from decimal import Decimal
    from production_sync import _fetch_all
    from supplier_ww import asn_with_ww
    known = {r['id']: r['ww_no'] for r in orders}
    totals = {key: Decimal('0') for key in known}
    if not known:
        return {}
    rows = _fetch_all(lambda: sb.table('supplier_asn')
                      .select('id,remark,total_pcs,status,kind').order('id'), require_complete=True)
    for row in rows:
        if row.get('status') in ('已取消', '作废', '已作废') or row.get('kind') == '返修回货':
            continue
        linked = asn_with_ww(row)
        order_id = linked['ww_order_id']
        if order_id not in known or linked['ww_no'] != known[order_id]:
            continue
        qty = Decimal(str(row.get('total_pcs') or 0))
        if not qty.is_finite() or qty < 0:
            raise ValueError('到货申报数量异常')
        totals[order_id] += qty
    return {key: float(qty) for key, qty in totals.items()}


def _combo_zbs(sb):
    try:
        return sorted({r['zb_code'] for r in (sb.table('subitem_profile').select('zb_code')
                       .eq('category', '组合加工').execute().data or []) if r.get('zb_code')})
    except Exception:
        return []


def _combo_lines(sb, item_table, zbs):
    """组合加工行:ZB 属于组合加工分类,或名字带「组合加工」;两路合并去重"""
    got = {}
    if zbs:
        for r in (sb.table(item_table).select('*').in_('zb_code', zbs).execute().data or []):
            got[r['id']] = r
    for r in (sb.table(item_table).select('*').ilike('item_name', '%组合加工%').execute().data or []):
        got[r['id']] = r
    return list(got.values())


def _by_ids(sb, table, cols, ids):
    out = {}
    ids = list(ids)
    for i in range(0, len(ids), 200):
        for p in (sb.table(table).select(cols).in_('id', ids[i:i + 200]).execute().data or []):
            out[p['id']] = p
    return out


@ww_order_bp.route('/api/erp/ww/po-options', methods=['GET'])
def ww_po_options():
    """可拆的组合加工单,按采购单行列出(已撤销的不列),附带每行已开委外的数量"""
    try:
        sb = _sb()
        zbs = _combo_zbs(sb)
        out = []

        items = _combo_lines(sb, 'purchase_order_item', zbs)          # 飞书历史单
        pos = _by_ids(sb, 'purchase_order',
                      'id,order_no,supplier,cancelled,purpose,arrival_status,order_date_ms,raw,feishu_record_id',
                      {x['po_id'] for x in items if x.get('po_id')})
        for x in items:
            p = pos.get(x.get('po_id'))
            if not p or p.get('cancelled'):
                continue
            out.append({
                'po_source': 'feishu', 'po_ref': p.get('feishu_record_id') or p['id'],
                'po_no': p.get('order_no') or '', 'po_line_no': int(x.get('line_no') or 1),
                'supplier_name': p.get('supplier') or '', 'item_name': x.get('item_name') or '',
                'zb_code': x.get('zb_code') or '', 'qty': float(x.get('qty') or 0),
                'service_project': _proj_text((p.get('raw') or {}).get('服务项目')),
                'purpose': p.get('purpose') or '', 'arrival_status': p.get('arrival_status') or '',
            })

        eitems = _combo_lines(sb, 'erp_po_item', zbs)                   # ERP 自建单
        epos = _by_ids(sb, 'erp_po', 'id,order_no,supplier_name,cancelled,purpose,arrival_status,service_project',
                       {x['po_id'] for x in eitems if x.get('po_id')})
        for x in eitems:
            p = epos.get(x.get('po_id'))
            if not p or p.get('cancelled'):
                continue
            out.append({
                'po_source': 'erp', 'po_ref': p['id'],
                'po_no': p.get('order_no') or '', 'po_line_no': int(x.get('line_no') or 1),
                'supplier_name': p.get('supplier_name') or '', 'item_name': x.get('item_name') or '',
                'zb_code': x.get('zb_code') or '', 'qty': float(x.get('qty') or 0),
                'service_project': p.get('service_project') or '',
                'purpose': p.get('purpose') or '', 'arrival_status': p.get('arrival_status') or '',
            })

        issued = defaultdict(int)                                        # 已开委外(作废不算)
        for r in (sb.table('ww_order').select('po_no,po_line_no,qty,status').execute().data or []):
            if r.get('status') != '作废':
                issued[(r.get('po_no'), int(r.get('po_line_no') or 1))] += int(r.get('qty') or 0)
        for o in out:
            o['issued'] = issued.get((o['po_no'], o['po_line_no']), 0)
        out.sort(key=lambda o: (o['po_no'], o['po_line_no']), reverse=True)
        return jsonify({'success': True, 'items': out})
    except Exception as e:
        if _schema_problem(e):
            return jsonify({'success': False, 'need_sql': True, 'error': _NEED_SQL})
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@ww_order_bp.route('/api/erp/ww/list', methods=['GET'])
def ww_list():
    """委外单列表,新的在前。?po_no=&po_line_no= 只看某张组合加工单(某一行)下的"""
    po_no = (request.args.get('po_no') or '').strip()
    line = (request.args.get('po_line_no') or '').strip()
    try:
        q = _sb().table('ww_order').select('*')
        if po_no:
            q = q.eq('po_no', po_no)
        if line.isdigit():
            q = q.eq('po_line_no', int(line))
        # 分批读到末尾,避免 Supabase 单次返回上限截断历史工单。
        # id 为同一创建时间提供稳定次序;默认不限制年份或状态。
        q = q.order('created_at', desc=True).order('id', desc=True)
        rows = []
        while True:
            batch = q.range(len(rows), len(rows) + 499).execute().data or []
            if not batch:
                break
            rows.extend(batch)
        items = [_decorate(r) for r in rows]
        completed_error = None
        try:
            completed = _completed_qty_by_ww(_sb(), rows)
            for item in items:
                item['completed_qty'] = completed.get(item['id'], 0)
        except Exception:
            completed_error = '产线完工数量暂不可用'
            for item in items:
                item['completed_qty'] = None
        declared_error = None
        try:
            declared = _declared_qty_by_ww(_sb(), rows)
            for item in items:
                item['declared_qty'] = declared.get(item['id'], 0)
        except Exception:
            declared_error = '到货申报数量暂不可用'
            for item in items:
                item['declared_qty'] = None
        return jsonify({'success': True, 'items': items, 'completed_qty_error': completed_error,
                        'declared_qty_error': declared_error})
    except Exception as e:
        if _schema_problem(e):
            return jsonify({'success': False, 'need_sql': True, 'error': _NEED_SQL})
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _po_alive(sb, source, ref):
    """服务端再确认一遍:这张组合加工单存在且没被撤销,不信前端传来的"""
    # 两张表的 id 都是 uuid 列:拿非 uuid 的串去 .eq('id', …) 会直接抛 22P02(变成 500),只在像 uuid 时才按 id 查
    looks_uuid = len(ref) == 36 and ref.count('-') == 4
    if source == 'erp':
        rows = (sb.table('erp_po').select('id,cancelled').eq('id', ref).execute().data or []) if looks_uuid else []
    else:
        rows = sb.table('purchase_order').select('id,cancelled').eq('feishu_record_id', ref).execute().data or []
        if not rows and looks_uuid:
            rows = sb.table('purchase_order').select('id,cancelled').eq('id', ref).execute().data or []
    return bool(rows) and not rows[0].get('cancelled')


@ww_order_bp.route('/api/erp/ww/create', methods=['POST'])
def ww_create():
    """把一张组合加工单(的某一行)拆成若干张委外单,每张各发一个代次。
    body: {po_source*(feishu|erp), po_ref*, po_no*, po_line_no, supplier_name, item_name, zb_code,
           service_project, by*, request_key*, lines*: [{qty*, note?}]}
    request_key 是幂等键:同一次提交重复到达(连点/网络重发),已发过的行原样返回、不再占新代次;
    如果上次只发出了一部分(中途出错),这次只补发缺的那几行。"""
    d = request.get_json() or {}
    source = str(d.get('po_source') or '').strip()
    ref = str(d.get('po_ref') or '').strip()
    po_no = str(d.get('po_no') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    rkey = str(d.get('request_key') or '').strip()
    lines = d.get('lines') or []
    if source not in ('feishu', 'erp') or not ref or not po_no:
        return jsonify({'success': False, 'error': '要先选组合加工单'}), 400
    if not by:
        return jsonify({'success': False, 'error': '未登录'}), 400
    if not rkey:
        return jsonify({'success': False, 'error': '缺少 request_key'}), 400
    if not isinstance(lines, list) or not lines:
        return jsonify({'success': False, 'error': '至少开一张委外单'}), 400
    if len(lines) > MAX_LINES:
        return jsonify({'success': False, 'error': f'一次最多开 {MAX_LINES} 张'}), 400
    qtys = []
    for k, ln in enumerate(lines, 1):
        try:
            q = int(str((ln or {}).get('qty') or '').strip())
        except ValueError:
            q = 0
        if q < 1 or q > MAX_PER_BATCH:
            return jsonify({'success': False,
                            'error': f'第 {k} 张委外单的数量要在 1 到 {MAX_PER_BATCH} 之间'}), 400
        qtys.append(q)
    try:
        po_line_no = int(str(d.get('po_line_no') or 1))
    except ValueError:
        po_line_no = 1

    try:
        sb = _sb()
        done = {r['line_no']: r for r in
                (sb.table('ww_order').select('*').eq('request_key', rkey).execute().data or [])}
        if not done and not _po_alive(sb, source, ref):
            return jsonify({'success': False, 'error': f'组合加工单 {po_no} 不存在或已撤销'}), 400
        year = datetime.now(_CN).strftime('%y')
        head = {
            'po_source': source, 'po_ref': ref, 'po_no': po_no, 'po_line_no': po_line_no,
            'supplier_name': str(d.get('supplier_name') or '').strip() or None,
            'item_name': str(d.get('item_name') or '').strip() or None,
            'zb_code': str(d.get('zb_code') or '').strip() or None,
            'service_project': str(d.get('service_project') or '').strip() or None,
        }
        out = []
        for k, q in enumerate(qtys, 1):
            if k in done:                       # 这一行上次已经发出去了
                out.append(_decorate(done[k]))
                continue
            row = None
            for _attempt in range(6):
                used = sb.table('ww_order').select('gen').eq('year', year).execute().data or []
                nxt = max((_idx_of(u['gen']) for u in used if u.get('gen')), default=-1) + 1
                if nxt >= 100:
                    raise ValueError(f'20{year} 年 100 个代次已全部发完,需要扩代次规则')
                gen = _gen_of(nxt)
                try:
                    row = (sb.table('ww_order').insert({
                        **head,
                        'ww_no': f'WW-{year}{gen}',
                        'year': year, 'gen': gen, 'seq_start': 1, 'qty': q,
                        'url_prefix': URL_PREFIX, 'status': '有效',
                        'note': str((lines[k - 1] or {}).get('note') or '').strip() or None,
                        'request_key': rkey, 'line_no': k, 'created_by': by,
                    }).execute().data or [None])[0]
                    break
                except Exception as e:
                    s = str(e)
                    if '23505' not in s and 'duplicate key' not in s:
                        raise
                    # 撞唯一约束:要么别人同时拿走了这个代次(换下一个再试),
                    # 要么同一次提交的重复请求刚写进去(直接用它)
                    again = (sb.table('ww_order').select('*').eq('request_key', rkey)
                             .eq('line_no', k).execute().data or [])
                    if again:
                        row = again[0]
                        break
            if row is None:
                raise RuntimeError('发代次时并发冲突,重试多次仍失败,请稍后再点一次提交')
            out.append(_decorate(row))
        return jsonify({'success': True, 'items': out, 'replayed': bool(done)})
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        if _schema_problem(e):
            return jsonify({'success': False, 'need_sql': True, 'error': _NEED_SQL})
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
