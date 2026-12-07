# ===== 新增：使用Jinja2模板生成PDF =====

import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
from weasyprint import HTML
from jinja2 import Environment, FileSystemLoader

# 创建Jinja2环境
templates_dir = os.path.join(backend_path, 'templates')
jinja_env = Environment(loader=FileSystemLoader(templates_dir))
jinja_env.globals.update(site_config.template_globals())


def extract_text_from_array(field_value):
    """从飞书数组字段提取文本"""
    if not field_value:
        return ""
    if isinstance(field_value, list):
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


def make_po_pdf_v2(record_data: dict) -> bytes:
    """
    使用Jinja2模板 + WeasyPrint生成采购订单PDF
    
    Args:
        record_data: 完整的飞书record数据（包含fields字典）
    
    Returns:
        bytes: PDF字节流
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
    
    # 供应商电话和收货人电话
    supplier_phone = ''
    receiver_phone = ''
    if receiver_contact:
        parts = receiver_contact.split()
        if len(parts) >= 2:
            receiver_phone = parts[1]
    
    # 采购日期
    purchase_date = datetime.now().strftime('%Y/%m/%d')
    
    # 处理明细行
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
    
    # 确定行数
    max_rows = max(len(model_list), len(item_list), len(quantity_list), len(price_list))
    
    # 构建明细行
    details = []
    total_amount = 0.0
    
    for i in range(max_rows):
        model = model_list[i] if i < len(model_list) else ''
        item = item_list[i] if i < len(item_list) else ''
        quantity = quantity_list[i] if i < len(quantity_list) else '1'
        price = price_list[i] if i < len(price_list) else '0'
        
        # 合并描述
        description = item
        if extra_desc and i == 0:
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
            'code': model,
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
    
    # 计算空行数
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
    
    # 加载模板并渲染
    template = jinja_env.get_template('purchase_order_v2.html')
    html_content = template.render(**template_data)
    
    # 生成PDF
    pdf_bytes = HTML(string=html_content, base_url=backend_path).write_pdf()
    
    return pdf_bytes

