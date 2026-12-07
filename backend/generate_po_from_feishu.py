#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
从飞书数据生成采购订单PDF
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import json
import os
from jinja2 import Environment, FileSystemLoader
from datetime import datetime

# 获取backend目录
backend_path = os.path.dirname(os.path.abspath(__file__))
templates_dir = os.path.join(backend_path, 'templates')

# 创建Jinja2环境
env = Environment(loader=FileSystemLoader(templates_dir))
env.globals.update(site_config.template_globals())


def extract_text_from_array(field_value):
    """从飞书数组字段提取文本"""
    if not field_value:
        return ""
    if isinstance(field_value, list):
        # 提取所有text字段，过滤掉逗号
        texts = [item.get('text', '') for item in field_value if item.get('text') and item.get('text') != ',']
        return ','.join(texts)
    return str(field_value)


def split_comma_separated(value):
    """分割逗号分隔的值"""
    if not value:
        return []
    return [v.strip() for v in str(value).split(',') if v.strip()]


def pick_company_seal(company_name: str):
    """按采购主体返回模板里使用的公章文件名。"""
    company_name = (company_name or '').strip()
    if '苏州' in company_name:
        return f"{site_config.get('COMPANY_LEGAL_NAME')}_公章.jpg"
    return '业务专用章.png'


def parse_feishu_record(record_data):
    """
    解析飞书记录数据，转换为模板需要的格式

    Args:
        record_data: 飞书API返回的record数据

    Returns:
        dict: 模板数据
    """
    fields = record_data.get('fields', {})

    # 提取基本字段
    order_number = fields.get('订单号', '')
    supplier = extract_text_from_array(fields.get('供应商', []))
    supplier_code = extract_text_from_array(fields.get('供应商代码', []))
    contact_person = extract_text_from_array(fields.get('联系人', []))
    company_name = fields.get('采购主体', site_config.get('COMPANY_PO_ENTITY'))
    delivery_address = fields.get('收货地址', '')
    receiver_contact = fields.get('收货联系人', '')
    currency = fields.get('交易币种', 'CNY')
    tax_rate_num = fields.get('税率', 0.13)
    tax_rate = f"{float(tax_rate_num) * 100:.0f}%"
    payment_status = fields.get('付款状态', '待付款')
    payment_method = '款到发货' if payment_status == '待付款' else '已付款'
    remark = fields.get('备注', '')

    # 采购员处理
    purchaser_list = fields.get('采购', [])
    if purchaser_list and isinstance(purchaser_list, list):
        purchaser = purchaser_list[0].get('name', '')
    else:
        purchaser = ''

    # 供应商电话和收货人电话（从收货联系人中提取）
    supplier_phone = ''
    receiver_phone = ''
    if receiver_contact:
        # 格式：张三 13800000000
        parts = receiver_contact.split()
        if len(parts) >= 2:
            receiver_phone = parts[1]

    # 采购日期
    purchase_date = datetime.now().strftime('%Y/%m/%d')

    # 处理明细行 - 关键逻辑
    model_specs = extract_text_from_array(fields.get('型号规格', []))
    purchase_items = extract_text_from_array(fields.get('采购标的', []))
    quantities = fields.get('数量', '')
    unit = fields.get('单位', '件')
    unit_prices = fields.get('单价', '')
    extra_desc = fields.get('额外描述', '')

    # 费用字段
    engineering_fee = fields.get('工程费', 0)
    fixture_fee = fields.get('治具费', 0)
    test_fixture_fee = fields.get('测试架费', 0) or fields.get('模具费', 0)

    # 拆分多值字段
    model_list = split_comma_separated(model_specs)
    item_list = split_comma_separated(purchase_items)
    quantity_list = split_comma_separated(quantities)
    price_list = split_comma_separated(unit_prices)

    # 确定行数（取最大长度）
    max_rows = max(len(model_list), len(item_list), len(quantity_list), len(price_list))

    # 构建明细行
    details = []
    total_amount = 0.0

    for i in range(max_rows):
        model = model_list[i] if i < len(model_list) else ''
        item = item_list[i] if i < len(item_list) else ''
        quantity = quantity_list[i] if i < len(quantity_list) else '1'
        price = price_list[i] if i < len(price_list) else '0'

        # 合并描述：采购标的 + 额外描述
        description = item
        if extra_desc and i == 0:  # 只在第一行加额外描述
            description = f"{item} {extra_desc}" if item else extra_desc

        # 计算金额
        try:
            qty = float(quantity)
            unit_price = float(price)
            amount = qty * unit_price * (1 + float(tax_rate_num))
            total_amount += amount
            amount_str = f"{amount:.2f}"
        except:
            amount_str = "0.00"

        details.append({
            'code': model,  # 编码 = 型号规格
            'description': description,
            'manufacturer': '',
            'model': model,
            'quantity': quantity,
            'unit': unit,
            'delivery_date': '',
            'unit_price': price,
            'work_order': '',
            'engineering_fee': engineering_fee if i == 0 else 0,
            'fixture_fee': fixture_fee if i == 0 else 0,
            'test_fixture_fee': test_fixture_fee if i == 0 else 0,
            'amount': amount_str,
            'item_remark': ''
        })

    # 计算空行数（至少保证总共5行明细）
    empty_rows = max(0, 4 - len(details))

    # 组装模板数据
    template_data = {
        'company_name': company_name,
        'order_number': order_number,
        'supplier': supplier,
        'supplier_code': supplier_code,
        'contact_person': contact_person,
        'delivery_address': delivery_address,
        'receiver_contact': receiver_contact.split()[0] if receiver_contact and ' ' in receiver_contact else receiver_contact,
        'purchaser': purchaser,
        'supplier_phone': supplier_phone,
        'tax_rate': tax_rate,
        'receiver_phone': receiver_phone,
        'purchase_date': purchase_date,
        'currency': currency,
        'payment_method': payment_method,
        'remark': remark,
        'details': details,
        'empty_rows': empty_rows,
        'total_amount': f"{total_amount:.2f}",
        'seal_image': pick_company_seal(company_name)
    }

    return template_data


def generate_html(record_data, output_path=None):
    """
    生成HTML

    Args:
        record_data: 飞书record数据
        output_path: 输出HTML路径（可选）

    Returns:
        str: HTML内容
    """
    # 解析数据
    template_data = parse_feishu_record(record_data)

    # 加载模板
    template = env.get_template('purchase_order_v2.html')

    # 渲染
    html_content = template.render(**template_data)

    # 保存到文件（如果提供路径）
    if output_path:
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(html_content)
        print(f"✓ HTML saved to: {output_path}")

    return html_content


if __name__ == '__main__':
    # 测试数据1：单个明细
    test_data_1 = {
        "fields": {
            "交易币种": "CNY",
            "付款状态": "待开单",
            "供应商": [{"text": "示例电路板有限公司", "type": "text"}],
            "供应商代码": [{"text": "00020002", "type": "text"}],
            "单价": "43.89",
            "单位": "件",
            "型号规格": [{"text": "ZZ-PT4-22kW-E3b145-V7", "type": "text"}],
            "备注": "全部自压，尽快出货",
            "收货地址": "某省某市某区某路 1 号 某某电子有限公司",
            "收货联系人": "张三 13800000000",
            "数量": "600",
            "税率": "0.13",
            "联系人": [{"text": "李四", "type": "text"}],
            "订单号": "0000088",
            "采购": [{"name": "王五", "id": "ou_xxx"}],
            "采购主体": site_config.get('COMPANY_PO_ENTITY'),
            "采购标的": [{"text": "22kw绕组PCB", "type": "text"}]
        }
    }

    # 测试数据2：多个明细
    test_data_2 = {
        "fields": {
            "交易币种": "CNY",
            "付款状态": "已付款",
            "供应商": [{"text": "示例电路板有限公司", "type": "text"}],
            "供应商代码": [{"text": "00020002", "type": "text"}],
            "单位": "件",
            "型号规格": [
                {"text": "PB-H250001101", "type": "text"},
                {"text": ",", "type": "text"},
                {"text": "ZZ-PA-L250003101-V2", "type": "text"}
            ],
            "数量": "300,300",
            "单价": "25.5,30.8",
            "联系人": [{"text": "李四", "type": "text"}],
            "订单号": "0000067",
            "采购": [{"name": "王五", "id": "ou_xxx"}],
            "采购主体": site_config.get('COMPANY_PO_ENTITY'),
            "采购标的": [{"text": "差共模电感PCB,HVCMC电感板", "text_arr": ["差共模电感PCB", "HVCMC电感板"], "type": "text"}],
            "税率": "0.13",
            "收货地址": "某省某市某区某路 1 号 某某电子有限公司",
            "收货联系人": "张三 13800000000",
            "备注": "多型号采购"
        }
    }

    print("=" * 80)
    print("测试飞书数据解析和HTML生成")
    print("=" * 80)

    # 测试1：单个明细
    print("\n测试1：单个明细")
    output_dir = os.path.join(backend_path, 'output')
    os.makedirs(output_dir, exist_ok=True)

    html1 = generate_html(test_data_1, os.path.join(output_dir, 'po_test_single.html'))

    # 测试2：多个明细
    print("\n测试2：多个明细")
    html2 = generate_html(test_data_2, os.path.join(output_dir, 'po_test_multiple.html'))

    print("\n" + "=" * 80)
    print("✓ 测试完成！HTML文件已生成到 backend/output/")
    print("=" * 80)

    # 自动打开第一个测试文件
    import webbrowser
    webbrowser.open(os.path.join(output_dir, 'po_test_single.html'))
