"""产线数据 xlsx 导出：批次体检 / 质量分析 / Cpk走势 / 合格 / 异常待复测 / 未合格 六个sheet。
数据口径与页面完全一致——直接复用 production_sync 的分类与统计函数。
导出为数据快照(纯值+配色)，不含公式。
"""
from __future__ import annotations
import io
from datetime import datetime
from flask import Blueprint, request, jsonify, send_file

from production_sync import (
    _classify_product, _shape_units, _spec_meta, _hot_mode, HOT_MODE_LABEL,
    quality_stats, cpk_trend,
)
from infrastructure.supabase_client import SupabaseManager

production_export_bp = Blueprint('production_export', __name__)

FONT = '微软雅黑'


def _resp_json(resp):
    """Flask 路由函数直接调用时返回 Response 或 (Response, code)。"""
    if isinstance(resp, tuple):
        return resp[0].get_json(), resp[1]
    return resp.get_json(), 200


def _fmt_ts(ts):
    if not ts:
        return ''
    return str(ts).replace('T', ' ')[:19]


@production_export_bp.route('/api/erp/production/export-xlsx', methods=['GET'])
def export_xlsx():
    """Query: product(必填), company, line, station, from, to"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.chart import LineChart, Reference

    product = request.args.get('product')
    if not product:
        return jsonify({'error': '缺 product 参数'}), 400
    company = request.args.get('company')
    line = request.args.get('line')
    station = request.args.get('station')
    date_from = request.args.get('from')
    date_to = request.args.get('to')

    hot_mode = _hot_mode()
    sb = SupabaseManager()
    try:
        c = _classify_product(sb, product, date_from, date_to, with_items=True,
                              company=company, line=line, station=station, include_hot=hot_mode)
    except Exception as e:
        return jsonify({'error': f'Supabase 查询失败: {e}'}), 500
    specs_map, spec_upd = _spec_meta(sb, product, company, line)
    qual_rows = _shape_units(c, 'qualified', product, specs=specs_map, spec_updated_ms=spec_upd)
    warn_rows = _shape_units(c, 'warning', product, specs=specs_map, spec_updated_ms=spec_upd)
    unq_rows = _shape_units(c, 'unqualified', product, specs=specs_map, spec_updated_ms=spec_upd)
    qual_rows.sort(key=lambda x: x.get('qualified_at') or '', reverse=True)
    warn_rows.sort(key=lambda x: x.get('last_test_ts') or '', reverse=True)
    unq_rows.sort(key=lambda x: x.get('last_test_at') or '', reverse=True)

    qs_data, _ = _resp_json(quality_stats())     # 同一请求上下文,参数一致
    ct_data, _ = _resp_json(cpk_trend())

    units = c['units']
    n_q, n_w, n_u = len(qual_rows), len(warn_rows), len(unq_rows)
    units_total = len(units)
    first_pass = sum(1 for u in units.values() if u['first_pass'])
    retest_pass = sum(1 for u in units.values()
                      if u['category'] in ('qualified', 'warning') and not u['first_pass'])
    retest_units = sum(1 for u in units.values() if u['retested'])
    fpy = round(first_pass / units_total * 100, 1) if units_total else None
    final_yield = round(n_q / units_total * 100, 1) if units_total else None

    # ── 样式 ──────────────────────────────────────────────
    GREEN_F, GREEN_T = PatternFill('solid', fgColor='C6EFCE'), Font(name=FONT, color='006100', bold=True)
    RED_F, RED_T = PatternFill('solid', fgColor='FFC7CE'), Font(name=FONT, color='9C0006', bold=True)
    YEL_F, YEL_T = PatternFill('solid', fgColor='FFEB9C'), Font(name=FONT, color='9C6500', bold=True)
    GRAY_F = PatternFill('solid', fgColor='EDEDED')
    HDR_F = PatternFill('solid', fgColor='1F4E79')
    HDR_FONT = Font(name=FONT, color='FFFFFF', bold=True)
    TITLE_FONT = Font(name=FONT, size=14, bold=True)
    BASE = Font(name=FONT)
    BOLD = Font(name=FONT, bold=True)
    MUTED = Font(name=FONT, color='808080', size=9)
    thin = Side(style='thin', color='BFBFBF')
    BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)
    CENTER = Alignment(horizontal='center', vertical='center')

    def style_header(ws, row, ncols):
        for i in range(1, ncols + 1):
            cell = ws.cell(row=row, column=i)
            cell.fill = HDR_F
            cell.font = HDR_FONT
            cell.border = BORDER
            cell.alignment = CENTER

    def cpk_style(cell, v):
        if v is None:
            cell.font = MUTED
        elif v >= 1.33:
            cell.fill, cell.font = GREEN_F, GREEN_T
        elif v >= 1.0:
            cell.fill, cell.font = YEL_F, YEL_T
        else:
            cell.fill, cell.font = RED_F, RED_T

    scope = ' / '.join(x for x in [company, line, station] if x) or '全部工位'
    period = f"{(date_from or '')[:10]} ~ {(date_to or '')[:10]}" if (date_from or date_to) else '全部日期'
    hot_note = HOT_MODE_LABEL[hot_mode]
    meta_line = (f'产品: {product}    工位: {scope}    日期: {period}    热机数据: {hot_note}    '
                 f'导出: {datetime.now().strftime("%Y-%m-%d %H:%M")}    识别口径: {c["id_label"]}(去重)')
    HOT_F, HOT_T = PatternFill('solid', fgColor='FCE4D6'), Font(name=FONT, color='C55A11', bold=True)

    wb = Workbook()

    # ── Sheet1 批次体检 ─────────────────────────────────
    ws = wb.active
    ws.title = '批次体检'
    ws['A1'] = '批次体检报告'
    ws['A1'].font = TITLE_FONT
    ws['A2'] = meta_line
    ws['A2'].font = MUTED
    rows = [
        ('总测试记录', c['total_records'], f"PASS {c['raw_pass']} / FAIL {c['raw_fail']}", None),
        ('唯一物件(去重)', units_total, f"按{c['id_label']}去重", None),
        ('合格物件', n_q, '最后一次测试PASS', 'green'),
        ('异常待复测', n_w, '曾PASS但最近一次FAIL', 'yellow'),
        ('不合格物件', n_u, '从没PASS过', 'red'),
        ('无效数据', c['no_id'], '无识别号', 'gray'),
        ('一次良率 FPY', f'{fpy}%' if fpy is not None else '—', f'首测即过 {first_pass}', None),
        ('最终良率', f'{final_yield}%' if final_yield is not None else '—', f'合格 {n_q}', None),
        ('重测后合格', retest_pass, '先FAIL后过', None),
        ('重测物件数', retest_units, '', None),
        ('热机测试记录', c.get('hot_records', 0),
         f'NTC 1–50 kΩ;DCR 按 ≤70 mΩ 判;本表{hot_note}', None),
    ]
    r0 = 4
    for i, (name, val, note, color) in enumerate(rows):
        r = r0 + i
        ws.cell(row=r, column=1, value=name).font = BOLD
        vc = ws.cell(row=r, column=2, value=val)
        vc.font = BOLD
        ws.cell(row=r, column=3, value=note).font = MUTED
        for col in (1, 2, 3):
            ws.cell(row=r, column=col).border = BORDER
        if color == 'green':
            vc.fill, vc.font = GREEN_F, GREEN_T
        elif color == 'yellow':
            vc.fill, vc.font = YEL_F, YEL_T
        elif color == 'red':
            vc.fill, vc.font = RED_F, RED_T
        elif color == 'gray':
            vc.fill = GRAY_F
    # 分类口径说明(三类互斥 + 无效)
    lr = r0 + len(rows) + 2
    ws.cell(row=lr, column=1, value='分类口径说明').font = BOLD
    legend = [
        ('合格', GREEN_F, GREEN_T, '最后一次测试是 PASS —— 结论:好的'),
        ('异常待复测', YEL_F, YEL_T,
         '曾经PASS过,但最近一次测试是 FAIL —— 证据矛盾(可能接触不良/误测/真退化),需复测定论:复测PASS转合格,持续FAIL按不合格处理'),
        ('未合格', RED_F, RED_T, '从头到尾一次 PASS 都没有 —— 确定不良'),
        ('无效数据', GRAY_F, MUTED, '记录无识别号,无法归属到具体物件,透明列出,不参与分类统计'),
    ]
    for i, (name, fill, tfont, desc) in enumerate(legend):
        r = lr + 1 + i
        nc = ws.cell(row=r, column=1, value=name)
        nc.fill, nc.font, nc.border = fill, tfont, BORDER
        nc.alignment = CENTER
        dc = ws.cell(row=r, column=2, value=desc)
        dc.font = BASE
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=6)
    ws.cell(row=lr + 5, column=1,
            value=f'识别口径: 按{c["id_label"]}去重;同一物件多次测试,以最后一次结果定类').font = MUTED

    ws.column_dimensions['A'].width = 18
    ws.column_dimensions['B'].width = 14
    ws.column_dimensions['C'].width = 32

    # ── Sheet2 质量分析 ─────────────────────────────────
    ws2 = wb.create_sheet('质量分析')
    ws2['A1'] = '质量分析（合格物件，按识别号去重取最后一次合格记录）'
    ws2['A1'].font = TITLE_FONT
    if qs_data.get('error'):
        ws2['A3'] = f"质量分析不可用: {qs_data['error']}"
        ws2['A3'].font = RED_T
    else:
        ws2['A2'] = (f"样本数: {qs_data.get('sample_count')}    规格来源: {qs_data.get('spec_source')}    "
                     f"Cpk: ≥1.33 绿(稳定) / 1~1.33 黄(偏紧) / <1 红(能力不足)")
        ws2['A2'].font = MUTED
        heads = ['测试项', '单位', 'n', '均值', '最小', '最大', '规格下限', '规格上限',
                 '最差偏差%', '余量%', 'σ', 'Cpk', '超差?']
        for j, h in enumerate(heads, 1):
            ws2.cell(row=4, column=j, value=h)
        style_header(ws2, 4, len(heads))
        for i, s in enumerate(qs_data.get('stats') or []):
            r = 5 + i
            vals = [s.get('label'), s.get('unit'), s.get('n'), s.get('mean'), s.get('min'), s.get('max'),
                    s.get('spec_lo'), s.get('spec_hi'), s.get('max_dev_pct'), s.get('margin_pct'),
                    s.get('std'), s.get('cpk'), '超差' if s.get('over_spec') else '']
            for j, v in enumerate(vals, 1):
                cell = ws2.cell(row=r, column=j, value=round(v, 4) if isinstance(v, float) else v)
                cell.font = BASE
                cell.border = BORDER
            cpk_style(ws2.cell(row=r, column=12), s.get('cpk'))
            if s.get('over_spec'):
                oc = ws2.cell(row=r, column=13)
                oc.fill, oc.font = RED_F, RED_T
        for j in range(1, 14):
            ws2.column_dimensions[get_column_letter(j)].width = 12
        ws2.column_dimensions['A'].width = 16

    # ── Sheet3 Cpk走势 ─────────────────────────────────
    ws3 = wb.create_sheet('Cpk走势')
    ws3['A1'] = 'Cpk 按天趋势（每物件每天取最后一次合格记录）'
    ws3['A1'].font = TITLE_FONT
    if ct_data.get('error'):
        ws3['A3'] = f"Cpk走势不可用: {ct_data['error']}"
        ws3['A3'].font = RED_T
    else:
        days = ct_data.get('days') or []
        labels = ct_data.get('labels') or []
        series = ct_data.get('series') or {}
        ws3.cell(row=3, column=1, value='日期')
        for j, lab in enumerate(labels, 2):
            ws3.cell(row=3, column=j, value=lab)
        ws3.cell(row=3, column=len(labels) + 2, value='当日样本n')
        style_header(ws3, 3, len(labels) + 2)
        for i, d in enumerate(days):
            r = 4 + i
            ws3.cell(row=r, column=1, value=d).font = BASE
            ws3.cell(row=r, column=1).border = BORDER
            n_day = 0
            for j, lab in enumerate(labels, 2):
                pts = series.get(lab) or []
                pt = pts[i] if i < len(pts) else None
                v = pt.get('cpk') if pt else None
                n_day = max(n_day, pt.get('n') or 0) if pt else n_day
                cell = ws3.cell(row=r, column=j, value=v)
                cell.border = BORDER
                cell.font = BASE
                cpk_style(cell, v)
            nc = ws3.cell(row=r, column=len(labels) + 2, value=n_day)
            nc.font = MUTED
            nc.border = BORDER
        for j in range(1, len(labels) + 3):
            ws3.column_dimensions[get_column_letter(j)].width = 12
        # 折线图:电感(Lx)+等效n
        if days and labels:
            chart = LineChart()
            chart.title = 'Cpk 趋势(Lx / 等效n)'
            chart.y_axis.title = 'Cpk'
            chart.height, chart.width = 9, 22
            for j, lab in enumerate(labels, 2):
                if lab.startswith('Lx') or lab == '等效n':
                    ref = Reference(ws3, min_col=j, min_row=3, max_row=3 + len(days))
                    chart.add_data(ref, titles_from_data=True)
            cats = Reference(ws3, min_col=1, min_row=4, max_row=3 + len(days))
            chart.set_categories(cats)
            ws3.add_chart(chart, f'A{6 + len(days)}')

    # ── Sheet4-6 分类明细 ───────────────────────────────
    item_labels = sorted({lab for u in units.values()
                          for rec in u['records'] for lab in (rec.get('items') or {})})

    def detail_sheet(title, rows_, ts_field, ts_head, extra_note, fill, tfont):
        wsx = wb.create_sheet(title)
        wsx['A1'] = f'{title}（{len(rows_)}）'
        wsx['A1'].font = TITLE_FONT
        wsx['A2'] = meta_line
        wsx['A2'].font = MUTED
        heads = [c['id_label'], ts_head, '测试次数', '热机'] + item_labels + ['超差项']
        for j, h in enumerate(heads, 1):
            wsx.cell(row=4, column=j, value=h)
        style_header(wsx, 4, len(heads))
        for i, row in enumerate(rows_):
            r = 5 + i
            uid = row.get('identifier')
            u = units.get(uid) or {}
            items = row.get('items') or row.get('last_test_items') or {}
            evals = row.get('item_evals') or {}
            idc = wsx.cell(row=r, column=1, value=uid)
            idc.fill, idc.font = fill, tfont
            idc.border = BORDER
            wsx.cell(row=r, column=2, value=_fmt_ts(row.get(ts_field))).font = BASE
            wsx.cell(row=r, column=3, value=u.get('n_records')).font = BASE
            is_hot = row.get('hot') if 'hot' in row else row.get('last_test_hot')
            station_ov = row.get('station_overall') or row.get('last_test_station_overall')
            hc = wsx.cell(row=r, column=4, value=('热机(工位原判FAIL)' if station_ov else '热机') if is_hot else '')
            hc.border = BORDER
            if is_hot:
                hc.fill, hc.font = HOT_F, HOT_T
            for j, lab in enumerate(item_labels, 5):
                v = items.get(lab)
                cell = wsx.cell(row=r, column=j,
                                value=round(v, 6) if isinstance(v, float) else v)
                cell.font = BASE
                cell.border = BORDER
                if lab in evals:
                    cell.fill, cell.font = RED_F, RED_T
            ec = wsx.cell(row=r, column=len(heads),
                          value='; '.join(f'{k}: {v}' for k, v in evals.items()))
            ec.font = RED_T if evals else BASE
            for j in (2, 3, len(heads)):
                wsx.cell(row=r, column=j).border = BORDER
        wsx.column_dimensions['A'].width = 16
        wsx.column_dimensions['B'].width = 19
        wsx.column_dimensions['D'].width = 18
        for j in range(5, len(heads)):
            wsx.column_dimensions[get_column_letter(j)].width = 12
        wsx.column_dimensions[get_column_letter(len(heads))].width = 36
        if extra_note:
            wsx.cell(row=3, column=1, value=extra_note).font = MUTED

    detail_sheet('合格', qual_rows, 'qualified_at', '合格时间',
                 '口径: 最后一次测试PASS;数值取最后一次合格记录', GREEN_F, GREEN_T)
    detail_sheet('异常待复测', warn_rows, 'last_test_ts', '最后测试时间(FAIL)',
                 '口径: 曾PASS但最近一次FAIL,需复测确认;数值取最后一次(FAIL)记录,红底为超差项', YEL_F, YEL_T)
    detail_sheet('未合格', unq_rows, 'last_test_at', '最后测试时间',
                 '口径: 从没PASS过;数值取最后一次记录,红底为超差项', RED_F, RED_T)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f"产线数据_{product}_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return send_file(buf, as_attachment=True, download_name=fname,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
