#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
使用ReportLab Table生成采购订单PDF（精确复制HTML模板布局）
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
from io import BytesIO
from pathlib import Path
from datetime import datetime
from reportlab.lib.pagesizes import landscape, A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT


def extract_text_from_array(field_value):
    """从飞书数组字段提取文本"""
    if not field_value:
        return ""
    if isinstance(field_value, list):
        texts = [item.get('text', '') for item in field_value if item.get('text') and item.get('text') != ',']
        return ','.join(texts)
    return str(field_value)


PAYMENT_METHOD_OPTION_MAP = {
    "optVaoGVIH": "款到发货",
    "optLZNbT5U": "货到付款",
    "opt1bILn5q": "月结60天",
    "optY0IJ1Wy": "月结90天",
}


def normalize_feishu_field(field_value, option_id_map=None):
    """归一化飞书字段，兼容字符串、list[str]、list[dict]等结构"""
    if field_value is None or field_value == "":
        return ""

    def map_option_id(raw_value):
        if raw_value is None:
            return ""
        raw_text = str(raw_value)
        if option_id_map and raw_text in option_id_map:
            return option_id_map[raw_text]
        return raw_text

    def normalize_item(item):
        if item is None:
            return ""
        if isinstance(item, dict):
            text_value = item.get("text")
            if text_value:
                return str(text_value)
            name_value = item.get("name")
            if name_value:
                return str(name_value)
            text_arr = item.get("text_arr")
            if isinstance(text_arr, list) and text_arr:
                parts = []
                for part in text_arr:
                    if isinstance(part, dict):
                        part_text = part.get("text", "")
                    else:
                        part_text = str(part)
                    if part_text and part_text != ",":
                        parts.append(part_text)
                if parts:
                    return "".join(parts)
            for key in ("id", "value"):
                if key in item:
                    return map_option_id(item.get(key))
            return ""
        if isinstance(item, str):
            if item == ",":
                return ""
            return map_option_id(item)
        return map_option_id(item)

    if isinstance(field_value, list):
        parts = []
        for item in field_value:
            text = normalize_item(item)
            if text:
                parts.append(text)
        return ",".join(parts)

    if isinstance(field_value, dict):
        return normalize_item(field_value)

    if isinstance(field_value, str):
        return map_option_id(field_value)

    return map_option_id(field_value)


def split_comma_separated(value):
    """分割逗号分隔的值"""
    if not value:
        return []
    return [v.strip() for v in str(value).split(',') if v.strip()]


def pick_company_seal(company_name: str, backend_path: Path) -> Path:
    """按采购主体选择公章；未知主体时回退到默认章。"""
    company_name = (company_name or '').strip()

    seal_candidates = []
    if '苏州' in company_name:
        seal_candidates.extend([
            backend_path / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.jpg",
            backend_path / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.png",
        ])
    elif '陕西' in company_name:
        seal_candidates.extend([
            backend_path / '业务专用章.png',
        ])

    # 默认回退：优先老的陕西章，避免未知主体时直接丢章
    seal_candidates.extend([
        backend_path / '业务专用章.png',
        backend_path / f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.jpg",
    ])

    for candidate in seal_candidates:
        if candidate.exists():
            return candidate

    return backend_path / '业务专用章.png'


def _resolve_zb_codes(fields, token):
    """采购标的(link子件建档) → 各行的ZB物料编号列表。拿不到就返回空(编码列回退型号规格)。"""
    if not token:
        return []
    try:
        import requests as _rq
        app_token = site_config.get('ERP_APP_TOKEN')
        sub_table = site_config.get('SUBITEM_TABLE_ID')
        ids = []
        v = fields.get('采购标的')
        if isinstance(v, list):
            for x in v:
                if isinstance(x, dict):
                    ids += x.get('record_ids') or []
        codes = []
        for rid in ids:
            try:
                r = _rq.get(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{sub_table}/records/{rid}',
                    headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
                zb = extract_text_from_array(
                    ((r.get('data') or {}).get('record') or {}).get('fields', {}).get('物料编号', ''))
                codes.append(zb.strip())
            except Exception:
                codes.append('')
        return codes
    except Exception:
        return []


def generate_po_pdf(record_data: dict, backend_path: Path, token: str = None) -> bytes:
    """
    从飞书record数据生成采购订单PDF

    Args:
        record_data: 飞书API返回的完整响应数据（包含 code, data, msg）
        backend_path: backend目录路径

    Returns:
        bytes: PDF字节流
    """
    # 从飞书API响应中提取 fields
    # 响应结构: {"code": 0, "data": {"record": {"fields": {...}}}}
    fields = record_data.get('data', {}).get('record', {}).get('fields', {})

    # ===== 深度调试：检查原始数据结构 =====
    print("=" * 80)
    print("DEBUG: 原始数据结构检查")
    print(f"record_data 类型: {type(record_data)}")
    print(f"record_data 的键: {list(record_data.keys()) if isinstance(record_data, dict) else '不是字典'}")
    print(f"fields 类型: {type(fields)}")
    print(f"fields 字段数: {len(fields) if fields else 0}")
    if fields:
        print(f"fields 前10个键: {list(fields.keys())[:10]}")
        print(f"'订单号' 原始值: {fields.get('订单号')!r}")
        print(f"'供应商' 原始值: {fields.get('供应商')!r}")
        print(f"'采购主体' 原始值: {fields.get('采购主体')!r}")
        print(f"'付款状态' 原始值: {fields.get('付款状态')!r}")
        # 检查是否有相似的键
        similar_keys = [k for k in fields.keys() if '订单' in str(k) or '供应' in str(k)]
        print(f"包含'订单'或'供应'的键: {similar_keys}")
    else:
        print("WARNING: fields 字典为空!")
    print("=" * 80)

    # 注册中文字体
    font_path = backend_path / 'fonts' / 'NotoSansSC-Regular.ttf'
    if font_path.exists():
        pdfmetrics.registerFont(TTFont('CNFont', str(font_path)))
        font_name = 'CNFont'
    else:
        font_name = 'Helvetica'

    # 提取基本字段
    order_number = fields.get('订单号', '')
    supplier = extract_text_from_array(fields.get('供应商', []))
    supplier_code = extract_text_from_array(fields.get('供应商代码', []))
    contact_person = extract_text_from_array(fields.get('联系人', []))
    company_name = fields.get('采购主体', site_config.get('COMPANY_PO_ENTITY'))
    delivery_address = fields.get('收货地址', '')
    address_or_freight_forwarder = extract_text_from_array(fields.get('地址或货带商', []))  # 从飞书读取
    currency = normalize_feishu_field(fields.get('交易币种', 'CNY'))
    tax_rate_num = fields.get('税率', 0.13)
    tax_rate = f"{float(tax_rate_num) * 100:.0f}%"
    payment_method = normalize_feishu_field(
        fields.get('付款方式', ''),
        option_id_map=PAYMENT_METHOD_OPTION_MAP
    )
    remark = fields.get('备注', '')

    # 采购员
    purchaser_list = fields.get('采购', [])
    if purchaser_list and isinstance(purchaser_list, list):
        purchaser = purchaser_list[0].get('name', '')
    else:
        purchaser = ''

    # 电话和联系人处理
    supplier_phone = extract_text_from_array(fields.get('供应商电话', []))  # 从飞书提取供应商电话

    # 收货联系人：飞书格式是"姓名 电话"，需要分离
    # 注意飞书里字段名曾被改成"收获联系人"(获)，两个名字都兼容，避免再因改名失效
    receiver_contact_full = (
        fields.get('收获联系人')
        or fields.get('收货联系人')
        or ''
    )
    receiver_contact_full = extract_text_from_array(receiver_contact_full) if isinstance(receiver_contact_full, list) else str(receiver_contact_full)
    receiver_contact_name = ''  # 只显示姓名
    receiver_phone = ''
    if receiver_contact_full:
        # 电话用正则提取(11位手机号),兼容"姓名电话"无空格的选项
        m = re.search(r'(1\d{10})', receiver_contact_full)
        if m:
            receiver_phone = m.group(1)
            receiver_contact_name = receiver_contact_full[:m.start()].strip()
        else:
            parts = receiver_contact_full.split()
            receiver_contact_name = parts[0] if parts else ''
            receiver_phone = parts[1] if len(parts) >= 2 else ''

    # 调试日志：打印提取的字段值
    print("=" * 80)
    print("DEBUG: 提取的字段值")
    print(f"订单号: {order_number!r}")
    print(f"供应商: {supplier!r}")
    print(f"供应商代码: {supplier_code!r}")
    print(f"联系人: {contact_person!r}")
    print(f"供应商电话: {supplier_phone!r}")
    print(f"公司名称: {company_name!r}")
    print(f"收货地址: {delivery_address!r}")
    print(f"收货联系人(姓名): {receiver_contact_name!r}")
    print(f"收货人电话: {receiver_phone!r}")
    print(f"采购员: {purchaser!r}")
    print(f"付款方式: {payment_method!r}")
    print(f"地址或货带商: {address_or_freight_forwarder!r}")
    print("=" * 80)

    # 采购日期
    purchase_date = datetime.now().strftime('%Y/%m/%d')

    # 处理明细行
    model_specs = extract_text_from_array(fields.get('型号规格', []))
    purchase_items = extract_text_from_array(fields.get('采购标的', []))
    quantities = fields.get('数量', '')
    unit = fields.get('单位', '件')
    unit_prices = fields.get('单价', '')
    amounts_with_tax = fields.get('金额(含税)', '')  # 直接提取金额
    extra_descs = fields.get('额外描述', '')  # 额外描述也是逗号分隔的

    # 费用字段
    engineering_fee = fields.get('工程费', 0)
    fixture_fee = fields.get('治具费', 0)
    test_fixture_fee = fields.get('测试架费', 0) or fields.get('模具费', 0)

    # 拆分多值字段
    model_list = split_comma_separated(model_specs)
    item_list = split_comma_separated(purchase_items)
    # 编码列 = 采购标的对应子件的ZB物料编号(link解析);拿不到再退回型号规格
    zb_list = _resolve_zb_codes(fields, token)
    # 子件档案:制造商列=原材厂牌,制造商型号列=原材型号(采购单各列各归其位)
    prof_by_zb = {}
    try:
        if zb_list:
            from infrastructure.supabase_client import SupabaseManager
            _sb = SupabaseManager().client
            for p in _sb.table('subitem_profile').select(
                    'zb_code,maker,maker_part_no').in_('zb_code', [z for z in zb_list if z]).execute().data or []:
                prof_by_zb[p['zb_code']] = p
    except Exception:
        pass
    quantity_list = split_comma_separated(quantities)
    price_list = split_comma_separated(unit_prices)
    amount_list = split_comma_separated(amounts_with_tax)  # 拆分金额字段
    extra_desc_list = split_comma_separated(extra_descs)  # 拆分额外描述

    # 确定行数
    max_rows = max(len(model_list), len(item_list), len(quantity_list), len(price_list), len(amount_list)) or 1
    pdf_lines = fields.get('_pdf_lines') if fields.get('_erp_po') else None
    if pdf_lines:
        max_rows = len(pdf_lines)

    # 构建明细行
    details = []
    total_amount = 0.0

    for i in range(max_rows):
        model = model_list[i] if i < len(model_list) else ''
        item = item_list[i] if i < len(item_list) else ''
        quantity = quantity_list[i] if i < len(quantity_list) else '1'
        price = price_list[i] if i < len(price_list) else '0'
        extra_desc = extra_desc_list[i] if i < len(extra_desc_list) else ''
        pdf_line = pdf_lines[i] if pdf_lines else None
        if pdf_line is not None:
            model = str(pdf_line.get('model_spec') or '')
            item = str(pdf_line.get('item_name') or '')
            quantity = str(pdf_line.get('qty') if pdf_line.get('qty') is not None else 1)
            price = str(pdf_line.get('unit_price') if pdf_line.get('unit_price') is not None else 0)
            extra_desc = str(pdf_line.get('extra_desc') or '')

        # 直接使用飞书的金额，不计算
        if pdf_line is not None:
            row_amount = pdf_line.get('amount')
            if row_amount is None:
                row_amount = float(quantity) * float(price) * (1 + float(tax_rate_num))
            total_amount += float(row_amount)
            amount_str = f'{float(row_amount):.2f}'
        elif i < len(amount_list) and amount_list[i]:
            amount_str = amount_list[i]
            try:
                total_amount += float(amount_str)
            except:
                pass
        else:
            # 如果飞书没有金额，才计算
            try:
                qty = float(quantity)
                unit_price = float(price)
                amount = qty * unit_price * (1 + float(tax_rate_num))
                total_amount += amount
                amount_str = f"{amount:.2f}"
            except:
                amount_str = "0.00"

        # 合并描述：采购标的 + 额外描述
        # 历史上"额外描述"被网页请购当请购人存放处(如"张三 xx@example.com"),
        # 这类人名/邮箱不是商品描述,过滤掉不上PDF
        description = item
        if extra_desc and '@' not in extra_desc:
            description = f"{item} {extra_desc}" if item else extra_desc

        zb = zb_list[i] if i < len(zb_list) else ''
        if pdf_line is not None:
            zb = pdf_line.get('zb_code') or pdf_line.get('rd_code') or ''
        prof = prof_by_zb.get(zb, {})
        manufacturer_model = prof.get('maker_part_no') or (model if zb else '')
        if pdf_line is not None and pdf_line.get('rd_code'):
            # 研发采购按用户填写的规格/型号展示，原厂料号仅在规格为空时兜底。
            manufacturer_model = model or pdf_line.get('maker_part_no') or ''
        details.append({
            'code': zb or model,  # 编码：ZB物料编号(采购标的link);无链接时退回型号规格
            'description': description,
            'manufacturer': (pdf_line or {}).get('maker') or prof.get('maker') or '',
            'model': manufacturer_model,
            'quantity': quantity,
            'unit': (pdf_line.get('unit') or unit) if pdf_line is not None else unit,
            'delivery_date': '',
            'unit_price': price,
            'work_order': '',
            'engineering_fee': engineering_fee if i == 0 else 0,
            'fixture_fee': fixture_fee if i == 0 else 0,
            'test_fixture_fee': test_fixture_fee if i == 0 else 0,
            'amount': amount_str,
            'item_remark': ''
        })

    print(f"DEBUG: 合计金额: {total_amount:.2f}")

    # 创建PDF
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        rightMargin=15*mm,
        leftMargin=15*mm,
        topMargin=15*mm,
        bottomMargin=15*mm
    )

    # 创建样式
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontName=font_name,
        fontSize=18,
        alignment=TA_CENTER,
        spaceAfter=5
    )
    subtitle_style = ParagraphStyle(
        'CustomSubtitle',
        parent=styles['Heading2'],
        fontName=font_name,
        fontSize=16,
        alignment=TA_CENTER,
        spaceAfter=10
    )
    normal_style = ParagraphStyle(
        'CustomNormal',
        parent=styles['Normal'],
        fontName=font_name,
        fontSize=9
    )

    # 构建PDF内容
    elements = []

    # 计算可用宽度
    usable_width = landscape(A4)[0] - 30*mm  # 减去左右边距
    
    # 标题 - 合并为一行节省空间
    combined_title = ParagraphStyle(
        'CombinedTitle',
        fontName=font_name,
        fontSize=16,
        alignment=TA_CENTER,
        spaceAfter=10
    )
    elements.append(Paragraph(f"{company_name} 采购订单", combined_title))
    elements.append(Spacer(1, 3*mm))

    # 小字体样式（用于单元格内文字）
    cell_style = ParagraphStyle('CellText', fontName=font_name, fontSize=9, leading=11)

    # Paragraph 不接受 None(NoneType.split崩溃):所有字段值空串兜底
    order_number, supplier, supplier_code, contact_person, supplier_phone, \
        delivery_address, receiver_contact_name, receiver_phone, purchaser, \
        payment_method, address_or_freight_forwarder, tax_rate, currency, \
        remark, purchase_date = [
            '' if v is None else str(v) for v in (
                order_number, supplier, supplier_code, contact_person, supplier_phone,
                delivery_address, receiver_contact_name, receiver_phone, purchaser,
                payment_method, address_or_freight_forwarder, tax_rate, currency,
                remark, purchase_date)]

    # 信息表格（8列）- 所有长文本用Paragraph包装以支持自动换行
    col_width = usable_width / 8
    info_data = [
        [Paragraph('<b>订单号：</b>', cell_style), Paragraph(order_number, cell_style), '', '',
         Paragraph('<b>采购类别：</b>', cell_style), Paragraph('采购订单', cell_style), '', ''],
        [Paragraph('<b>供应商</b>', cell_style), Paragraph(supplier, cell_style), '', '',
         Paragraph('<b>采购主体</b>', cell_style), Paragraph(company_name, cell_style), '', ''],
        [Paragraph('<b>联系人</b>', cell_style), Paragraph(contact_person, cell_style),
         Paragraph('<b>供应商代码</b>', cell_style), Paragraph(supplier_code, cell_style),
         Paragraph('<b>地址</b>', cell_style), Paragraph(delivery_address, cell_style), '', ''],
        [Paragraph('<b>地址或货带商</b>', cell_style), Paragraph(address_or_freight_forwarder, cell_style), '', '',
         Paragraph('<b>收货联系人</b>', cell_style), Paragraph(receiver_contact_name, cell_style),
         Paragraph('<b>采购员</b>', cell_style), Paragraph(purchaser, cell_style)],
        [Paragraph('<b>供应商电话</b>', cell_style), Paragraph(supplier_phone, cell_style),
         Paragraph('<b>税率</b>', cell_style), Paragraph(tax_rate, cell_style),
         Paragraph('<b>收货人电话</b>', cell_style), Paragraph(receiver_phone, cell_style),
         Paragraph('<b>采购日期</b>', cell_style), Paragraph(purchase_date, cell_style)],
        [Paragraph('<b>交易币种</b>', cell_style), Paragraph(currency, cell_style),
         Paragraph('<b>付款方式</b>', cell_style), Paragraph(payment_method, cell_style),
         Paragraph('<b>备注：</b>', cell_style), Paragraph(remark, cell_style), '', '']
    ]

    info_table = Table(info_data, colWidths=[col_width]*8)
    info_table.setStyle(TableStyle([
        ('FONT', (0, 0), (-1, -1), font_name, 9),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
        ('BACKGROUND', (0, 0), (0, -1), colors.Color(0.94, 0.94, 0.94)),
        ('BACKGROUND', (2, 0), (2, -1), colors.Color(0.94, 0.94, 0.94)),
        ('BACKGROUND', (4, 0), (4, -1), colors.Color(0.94, 0.94, 0.94)),
        ('BACKGROUND', (6, 0), (6, -1), colors.Color(0.94, 0.94, 0.94)),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 5),
        ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        # Row 1 spans
        ('SPAN', (1, 0), (3, 0)),  # 订单号值
        ('SPAN', (5, 0), (7, 0)),  # 采购订单
        # Row 2 spans
        ('SPAN', (1, 1), (3, 1)),  # 供应商值
        ('SPAN', (5, 1), (7, 1)),  # 采购主体值
        # Row 3 spans
        ('SPAN', (5, 2), (7, 2)),  # 地址
        # Row 4 spans
        ('SPAN', (1, 3), (3, 3)),  # 地址或货带商值
        # Row 6 spans
        ('SPAN', (5, 5), (7, 5)),  # 备注
    ]))
    elements.append(info_table)
    elements.append(Spacer(1, 5*mm))

    # 明细表格
    detail_headers = ['编码', '描述', '制造商', '制造商型号', '数量', '单位', '交货日期',
                     '单价', '工单号', '工程费', '治具费', '测试架/模具费', '金额(含税)', '备注']
    detail_data = [detail_headers]

    # 小字体样式（明细表格用）
    detail_cell_style = ParagraphStyle('DetailCell', fontName=font_name, fontSize=8, leading=10)
    
    # 添加明细行 - 所有可能超长的列都用Paragraph包装以支持换行
    for item in details:
        for _k in list(item.keys()):
            # None 上表会显示成字面"None"(工程费/治具费等),统一清空
            if item.get(_k) is None or item.get(_k) == 'None':
                item[_k] = ''
        detail_data.append([
            Paragraph(item['code'], detail_cell_style),         # 编码
            Paragraph(item['description'], detail_cell_style),  # 描述
            Paragraph(item['manufacturer'], detail_cell_style), # 制造商
            Paragraph(item['model'], detail_cell_style),        # 制造商型号
            item['quantity'],
            item['unit'],
            item['delivery_date'],
            item['unit_price'],
            item['work_order'],
            str(item['engineering_fee']),
            str(item['fixture_fee']),
            str(item['test_fixture_fee']),
            item['amount'],
            item['item_remark']
        ])

    # "以下空白"行
    detail_data.append(['', '以下空白', '', '', '', '', '', '', '', '', '', '', '', ''])

    # 合计行
    total_row = ['合计', '', '', '', '', '', '', '', '', '', '', '', f'{total_amount:.2f}', '']
    detail_data.append(total_row)

    # 明细表格列宽：使用usable_width计算比例
    detail_col_widths = [
        usable_width * 0.05,   # 编码
        usable_width * 0.20,   # 描述（长文本）
        usable_width * 0.08,   # 制造商
        usable_width * 0.12,   # 型号
        usable_width * 0.05,   # 数量
        usable_width * 0.04,   # 单位
        usable_width * 0.08,   # 交货日期
        usable_width * 0.06,   # 单价
        usable_width * 0.06,   # 工单号
        usable_width * 0.05,   # 工程费
        usable_width * 0.05,   # 治具费
        usable_width * 0.06,   # 测试架/模具费
        usable_width * 0.07,   # 金额(含税)
        usable_width * 0.03    # 备注
    ]  # 总和：1.00
    
    detail_table = Table(detail_data, colWidths=detail_col_widths)
    detail_table.setStyle(TableStyle([
        ('FONT', (0, 0), (-1, -1), font_name, 8),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
        ('BACKGROUND', (0, 0), (-1, 0), colors.Color(0.94, 0.94, 0.94)),
        ('BACKGROUND', (0, -1), (-1, -1), colors.Color(0.98, 0.98, 0.98)),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('ALIGN', (1, 1), (1, -2), 'LEFT'),  # 描述列左对齐
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('FONTNAME', (0, 0), (-1, 0), font_name),
        ('FONTSIZE', (0, 0), (-1, 0), 8),
        ('FONTNAME', (0, -1), (-1, -1), font_name),
        ('FONTSIZE', (0, -1), (-1, -1), 9),
        ('SPAN', (0, -1), (11, -1)),  # 合计行span
        ('SPAN', (12, -1), (13, -1)),  # 合计金额span
        ('SPAN', (1, len(details)+1), (-1, len(details)+1)),  # "以下空白"行span
    ]))
    elements.append(detail_table)
    elements.append(Spacer(1, 5*mm))

    # 备注和签名表格
    notes_text = f"""<b>备 注：</b><br/>
1. 收到订单后4小时内回复交货日期，如24小时未回传，视为默认务必准时交货，有问题及时通知采购员<br/>
2. 交期如有修改我司另行通知<br/>
3. 所有物品必须贴上物料标签，含订单号码、物料编码、数量、批次等<br/>
4. 工单在交货后15天内必须关单，不能关单将索赔关单。<br/>
5. 所有原材料必须符合ROHS标准<br/>
6. 有货带业务订单，供应商交货到货带供应商，货带再交货给{site_config.get('COMPANY_SHORT')}。{site_config.get('COMPANY_SHORT')}付RMB给货带供应商，货带付USD给海外供应商。因汇率波动产生的汇差在下月进货进行分摊调整。"""

    notes_para = Paragraph(notes_text, ParagraphStyle(
        'Notes',
        parent=styles['Normal'],
        fontName=font_name,
        fontSize=7,
        leading=10
    ))

    # 按采购主体加载公章图片
    seal_path = pick_company_seal(company_name, backend_path)
    print(f"DEBUG: 采购主体 {company_name!r} 使用公章: {seal_path}")
    seal_img = None
    if seal_path.exists():
        seal_img = Image(str(seal_path), width=40*mm, height=40*mm)  # 144px ≈ 40mm
    
    # 签名表格数据
    sig_data = [
        [notes_para, '',
         Paragraph('<b>供应商（回签）</b><br/><font size=6>Please chop &amp;sign</font>', normal_style),
         Paragraph('<b>批准</b><br/><font size=6>Approve</font>', normal_style),
         Paragraph('<b>审核</b><br/><font size=6>Verified</font>', normal_style),
         Paragraph('<b>采购</b><br/><font size=6>Purchaser</font>', normal_style)],
        ['', '', '', seal_img if seal_img else '', '', purchaser]  # 公章在"批准"列
    ]

    # 签名表格列宽：确保和其他表格对齐
    sig_col_widths = [
        usable_width * 0.40,   # 备注区域（左2列合并）
        usable_width * 0.10,   # （合并到备注）
        usable_width * 0.125,  # 供应商回签
        usable_width * 0.125,  # 批准
        usable_width * 0.125,  # 审核
        usable_width * 0.125   # 采购
    ]  # 总和：0.4 + 0.1 + 4*0.125 = 1.0
    
    # 签名表格行高：第1行标题较小，第2行签名区域较大以容纳公章
    sig_row_heights = [15*mm, 50*mm]  # 第1行15mm，第2行50mm（容纳40mm公章+边距）
    
    sig_table = Table(sig_data, colWidths=sig_col_widths, rowHeights=sig_row_heights)
    sig_table.setStyle(TableStyle([
        ('FONT', (0, 0), (-1, -1), font_name, 9),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
        ('SPAN', (0, 0), (1, 1)),  # 备注区域
        ('VALIGN', (0, 0), (1, 1), 'TOP'),
        ('VALIGN', (2, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (2, 0), (-1, -1), 'CENTER'),
        ('LEFTPADDING', (0, 0), (1, 1), 10),
        ('RIGHTPADDING', (0, 0), (1, 1), 10),
    ]))
    elements.append(sig_table)

    # 生成PDF
    doc.build(elements)
    return buf.getvalue()
