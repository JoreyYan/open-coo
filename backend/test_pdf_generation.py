#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""测试PDF生成"""
import os
from pathlib import Path
from generate_po_pdf_table import generate_po_pdf

# 测试数据
test_data = {
    "data": {
        "record": {
            "fields": {
                "交易币种": "CNY",
                "付款状态": "已付款",
                "付款方式": ["optVaoGVIH"],
                "供应商": [{"text": "湖南卓胜科技电路板有限公司", "type": "text"}],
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
                "采购主体": "陕西示例科技科技有限公司",
                "采购标的": [{"text": "差共模电感PCB,HVCMC电感板", "type": "text"}],
                "税率": 0.13,
                "收货地址": "江苏省徐州市经济技术开发区荆山路40号科技创业园B区C7栋 徐州恒通电子有限公司",
                "收货联系人": "张三 13800000000",
                "备注": "多型号采购",
                "额外描述": "smt"
            }
        }
    }
}

backend_path = Path(__file__).parent

try:
    pdf_bytes = generate_po_pdf(test_data, backend_path)
    output_file = backend_path / 'output' / 'test_po.pdf'
    output_file.parent.mkdir(exist_ok=True)

    with open(output_file, 'wb') as f:
        f.write(pdf_bytes)

    print(f"✓ PDF generated: {output_file}")
    print(f"  Size: {len(pdf_bytes)} bytes")
except Exception as e:
    print(f"✗ Error: {e}")
    import traceback
    traceback.print_exc()
