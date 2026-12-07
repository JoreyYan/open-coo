#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
测试 WeasyPrint 生成采购订单 PDF
"""
from weasyprint import HTML
import os

# 获取当前脚本所在目录
backend_path = os.path.dirname(os.path.abspath(__file__))

# HTML 文件路径
html_file = os.path.join(backend_path, 'purchase_order_preview.html')

# 输出 PDF 文件路径
output_pdf = os.path.join(backend_path, 'output', 'purchase_order_preview.pdf')

# 确保输出目录存在
os.makedirs(os.path.dirname(output_pdf), exist_ok=True)

print(f"正在读取 HTML: {html_file}")
print(f"输出 PDF 到: {output_pdf}")

# 生成 PDF
HTML(filename=html_file).write_pdf(output_pdf)

print(f"✓ PDF 生成成功！")

# 自动打开 PDF
os.startfile(output_pdf)
