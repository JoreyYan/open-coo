"""Fill company form QM-04040001C without substituting measurements."""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
_CORE_VENDOR = site_config.get('CORE_VENDOR')   # 磁芯出厂端那家
import io
from copy import copy
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from iqc_evidence import inspection_item_state

TEMPLATE = Path(__file__).parent / 'templates' / 'iqc-general-vC.xlsx'


def _insert_sample_rows(ws, at, count):
    """Extend a sample block, retaining the form's merged sections and styles."""
    if count <= 0:
        return
    merges = [copy(r) for r in ws.merged_cells.ranges]
    for r in list(ws.merged_cells.ranges):
        ws.unmerge_cells(str(r))
    ws.insert_rows(at, count)
    for rr in range(at, at + count):
        ws.row_dimensions[rr].height = ws.row_dimensions[at - 1].height
        for cc in range(1, 12):
            ws.cell(rr, cc)._style = copy(ws.cell(at - 1, cc)._style)
    for r in merges:
        if r.min_row >= at:
            r.shift(row_shift=count)
        elif r.max_row >= at:
            r.max_row += count
        ws.merge_cells(str(r))


def _conclusion(items, sampling):
    states = [inspection_item_state(it, sampling) for it in items]
    if not states:
        return '不适用'
    if 'FAIL' in states:
        return '□合格  ☑不合格'
    if all(s in ('PASS', '不适用') for s in states):
        return '☑合格  □不合格'
    return '□合格  □不合格  待补数据/判定'


def _block(ws, items, header_row, sample_row, count):
    for col, it in enumerate(items, 2):
        name = it.get('item') or ''
        if header_row >= 22 and it.get('unit'):
            name += '\n(' + it['unit'] + ')'
        ws.cell(header_row, col, name)
        ws.cell(header_row, col).alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        if header_row >= 22:
            ws.cell(header_row + 1, col, it.get('condition') or '')
            specrow = header_row + 2
        else:
            specrow = header_row + 1
        nominal = it.get('nominal')
        try:
            nominal = float(nominal) if nominal not in (None, '') else None
        except (TypeError, ValueError):
            pass
        ws.cell(specrow, col, nominal)
        tol = it.get('tol_type') or ''
        value = it.get('tol_val')
        tolerance = (f'±{value}%' if tol == '±%' else f'±{value}' if tol == '±值'
                     else f'≤{nominal}' if tol == 'MAX' else f'≥{nominal}' if tol == 'MIN'
                     else f'{nominal}～{value}' if tol == '范围' else it.get('standard') or '')
        ws.cell(specrow + 1, col, tolerance)
        source = '\n'.join(filter(None, [it.get('note'), it.get('source_url')]))
        if source:
            ws.cell(header_row, col).comment = Comment(source, '来源')
        samples = it.get('samples') or []
        for index in range(count):
            ws.cell(sample_row + index, 1, index + 1)
            if index >= len(samples):
                continue
            value = samples[index]
            if value in ('', None):
                continue
            try:
                value = float(value)
            except (TypeError, ValueError):
                pass
            cell = ws.cell(sample_row + index, col, value)
            cell.number_format = '0.0000'
            provenance = (it.get('sample_sources') or [])
            if index < len(provenance):
                record = provenance[index]
                cell.comment = Comment(f"编号 {record.get('identifier')}\n{record.get('timestamp')}\n记录 {record.get('record_id')}", '测量记录')
        if not samples and it.get('evidence_status') == 'historical_confirmation':
            ws.cell(sample_row, col, 'PASS')


def general_iqc_report(insp):
    """Return the original company form filled from one inspection snapshot."""
    wb = load_workbook(TEMPLATE)
    source = wb.active
    checks = [it for it in insp.get('checks') or [] if it.get('evidence_status') != 'not_applicable']
    dimensions = [it for it in checks if '尺寸' in (it.get('category') or '')]
    features = [it for it in checks if it not in dimensions and it.get('item') != '外观'
                and it.get('category') not in ('外观', '外觀')]
    sampling = insp.get('sampling') or {}
    nvar = int((sampling.get('II|计量') or {}).get('n') or 0)
    nattr = int((sampling.get('II|计数') or {}).get('n') or 0)
    pages = max(1, (len(dimensions) + 9) // 10, (len(features) + 9) // 10)
    worksheets = [source] + [wb.copy_worksheet(source) for _ in range(pages - 1)]
    ctx = insp.get('receiving_context') or {}
    historical = ctx.get('historical_iqc_backfill') or {}
    for page, ws in enumerate(worksheets):
        ws.title = '检验报告' if page == 0 else f'检验报告续{page}'
        dims = dimensions[page * 10:(page + 1) * 10]
        feats = features[page * 10:(page + 1) * 10]
        dn = max(5, nvar if dims else 0, max((len(it.get('samples') or []) for it in dims), default=0))
        fn = max(10, nvar if feats else 0, max((len(it.get('samples') or []) for it in feats), default=0))
        de, fe = dn - 5, fn - 10
        _insert_sample_rows(ws, 20, de)
        _insert_sample_rows(ws, 36 + de, fe)
        ws['I2'] = f"NO.: {insp.get('iqc_no') or insp['id']}"
        ws.merge_cells('I2:K2')
        nofont = copy(ws['I2'].font)
        nofont.sz = 10
        ws['I2'].font = nofont
        ws['I2'].alignment = Alignment(horizontal='left', shrink_to_fit=True)
        date = str(insp.get('completed_at') or '')[:10]
        ws['A3'] = '日期：' + (date or '原检验日期未记录')
        ws['B4'] = '☑ IQC检验  □ FQC检验  □ OQC检验'
        measurement_import = ctx.get('dongci_measurement_import') or {}
        if measurement_import.get('association') == 'date_window':
            ws['B4'] = f'☑ IQC 数据复核（{_CORE_VENDOR}厂测按时间归集）'
        ws['B5'] = f'MIL-STD-1916 正常 VL-II：计量计划 {nvar} PCS，计数计划 {nattr} PCS。'
        ws['B6'], ws['F6'], ws['I6'] = insp.get('supplier_name'), insp.get('material'), insp.get('material_code')
        ws.row_dimensions[6].height = max(ws.row_dimensions[6].height or 0, 36)
        for address in ('B6', 'F6', 'I6'):
            ws[address].alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
            font = copy(ws[address].font)
            font.sz = 10
            ws[address].font = font
        ws['B7'] = insp.get('qty')
        ws['F7'] = f'计量{nvar} / 计数{nattr}'
        ws['B8'] = 'MIL-STD-1916  VL-II  正常检验'
        ws['H8'] = '计量 k'
        ws['I8'] = (sampling.get('II|计量') or {}).get('k')
        # Defect-class counts are not inferred from a historical acceptance decision.
        ws['B9'] = 'CR：未记录  MA：未记录  MI：未记录'
        ws['H9'], ws['I9'], ws['J9'], ws['K9'] = '计数 Ac/Re', '0/1', '', ''
        visual = [it for it in checks if it.get('item') == '外观']
        ws['H11'] = _conclusion(visual, sampling)
        _block(ws, dims, 12, 15, dn)
        _block(ws, feats, 22 + de, 26 + de, fn)
        ws.row_dimensions[22 + de].height = 36 if feats else 22
        ws.row_dimensions[23 + de].height = 110 if feats else 22
        for col in range(2, 12):
            font = copy(ws.cell(23 + de, col).font)
            font.sz = 9
            ws.cell(23 + de, col).font = font
            ws.cell(23 + de, col).alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        ws.cell(20 + de, 2, _conclusion(dims, sampling))
        ws.cell(36 + de + fe, 2, _conclusion(feats, sampling))
        identifiers = []
        for it in feats:
            if it.get('sample_sources'):
                identifiers = [str(r.get('identifier') or '') for r in it['sample_sources']]
                break
        remark = ('批次号：' + str(ctx.get('batch_number') or historical.get('batch_number') or '')
                  + '；采购单：' + str(insp.get('po_no') or '') + f'；第 {page + 1}/{pages} 页')
        if measurement_import.get('association') == 'date_window':
            remark += (f'\n{_CORE_VENDOR}厂测：' + str(measurement_import.get('window_from') or '')
                       + '～' + str(measurement_import.get('window_to') or '') + '；按时间归集，批次对应未核定')
            ws.row_dimensions[37 + de + fe].height = 60
        if identifiers:
            remark += '\n样本序号对应磁芯：' + '、'.join(identifiers)
            ws.row_dimensions[37 + de + fe].height = max(ws.row_dimensions[37 + de + fe].height or 0, 45)
        factory_fail = sorted({str(r.get('identifier')) for it in feats for r in it.get('sample_sources') or []
                               if r.get('overall') == 'FAIL'})
        if factory_fail:
            remark += f'\n{_CORE_VENDOR}厂测末次 FAIL：' + '、'.join(factory_fail)
            ws.row_dimensions[37 + de + fe].height = max(ws.row_dimensions[37 + de + fe].height or 0, 75)
        ws.cell(37 + de + fe, 2, remark)
        result = insp.get('result')
        ws.cell(38 + de + fe, 2, ('☑合格  □不合格' if result == '完全合格'
                                 else '□合格  ☑不合格：' + result if result else '□合格  □不合格  原结论未记录'))
        if any(inspection_item_state(it, sampling) not in ('PASS', 'FAIL', '不适用') for it in checks):
            ws.cell(38 + de + fe, 2, '原记录：' + str(result or '未记录') + '；补录项目待复核')
        ws.cell(40 + de + fe, 1, '检验员：' + str(insp.get('inspector') or ''))
        ws.print_options.horizontalCentered = True
        ws.page_setup.orientation = 'portrait'
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 1
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_area = f'A1:K{40 + de + fe}'
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
