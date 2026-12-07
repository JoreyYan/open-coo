"""Export per-serial measurements and evidence without fabricating missing test results."""
from io import BytesIO
import json
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from full_inspection import matrix


def _text(cell, value):
    cell.value = str(value or '')
    cell.data_type = 's'


def _finish(book):
    stream = BytesIO()
    book.save(stream); stream.seek(0)
    return stream


def headings(inspection):
    return [f'{i + 1}.{c["item"]} [{c.get("pin") or ""}]' for i, c in enumerate(inspection.get('checks') or [])]


def build_template(inspection):
    book = Workbook(); sheet = book.active; sheet.title = '全检导入'
    sheet.append(['产品序列号'] + headings(inspection))
    for code in inspection.get('serial_numbers') or []:
        sheet.append([code])
    sheet.freeze_panes = 'B2'; sheet.column_dimensions['A'].width = 23
    for cells in sheet.iter_rows(min_row=2, max_row=max(2, len(inspection.get('serial_numbers') or []) + 1), max_col=1):
        cells[0].number_format = '@'
    for col in range(2, len(inspection.get('checks') or []) + 2):
        sheet.column_dimensions[get_column_letter(col)].width = 28
    return _finish(book)


def build_report(inspection):
    book = Workbook(); sheet = book.active; sheet.title = '逐颗全检报告'
    progress = matrix(inspection); checks = inspection.get('checks') or []
    sheet.append(['产线全检报告', '已完成' if inspection.get('status') in ('已完成', '已入库') else '草稿：尚未完成全检'])
    sheet.append(['单号', inspection.get('iqc_no'), '到货单', inspection.get('asn_no'), '采购单', inspection.get('po_no')])
    sheet.append(['物料', inspection.get('material'), '物料编号', inspection.get('material_code'), '供应商', inspection.get('supplier_name')])
    sheet.append(['标准版本', inspection.get('standard_version'), '规范', '；'.join(inspection.get('spec_refs') or [])])
    sheet.append(['领取人', (inspection.get('claim_info') or {}).get('actor'), '领取数量', (inspection.get('claim_info') or {}).get('quantity'), '领取时间', (inspection.get('claim_info') or {}).get('claimed_at')])
    sheet.append(['合格', progress['accepted'], '不合格', progress['rejected'], '未完成', progress['pending'] + progress['unregistered']])
    sheet.append(['检验人', inspection.get('inspector'), '完成时间', inspection.get('completed_at'), '品质议题', inspection.get('issue_no')])
    sheet.append([])
    sheet.append(['行号', '产品序列号'] + [c.get('item') for c in checks] + ['综合结果'])
    sheet.append(['', '测试端'] + [c.get('pin') or c.get('condition') for c in checks])
    sheet.append(['', '单位'] + [c.get('unit') for c in checks])
    sheet.append(['', '规格'] + [f'{c.get("lower") if c.get("lower") is not None else "—"} ～ {c.get("upper") if c.get("upper") is not None else "—"}'
                             if c.get('judge') != '计数' and c.get('tol_type') != '目视' else c.get('standard') or c.get('note') or 'PASS / FAIL' for c in checks])
    for number, row in enumerate(progress['rows'], 1):
        sheet.append([number, row['serial']] + row['values'] + [row['state']])
        for index, state in enumerate(row['states'], 3):
            sheet.cell(sheet.max_row, index).font = Font(color='B91C1C' if state == 'FAIL' else '065F46' if state == 'PASS' else '92400E')
    sheet.freeze_panes = 'C13'; sheet.auto_filter.ref = f'A9:{get_column_letter(len(checks) + 3)}{max(12, sheet.max_row)}'
    sheet.column_dimensions['A'].width = 9; sheet.column_dimensions['B'].width = 26
    for index in range(3, len(checks) + 4):
        sheet.column_dimensions[get_column_letter(index)].width = 23
    evidence = book.create_sheet('来源与测试依据')
    evidence.append(['产品序列号', '检验项', '来源', '记录号', '登记人', '登记时间', '原始依据'])
    for index, code in enumerate(inspection.get('serial_numbers') or []):
        for check in checks:
            sources = check.get('sample_sources') or []
            source = sources[index] if index < len(sources) else None
            if source:
                evidence.append([code, check.get('item'), source.get('kind'), source.get('record_id'), source.get('actor'), source.get('at'), json.dumps(source, ensure_ascii=False)])
    for ws in book:
        for cells in ws:
            for cell in cells:
                if isinstance(cell.value, str):
                    _text(cell, cell.value)
                cell.alignment = Alignment(vertical='top', wrap_text=True)
        header = 9 if ws == sheet else 1
        for cell in ws[header]:
            cell.fill = PatternFill('solid', fgColor='173C50'); cell.font = Font(color='FFFFFF', bold=True)
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.orientation = 'landscape'; ws.page_setup.paperSize = ws.PAPERSIZE_A3
        ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
    sheet.print_title_rows = '1:12'
    return _finish(book)


def serial_appendix(stream, inspection):
    """Keep the IQC company form and append each item's exact sample-to-serial association."""
    from openpyxl import load_workbook
    checks = inspection.get('checks') or []
    if not any(any(c.get('sample_serials') or []) for c in checks):
        return stream
    book = load_workbook(stream)
    sheet = book.create_sheet('序列号对应')
    sheet.append(['检验项', '测试端', '样本行号', '产品序列号', '实测值'])
    for check in checks:
        for index, value in enumerate(check.get('samples') or []):
            codes = check.get('sample_serials') or []
            code = codes[index] if index < len(codes) else ''
            sheet.append([check.get('item'), check.get('pin'), index + 1, code or '未关联序列号', value])
    for cells in sheet:
        for cell in cells:
            if isinstance(cell.value, str):
                _text(cell, cell.value)
    return _finish(book)
