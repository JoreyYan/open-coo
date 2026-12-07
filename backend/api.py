"""Flask Web API for SOAI
提供 HTTP 接口供前端调用，桥接 Next.js 前端和 Python 优化引擎。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import sys
import os
import re
import json
import threading
import time
import secrets
import string
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional, List
from flask import Flask, request, jsonify, send_file, Response
from flask_cors import CORS
import llm  # 大模型统一走 DeepSeek(llm.py)
from dotenv import load_dotenv
from PIL import Image
import io
import zipfile
import tempfile
import requests
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.units import mm
from io import BytesIO
from jinja2 import Environment, FileSystemLoader
try:
    from weasyprint import HTML as WeasyHTML
    WEASYPRINT_AVAILABLE = True
except (ImportError, OSError):
    WEASYPRINT_AVAILABLE = False

# 加载环境变量
load_dotenv()

# 添加路径
backend_path = Path(__file__).parent
sys.path.insert(0, str(backend_path))

from infrastructure.supabase_client import SupabaseManager


# 设计工具(/ai)和它的设计引擎不在开源范围,没装时相关接口不注册,见 design_optional.py
from design_optional import optional as _design_optional

terminal_config_bp = terminal_templates_bp = hg_calc_bp = None
from services.auth_service import AuthService, refresh_token_shape
from services.usage_limits import UsageLimitsService
from services.favorites import FavoritesService
from services.session_service import SessionService
from services.feedback_service import FeedbackService
from middleware.auth_middleware import require_auth, optional_auth
from master_data import reads_table, writes_tables
from ai_prompts_api import ai_prompts_bp, get_cached_system_prompt
with _design_optional:
    from terminal_config_api import terminal_config_bp
with _design_optional:
    from terminal_templates_api import terminal_templates_bp
with _design_optional:
    from hg_calc_api import hg_calc_bp
from n_calc_api import n_calc_bp
from outbound_api import outbound_bp
from invoice_api import invoice_bp
from invoice_claim_api import claim_bp
from inbound_api import inbound_bp
from test_sync_api import test_sync_bp
from order_api import order_bp
from delivery_plan_api import delivery_bp
from bom_binding_api import bom_bp
from production_sync import production_sync_bp
from production_export import production_export_bp
from po_batch_api import po_batch_bp
from customer_recon_api import customer_recon_bp
from ng_stock_api import ng_stock_bp
from rd_progress_api import rd_progress_bp
from ai_access_api import ai_access_bp
from feishu_doc_writer import feishu_doc_bp
from core_trace_api import core_trace_bp
from deployment_config import deployment_bp
from loadtest_api import loadtest_bp
from test_ingest_api import test_ingest_bp
from dashboard_api import dashboard_bp
from supplier_portal_api import supplier_bp
from supplier_production_api import supplier_prod_bp

# 添加 core 路径以导入端子计算函数
core_path = backend_path / 'core'
if str(core_path) not in sys.path:
    sys.path.insert(0, str(core_path))

# 设计工具的接口(优化、对话、会话、收藏、分享、团购),从本文件搬出,见 design_api.py
design_bp = None
with _design_optional:
    from design_api import design_bp
DESIGN_ENGINE = _design_optional.available
import numpy as np

# 创建 Flask 应用
app = Flask(__name__)

# 初始化 Jinja2 环境用于 PDF 模板
templates_dir = backend_path / 'templates'
jinja_env = Environment(loader=FileSystemLoader(str(templates_dir)))
jinja_env.globals.update(site_config.template_globals())

# 配置 CORS - 支持本地开发和生产环境
# 从环境变量读取允许的域名（用逗号分隔）
allowed_origins = site_config.get('ALLOWED_ORIGINS')
origins_list = [origin.strip() for origin in allowed_origins.split(',')]

CORS(app, resources={
    r"/api/*": {
        "origins": origins_list,
        "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        "allow_headers": ["Content-Type", "Authorization"],
        "expose_headers": ["Content-Type", "X-Auth-Gate"],
        "supports_credentials": True
    }
})

# 总闸:默认要身份,公开的接口写在 auth_gate.PUBLIC 里。必须挂在所有蓝图之前说明白 ——
# 新加的接口不用记得加校验,忘了也是关着的。档位见环境变量 AUTH_GATE(当前默认只记录不拦截)。
import auth_gate
auth_gate.install(app)

# 注册 AI Prompts Blueprint
app.register_blueprint(ai_prompts_bp)

# 注册设计工具 Blueprint
if design_bp is not None:
    app.register_blueprint(design_bp)

# 注册 Terminal Configuration Blueprint
if terminal_config_bp is not None:
    app.register_blueprint(terminal_config_bp)

# 注册 Terminal Templates Blueprint
if terminal_templates_bp is not None:
    app.register_blueprint(terminal_templates_bp)

# 注册气隙计算 Blueprint
if hg_calc_bp is not None:
    app.register_blueprint(hg_calc_bp)

# 注册 N 值计算记录 Blueprint
app.register_blueprint(n_calc_bp)

# 注册出库申请 Blueprint
app.register_blueprint(outbound_bp)

# 注册 INVOICE/PL Blueprint
app.register_blueprint(invoice_bp)
app.register_blueprint(claim_bp)

# 注册入库申请 Blueprint
app.register_blueprint(inbound_bp)

# 注册测试数据同步 Blueprint
app.register_blueprint(test_sync_bp)

# 注册订单 Blueprint
app.register_blueprint(order_bp)

# 注册交付计划 Blueprint
app.register_blueprint(delivery_bp)
# 客户 Forecast → 物料需求与采购建议(不改 /planning 的结果,每日派工靠它)
from forecast_api import forecast_bp
app.register_blueprint(forecast_bp)

# 注册 BOM 位置绑定 Blueprint
app.register_blueprint(bom_bp)
app.register_blueprint(production_sync_bp)
app.register_blueprint(production_export_bp)
app.register_blueprint(po_batch_bp)
app.register_blueprint(customer_recon_bp)
app.register_blueprint(ng_stock_bp)
app.register_blueprint(rd_progress_bp)
app.register_blueprint(ai_access_bp)
app.register_blueprint(feishu_doc_bp)
app.register_blueprint(core_trace_bp)
app.register_blueprint(deployment_bp)
app.register_blueprint(loadtest_bp)
from pdtest_api import pdtest_bp
app.register_blueprint(pdtest_bp)
from pd_recipes_api import pd_recipes_bp
app.register_blueprint(pd_recipes_bp)
# 工位测试记录直推(autotest 1.7.5 新成品码,不经飞书)→ test_records
app.register_blueprint(test_ingest_bp)
# ERP 每日看板（产线良率/订单/交付/出货汇总 + AI 日报）
app.register_blueprint(dashboard_bp)

# 委外(代工厂)对账：发料/回冲/结存/还能做几套
from subcontract_api import subcontract_bp
app.register_blueprint(subcontract_bp)

# 供应商门户：账号/未完结订单/发货申报ASN/外箱标签
app.register_blueprint(supplier_bp)
app.register_blueprint(supplier_prod_bp)

# 技术文档中心：承认书/图纸/UL/绿料 提交与完整度
from tech_docs_api import techdocs_bp
app.register_blueprint(techdocs_bp)
from subitem_ai_api import subitem_ai_bp
app.register_blueprint(subitem_ai_bp)

# 项目管理：料号阶段状态机(立项研发→DVT→量产)+门禁+订单金额闸门
from project_api import project_bp
app.register_blueprint(project_bp)

from rd_purchase_api import rd_purchase_bp
app.register_blueprint(rd_purchase_bp)
from po_prices_api import po_prices_bp
app.register_blueprint(po_prices_bp)

# 委外生成单 + 批次条码:一张委外单一批成品条码,代次统一发放、只增不减
from ww_order_api import ww_order_bp
app.register_blueprint(ww_order_bp)
from ww_kitting_api import ww_kitting_bp
app.register_blueprint(ww_kitting_bp)
# 成品码公开查询:二维码 /t/<码> 页面用,只读、不设访问限制
from unit_trace_api import unit_trace_bp
app.register_blueprint(unit_trace_bp)

# 长期品质目标:一个目标=一个改进项目,立项即自动建飞书文档并发品质群
from quality_goal_api import qgoal_bp
app.register_blueprint(qgoal_bp)

# 采购镜像同步(飞书→Supabase 双维护)
from po_sync import posync_bp
app.register_blueprint(posync_bp)

# 供应商主数据(对账基础:付款方式/月结天数)
from supplier_master_api import supmaster_bp
app.register_blueprint(supmaster_bp)

# 供应商对账(物料确认+财务结算)
from supplier_recon_api import suprecon_bp
app.register_blueprint(suprecon_bp)

# 角色权限：admin/采购/品质/研发,权限管理页维护
from role_api import role_bp
app.register_blueprint(role_bp)

# IQC来料检验 + 品质异常
from iqc_api import iqc_bp
app.register_blueprint(iqc_bp)
from full_inspection_api import full_inspection_bp
app.register_blueprint(full_inspection_bp)
from ai_image_api import ai_image_bp
app.register_blueprint(ai_image_bp)
from erp_catalog_api import erp_catalog_bp
app.register_blueprint(erp_catalog_bp)
from erp_write_api import erp_write_bp
app.register_blueprint(erp_write_bp)
from ai_files_api import ai_files_bp
app.register_blueprint(ai_files_bp)
from quality_revision import quality_revision_bp
app.register_blueprint(quality_revision_bp)
from inv_ledger_api import inv_bp
app.register_blueprint(inv_bp)
from master_data import master_bp
app.register_blueprint(master_bp)
from md_write_api import md_write_bp   # 主数据维护:客户/地址/出货主体/产品/供应商/子件(W1)
app.register_blueprint(md_write_bp)
import erp_local                        # 出货链 8 张表存 Supabase(W2-2);ERP_TABLES_WRITE 不设时什么都不装
erp_local.install()
app.register_blueprint(erp_local.erp_local_bp)
from material_codes_api import material_codes_bp   # 新料号(8 位)↔ ZB 对照:新号为主显示,ZB 照旧做关联键
app.register_blueprint(material_codes_bp)
from harness_api import harness_bp   # 工作提示 harness:每天派工到采购/品质,发主群 @ 到人
app.register_blueprint(harness_bp)
from quality_patrol_api import patrol_bp   # 数据巡航:每天把产线数据过一遍,品质签核
app.register_blueprint(patrol_bp)
from quality_plan_sheet import plan_bp     # 品质部工作计划表(飞书电子表格)·ERP 联动
app.register_blueprint(plan_bp)
from quality_issue_doc import qidoc_bp     # 品质议题:开单即建固定格式文档并发群
app.register_blueprint(qidoc_bp)
from ar_receipt_api import ar_bp           # 回款登记与确认(财务侧,补上「实收」那一半)
app.register_blueprint(ar_bp)
# 采购草稿(Supabase独立存储,审批通过才落飞书采购表)
from po_draft_api import podraft_bp
app.register_blueprint(podraft_bp)
from bom_library_api import library_bp
app.register_blueprint(library_bp)

# ERP 侧边栏 AI 助手 soai:会话归属在这边判,对话转发给独立部署的 coo 服务
from assistant_api import assistant_bp
app.register_blueprint(assistant_bp)
# AI 私聊回执(只读,admin 闸门):机器人私下跟谁说了什么、对方回了没有
from coo_api import coo_bp
app.register_blueprint(coo_bp)
# 大飞周会主持台:结构化 Check 清单、多模型追问(DeepSeek/Claude/Gemini)、豆包语音播报、一键落账飞书与ERP
from meeting_host_api import meeting_host_bp
app.register_blueprint(meeting_host_bp)
from purchase_reconciliation_api import purchase_reconciliation_bp
app.register_blueprint(purchase_reconciliation_bp)


# ── 内部数据修正（录入错误订正用;与其余ERP端点同为内网开放口径）──

@app.route('/api/erp/admin/create-sheet', methods=['POST'])
def admin_create_sheet():
    """建飞书电子表格并写入内容(IQC模板等)。body: {title, values: [[...]], share: tenant_editable}"""
    d = request.get_json() or {}
    title = str(d.get('title') or '未命名表格')
    values = d.get('values') or []
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    H = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json; charset=utf-8'}
    try:
        r = requests.post('https://open.feishu.cn/open-apis/sheets/v3/spreadsheets',
                          headers=H, json={'title': title}, timeout=30).json()
        if r.get('code') != 0:
            return jsonify({'success': False, 'error': f"建表失败: {r.get('msg')}"}), 500
        sp = (r.get('data') or {}).get('spreadsheet') or {}
        st = sp.get('spreadsheet_token')
        url = sp.get('url')
        q = requests.get(f'https://open.feishu.cn/open-apis/sheets/v3/spreadsheets/{st}/sheets/query',
                         headers=H, timeout=30).json()
        sid = (((q.get('data') or {}).get('sheets') or [{}])[0]).get('sheet_id')
        if values and sid:
            rows = len(values)
            cols = max(len(v) for v in values)
            def col_letter(n):
                s = ''
                while n > 0:
                    n, rem = divmod(n - 1, 26)
                    s = chr(65 + rem) + s
                return s
            w = requests.put(f'https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{st}/values',
                             headers=H, json={'valueRange': {
                                 'range': f'{sid}!A1:{col_letter(cols)}{rows}',
                                 'values': [v + [''] * (cols - len(v)) for v in values]}},
                             timeout=30).json()
            if w.get('code') != 0:
                return jsonify({'success': False, 'error': f"写入失败: {w.get('msg')}",
                                'url': url}), 500
        share = d.get('share') or 'tenant_editable'
        try:
            requests.patch(f'https://open.feishu.cn/open-apis/drive/v1/permissions/{st}/public?type=sheet',
                           headers=H, json={'link_share_entity': share}, timeout=15)
        except Exception:
            pass
        return jsonify({'success': True, 'url': url, 'spreadsheet_token': st, 'sheet_id': sid})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/admin/write-sheet', methods=['POST'])
def admin_write_sheet():
    """改写已有飞书电子表格内容。body: {spreadsheet_token, sheet_id, values, start_cell='A1'}"""
    d = request.get_json() or {}
    st, sid = d.get('spreadsheet_token'), d.get('sheet_id')
    values = d.get('values') or []
    if not st or not sid or not values:
        return jsonify({'success': False, 'error': '缺少 spreadsheet_token/sheet_id/values'}), 400
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    H = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json; charset=utf-8'}
    try:
        rows = len(values)
        cols = max(len(v) for v in values)
        def col_letter(n):
            s = ''
            while n > 0:
                n, rem = divmod(n - 1, 26)
                s = chr(65 + rem) + s
            return s
        w = requests.put(f'https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{st}/values',
                         headers=H, json={'valueRange': {
                             'range': f'{sid}!A1:{col_letter(cols)}{rows}',
                             'values': [v + [''] * (cols - len(v)) for v in values]}},
                         timeout=30).json()
        if w.get('code') != 0:
            return jsonify({'success': False, 'error': f"写入失败: {w.get('msg')}"}), 500
        return jsonify({'success': True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/admin/create-doc', methods=['POST'])
def admin_create_doc():
    """建飞书文档(占位/说明用)。body: {title, share}"""
    d = request.get_json() or {}
    title = str(d.get('title') or '未命名文档')
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    H = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json; charset=utf-8'}
    try:
        r = requests.post('https://open.feishu.cn/open-apis/docx/v1/documents',
                          headers=H, json={'title': title}, timeout=30).json()
        if r.get('code') != 0:
            return jsonify({'success': False, 'error': f"建文档失败: {r.get('msg')}"}), 500
        doc = (r.get('data') or {}).get('document') or {}
        did = doc.get('document_id')
        url = f'https://{site_config.get("FEISHU_DOC_HOST")}/docx/{did}'
        try:
            requests.patch(f'https://open.feishu.cn/open-apis/drive/v1/permissions/{did}/public?type=docx',
                           headers=H, json={'link_share_entity': d.get('share') or 'tenant_editable'},
                           timeout=15)
        except Exception:
            pass
        return jsonify({'success': True, 'url': url, 'document_id': did})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/admin/add-select-option', methods=['POST'])
def admin_add_select_option():
    """给单选字段加选项(如采购表收货联系人)。body: {table_id, field, option}"""
    d = request.get_json() or {}
    table_id = str(d.get('table_id') or '').strip()
    field = str(d.get('field') or '').strip()
    option = str(d.get('option') or '').strip()
    if not table_id or not field or not option:
        return jsonify({'success': False, 'error': '缺少 table_id/field/option'}), 400
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        fr = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{table_id}/fields',
            headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
        target = None
        for f in (fr.get('data') or {}).get('items') or []:
            if f.get('field_name') == field and f.get('type') in (3, 4):   # 单选/多选都支持
                target = f
                break
        if not target:
            return jsonify({'success': False, 'error': f'字段[{field}]不存在或不是选择类型'}), 404
        opts = (target.get('property') or {}).get('options') or []
        if option in [o.get('name') for o in opts]:
            return jsonify({'success': True, 'existed': True})
        pr = requests.put(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{table_id}/fields/{target["field_id"]}',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'field_name': field, 'type': target['type'],
                  'property': {'options': opts + [{'name': option}]}}, timeout=30).json()
        return jsonify({'success': pr.get('code') == 0, 'feishu_msg': pr.get('msg'),
                        'field_type': target['type']})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/admin/delete-record', methods=['POST'])
def admin_delete_record():
    """删除单条记录(数据修正用,如自动化重复建的执行行)。body: {table_id, record_id}"""
    d = request.get_json() or {}
    table_id = str(d.get('table_id') or '').strip()
    record_id = str(d.get('record_id') or '').strip()
    if not table_id or not record_id:
        return jsonify({'success': False, 'error': '缺少 table_id/record_id'}), 400
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        r = requests.delete(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{table_id}/records/{record_id}',
            headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
        return jsonify({'success': r.get('code') == 0, 'feishu_msg': r.get('msg')})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/procurement/approve-count', methods=['GET'])
def procurement_approve_count():
    """待审批草单数——导航采购系统/审批中心红色角标(search接口带filter,只取total,轻量)"""
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'count': 0}), 200
    try:
        r = requests.post(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records/search',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
            json={'filter': {'conjunction': 'and',
                             'conditions': [{'field_name': '草单状态', 'operator': 'is', 'value': ['待审批']}]},
                  'automatic_fields': False, 'page_size': 1}, timeout=15).json()
        total = ((r.get('data') or {}).get('total')) or 0
        return jsonify({'success': True, 'count': total})
    except Exception as e:
        return jsonify({'success': False, 'count': 0, 'error': str(e)}), 200


@app.route('/api/erp/procurement/select-options', methods=['GET'])
def procurement_select_options():
    """采购表选择类字段的实时选项(收货地址/收货联系人等,前端不再写死)。
    ?fields=收货地址,收货联系人 ;收货联系人自动兼容历史字段名 收获联系人,resolved 返回实际字段名"""
    wanted = [x.strip() for x in (request.args.get('fields') or '').split(',') if x.strip()]
    if not wanted:
        return jsonify({'success': False, 'error': '缺少 fields'}), 400
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        fr = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/fields',
            headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
        by_name = {f.get('field_name'): f for f in (fr.get('data') or {}).get('items') or []
                   if f.get('type') in (3, 4)}
        variants = {'收货联系人': ['收货联系人', '收获联系人'],
                    '收获联系人': ['收获联系人', '收货联系人']}
        options, resolved = {}, {}
        for w in wanted:
            target, real = None, w
            for cand in variants.get(w, [w]):
                if cand in by_name:
                    target, real = by_name[cand], cand
                    break
            resolved[w] = real
            options[w] = [o.get('name') for o in ((target or {}).get('property') or {}).get('options') or []
                          if o.get('name')] if target else []
        # debug=1: 返回全部字段的原始类型/属性,排查清洗问题用
        dbg = None
        if request.args.get('debug') == '1':
            all_defs = (fr.get('data') or {}).get('items') or []
            dbg = {f.get('field_name'): {'type': f.get('type'),
                                         'ui': (f.get('ui_type') or ''),
                                         'prop_keys': list((f.get('property') or {}).keys())}
                   for f in all_defs}
        return jsonify({'success': True, 'table_id': _PROCUREMENT_TABLE_ID,
                        'options': options, 'resolved': resolved, 'debug_types': dbg})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/admin/bot-chats', methods=['GET'])
def admin_bot_chats():
    """机器人所在的飞书群列表(拿chat_id配通知用,如 SUBITEM_NOTIFY_CHAT_ID)"""
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        r = requests.get('https://open.feishu.cn/open-apis/im/v1/chats?page_size=100',
                         headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
        if r.get('code') != 0:
            return jsonify({'success': False, 'error': r.get('msg')}), 500
        chats = [{'chat_id': c.get('chat_id'), 'name': c.get('name')}
                 for c in (r.get('data') or {}).get('items') or []]
        return jsonify({'success': True, 'chats': chats})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/admin/find-records', methods=['GET'])
def admin_find_records():
    """按字段内容找记录。query: table_id, field, contains"""
    table_id = request.args.get('table_id', '')
    field = request.args.get('field', '')
    contains = request.args.get('contains', '')
    if not table_id or not field:
        return jsonify({'success': False, 'error': '缺少 table_id/field'}), 400
    token = get_tenant_token()
    app_token = request.args.get('app_token') or _PROCUREMENT_APP_TOKEN   # 默认 ERP 库,可指定测试库等其它 base
    auto = request.args.get('auto') == '1'      # 带 created_time/last_modified_time(走 search 接口)
    out, page_token = [], None
    while True:
        params = {'page_size': 500}
        if page_token:
            params['page_token'] = page_token
        if auto:
            rr = requests.post(f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/search",
                               headers={'Authorization': f'Bearer {token}'}, params=params,
                               json={'automatic_fields': True}, timeout=30).json()
        else:
            rr = requests.get(f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records",
                              headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30).json()
        data = rr.get('data') or {}
        for rec in data.get('items') or []:
            v = extract_text_from_array(rec.get('fields', {}).get(field, ''))
            if contains in str(v):
                item = {'record_id': rec['record_id'], 'fields': rec.get('fields', {})}
                if auto:
                    item['created_time'] = rec.get('created_time')
                    item['last_modified_time'] = rec.get('last_modified_time')
                out.append(item)
        page_token = data.get('page_token')
        if not data.get('has_more'):
            break
    return jsonify({'success': True, 'items': out, 'count': len(out)})


@app.route('/api/erp/admin/feishu-call', methods=['POST'])
def admin_feishu_call():
    """通用飞书开放平台调用(排查/一次性操作用)。body:{method, path, json?, params?, timeout?}
    path 形如 /sheets/v3/spreadsheets。设了 ADMIN_KEY 环境变量时要求请求头 X-Admin-Key 匹配。"""
    key = os.getenv('ADMIN_KEY')
    if key and request.headers.get('X-Admin-Key') != key:
        return jsonify({'success': False, 'error': 'forbidden'}), 403
    d = request.get_json() or {}
    method = str(d.get('method') or 'GET').upper()
    path = str(d.get('path') or '')
    if not path.startswith('/'):
        return jsonify({'success': False, 'error': 'path 须以 / 开头'}), 400
    token = get_tenant_token()
    try:
        rr = requests.request(method, 'https://open.feishu.cn/open-apis' + path,
                              headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json; charset=utf-8'},
                              params=d.get('params'), json=d.get('json'), timeout=int(d.get('timeout') or 60))
        try:
            body = rr.json()
        except Exception:
            body = {'raw': rr.text[:2000]}
        return jsonify({'success': rr.status_code < 300 and body.get('code', 0) == 0, 'status': rr.status_code, 'body': body})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/admin/list-tables', methods=['GET'])
def admin_list_tables():
    """列出某个 base 的全部数据表(排查数据落在哪张表用)。query: app_token(默认 ERP 库)"""
    app_token = request.args.get('app_token') or _PROCUREMENT_APP_TOKEN
    token = get_tenant_token()
    out, page_token = [], None
    while True:
        params = {'page_size': 100}
        if page_token:
            params['page_token'] = page_token
        rr = requests.get(f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables",
                          headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30).json()
        data = rr.get('data') or {}
        out += [{'table_id': t.get('table_id'), 'name': t.get('name')} for t in data.get('items') or []]
        page_token = data.get('page_token')
        if not data.get('has_more'):
            break
    return jsonify({'success': True, 'app_token': app_token, 'tables': out, 'count': len(out)})


@app.route('/api/erp/admin/create-record', methods=['POST'])
def admin_create_record():
    """新建单条记录(历史平账等数据修正用)。body: {table_id, fields}"""
    d = request.get_json() or {}
    table_id, fields = d.get('table_id'), d.get('fields')
    if not table_id or not isinstance(fields, dict) or not fields:
        return jsonify({'success': False, 'error': '缺少 table_id/fields'}), 400
    token = get_tenant_token()
    rr = requests.post(f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{table_id}/records",
                       headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                       json={'fields': fields}, timeout=30).json()
    if rr.get('code') != 0:
        return jsonify({'success': False, 'error': rr.get('msg')}), 500
    return jsonify({'success': True,
                    'record_id': ((rr.get('data') or {}).get('record') or {}).get('record_id')})


@app.route('/api/erp/admin/update-record', methods=['POST'])
def admin_update_record():
    """修正单条记录字段。body: {table_id, record_id, fields}"""
    d = request.get_json() or {}
    table_id, record_id, fields = d.get('table_id'), d.get('record_id'), d.get('fields')
    if not table_id or not record_id or not isinstance(fields, dict) or not fields:
        return jsonify({'success': False, 'error': '缺少 table_id/record_id/fields'}), 400
    token = get_tenant_token()
    rr = requests.put(f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{table_id}/records/{record_id}",
                      headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                      json={'fields': fields}, timeout=30).json()
    if rr.get('code') != 0:
        return jsonify({'success': False, 'error': rr.get('msg')}), 500
    return jsonify({'success': True})


@app.route('/api/erp/dashboard/scheduler-status', methods=['GET'])
def _scheduler_status():
    """定时任务状态：下次运行时间 + 上次执行结果"""
    try:
        import scheduler
        return jsonify({'success': True, **scheduler.status()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# (设计工具的接口已搬到 design_api.py)


# ==================== 飞书集成辅助函数 ====================

def extract_text_from_array(field_value):
    """从飞书数组字段提取文本（通用辅助函数）"""
    if not field_value:
        return ""
    if isinstance(field_value, list):
        # 提取所有text字段，过滤掉逗号
        texts = []
        for item in field_value:
            if isinstance(item, dict):
                # 增强：支持 text, name, value, number (序列号专用)
                text = item.get('text') or item.get('name') or item.get('value') or item.get('number') or ''
                if text and text != ',':
                    texts.append(str(text))
            else:
                texts.append(str(item))
        return ', '.join(texts)
    return str(field_value)

def get_tenant_token():
    """获取飞书 tenant_access_token"""
    app_id = os.getenv('FEISHU_APP_ID')
    app_secret = os.getenv('FEISHU_APP_SECRET')

    if not app_id or not app_secret:
        print("❌ 未设置 FEISHU_APP_ID 或 FEISHU_APP_SECRET 环境变量")
        return None

    url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    headers = {"Content-Type": "application/json"}
    data = {
        "app_id": app_id,
        "app_secret": app_secret
    }

    try:
        response = requests.post(url, headers=headers, json=data)
        result = response.json()

        if result.get('code') == 0:
            return result.get('tenant_access_token')
        else:
            print(f"❌ 获取 token 失败: {result}")
            return None
    except Exception as e:
        print(f"❌ 获取 token 异常: {str(e)}")
        return None


def make_po_pdf(data: dict) -> bytes:
    """
    生成采购单 PDF（支持中文）

    data 示例:
    {
      "订单号": "68",
      "供应商": "某某电子有限公司",
      "采购员": "张三",
      "采购日期": "2025-11-05",
      "总金额(含税)": "84060",
      "备注": "按钮触发自动生成",
      "明细编码": "22KWE电源半成品",
      "明细描述": "客户磁芯模块（不需要代工厂预加工）",
      "数量": "200",
      "单价": "255.48",
      "金额(含税)": "51096"
    }
    """
    # 获取字体路径
    font_path = os.path.join(backend_path, 'fonts', 'NotoSansSC-Regular.ttf')

    # 注册中文字体
    if os.path.exists(font_path):
        try:
            pdfmetrics.registerFont(TTFont("CN", font_path))
            font_name = "CN"
        except Exception as e:
            print(f"⚠️ 字体注册失败，使用默认字体: {e}")
            font_name = "Helvetica"
    else:
        print(f"⚠️ 字体文件不存在: {font_path}")
        font_name = "Helvetica"

    buf = io.BytesIO()
    w, h = A4
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("采购单")

    # 标题
    c.setFont(font_name, 18)
    c.drawString(25*mm, (h - 25*mm), f"{site_config.get('COMPANY_PO_ENTITY')} - 采购单")

    # 基础信息区（左上）
    c.setFont(font_name, 11)
    top = h - 40*mm
    line_gap = 8*mm
    left = 25*mm
    c.drawString(left, top,              f"订单号：{data.get('订单号', '')}")
    c.drawString(left, top - line_gap,   f"供应商：{data.get('供应商', '')}")
    c.drawString(left, top - 2*line_gap, f"采购员：{data.get('采购员', '')}")
    c.drawString(left, top - 3*line_gap, f"采购日期：{data.get('采购日期', time.strftime('%Y-%m-%d'))}")
    c.drawString(left, top - 4*line_gap, f"币种：CNY")
    c.drawString(left, top - 5*line_gap, f"备注：{data.get('备注', '')}")

    # 明细表头
    table_left  = 20*mm
    table_right = w - 20*mm
    table_top   = top - 30*mm
    row_h = 10*mm
    col_x = [
        table_left,            # 编码
        table_left + 30*mm,    # 描述
        table_left + 95*mm,    # 数量
        table_left + 115*mm,   # 单价
        table_left + 135*mm,   # 金额(含税)
        table_right            # 右边界
    ]

    # 外框与表头
    c.rect(table_left, table_top - 4*row_h, table_right - table_left, 4*row_h)  # 简化：画 4 行框
    # 竖线
    for x in col_x:
        c.line(x, table_top, x, table_top - 4*row_h)
    # 横线
    for i in range(5):
        y = table_top - i*row_h
        c.line(table_left, y, table_right, y)

    # 表头文字
    headers = ["编码", "描述", "数量", "单价", "金额(含税)"]
    c.setFont(font_name, 11)
    for i, text in enumerate(headers):
        c.drawString(col_x[i] + 2*mm, table_top - 8, text)

    # 填一行明细
    c.setFont(font_name, 10)
    detail_y = table_top - row_h - 8
    c.drawString(col_x[0] + 2*mm, detail_y, data.get("明细编码", "22KWE电源半成品"))
    c.drawString(col_x[1] + 2*mm, detail_y, data.get("明细描述", "客户磁芯模块"))
    c.drawRightString(col_x[2+1] - 2*mm, detail_y, str(data.get("数量", "200")))
    c.drawRightString(col_x[3+1] - 2*mm, detail_y, str(data.get("单价", "255.48")))
    c.drawRightString(col_x[4+1] - 2*mm, detail_y, str(data.get("金额(含税)", "51096")))

    # 合计
    c.setFont(font_name, 12)
    c.drawRightString(table_right, table_top - 4*row_h - 8, f"合计：{data.get('总金额(含税)', '') or ''}")

    c.showPage()
    c.save()
    pdf_bytes = buf.getvalue()
    buf.close()
    return pdf_bytes




def extract_text_from_array(field_value):
    """从飞书数组字段提取文本"""
    if not field_value:
        return ""
    if isinstance(field_value, list):
        texts = []
        for item in field_value:
            if isinstance(item, dict):
                t = item.get('text', '')
                if t and t != ',':
                    texts.append(t)
            elif isinstance(item, str) and item and item != ',':
                texts.append(item)
        return ','.join(texts)
    return str(field_value)


def split_comma_separated(value):
    """分割逗号分隔的值"""
    if not value:
        return []
    return [v.strip() for v in str(value).split(',') if v.strip()]


def make_po_pdf_v2(record_data: dict, token: str = None) -> bytes:
    """
    使用ReportLab Table生成采购订单PDF（精确复制HTML模板布局）
    
    Args:
        record_data: 完整的飞书record数据（包含fields字典）
    
    Returns:
        bytes: PDF字节流
    """
    from generate_po_pdf_table import generate_po_pdf
    return generate_po_pdf(record_data, backend_path, token)





def upload_to_feishu(file_bytes: bytes, file_name: str, token: str, app_token: str, table_id: str) -> Optional[str]:
    """上传附件到多维表格并返回 file_token

    根据飞书官方文档，使用素材上传接口，通过指定 parent_type 和 extra 参数
    让上传的文件归属到指定的多维表格。

    Args:
        file_bytes: PDF文件字节流
        file_name: 文件名
        token: tenant_access_token
        app_token: 多维表格的 app_token
        table_id: 数据表的 table_id (此参数暂不使用，保留为了兼容性)

    Returns:
        file_token 或 None
    """
    # 使用素材上传接口，指定归属到 bitable
    # https://open.feishu.cn/document/server-docs/docs/drive-v1/media/overview
    url = "https://open.feishu.cn/open-apis/drive/v1/medias/upload_all"

    headers = {
        "Authorization": f"Bearer {token}"
    }

    # 构造 multipart/form-data
    # 关键：parent_type 指定为 bitable_file，parent_node 为 app_token
    # extra 参数必须包含 drive_route_token
    files = {
        'file': (file_name, io.BytesIO(file_bytes), 'application/pdf')
    }

    data = {
        'file_name': file_name,
        'parent_type': 'bitable_file',  # 指定文件归属到 bitable
        'parent_node': app_token,       # 多维表格的 app_token
        'size': str(len(file_bytes)),   # 文件大小（字节）
        'extra': json.dumps({"drive_route_token": app_token})  # 必需的路由参数
    }

    try:
        response = requests.post(url, headers=headers, files=files, data=data, timeout=30)

        # 先打印状态码和原始响应
        print(f"⬅️ 上传响应 HTTP Status: {response.status_code}")
        print(f"⬅️ 上传响应 Content-Type: {response.headers.get('Content-Type')}")
        print("=" * 80)
        print(f"⬅️ 上传响应原始内容:")
        print(response.text)
        print("=" * 80)

        # 尝试解析 JSON
        try:
            result = response.json()
            print(f"📥 Bitable 附件上传 API 解析后响应: {result}")
        except json.JSONDecodeError as je:
            print(f"❌ JSON 解析失败: {str(je)}")
            print(f"⚠️ 响应不是有效的 JSON 格式")
            return None

        if result.get('code') == 0:
            file_token = result.get('data', {}).get('file_token')
            print(f"✅ 文件上传成功，file_token: {file_token}")
            return file_token
        else:
            print(f"❌ 文件上传失败: {result}")
            return None
    except Exception as e:
        print(f"❌ 文件上传异常: {str(e)}")
        import traceback
        traceback.print_exc()
        return None


def get_record(app_token: str, table_id: str, record_id: str, token: str) -> dict:
    """获取飞书多维表格记录（用于验证记录是否存在）"""
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}"

    headers = {
        "Authorization": f"Bearer {token}"
    }

    try:
        response = requests.get(url, headers=headers, timeout=15)
        print(f"🔍 验证记录 - HTTP Status: {response.status_code}")
        print(f"🔍 验证记录 - Content-Type: {response.headers.get('Content-Type')}")
        print(f"🔍 验证记录 - 响应内容: {response.text}")

        if response.status_code == 200:
            result = response.json()
            return result
        else:
            print(f"⚠️ 获取记录失败: status {response.status_code}")
            return None
    except Exception as e:
        print(f"❌ 获取记录异常: {str(e)}")
        return None


def patch_record(app_token: str, table_id: str, record_id: str, fields: dict, token: str) -> bool:
    """更新飞书多维表格记录"""
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/{record_id}"

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=utf-8"
    }

    data = {
        "fields": fields
    }

    # 打印请求信息
    print("➡️ PUT URL:", url)
    print("➡️ PUT Body:", json.dumps(data, ensure_ascii=False))

    try:
        # 根据飞书 API 文档，更新记录应该使用 PUT 方法而不是 PATCH
        response = requests.put(url, headers=headers, json=data, timeout=15)

        # 打印响应基础信息
        print(f"⬅️ HTTP Status: {response.status_code}")
        print(f"⬅️ Content-Type: {response.headers.get('Content-Type')}")

        # 先打印完整原始响应
        print("=" * 80)
        print("⬅️ 完整原始响应内容:")
        print(response.text)
        print("=" * 80)

        # 尝试解析 JSON
        try:
            result = response.json()
            print(f"📥 更新记录 API 响应 (解析后): {result}")
        except json.JSONDecodeError as je:
            print(f"❌ JSON 解析失败: {str(je)}")
            print(f"⚠️ 这不是有效的 JSON 格式，可能是 HTML 或其他格式")
            return False

        if result.get('code') == 0:
            print(f"✅ 记录更新成功")
            return True
        else:
            print(f"❌ 记录更新失败: {result}")
            return False
    except Exception as e:
        print(f"❌ 记录更新异常: {str(e)}")
        import traceback
        traceback.print_exc()
        return False


# ==================== API 端点 ====================

@app.route('/api/health', methods=['GET'])
def health():
    """健康检查"""
    return jsonify({
        'status': 'ok',
        'message': 'SOAI Flask API is running',
        'version': '2.1'
    })


@app.route('/hooks/bitable-generate-pdf', methods=['POST'])
def feishu_webhook():
    """接收飞书多维表格的按钮请求，生成 PDF 并上传"""
    try:
        # 获取环境变量：PDF 字段名称
        pdf_field_name = os.getenv('FEISHU_PDF_FIELD_NAME')

        if not pdf_field_name:
            print("❌ 未设置 FEISHU_PDF_FIELD_NAME 环境变量")
            return jsonify({
                'success': False,
                'error': '服务器配置错误：未设置 PDF 字段名称'
            }), 500

        # 获取表单数据（飞书发送的是 x-www-form-urlencoded）
        form_data = request.form.to_dict()

        # 打印到控制台（Railway 日志可见）
        print("=" * 80)
        print("✅ 收到来自飞书的请求")
        print("=" * 80)
        for key, value in form_data.items():
            print(f"  {key} = {value}")
        print("=" * 80)
        print(f"📋 PDF 字段名称: {pdf_field_name}")

        # 提取必要的参数
        app_token = form_data.get('app_token')
        table_id = form_data.get('table_id')
        record_id = form_data.get('record_id')

        if not all([app_token, table_id, record_id]):
            return jsonify({
                'success': False,
                'error': '缺少必要参数: app_token, table_id, 或 record_id'
            }), 400

        # 1. 获取飞书 token
        print("🔑 获取飞书 tenant_access_token...")
        tenant_token = get_tenant_token()
        if not tenant_token:
            return jsonify({
                'success': False,
                'error': '无法获取飞书 API token'
            }), 500

        # 2. 获取完整的record数据（包含数组、嵌套结构）
        print("🔍 获取完整record数据...")
        record_data = get_record(app_token, table_id, record_id, tenant_token)
        if not record_data:
            return jsonify({
                'success': False,
                'error': f'无法获取记录数据: record_id={record_id}'
            }), 404

        print(f"📝 记录数据获取成功")

        # 3. 生成 PDF（使用Jinja2模板 + WeasyPrint）
        print("📄 生成采购单 PDF...")
        pdf_bytes = make_po_pdf_v2(record_data, tenant_token)
        order_no = record_data.get('fields', {}).get('订单号', record_id)
        file_name = f"采购单_{order_no}.pdf"

        # 4. 上传到多维表格（bitable 附件接口）
        print("☁️ 上传 PDF 到多维表格附件...")
        file_token = upload_to_feishu(pdf_bytes, file_name, tenant_token, app_token, table_id)
        if not file_token:
            return jsonify({
                'success': False,
                'error': 'PDF 上传失败'
            }), 500

        # 5. 验证记录是否存在
        print("🔍 验证记录是否存在...")
        existing_record = get_record(app_token, table_id, record_id, tenant_token)
        if not existing_record:
            return jsonify({
                'success': False,
                'error': f'记录不存在或无权限访问: record_id={record_id}'
            }), 404

        # 6. 更新多维表格记录，将 file_token 填入指定的 PDF 字段
        print(f"✏️ 更新多维表格记录，字段名：{pdf_field_name}...")
        # 根据飞书 API 文档，附件字段格式为：[{"file_token": "xxx"}]
        update_fields = {
            pdf_field_name: [{
                "file_token": file_token
            }]
        }

        success = patch_record(app_token, table_id, record_id, update_fields, tenant_token)
        if not success:
            return jsonify({
                'success': False,
                'error': '记录更新失败'
            }), 500

        # 返回成功响应
        print("=" * 80)
        print("🎉 PDF 生成并上传成功！")
        print("=" * 80)
        return jsonify({
            'success': True,
            'message': 'PDF 已生成并填入表格',
            'file_token': file_token,
            'file_name': file_name
        }), 200

    except Exception as e:
        print(f"❌ 处理飞书请求时出错: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e),
            'trace': traceback.format_exc()[-1500:]
        }), 500


@app.route('/api/erp/procurement/recent-records', methods=['GET'])
def get_procurement_records():
    """获取最近的采购记录（用于ERP前端展示）"""
    try:
        # 使用用户提供的采购表信息
        app_token = site_config.get('ERP_APP_TOKEN')
        table_id = site_config.get('PURCHASE_TABLE_ID')
        
        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

        # 拉取最近20条 (view_id 可选，默认全部)
        # 飞书 API 默认按创建时间正序，我们需要倒序，或者前端自己排。
        # 我们可以用 sort 参数: ["创建时间 DESC"] (前提是有这个字段)
        # 为保险起见，先拉回来再在内存里倒序
        
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records"
        params = {
            "page_size": 500 # 一次多拉一点，确保包含最新记录
        }
        
        resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params)
        res_json = resp.json()
        
        if res_json.get('code') != 0:
             return jsonify({'success': False, 'error': f"获取记录失败: {res_json.get('msg')}"}), 500

        records = res_json.get('data', {}).get('items') or []
        
        # 处理数据供前端展示
        processed_records = []
        for rec in records:
            fields = rec['fields']
            
            # 检查是否有采购单PDF
            has_pdf = False
            file_token = ""
            for key, val in fields.items():
                if "采购单" in key and isinstance(val, list) and len(val) > 0 and 'file_token' in val[0]:
                    has_pdf = True
                    file_token = val[0]['file_token']
                    break
            
            supplier = extract_text_from_array(fields.get('供应商', ''))
            item_desc = (extract_text_from_array(fields.get('采购标的', ''))
                         or extract_text_from_array(fields.get('型号规格', ''))
                         or extract_text_from_array(fields.get('额外描述', '')))
            order_no = fields.get('订单号', rec['record_id'])
            status = fields.get('付款状态', '未付款')

            # 草单相关字段（单选字段可能返回 dict）
            draft_status_raw = fields.get('草单状态', '')
            if isinstance(draft_status_raw, dict):
                draft_status = draft_status_raw.get('text', '')
            else:
                draft_status = str(draft_status_raw) if draft_status_raw else ''
            approval_comment = extract_text_from_array(fields.get('审批意见', ''))

            processed_records.append({
                'record_id': rec['record_id'],
                'order_no': str(order_no),
                'supplier': supplier,
                'item_desc': item_desc,
                'status': status,
                'has_pdf': has_pdf,
                'file_token': file_token,
                'draft_status': draft_status,
                'approval_comment': approval_comment,
                'qty': str(fields.get('数量', '')),
                'unit': str(fields.get('单位', '')),
                'price': str(fields.get('单价', '')),
            })
            
        # 按照订单号数字部分倒序排列（大的排前面）
        def try_int(val):
            try:
                import re
                match = re.match(r'^(\d+)', str(val))
                return int(match.group(1)) if match else 0
            except:
                return 0

        processed_records.sort(key=lambda x: try_int(x['order_no']), reverse=True)

        # 只取前30条返回，避免前端渲染压力，但来源是500条里挑最新的
        return jsonify({
            'success': True,
            'records': processed_records[:30],
            'app_token': app_token,
            'table_id': table_id
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/procurement/cancel-po', methods=['POST'])
def cancel_purchase_order():
    """撤销采购单:备注写 [已取消] 标记。所有计算(物料规划在途/特采/加工在途/入库可选单/催货表)
    统一按该标记排除。Body: {order_no, by(操作人), reason}"""
    data = request.get_json() or {}
    order_no = str(data.get('order_no') or '').strip()
    by = str(data.get('by') or '').strip() or '未知'
    reason = str(data.get('reason') or '').strip()
    if not order_no:
        return jsonify({'success': False, 'error': '缺少 order_no'}), 400
    # ERP 自建采购单(只在 Supabase):标 cancelled 即可,读方拿到的伪装记录备注里会带
    # [已取消],物料规划在途/可入库清单/采购看板照原有规则自动跳过
    try:
        from rd_purchase_api import _sb as _rd_sb
        _rows = _rd_sb().table('erp_po').select('id,order_no,cancelled').eq('order_no', order_no).execute().data or []
        if _rows:
            if _rows[0].get('cancelled'):
                return jsonify({'success': False, 'error': f'{order_no} 已经撤销过了'}), 400
            _rd_sb().table('erp_po').update({'cancelled': True}).eq('id', _rows[0]['id']).execute()
            try:
                from infrastructure.supabase_client import SupabaseManager
                SupabaseManager().client.table('po_draft').update({'status': '已撤销'}).eq('order_no', order_no).execute()
            except Exception:
                pass
            return jsonify({'success': True, 'cancelled': 1, 'order_no': order_no, 'erp_po': True})
    except Exception:
        import traceback; traceback.print_exc()
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records"
        resp = requests.get(url, headers={"Authorization": f"Bearer {token}"},
                            params={"page_size": 500}, timeout=15).json()
        hits = []
        for rec in (resp.get('data') or {}).get('items') or []:
            if str(rec['fields'].get('订单号', '') or '').strip() == order_no:
                hits.append(rec)
        if not hits:
            return jsonify({'success': False, 'error': f'找不到订单号 {order_no}'}), 404
        ts = datetime.now().strftime('%Y-%m-%d %H:%M')
        done = 0
        for rec in hits:
            old = extract_text_from_array(rec['fields'].get('备注', ''))
            if '[已取消' in old:
                continue
            mark = f'[已取消 {by} {ts}' + (f' {reason}' if reason else '') + ']'
            r2 = requests.put(
                f"{url}/{rec['record_id']}",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
                json={"fields": {"备注": (mark + ' ' + old).strip()}}, timeout=15).json()
            if r2.get('code') == 0:
                done += 1
        if done == 0:
            return jsonify({'success': False, 'error': f'{order_no} 已是取消状态'}), 400
        from po_sync import kick; kick('cancel-po')
        # 同步审批中心:该单若来自网页审批(po_draft),状态翻成已撤销
        try:
            from infrastructure.supabase_client import SupabaseManager
            SupabaseManager().client.table('po_draft').update({'status': '已撤销'}) \
                .eq('order_no', order_no).execute()
        except Exception:
            pass
        return jsonify({'success': True, 'cancelled': done, 'order_no': order_no})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/procurement/generate-po', methods=['POST'])
def manual_generate_po():
    """手动触发生成采购单PDF"""
    try:
        data = request.get_json()
        record_id = data.get('record_id')
        app_token = data.get('app_token', site_config.get('ERP_APP_TOKEN'))
        table_id = data.get('table_id', site_config.get('PURCHASE_TABLE_ID'))
        
        if not record_id:
            return jsonify({'success': False, 'error': '缺少 record_id'}), 400
            
        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': 'Token 获取失败'}), 500
            
        # 1. 获取完整记录数据
        record_data = get_record(app_token, table_id, record_id, token)
        if not record_data:
            return jsonify({'success': False, 'error': '记录不存在'}), 404
            
        # 2. 生成 PDF (复用现有逻辑)
        pdf_bytes = make_po_pdf_v2(record_data, token)
        order_no = record_data.get('fields', {}).get('订单号', record_id)
        file_name = f"采购单_{order_no}.pdf"
        
        # 3. 上传到飞书
        file_token = upload_to_feishu(pdf_bytes, file_name, token, app_token, table_id)
        if not file_token:
            return jsonify({'success': False, 'error': 'PDF 上传飞书失败'}), 500
            
        # 4. 回填到表格 (尝试写入 "采购单" 列)
        # 获取环境变量或默认字段名
        pdf_field_name = os.getenv('FEISHU_PDF_FIELD_NAME', '采购单')
        
        update_fields = {
            pdf_field_name: [{"file_token": file_token}]
        }
        
        patch_record(app_token, table_id, record_id, update_fields, token)
        
        return jsonify({
            'success': True,
            'message': 'PDF 生成并回传成功',
            'file_token': file_token
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ── 采购请购草单 + 审批 ────────────────────────────────────────────

_PROCUREMENT_APP_TOKEN = site_config.get('ERP_APP_TOKEN')
_PROCUREMENT_TABLE_ID  = site_config.get('PURCHASE_TABLE_ID')


@app.route('/api/erp/procurement/suppliers', methods=['GET'])
def procurement_suppliers():
    """供应商选择器:名称+类别+record_id(采购表供应商是link字段,写入需record_id)"""
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{site_config.get('SUPPLIER_TABLE_ID')}/records"
        items, page = [], None
        while True:
            params = {'page_size': 500}
            if page:
                params['page_token'] = page
            r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params, timeout=30).json()
            data = r.get('data') or {}
            for rec in data.get('items') or []:
                f = rec.get('fields') or {}
                name = (extract_text_from_array(f.get('供应商厂家', '')) or
                        extract_text_from_array(f.get('供应商厂家名称', '')) or
                        extract_text_from_array(f.get('名称', '')))
                if not name:
                    continue
                items.append({'record_id': rec['record_id'], 'name': name,
                              'category': extract_text_from_array(f.get('供应商类别', '')),
                              'contact': extract_text_from_array(f.get('联系人', ''))})
            page = data.get('page_token')
            if not data.get('has_more'):
                break
        # 代码/电话/付款方式在飞书供应商表上,这里不再逐字段猜名字——
        # supplier_profile 是它的镜像(110家已同步),下单页选完供应商直接带出
        try:
            from infrastructure.supabase_client import SupabaseManager
            _prof = {r['feishu_record_id']: r for r in
                     (SupabaseManager().client.table('supplier_profile')
                      .select('feishu_record_id,code,phone,contact,payment_method')
                      .execute().data or [])}
            for it in items:
                pr = _prof.get(it['record_id']) or {}
                it['code'] = pr.get('code') or ''
                it['phone'] = pr.get('phone') or ''
                it['payment_method'] = pr.get('payment_method') or ''
                it['contact'] = it.get('contact') or pr.get('contact') or ''
        except Exception:
            import traceback; traceback.print_exc()
        from master_data import disabled_ids, SUPPLIER
        off = disabled_ids(SUPPLIER)        # ERP 里停用的供应商:下单、请购选不到
        items = [it for it in items if it['record_id'] not in off]
        items.sort(key=lambda x: x['name'])
        return jsonify({'success': True, 'items': items})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/procurement/draft', methods=['POST'])
def procurement_draft():
    """创建或更新采购请购草单"""
    try:
        data = request.get_json()
        record_id = data.get('record_id')

        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

        fields = {}
        field_map = {
            '采购标的': '采购标的',
            '供应商': '供应商',
            '数量': '数量',
            '单价': '单价',
            '单位': '单位',
            '请购人文字': '额外描述',  # 请购人姓名存至额外描述（User字段需open_id，前端无法写入）
            '服务项目': '服务项目',
            '备注': '备注',
            '采购目的': '采购目的',
            '采购主体': '采购主体',
            '税率': '税率',
            '金额(含税)': '金额(含税)',
            '交易币种': '交易币种',
            '收货地址': '收货地址',
            # 收货联系人有历史字段名变体,前端按 select-options 返回的 resolved 实名提交
            '收货联系人': '收货联系人',
            '收获联系人': '收获联系人',
        }
        for key, bitable_key in field_map.items():
            if key in data and data[key]:
                fields[bitable_key] = data[key]

        # 供应商是link字段:前端传record_id列表直接用;传文本则按名称解析成link,解析不到就并进备注
        sup_v = fields.get('供应商')
        if isinstance(sup_v, str) and sup_v.strip():
            rid = None
            try:
                r = requests.get(
                    f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{site_config.get('SUPPLIER_TABLE_ID')}/records",
                    headers={"Authorization": f"Bearer {token}"}, params={'page_size': 500}, timeout=30).json()
                _needle = re.sub(r'\s+', '', sup_v).lower()
                for rec in (r.get('data') or {}).get('items') or []:
                    nm = (extract_text_from_array(rec['fields'].get('供应商厂家', '')) or
                          extract_text_from_array(rec['fields'].get('供应商厂家名称', '')))
                    nn = re.sub(r'\s+', '', nm).lower()
                    if nn and (_needle in nn or nn in _needle):
                        rid = rec['record_id']
                        break
            except Exception:
                pass
            if rid:
                fields['供应商'] = [rid]
            else:
                fields.pop('供应商', None)
                fields['备注'] = (f"供应商(待关联): {sup_v} " + str(fields.get('备注') or '')).strip()

        # 数字字段统一转数值:飞书Number字段收字符串会 NumberFieldConvFail
        # 按字段元数据自动识别(type=2),清洗 ¥/逗号,带%的按百分比换算(如税率13%→0.13)
        _clean_err = None
        try:
            fmeta = requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/fields',
                headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
            fdefs = {f.get('field_name'): f
                     for f in (fmeta.get('data') or {}).get('items') or []}
            # 不可写字段(公式/引用/系统字段,如交易币种是公式):直接丢弃,写它们飞书也报Permission denied
            for k in list(fields.keys()):
                t = (fdefs.get(k) or {}).get('type')
                if t in (19, 20, 1001, 1002, 1003, 1004, 1005):
                    fields.pop(k, None)
            for k, v in list(fields.items()):
                if (fdefs.get(k) or {}).get('type') == 2 and isinstance(v, str):
                    s = v.replace('¥', '').replace(',', '').replace('，', '').strip()
                    pct = s.endswith('%')
                    if pct:
                        s = s[:-1].strip()
                    try:
                        num = float(s)
                        fields[k] = num / 100 if pct else num
                    except ValueError:
                        fields.pop(k, None)   # 转不动就不写,避免整单失败
            # link字段通用解析:传文本→按被链接表主字段匹配record_id(如 采购标的→子件建档,服务项目→产品表)
            # 解析不到的并进备注,不让整单失败(LinkFieldConvFail)
            for k, v in list(fields.items()):
                fdef = fdefs.get(k) or {}
                if fdef.get('type') != 18 or not isinstance(v, str) or not v.strip():
                    continue
                lt = (fdef.get('property') or {}).get('table_id')
                if not lt:
                    continue
                rid = None
                try:
                    lf = requests.get(
                        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{lt}/fields',
                        headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
                    prim = next((x.get('field_name') for x in (lf.get('data') or {}).get('items') or []
                                 if x.get('is_primary')), None)
                    recs = requests.get(
                        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{lt}/records',
                        headers={'Authorization': f'Bearer {token}'}, params={'page_size': 500}, timeout=60).json()
                    needle = re.sub(r'\s+', '', v).lower()
                    best = None
                    for rec in (recs.get('data') or {}).get('items') or []:
                        nm = extract_text_from_array(rec['fields'].get(prim, '')) if prim else ''
                        nn = re.sub(r'\s+', '', nm).lower()
                        if not nn:
                            continue
                        if nn == needle:
                            best = rec['record_id']
                            break
                        if best is None and (needle in nn or nn in needle):
                            best = rec['record_id']
                    rid = best
                except Exception:
                    pass
                if rid:
                    fields[k] = [rid]
                else:
                    fields.pop(k, None)
                    fields['备注'] = (f'{k}(待关联): {v} ' + str(fields.get('备注') or '')).strip()
            # 单选/多选字段:值必须是已有选项,否则飞书报 Permission denied(迷之错误码)
            # 先精确后模糊匹配选项;匹配不到挪备注,不让整单失败
            for k, v in list(fields.items()):
                fdef = fdefs.get(k) or {}
                if fdef.get('type') not in (3, 4) or not isinstance(v, str) or not v.strip():
                    continue
                opts = [o.get('name') for o in (fdef.get('property') or {}).get('options') or []
                        if o.get('name')]
                is_multi = fdef.get('type') == 4   # 多选必须传数组,传字符串报Permission denied
                if v in opts:
                    if is_multi:
                        fields[k] = [v]
                    continue
                nv = re.sub(r'\s+', '', v).lower()
                hit = next((o for o in opts if re.sub(r'\s+', '', o).lower() == nv), None) or \
                    next((o for o in opts if nv in re.sub(r'\s+', '', o).lower()
                          or re.sub(r'\s+', '', o).lower() in nv), None)
                if hit:
                    fields[k] = [hit] if is_multi else hit
                else:
                    fields.pop(k, None)
                    fields['备注'] = (f'{k}(非选项): {v} ' + str(fields.get('备注') or '')).strip()
        except Exception:
            import traceback
            _clean_err = traceback.format_exc()
            traceback.print_exc()

        # 草单状态始终设为"草稿"
        fields['草单状态'] = '草稿'

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8"
        }

        if record_id:
            # 更新已有记录
            url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records/{record_id}"
            resp = requests.put(url, headers=headers, json={"fields": fields}, timeout=15)
            result = resp.json()
            if result.get('code') != 0:
                return jsonify({'success': False, 'error': f"更新失败: {result.get('msg')}"}), 500
            return jsonify({'success': True, 'record_id': record_id, 'message': '草稿已更新'})
        else:
            # 创建新记录
            url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records"
            resp = requests.post(url, headers=headers, json={"fields": fields}, timeout=15)
            result = resp.json()
            if result.get('code') != 0:
                return jsonify({'success': False, 'error': f"创建失败: {result.get('msg')}",
                                'debug_fields': {k: (v if not isinstance(v, str) or len(v) < 40 else v[:40])
                                                 for k, v in fields.items()},
                                'clean_error': _clean_err,
                                'feishu_code': result.get('code')}), 500
            new_id = result.get('data', {}).get('record', {}).get('record_id')
            from po_sync import kick; kick('draft-create')
            return jsonify({'success': True, 'record_id': new_id, 'message': '草稿已创建'})

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _dfmea_first_order_gate(hit_zbs, zb2prod):
    """第一次给代工厂下「组合加工」单之前,该产品必须先有 DFMEA。

    只卡**第一次**:该加工件已经有采购历史就放行——在产料号照常下单不受影响。
    判不出来的一律放行(分类不是组合加工、没挂关联产品、查库失败):
    门禁自身的不确定不该挡住生产。返回 (allowed, err)。
    """
    try:
        from infrastructure.supabase_client import SupabaseManager
        sb = SupabaseManager().client
        zbs = list({z for z in hit_zbs.values() if z})
        if not zbs:
            return True, ''
        cats = {r['zb_code']: (r.get('category') or '')
                for r in (sb.table('subitem_profile').select('zb_code,category')
                          .in_('zb_code', zbs).execute().data or [])}
        comb = [z for z in zbs if cats.get(z) == '组合加工']
        if not comb:
            return True, ''
        bought = set()          # 买过的就不是第一次
        for t in ('purchase_order_item', 'erp_po_item'):
            try:
                for r in (sb.table(t).select('zb_code').in_('zb_code', comb).execute().data or []):
                    if r.get('zb_code'):
                        bought.add(r['zb_code'])
            except Exception:
                pass
        first = [z for z in comb if z not in bought]
        if not first:
            return True, ''
        prods = {zb2prod.get(z, '') for z in first}
        prods.discard('')
        if not prods:
            return True, ''     # 加工件没挂关联产品,判不了归属,放行
        have = {r['owner_key'] for r in (sb.table('tech_doc')
                .select('owner_key').eq('owner_type', 'product')
                .eq('doc_type', 'DFMEA').eq('status', '有效')
                .in_('owner_key', list(prods)).execute().data or [])}
        lack = sorted(prods - have)
        if lack:
            return False, ('第一次给代工厂下组合加工单之前,必须先有 DFMEA。缺 DFMEA 的产品: '
                           + '、'.join(lack) +
                           '。请先到[技术文档中心]以该产品为归属提交 DFMEA;'
                           '此闸门只卡第一次,已有采购记录的加工件不受影响。')
        return True, ''
    except Exception:
        import traceback; traceback.print_exc()
        return True, ''


def _po_subitem_gate(record_fields, token):
    """采购门禁:已有ZB料号但未通过承认审批的子件,不得下采购单。
    - 采购标的文本按逗号拆开,逐个与子件建档[产品名称]精确匹配;匹配不到的(服务/资产)放行
    - 供应商命中白名单(组装厂,PO_GATE_SUPPLIER_WHITELIST)整单豁免——组装厂不需要资料审批
    - 已通过 = 子件承认申请已批准(研发或量产均可) 或 BOM绑定里已承认
    返回 (allowed, error_msg)"""
    try:
        # 注意:组装厂白名单豁免**不能**放在这里。DFMEA 闸门要卡的正是代工厂这条路径,
        # 提前 return 就永远触发不到;豁免挪到 ZB 匹配之后、只豁免子件资料审批那一段。
        items_txt = extract_text_from_array(record_fields.get('采购标的', ''))
        names = [x.strip() for x in str(items_txt).split(',') if x.strip()]
        if not names:
            return True, ''
        def _norm(s):
            return re.sub(r'\s+', '', str(s)).lower()
        # 子件建档: 产品名称 → ZB
        name2zb = {}
        zb2prod = {}          # ZB → 关联产品(DFMEA 挂在产品上,靠它定归属)
        page = None
        while True:
            params = {'page_size': 500}
            if page:
                params['page_token'] = page
            lr = requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{site_config.get("SUBITEM_TABLE_ID")}/records',
                headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30).json()
            data = lr.get('data') or {}
            for r in data.get('items') or []:
                f = r.get('fields') or {}
                nm = extract_text_from_array(f.get('产品名称', '')).strip()
                zb = extract_text_from_array(f.get('物料编号', '')).strip()
                if nm and zb:
                    name2zb[_norm(nm)] = zb
                    name2zb[_norm(zb)] = zb   # 文本里直接写ZB码也认
                if zb:
                    _p = extract_text_from_array(
                        f.get('fldOARJkaw') or f.get('关联产品') or '').strip()
                    if _p:
                        zb2prod[zb] = _p
            page = data.get('page_token')
            if not data.get('has_more'):
                break
        # 改过名的子件:旧名也认回同一个ZB,否则改名当天历史单据就全部匹配不上、门禁形同虚设。
        # 现名优先,只补没被占用的键;表还没建(或查不动)不影响门禁本身。
        try:
            from infrastructure.supabase_client import SupabaseManager as _SM
            for r in (_SM().client.table('subitem_rename_log')
                      .select('old_name,zb_code').execute().data or []):
                k, z = _norm(r.get('old_name') or ''), str(r.get('zb_code') or '').strip()
                if k and z and k not in name2zb:
                    name2zb[k] = z
        except Exception:
            pass
        # 归一化匹配(去空格/大小写),手填的近似名也能命中
        hit_zbs = {}
        for n in names:
            z = name2zb.get(_norm(n))
            if not z:
                m = re.search(r'ZB-\d{4,6}', n, re.I)
                if m:
                    z = name2zb.get(_norm(m.group(0)))
            if z:
                hit_zbs[n] = z
        if not hit_zbs:
            return True, ''
        # ① DFMEA 闸门(代工厂也要过,所以必须在白名单豁免之前)
        _ok, _err = _dfmea_first_order_gate(hit_zbs, zb2prod)
        if not _ok:
            return False, _err
        # ② 组装厂白名单:只豁免下面的「子件资料审批」,不豁免 DFMEA
        wl = [w.strip() for w in site_config.get('PO_GATE_SUPPLIER_WHITELIST').split(',') if w.strip()]
        sup = extract_text_from_array(record_fields.get('供应商', ''))
        if any(w in sup for w in wl):
            return True, ''
        from infrastructure.supabase_client import SupabaseManager
        sb = SupabaseManager().client
        zbs = list(hit_zbs.values())
        ok_app = {r['zb_code'] for r in sb.table('subitem_application')
                  .select('zb_code').in_('zb_code', zbs).eq('status', '已批准').execute().data or []}
        ok_bom = {r['subitem_code'] for r in sb.table('bom_position_subitem')
                  .select('subitem_code').in_('subitem_code', zbs)
                  .eq('approval_status', '已承认').execute().data or []}
        bad = [f'{n}({z})' for n, z in hit_zbs.items() if z not in ok_app and z not in ok_bom]
        if bad:
            return False, ('以下子件未通过承认审批,不能下采购单: ' + '、'.join(bad) +
                           '。请先在[子件承认申请]提交并获批准(研发物料选研发子件,由研发审批)。'
                           '组装厂采购不受此限。')
        return True, ''
    except Exception:
        import traceback; traceback.print_exc()
        return True, ''   # 门禁自身故障不阻塞业务


@app.route('/api/erp/procurement/submit', methods=['POST'])
def procurement_submit():
    """将草单提交审批：更新状态为待审批，并通过飞书消息通知审批人"""
    try:
        data = request.get_json()
        record_id = data.get('record_id')
        if not record_id:
            return jsonify({'success': False, 'error': '缺少 record_id'}), 400

        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

        # 1. 读取当前记录获取摘要信息
        rec_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records/{record_id}"
        rec_resp = requests.get(rec_url, headers={"Authorization": f"Bearer {token}"}, timeout=15)
        rec_result = rec_resp.json()
        if rec_result.get('code') != 0:
            return jsonify({'success': False, 'error': f"读取记录失败: {rec_result.get('msg')}"}), 500

        fields = rec_result.get('data', {}).get('record', {}).get('fields', {})

        # 1.5 采购门禁:未通过承认审批的子件不能下单(组装厂白名单豁免)
        allowed, gate_err = _po_subitem_gate(fields, token)
        if not allowed:
            return jsonify({'success': False, 'error': gate_err}), 400

        # 2. 更新草单状态为"待审批"
        update_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records/{record_id}"
        update_resp = requests.put(
            update_url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
            json={"fields": {"草单状态": "待审批"}},
            timeout=15
        )
        update_result = update_resp.json()
        if update_result.get('code') != 0:
            return jsonify({'success': False, 'error': f"状态更新失败: {update_result.get('msg')}"}), 500

        # 3. 组装通知消息
        item_desc = extract_text_from_array(fields.get('采购标的', '')) or extract_text_from_array(fields.get('额外描述', '')) or '未填写'
        qty = fields.get('数量') or '-'
        unit = fields.get('单位') or ''
        price = fields.get('单价') or '-'
        supplier = extract_text_from_array(fields.get('供应商', '')) or '-'
        service_project = extract_text_from_array(fields.get('服务项目', '')) or '-'
        purpose = extract_text_from_array(fields.get('采购目的', '')) or '-'
        remark = extract_text_from_array(fields.get('备注', '')) or '无'
        # 请购人：优先读 额外描述（前端写入），其次读 User 字段
        requester_name = extract_text_from_array(fields.get('额外描述', ''))
        if not requester_name:
            requester_field = fields.get('请购人', [])
            requester_name = requester_field[0].get('name', '未知') if isinstance(requester_field, list) and requester_field else '未知'

        msg_text = (
            f"📋 新采购请购单待审批\n\n"
            f"采购内容：{item_desc}\n"
            f"供应商：{supplier}\n"
            f"数量：{qty} {unit}\n"
            f"单价：{price}元\n"
            f"采购目的：{purpose}\n"
            f"服务项目：{service_project}\n"
            f"请购人：{requester_name}\n"
            f"备注：{remark}\n\n"
            f"请前往 ERP 审批：https://{site_config.get('FEISHU_DOC_HOST')}/base/{site_config.get('ERP_APP_TOKEN')}"
        )

        # 4. 发送飞书消息给审批人(PO_APPROVER_OPEN_ID)
        approver_open_id = site_config.get('PO_APPROVER_OPEN_ID')
        msg_url = "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id"
        msg_resp = requests.post(
            msg_url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
            json={
                "receive_id": approver_open_id,
                "msg_type": "text",
                "content": json.dumps({"text": msg_text})
            },
            timeout=15
        )
        msg_result = msg_resp.json()
        msg_sent = msg_result.get('code') == 0
        if not msg_sent:
            print(f"⚠️ 飞书消息发送失败: {msg_result}")

        from po_sync import kick; kick('submit')
        return jsonify({
            'success': True,
            'message': '已提交审批',
            'notification_sent': msg_sent,
            'record_id': record_id
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/procurement/approve', methods=['POST'])
def procurement_approve():
    """审批通过或驳回采购请购草单"""
    try:
        data = request.get_json()
        record_id = data.get('record_id')
        action = data.get('action')  # "approve" or "reject"
        comment = data.get('comment', '')

        if not record_id:
            return jsonify({'success': False, 'error': '缺少 record_id'}), 400
        if action not in ('approve', 'reject'):
            return jsonify({'success': False, 'error': 'action 须为 approve 或 reject'}), 400

        # 采购审批权:procurement 角色(权限管理页配置)。名单空=未启用门禁,放行
        try:
            from role_api import get_role
            _proc = get_role('procurement')
            if _proc:
                _by = str(data.get('by') or '').strip().lower()
                if _by not in _proc and _by not in get_role('admin'):
                    return jsonify({'success': False,
                                    'error': '仅采购角色可审批采购单(权限管理页可配置)'}), 403
        except Exception:
            pass

        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

        # 批准前再过一遍采购门禁(草单提交后子件状态可能变化)
        if action == 'approve':
            rec_r = requests.get(
                f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records/{record_id}",
                headers={"Authorization": f"Bearer {token}"}, timeout=15).json()
            if rec_r.get('code') == 0:
                _gf = rec_r.get('data', {}).get('record', {}).get('fields', {})
                allowed, gate_err = _po_subitem_gate(_gf, token)
                if not allowed:
                    return jsonify({'success': False, 'error': gate_err}), 400

        new_status = '已审批' if action == 'approve' else '已驳回'
        update_fields = {'草单状态': new_status}
        if comment:
            update_fields['审批意见'] = comment

        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records/{record_id}"
        resp = requests.put(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"},
            json={"fields": update_fields},
            timeout=15
        )
        result = resp.json()
        if result.get('code') != 0:
            return jsonify({'success': False, 'error': f"审批操作失败: {result.get('msg')}"}), 500

        from po_sync import kick; kick('approve')
        return jsonify({
            'success': True,
            'message': f'已{new_status}',
            'record_id': record_id,
            'status': new_status
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


_PROCUREMENT_EXEC_TABLE_ID = site_config.get('PROCUREMENT_EXEC_TABLE_ID')


@app.route('/api/erp/procurement/dashboard', methods=['GET'])
def procurement_dashboard():
    """统一采购看板：返回草单、正式采购单、采购执行记录三组数据"""
    try:
        from po_references import reference_fields
        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

        headers = {"Authorization": f"Bearer {token}"}

        # ── 1. 采购表（草单 + 正式采购单）──
        proc_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records"
        proc_resp = requests.get(proc_url, headers=headers, params={"page_size": 500}, timeout=15)
        proc_result = proc_resp.json()
        if proc_result.get('code') != 0:
            return jsonify({'success': False, 'error': f"采购表读取失败: {proc_result.get('msg')}"}), 500

        proc_items = proc_result.get('data', {}).get('items') or []
        # ERP 自建采购单(研发物料采购,只在 Supabase):伪装成采购表记录形态并进来,
        # 下面的解析一行不用改(同 inv_ledger_api.erp_virtual_batches 的路子)
        try:
            from rd_purchase_api import erp_virtual_pos
            _erp_pos = erp_virtual_pos()
        except Exception:
            import traceback; traceback.print_exc()
            _erp_pos = []
        proc_items = proc_items + _erp_pos

        drafts = []
        orders = []
        pdf_by_order = {}      # 订单号 → 采购单PDF file_token
        supplier_by_order = {} # 订单号 → 供应商名（供执行表 join）
        kingdee_by_order = {}  # 只投影已核实的独立外部编号，不从备注推断
        rid_to_no = {}         # 采购表 record_id → 订单号（供入库流水归集）
        cancelled_nos = set()  # [已取消] 的订单号:催货表不再显示
        for rec in proc_items:
            fields = rec['fields']
            if '[已取消' in extract_text_from_array(fields.get('备注', '')):
                _cno = str(fields.get('订单号', '') or '').strip()
                if _cno:
                    cancelled_nos.add(_cno)
            # 采购单 PDF 附件（按订单号索引，供执行表 join）
            _no = str(fields.get('订单号', '') or '')
            _pdf = fields.get('采购单', [])
            if _no and isinstance(_pdf, list) and _pdf and isinstance(_pdf[0], dict):
                pdf_by_order[_no] = _pdf[0].get('file_token', '')
            if _no:
                existing = kingdee_by_order.setdefault(_no, [])
                for number in reference_fields(fields):
                    if number not in existing:
                        existing.append(number)
                rid_to_no[rec['record_id']] = _no
                _sup = extract_text_from_array(fields.get('供应商', ''))
                if _sup:
                    supplier_by_order.setdefault(_no, _sup)
            draft_status_raw = fields.get('草单状态', '')
            if isinstance(draft_status_raw, dict):
                draft_status = draft_status_raw.get('text', '')
            else:
                draft_status = str(draft_status_raw) if draft_status_raw else ''
            item_desc = (extract_text_from_array(fields.get('采购标的', ''))
                         or extract_text_from_array(fields.get('额外描述', ''))
                         or extract_text_from_array(fields.get('型号规格', '')))
            # 请购人：优先读额外描述（前端草单写入），其次读 User 字段
            requester_text = extract_text_from_array(fields.get('额外描述', ''))
            if not requester_text:
                requester_field = fields.get('请购人', [])
                requester_text = requester_field[0].get('name', '') if isinstance(requester_field, list) and requester_field else ''
            order_no = fields.get('订单号', '')
            approval_comment = extract_text_from_array(fields.get('审批意见', ''))

            if draft_status in ('草稿', '待审批', '已审批', '已驳回'):
                drafts.append({
                    'record_id': rec['record_id'],
                    'item_desc': item_desc,
                    'draft_status': draft_status,
                    'requester': requester_text,
                    'qty': str(fields.get('数量', '')),
                    'unit': str(fields.get('单位', '')),
                    'price': str(fields.get('单价', '')),
                    'remark': extract_text_from_array(fields.get('备注', '')),
                    'purpose': extract_text_from_array(fields.get('采购目的', '')),
                    'approval_comment': approval_comment,
                    'order_no': str(order_no) if order_no else '',
                    'supplier': extract_text_from_array(fields.get('供应商', '')),
                    'service_project': extract_text_from_array(fields.get('服务项目', '')),
                })

            # 已驳回的草单可能被飞书自动化误发了订单号,不算正式采购单
            if order_no and draft_status != '已驳回':
                orders.append({
                    'record_id': rec['record_id'],
                    'cancelled': str(order_no).strip() in cancelled_nos,
                    'order_no': str(order_no),
                    'kingdee_order_nos': reference_fields(fields),
                    'item_desc': item_desc,
                    'qty': str(fields.get('数量', '')),
                    'qty_text': extract_text_from_array(fields.get('数量', '')),
                    'price': str(fields.get('单价', '')),
                    'payment_status': extract_text_from_array(fields.get('付款状态', '')) or '未付款',
                    'supplier': extract_text_from_array(fields.get('供应商', '')),
                    # 采购目的决定这单能不能走入库流程（inbound_api 只放行「批量」），
                    # 看板上要能直接看到，否则被挡掉的单子查不出原因
                    'purpose': extract_text_from_array(fields.get('采购目的', '')),
                    'arrival_status': extract_text_from_array(fields.get('是否到货', '')),
                })

        # ── 1b. 真实到货：入库流水按「关联采购订单」归集（与物料规划同口径）。
        # 采购执行表的「实际到货数量」是手工字段没人填(全0)，不能用。
        arrived_by_no = {}
        recv_by_rid = {}          # 采购表 record_id(单行) → 已入库合计
        _warehouse_rows, _receipt_failure = [], False
        try:
            from delivery_plan_api import (_list_records as _dp_list, _linked_ids as _dp_links,
                                           _txt as _dp_txt, _num as _dp_num)
            _wh_table = site_config.get('WAREHOUSE_TABLE_ID')
            _by_rid = {}
            _warehouse_rows = _dp_list(_wh_table, token)
            for _b in _warehouse_rows:
                _f = _b.get('fields', {})
                if '[已撤销]' in _dp_txt(_f.get('批次备注', '')):
                    continue
                _q = _dp_num(_dp_txt(_f.get('入库数量', ''))) or 0
                for _pid in _dp_links(_f.get('关联采购订单', [])):
                    _by_rid[_pid] = _by_rid.get(_pid, 0) + _q
            recv_by_rid = _by_rid
            for _rid, _no2 in rid_to_no.items():
                if _rid in _by_rid:
                    arrived_by_no[_no2] = arrived_by_no.get(_no2, 0) + _by_rid[_rid]
        except Exception:
            _receipt_failure = True
            import traceback; traceback.print_exc()

        for o in orders:
            o['received'] = arrived_by_no.get(o['order_no'], 0)

        # 采购单逐行算未结:下单量 − 本行已入库。采购表一行也可能填多个物料——
        # 「数量」是 "135000,90000" 这种逗号串,和「采购标的」一一对应,要拆开求和
        lines_by_no = {}
        for o in orders:
            if o.get('cancelled'):
                continue
            _nums = [float(x) for x in re.findall(r'[0-9]+(?:[.][0-9]+)?', o.get('qty_text') or '')]
            if not _nums:
                continue
            _q = sum(_nums)
            _r = float(recv_by_rid.get(o['record_id'], 0) or 0)
            _names = [x.strip() for x in (o.get('item_desc') or '').split(',')]
            _named = len(_names) == len(_nums)
            lines_by_no.setdefault(str(o['order_no']).strip(), []).append({
                'item': o.get('item_desc') or '', 'qty': _q, 'open': round(max(_q - _r, 0), 3),
                # 一件没到时才拆得开;到过货就分不清到的是哪个物料,只给合计
                'parts': ([{'item': (_names[i] if _named else f'第{i + 1}项'), 'open': n}
                           for i, n in enumerate(_nums)] if len(_nums) > 1 and _r <= 0 else None),
            })

        # ── 2. 采购执行表 ──
        exec_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_EXEC_TABLE_ID}/records"
        # Include all pages now that completed orders are displayed as well.
        exec_items = []
        exec_params = {"page_size": 500}
        while True:
            exec_resp = requests.get(exec_url, headers=headers, params=exec_params, timeout=15)
            exec_resp.raise_for_status()
            exec_result = exec_resp.json()
            if exec_result.get('code') != 0:
                raise RuntimeError('采购执行记录读取失败')
            page = exec_result.get('data') or {}
            exec_items.extend(page.get('items') or [])
            if not page.get('has_more'):
                break
            next_page = page.get('page_token')
            if not next_page or next_page == exec_params.get('page_token'):
                raise RuntimeError('采购执行记录分页异常')
            exec_params['page_token'] = next_page
        exec_result = {'code': 0, 'data': {'items': exec_items}}

        execution = []
        if exec_result.get('code') == 0:
            for rec in exec_result.get('data', {}).get('items') or []:
                fields = rec['fields']
                arrival_status_raw = fields.get('到货状态', '')
                # 到货状态是 lookup 字段，返回选项ID列表如 ['optXtM8GQo']
                # optXtM8GQo=全部到货, opt2GlrP7f=部分到货, opt9YvUV9Q=未到货
                arrival_status_str = str(arrival_status_raw)
                # 转换为可读文字
                arrival_status = arrival_status_str.replace('optXtM8GQo','全部到货').replace('opt2GlrP7f','部分到货').replace('opt9YvUV9Q','未到货').strip("[']")
                if not arrival_status or arrival_status == 'None':
                    arrival_status = ''
                _exec_no = str(fields.get('订单号', ''))
                if _exec_no.strip() in cancelled_nos:
                    continue   # 已取消的单不进催货表
                # 采购时间(lookup)= 下单时间，返回 [ms]
                _ptime = fields.get('采购时间')
                if isinstance(_ptime, list) and _ptime:
                    _ptime = _ptime[0]
                # 实际到货：优先用入库流水归集值；手工字段只当兜底
                _calc = arrived_by_no.get(_exec_no, 0)
                _fld = fields.get('实际到货数量')
                if _calc > 0:
                    _actual = f'{_calc:g}'
                elif _fld not in (None, '', 0, '0'):
                    _actual = str(_fld)
                else:
                    _actual = ''
                if _calc > 0 and arrival_status in ('', '未到货'):
                    arrival_status = '部分到货'
                # 未结数量 = Σ采购表各行(下单量 − 本行已入库);没有入库流水时退回手工「实际到货数量」
                _lines = lines_by_no.get(_exec_no.strip()) or []
                _fm = re.search(r'[0-9]+(?:[.][0-9]+)?', str(_fld)) if _fld not in (None, '', 0, '0') else None
                _manual = float(_fm.group()) if _fm else 0.0
                if _lines and (_calc > 0 or _manual <= 0):
                    _open_n = round(sum(l['open'] for l in _lines), 3)
                else:
                    _qs = ([l['qty'] for l in _lines] or
                           [float(x) for x in re.findall(r'[0-9]+(?:[.][0-9]+)?',
                                                         str(extract_text_from_array(fields.get('采购数量', ''))))])
                    _open_n = round(max(sum(_qs) - (_calc if _calc > 0 else _manual), 0), 3) if _qs else None
                # 明细:多条采购表行 → 每行未结;一行多物料且没到过货 → 按物料拆
                if len(_lines) > 1:
                    _open_lines = [{'item': l['item'], 'open': l['open']} for l in _lines]
                elif len(_lines) == 1 and _lines[0].get('parts') and _calc <= 0 and _manual <= 0:
                    _open_lines = _lines[0]['parts']
                else:
                    _open_lines = None
                execution.append({
                    'record_id': rec['record_id'],
                    'order_no': _exec_no,
                    'kingdee_order_nos': kingdee_by_order.get(_exec_no, []),
                    'item_desc': extract_text_from_array(fields.get('采购标的', '')),
                    'qty': extract_text_from_array(fields.get('采购数量', '')),
                    'order_date_ms': _ptime if isinstance(_ptime, (int, float)) else None,
                    'delivery_date_ms': fields.get('交期'),
                    'delivery_progress': extract_text_from_array(fields.get('交期进展', '')),
                    'arrival_status': arrival_status,
                    'actual_qty': _actual,
                    'open_qty': _open_n,
                    'open_lines': _open_lines,
                    'actual_date': str(fields.get('实际到货日期', '')),
                    'service_project': extract_text_from_array(fields.get('服务项目', '')),
                    'pdf_file_token': pdf_by_order.get(_exec_no, ''),
                    'supplier': (extract_text_from_array(fields.get('供应商', ''))
                                 or supplier_by_order.get(_exec_no, '')),
                })

        # 自建采购单的执行行:飞书执行表里没有它,按自建单拼出来(record_id 带 erp: 前缀,
        # 前端改交期时 PUT 回来按这个前缀路由到自建单)
        for _p in _erp_pos:
            _f = _p.get('fields') or {}
            if '[已取消' in str(_f.get('备注') or ''):
                continue
            _q = [float(x) for x in re.findall(r'[0-9]+(?:[.][0-9]+)?', str(_f.get('数量') or ''))]
            _got = float(_f.get('实际到货数量') or 0)
            execution.append({
                'record_id': _p.get('record_id'),
                'order_no': _f.get('订单号') or '',
                'kingdee_order_nos': reference_fields(_f),
                'item_desc': _f.get('采购标的') or '',
                'qty': _f.get('数量') or '',
                'order_date_ms': _f.get('采购时间'),
                'delivery_date_ms': _f.get('交货日期'),
                'delivery_progress': _f.get('交期进展') or '',
                'arrival_status': _f.get('是否到货') or '未到货',
                'actual_qty': f'{_got:g}' if _got else '',
                'actual_date': '',
                'service_project': _f.get('服务项目') or '',
                'pdf_file_token': '',
                'pdf_url': _f.get('_pdf_url') or '',     # 自建单的采购单PDF存在 Supabase,直链
                'unit_price': _f.get('_unit_price'),
                'supplier': _f.get('供应商') or '',
                'open_qty': round(max(sum(_q) - _got, 0), 3) if _q else None,
                'open_lines': None,
                'erp_po_id': _f.get('_erp_po_id'),
                'is_erp_po': True,
            })
        from po_replan import get_active_replans
        from po_replan_views import read_projection, overlay_execution
        _replans = get_active_replans()
        if _replans and _receipt_failure:
            raise RuntimeError('采购合单收货记录未能读取，请刷新核对')
        _projection = read_projection(_warehouse_rows, _erp_pos, _replans)
        execution = overlay_execution(execution, _projection, proc_items)
        execution.sort(key=lambda x: (x.get('order_date_ms') or 0), reverse=True)

        return jsonify({
            'success': True,
            'drafts': drafts,
            'orders': orders,
            'execution': execution,
            'replan_adjustments': _projection['adjustments'],
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/procurement/execution/<record_id>', methods=['PUT'])
def update_procurement_execution(record_id):
    """改采购执行行：交期(日期,ms) / 交期进展(文本)。
    本地模式保留历史执行ID，交期通过历史采购修订服务同步；erp: 行直接改自建采购单。"""
    data = request.get_json() or {}
    if str(record_id or '').startswith('replan:'):
        from po_replan import update_line, ReplanError
        try:
            from procurement_identity import procurement_actor
            who = procurement_actor()
            _, plan_id, line_id = record_id.split(':', 2)
            patch = {key: data[key] for key in ('qty', 'our_reply', 'reply', 'scheduled') if key in data}
            if 'delivery_date_ms' in data:
                patch['due_ms'] = data['delivery_date_ms']
            if 'delivery_progress' in data:
                patch['our_reply'] = data['delivery_progress']
            result = update_line(plan_id, line_id, patch, data.get('expected_replan_version'), who)
            return jsonify(success=True, replan=True, result=result)
        except PermissionError as exc:
            return jsonify(success=False, error=str(exc)), 401
        except ReplanError as exc:
            return jsonify(success=False, error=str(exc)), exc.status
        except ValueError:
            return jsonify(success=False, error='采购合单行标识无效'), 400
    if str(record_id or '').startswith('erp:'):
        try:
            from rd_purchase_api import update_po
            _d = {}
            if 'delivery_date_ms' in data:
                _d['due_ms'] = int(data['delivery_date_ms']) if data['delivery_date_ms'] else None
            for _k in ('delivery_progress', 'supplier_name', 'supplier_rid', 'unit_price',
                       'kingdee_order_nos', 'expected_kingdee_order_nos'):
                if _k in data:
                    _d[_k] = data[_k]
            _ok, _err, _done = update_po(record_id, _d)
            if not _ok:
                return jsonify({'success': False, 'error': _err}), 400
            return jsonify({'success': True, 'erp_po': True, 'updated': _done})
        except PermissionError as exc:
            return jsonify(success=False, error=str(exc)), 401
        except ValueError as exc:
            return jsonify(success=False, error=str(exc)), getattr(exc, 'status', 400)
        except Exception as e:
            import traceback; traceback.print_exc()
            return jsonify({'success': False, 'error': str(e)}), 500
    from erp_local import mode as _local_mode
    if _local_mode() == 'local':
        from legacy_tables import update_execution, ExecutionUpdateError
        try:
            from ww_kitting_api import actor
            from erp_local import engine
            from purchase_history import update_record
            who = actor()
            fields = {}
            if 'delivery_date_ms' in data:
                value = data['delivery_date_ms']
                fields['交期'] = None if value in (None, '') else value
            if 'delivery_progress' in data:
                fields['交期进展'] = str(data['delivery_progress'] or '')
            if 'kingdee_order_nos' in data:
                from po_references import kingdee_order_nos
                fields['金蝶订单号'] = ','.join(kingdee_order_nos(data['kingdee_order_nos']))
            result = update_execution(record_id, fields, engine=engine(),
                                      purchase_update=update_record, actor=who,
                                      expected_kingdee_order_nos=data.get('expected_kingdee_order_nos'))
            return jsonify(success=True, **result)
        except PermissionError as exc:
            return jsonify(success=False, error=str(exc)), 401
        except ValueError as exc:
            return jsonify(success=False, error=str(exc)), getattr(exc, 'status', 400)
        except ExecutionUpdateError as exc:
            return jsonify(success=False, error=str(exc), phase=exc.phase,
                           updated_purchase_ids=exc.updated_purchase_ids,
                           unconfirmed_purchase_id=exc.unconfirmed_purchase_id,
                           requires_verification=True), exc.status
        except Exception:
            import traceback; traceback.print_exc()
            return jsonify(success=False, error='采购执行更新结果待核，请刷新核对后重试',
                           requires_verification=True), 503
    if 'kingdee_order_nos' in data:
        return jsonify(success=False, error='金蝶订单号需使用 Supabase 采购修订通道，尚未修改'), 409
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        fields = {}
        if 'delivery_date_ms' in data:
            fields['交期'] = int(data['delivery_date_ms']) if data['delivery_date_ms'] else None
        if 'delivery_progress' in data:
            fields['交期进展'] = str(data['delivery_progress'] or '')
        if not fields:
            return jsonify({'success': False, 'error': '没有要更新的字段'}), 400
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_EXEC_TABLE_ID}/records/{record_id}"
        r = requests.put(url, headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                         json={'fields': fields}, timeout=20)
        rr = r.json()
        if rr.get('code') != 0:
            return jsonify({'success': False, 'error': rr.get('msg')}), 500

        # 双写:执行表的「交期」同步到采购表的「交货日期」——
        # 物料规划/催货的在途ETA读的是采购表,不同步的话采购员填了规划也看不见
        synced = False
        if 'delivery_date_ms' in data:
            try:
                g = requests.get(url, headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
                ef = ((g.get('data') or {}).get('record') or {}).get('fields') or {}
                order_no = extract_text_from_array(ef.get('订单号', '')) or str(ef.get('订单号') or '')
                if order_no:
                    lr = requests.get(
                        f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records",
                        headers={'Authorization': f'Bearer {token}'},
                        params={'page_size': 500,
                                'filter': f'CurrentValue.[订单号]="{order_no}"'},
                        timeout=20).json()
                    for rec in (lr.get('data') or {}).get('items') or [] or []:
                        pf = {'交货日期': int(data['delivery_date_ms'])} if data['delivery_date_ms'] else {'交货日期': None}
                        pr = requests.put(
                            f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_PROCUREMENT_APP_TOKEN}/tables/{_PROCUREMENT_TABLE_ID}/records/{rec['record_id']}",
                            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                            json={'fields': pf}, timeout=20).json()
                        if pr.get('code') == 0:
                            synced = True
            except Exception:
                import traceback; traceback.print_exc()
        from po_sync import kick; kick('exec-update')
        return jsonify({'success': True, 'po_synced': synced})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/procurement/replans', methods=['GET'])
def procurement_replans():
    """Read active supplier consolidations with their frozen original PO references."""
    from po_replan import get_active_replans, ReplanError
    from procurement_identity import procurement_actor
    try:
        procurement_actor()
        return jsonify(success=True, plans=get_active_replans())
    except PermissionError as exc:
        return jsonify(success=False, error=str(exc)), 401
    except ReplanError as exc:
        return jsonify(success=False, error=str(exc)), exc.status


@app.route('/api/erp/procurement/replans/<plan_id>', methods=['PUT'])
def procurement_replan_replace(plan_id):
    """Save an explicit consolidation version through the atomic replacement RPC."""
    from po_replan import replace_plan, ReplanError
    from procurement_identity import procurement_actor
    from uuid import uuid4
    try:
        who = procurement_actor()
        data = request.get_json() or {}
        payload = data.get('plan')
        if not isinstance(payload, dict) or payload.get('id') != plan_id:
            return jsonify(success=False, error='采购合单计划ID不一致'), 400
        result = replace_plan(payload, expected_version=data.get('expected_version'),
                              operation_id=data.get('operation_id') or str(uuid4()), actor=who)
        return jsonify(success=True, result=result)
    except PermissionError as exc:
        return jsonify(success=False, error=str(exc)), 401
    except ReplanError as exc:
        return jsonify(success=False, error=str(exc)), exc.status


@app.route('/api/erp/procurement/download-pdf', methods=['GET'])
def download_procurement_pdf():
    """下载采购单 PDF（飞书 bitable 附件，需 batch_get_tmp_download_url + extra）。"""
    file_token = request.args.get('file_token')
    if not file_token:
        return jsonify({'success': False, 'error': '缺少 file_token'}), 400
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        extra = json.dumps({'bitablePerm': {'tableId': _PROCUREMENT_TABLE_ID, 'rev': 0}})
        tmp = requests.get('https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
                           headers={'Authorization': f'Bearer {token}'},
                           params={'file_tokens': file_token, 'extra': extra}, timeout=30).json()
        tmp_url = ''
        if tmp.get('code') == 0:
            urls = tmp.get('data', {}).get('tmp_download_urls', [])
            if urls:
                tmp_url = urls[0].get('tmp_download_url', '')
        if tmp_url:
            dl = requests.get(tmp_url, timeout=60)
            if dl.status_code == 200:
                return send_file(io.BytesIO(dl.content), mimetype='application/pdf',
                                 as_attachment=False, download_name=f'po_{file_token}.pdf')
        r = requests.get(f'https://open.feishu.cn/open-apis/drive/v1/medias/{file_token}/download',
                         headers={'Authorization': f'Bearer {token}'}, params={'extra': extra}, stream=True, timeout=60)
        if r.status_code != 200:
            return jsonify({'success': False, 'error': f'下载失败: {r.status_code}'}), 500
        return send_file(io.BytesIO(r.content), mimetype='application/pdf', as_attachment=False, download_name=f'po_{file_token}.pdf')
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/feishu/auto-number', methods=['POST'])
def auto_number_feishu_records():
    """为飞书多维表格记录自动生成序号（写入第一列）"""
    import re
    
    try:
        data = request.get_json()
        feishu_url = data.get('url')
        start_index = data.get('start_index', 1)  # 默认从1开始
        
        if not feishu_url:
            return jsonify({'success': False, 'error': '请提供飞书多维表格链接'}), 400

        # 1. 提取 Token
        pattern = r"base/([a-zA-Z0-9]+).*table=([a-zA-Z0-9]+)"
        match = re.search(pattern, feishu_url)
        if not match:
            return jsonify({'success': False, 'error': '无法从链接中解析 App Token 或 Table ID'}), 400
            
        app_token = match.group(1)
        table_id = match.group(2)
        
        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 API Token'}), 500

        # 2. 找到第一列（Primary Field）的 ID
        fields_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields"
        resp = requests.get(fields_url, headers={"Authorization": f"Bearer {token}"}, params={"page_size": 100})
        fields_data = resp.json()
        
        if fields_data.get('code') != 0:
            return jsonify({'success': False, 'error': f"获取字段失败: {fields_data.get('msg')}"}), 500
            
        primary_field_id = None
        primary_field_name = ""
        
        for field in fields_data.get('data', {}).get('items') or []:
            if field.get('is_primary'):
                primary_field_id = field['field_id']
                primary_field_name = field['field_name']
                break
                
        if not primary_field_id:
            # 如果没找到 is_primary 属性（极少见），尝试用第一个字段
            items = fields_data.get('data', {}).get('items') or []
            if items:
                primary_field_id = items[0]['field_id']
                primary_field_name = items[0]['field_name']
            else:
                return jsonify({'success': False, 'error': '未找到任何字段，无法写入序号'}), 500

        print(f"🎯 找到主列: {primary_field_name} (ID: {primary_field_id})")

        # 3. 获取所有记录 ID
        all_record_ids = []
        page_token = None
        has_more = True
        
        while has_more:
            list_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records"
            params = {"page_size": 500}
            if page_token:
                params["page_token"] = page_token
            
            resp = requests.get(list_url, headers={"Authorization": f"Bearer {token}"}, params=params)
            res_json = resp.json()
            
            if res_json.get('code') != 0:
                return jsonify({'success': False, 'error': f"拉取记录失败: {res_json.get('msg')}"}), 500
                
            items = res_json.get('data', {}).get('items') or []
            all_record_ids.extend([item['record_id'] for item in items])
            
            has_more = res_json.get('data', {}).get('has_more', False)
            page_token = res_json.get('data', {}).get('page_token')

        if not all_record_ids:
            return jsonify({'success': True, 'message': '表格为空，无需编号'})

        # 4. 批量更新序号 (Batch Update)
        batch_size = 100 # 飞书批量更新上限通常为 100
        total_updated = 0
        
        print(f"🔢 开始为 {len(all_record_ids)} 条记录编号...")
        
        for i in range(0, len(all_record_ids), batch_size):
            chunk_ids = all_record_ids[i:i + batch_size]
            records_to_update = []
            
            for idx, record_id in enumerate(chunk_ids):
                # 序号格式: 1, 2, 3...
                current_num = start_index + i + idx
                records_to_update.append({
                    "record_id": record_id,
                    "fields": {
                        primary_field_id: str(current_num) # 飞书主键通常接受字符串或数字
                    }
                })
            
            update_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_update"
            body = {"records": records_to_update}
            
            resp = requests.post(update_url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json=body)
            res_json = resp.json()
            
            if res_json.get('code') == 0:
                total_updated += len(records_to_update)
            else:
                print(f"⚠️ 批次更新失败: {res_json}")
                
        return jsonify({
            'success': True,
            'message': f'成功为 {total_updated} 条记录生成序号',
            'primary_field': primary_field_name
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/inventory/analysis', methods=['GET'])
def analyze_inventory_history():
    """计算仓库物料的历史采购总量"""
    try:
        app_token = site_config.get('ERP_APP_TOKEN')
        inventory_table_id = site_config.get('WAREHOUSE_TABLE_ID')
        purchase_table_id = site_config.get('PURCHASE_TABLE_ID')
        
        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': 'Token 获取失败'}), 500

        # 1. 获取所有采购单数据，并按“订单号”建立索引
        print("📥 正在拉取采购单数据并建立索引...")
        po_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{purchase_table_id}/records"
        po_resp = requests.get(po_url, headers={"Authorization": f"Bearer {token}"}, params={"page_size": 500})
        po_data = po_resp.json()
        
        purchase_by_no = {} # Key: 订单号, Value: {items, quantities}
        
        if po_data.get('code') == 0:
            for item in po_data['data']['items']:
                fields = item['fields']
                
                order_no = str(fields.get('订单号', '')).strip()
                if not order_no: continue

                # 跳过已取消的订单
                payment_status = fields.get('付款状态', '')
                if isinstance(payment_status, list):
                    payment_status = payment_status[0] if payment_status else ''
                if isinstance(payment_status, dict):
                    payment_status = payment_status.get('text', '') or payment_status.get('id', '')
                if str(payment_status) in ('已取消', 'optKH2OIbl'):
                    continue
                
                items_val = fields.get('采购标的') or fields.get('型号规格') or ''
                items_str = extract_text_from_array(items_val)
                items_list = [x.strip() for x in items_str.split(',') if x.strip()]
                
                qtys_val = fields.get('数量') or '0'
                qtys_str = extract_text_from_array(qtys_val) if isinstance(qtys_val, list) else str(qtys_val)
                qtys_list = [x.strip() for x in qtys_str.split(',') if x.strip()]
                
                purchase_by_no[order_no] = {
                    'items': items_list,
                    'quantities': qtys_list
                }
        else:
            return jsonify({'success': False, 'error': f"采购单拉取失败: {po_data.get('msg')}"}), 500

        # 2. 获取仓库物料数据
        print("📥 正在拉取仓库数据进行关联计算...")
        inv_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{inventory_table_id}/records"
        inv_resp = requests.get(inv_url, headers={"Authorization": f"Bearer {token}"}, params={"page_size": 100})
        inv_data = inv_resp.json()
        
        results = []
        
        if inv_data.get('code') == 0:
            for item in inv_data['data']['items']:
                fields = item['fields']
                
                # 物料名称 (优先用 ID: fldu2qn6EU)
                material_val = fields.get('fldu2qn6EU') or fields.get('物料')
                material_name = extract_text_from_array(material_val).strip()
                if not material_name:
                    material_name = extract_text_from_array(fields.get('名称') or fields.get('产品名称') or '').strip()

                # 物料序列号 (优先用 ID: fldP898Ylb)
                serial_val = fields.get('fldP898Ylb') or fields.get('BOMID') or fields.get('物料序列号') or fields.get('序列号')
                serial_no = ""
                if serial_val:
                    if isinstance(serial_val, list):
                        parts = []
                        for s_item in serial_val:
                            if isinstance(s_item, dict):
                                v = s_item.get('number') or s_item.get('text') or s_item.get('value') or ''
                                if v: parts.append(str(v))
                            else:
                                parts.append(str(s_item))
                        serial_no = ", ".join(parts).strip()
                    else:
                        serial_no = str(serial_val).strip()

                # 关联产品 (优先用 ID: fldOARJkaw)
                product_val = fields.get('fldOARJkaw') or fields.get('关联产品') or fields.get('Product')
                related_product = extract_text_from_array(product_val).strip()

                # 关联的采购单 (优先用 ID: fldwOzxfSx)
                linked_raw = fields.get('fldwOzxfSx') or fields.get('采购订单') or []
                linked_order_nos = []
                if isinstance(linked_raw, list):
                    linked_order_nos = [x.get('text', '').strip() for x in linked_raw if x.get('text') and x.get('text') != ',']
                
                total_qty = 0.0
                breakdown = []
                
                for uno in linked_order_nos:
                    po_info = purchase_by_no.get(uno)
                    
                    if po_info:
                        idx = -1
                        for i, p_item in enumerate(po_info['items']):
                            if material_name == p_item:
                                idx = i
                                break
                        
                        if idx != -1:
                            if idx < len(po_info['quantities']):
                                try:
                                    q = float(po_info['quantities'][idx])
                                    total_qty += q
                                    breakdown.append(f"{uno}: +{q}")
                                except:
                                    breakdown.append(f"{uno}: 数量错误")
                            else:
                                breakdown.append(f"{uno}: 数量缺失")
                        else:
                            breakdown.append(f"{uno}: 未找到物料")
                    else:
                        breakdown.append(f"{uno}: 无采购单信息")
                            
                results.append({
                    'id': item.get('record_id', f'unknown_{len(results)}'),
                    'name': material_name or "未命名物料",
                    'serial_no': serial_no,
                    'related_product': related_product or "未关联产品",
                    'linked_count': len(linked_order_nos),
                    'total_history': total_qty,
                    'breakdown': breakdown
                })
                
        return jsonify({
            'success': True,
            'count': len(results),
            'records': results
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/material/records', methods=['GET'])
def get_material_records():
    """获取物料表记录（默认拉取全部，支持内存搜索）"""
    try:
        app_token = site_config.get('ERP_APP_TOKEN')
        table_id = site_config.get('PRODUCT_TABLE_ID')
        
        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

        query = request.args.get('query', '').strip()
        
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records"
        params = {"page_size": 500} # 默认拉取更多数据
        
        resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params)
        res_json = resp.json()
        
        if res_json.get('code') != 0:
             return jsonify({'success': False, 'error': f"获取记录失败: {res_json.get('msg')}"}), 500

        records = res_json.get('data', {}).get('items') or []
        
        processed_records = []
        for rec in records:
            fields = rec['fields']
            # Keep retired product records for historical PO/BOM/project links.
            # Only explicitly retired applications are hidden from this list.
            if '[ERP停用]' in str(fields.get('说明') or ''):
                continue
            
            # 智能提取字段 (兼容多种常见列名)
            # 料号
            code = (fields.get('料号') or fields.get('产品料号') or fields.get('物料编码') or 
                   fields.get('Part Number') or rec['record_id'])
            # 名称
            name = (fields.get('产品名称') or fields.get('名称') or fields.get('Name') or '')
            # 产品形态
            form = (fields.get('产品形态') or fields.get('形态') or fields.get('Form') or '')
            # 绕线方式
            winding = (fields.get('绕线方式') or fields.get('Winding') or '')
            # 客户
            client = (fields.get('客户') or fields.get('Client') or fields.get('Customer') or '')
            # 说明
            desc = (fields.get('说明') or fields.get('备注') or fields.get('Description') or '')

            # 处理列表/字典类型的字段值
            def clean_val(v):
                if isinstance(v, list):
                    return extract_text_from_array(v)
                return str(v) if v else ''

            record_obj = {
                'id': rec['record_id'],
                'code': clean_val(code),
                'name': clean_val(name),
                'form': clean_val(form),
                'winding': clean_val(winding),
                'client': clean_val(client),
                'desc': clean_val(desc)
            }
            
            # 内存搜索过滤
            if query:
                q = query.lower()
                # 搜索范围扩大到所有展示字段
                if (q in record_obj['code'].lower() or 
                    q in record_obj['name'].lower() or 
                    q in record_obj['form'].lower() or
                    q in record_obj['winding'].lower() or
                    q in record_obj['desc'].lower()):
                    processed_records.append(record_obj)
            else:
                processed_records.append(record_obj)
            
        return jsonify({
            'success': True,
            'count': len(processed_records),
            'records': processed_records
        })

    except Exception as e:
        import traceback
        print(f"[ERROR] 获取物料记录失败: {str(e)}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/feishu/get-batch-links', methods=['POST'])
def get_feishu_batch_links():
    """批量获取飞书多维表格的分享链接（精确匹配主列内容）"""
    import re
    
    try:
        data = request.get_json()
        feishu_url = data.get('url')
        
        if not feishu_url:
            return jsonify({'success': False, 'error': '请提供飞书多维表格链接'}), 400

        # 1. 从 URL 提取 App Token 和 Table ID
        pattern = r"base/([a-zA-Z0-9]+).*table=([a-zA-Z0-9]+)"
        match = re.search(pattern, feishu_url)
        
        if not match:
            return jsonify({'success': False, 'error': '无法从链接中解析 App Token 或 Table ID'}), 400
            
        app_token = match.group(1)
        table_id = match.group(2)
        
        # 2. 获取 Token
        token = get_tenant_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 API Token'}), 500

        # 3. 锁定主列 ID 和 名称
        print("🔍 正在查询主列定义...")
        fields_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/fields"
        resp = requests.get(fields_url, headers={"Authorization": f"Bearer {token}"}, params={"page_size": 100})
        fields_data = resp.json()
        
        primary_field_id = None
        primary_field_name = None
        
        if fields_data.get('code') == 0:
            fields_list = fields_data.get('data', {}).get('items') or []
            
            # 策略A：优先找名字匹配
            target_names = ['序号', '编号', 'No.', 'ID', 'Id']
            for field in fields_list:
                if field['field_name'] in target_names:
                    primary_field_id = field['field_id']
                    primary_field_name = field['field_name']
                    print(f"🎯 命中名称匹配: {primary_field_name} ({primary_field_id})")
                    break
            
            # 策略B：没找到名字匹配，找 is_primary=true
            if not primary_field_id:
                for field in fields_list:
                    if field.get('is_primary'):
                        primary_field_id = field['field_id']
                        primary_field_name = field['field_name']
                        print(f"🎯 命中主键属性: {primary_field_name} ({primary_field_id})")
                        break
        
        if not primary_field_id:
            print("⚠️ 未找到任何合适的主列")

        # 4. 获取所有记录 ID (处理分页)
        all_record_ids = []
        page_token = None
        has_more = True
        
        print("📥 开始拉取所有记录 ID...")
        while has_more:
            list_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records"
            params = {"page_size": 500}
            if page_token:
                params["page_token"] = page_token
                
            resp = requests.get(list_url, headers={"Authorization": f"Bearer {token}"}, params=params)
            res_json = resp.json()
            
            if res_json.get('code') != 0:
                error_msg = f"拉取记录失败: {res_json.get('msg')}"
                if res_json.get('code') == 1254101:
                     error_msg += " (请检查飞书应用是否有该表格的权限)"
                return jsonify({'success': False, 'error': error_msg}), 500
                
            items = res_json.get('data', {}).get('items') or []
            all_record_ids.extend([item['record_id'] for item in items])
            
            has_more = res_json.get('data', {}).get('has_more', False)
            page_token = res_json.get('data', {}).get('page_token')
            
        print(f"✅ 共获取到 {len(all_record_ids)} 条记录 ID")
        
        if not all_record_ids:
             return jsonify({'success': True, 'records': []})

        # 5. 批量获取分享链接 (Batch Get, 每次最多 100)
        final_results = []
        batch_size = 100
        
        print("🔗 开始批量换取分享链接...")
        for i in range(0, len(all_record_ids), batch_size):
            chunk_ids = all_record_ids[i:i + batch_size]
            batch_url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{app_token}/tables/{table_id}/records/batch_get"
            
            # 注意：batch_get 默认可能只返回少量字段或 ID，如果不指定 fields 可能只返回 record_id
            # 这里我们只依赖 record_id 和 shared_url，字段内容我们尝试从刚才 list_records 的缓存里拿？
            # 不，list_records 没有存。所以 batch_get 返回的 records 里必须包含 fields。
            # 飞书 batch_get 默认返回所有字段。
            
            body = {
                "record_ids": chunk_ids,
                "with_shared_url": True
            }
            
            resp = requests.post(batch_url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, json=body)
            res_json = resp.json()
            
            if res_json.get('code') == 0:
                records = res_json.get('data', {}).get('records', [])
                for rec in records:
                    fields = rec.get('fields', {})
                    
                    # 双重保险提取逻辑
                    primary_text = ""
                    val = None
                    
                    # 1. 尝试用 ID 取
                    if primary_field_id and primary_field_id in fields:
                        val = fields[primary_field_id]
                    # 2. 尝试用 Name 取 (飞书 API 的坑点)
                    elif primary_field_name and primary_field_name in fields:
                        val = fields[primary_field_name]
                    # 3. 兜底：遍历找包含"序号"的键
                    elif not primary_field_id:
                         for k, v in fields.items():
                             if k in ['序号', '编号', 'No.', 'ID']:
                                 val = v
                                 break

                    if val is not None:
                        if isinstance(val, list):
                            parts = []
                            for item in val:
                                if isinstance(item, dict):
                                    parts.append(str(item.get('text', item.get('name', item.get('value', '')))))
                                else:
                                    parts.append(str(item))
                            primary_text = ", ".join([p for p in parts if p])
                        elif isinstance(val, dict):
                            primary_text = str(val.get('text', val.get('name', val.get('value', ''))))
                        else:
                            primary_text = str(val)
                    
                    final_results.append({
                        'record_id': rec['record_id'],
                        'primary_text': primary_text or "未命名", 
                        'shared_url': rec.get('shared_url', '无链接')
                    })
            else:
                print(f"⚠️ 批次 {i} 获取失败: {res_json}")
                
        print(f"🎉 处理完成，返回 {len(final_results)} 条结果")
        
        return jsonify({
            'success': True,
            'count': len(final_results),
            'records': final_results
        })

    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# (设计工具的接口已搬到 design_api.py)


# ==================== 认证端点 ====================

@app.route('/api/auth/signup', methods=['POST'])
def signup():
    """用户注册（需要邮箱验证）

    Request Body:
        {
            "email": "user@company.com",  // 必填：公司邮箱
            "password": "password123",     // 必填：密码
            "company": "ABC科技有限公司",  // 必填：公司/机构
            "department": "工程师",        // 必填：角色
            "display_name": "张三",        // 可选：显示名称
            "phone_number": "+8613800138000"  // 可选：电话号码（含区号）
        }

    Response:
        {
            "success": true,
            "needs_verification": true,  // 是否需要邮箱验证
            "message": "Please check your email to verify your account",
            "user": {
                "id": "uuid",
                "email": "user@company.com",
                "display_name": "张三",
                "email_confirmed": false
            },
            "session": null  // 如果需要验证，session 为 null
        }
    """
    try:
        data = request.get_json()
        email = data.get('email')
        password = data.get('password')
        display_name = data.get('display_name')
        phone_number = data.get('phone_number')
        company = data.get('company')
        department = data.get('department')

        if not email or not password:
            return jsonify({
                'success': False,
                'error': '邮箱和密码不能为空'
            }), 400

        email = email.strip().lower()
        if not email.endswith('@' + site_config.get('COMPANY_EMAIL_DOMAIN')):
            return jsonify({
                'success': False,
                'error': f"仅允许 @{site_config.get('COMPANY_EMAIL_DOMAIN')} 邮箱注册"
            }), 400

        auth_service = AuthService()
        result = auth_service.sign_up(email, password, display_name, phone_number, company, department)

        if result['success']:
            return jsonify(result), 201
        else:
            return jsonify(result), 400

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/auth/resend-verification', methods=['POST'])
def resend_verification():
    """重新发送验证邮件

    Request Body:
        {
            "email": "user@company.com"
        }

    Response:
        {
            "success": true,
            "message": "Verification email sent"
        }
    """
    try:
        data = request.get_json()
        email = data.get('email')

        if not email:
            return jsonify({
                'success': False,
                'error': '邮箱不能为空'
            }), 400

        auth_service = AuthService()
        result = auth_service.resend_verification_email(email)

        if result['success']:
            return jsonify(result), 200
        else:
            return jsonify(result), 400

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/auth/signin', methods=['POST'])
def signin():
    """用户登录

    Request Body:
        {
            "email": "user@example.com",
            "password": "password123"
        }

    Response:
        {
            "success": true,
            "user": {
                "id": "uuid",
                "email": "user@example.com",
                "display_name": "张三"
            },
            "session": {
                "access_token": "...",
                "refresh_token": "..."
            }
        }
    """
    try:
        data = request.get_json()
        email = data.get('email')
        password = data.get('password')

        if not email or not password:
            return jsonify({
                'success': False,
                'error': '邮箱和密码不能为空'
            }), 400

        auth_service = AuthService()
        result = auth_service.sign_in(email, password)

        if result['success']:
            return jsonify(result), 200
        elif result.get('retryable'):
            return jsonify(result), 503
        else:
            return jsonify(result), 401

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/auth/signout', methods=['POST'])
@require_auth
def signout():
    """用户登出

    Headers:
        Authorization: Bearer <access_token>

    Response:
        {
            "success": true,
            "message": "Signed out successfully"
        }
    """
    try:
        auth_header = request.headers.get('Authorization')
        token = auth_header.split(' ')[1] if auth_header else None

        auth_service = AuthService()
        result = auth_service.sign_out(token)

        return jsonify(result), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/auth/me', methods=['GET'])
@require_auth
def get_current_user():
    """获取当前登录用户信息

    Headers:
        Authorization: Bearer <access_token>

    Response:
        {
            "success": true,
            "user": {
                "id": "uuid",
                "email": "user@example.com",
                "display_name": "张三",
                "company": "...",
                "department": "..."
            }
        }
    """
    try:
        # request.user 由 require_auth 中间件设置
        user = request.user
        return jsonify({
            'success': True,
            'user': user
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/auth/refresh', methods=['POST'])
def refresh_token():
    """刷新访问令牌

    Request Body:
        {
            "refresh_token": "..."
        }

    Response:
        {
            "success": true,
            "session": {
                "access_token": "...",
                "refresh_token": "..."
            }
        }

    失败时**状态码本身就是给客户端的指令**,不要合并成一个 401:
        400  请求里没带 refresh_token
        401  这枚刷新令牌无效(invalid_token)—— 客户端必须清会话、重新登录
        503  上游不通(retryable)—— 客户端**不要**登出,过会儿重试
    """
    try:
        data = request.get_json()
        refresh_tok = data.get('refresh_token')

        if not refresh_tok:
            # 线上真出现过这个 400(2026-10-15 08:00:17,紧挨着一串刷不动的 401)。
            # 前端在 `!activeSession?.refresh_token` 时是**直接不发**的,所以走到这里
            # 说明浏览器跑的是**旧包**,或者 body 里 refresh_token 是 undefined
            # (JSON.stringify 会把 undefined 的键整个丢掉)。两种情况都不该靠猜。
            print('[auth] 刷新请求里没有 refresh_token(旧包?还是键被 stringify 丢了?)',
                  flush=True)
            return jsonify({
                'success': False,
                'error': 'Refresh token 不能为空'
            }), 400

        auth_service = AuthService()
        result = auth_service.refresh_token(refresh_tok)

        if result['success']:
            return jsonify(result), 200

        # **失败要吵。** 这里原来什么都不打印,线上只看得见一行 401 ——
        # 连「会话真的过期了」和「发来的东西根本不是刷新令牌」都分不出来,
        # 「登录已过期」因此查不出根因。形状(不是值)是唯一能区分两者的线索。
        print(f"[auth] 刷新失败 token_shape={refresh_token_shape(refresh_tok)} "
              f"retryable={result.get('retryable')} error={result.get('error')}", flush=True)
        if result.get('retryable'):
            # 上游(GoTrue)不通。**不能**让前端登出 —— 那会把一次网络抖动变成全员重新登录。
            return jsonify(result), 503
        return jsonify(result), 401

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/auth/profile', methods=['PUT'])
@require_auth
def update_profile():
    """更新用户资料

    Headers:
        Authorization: Bearer <access_token>

    Request Body:
        {
            "display_name": "新名字",
            "company": "公司名",
            "department": "部门"
        }

    Response:
        {
            "success": true,
            "profile": {...}
        }
    """
    try:
        data = request.get_json()
        user_id = request.user_id  # 由 require_auth 中间件设置

        auth_service = AuthService()
        result = auth_service.update_profile(user_id, data)

        if result['success']:
            return jsonify(result), 200
        else:
            return jsonify(result), 400

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# (设计工具的接口已搬到 design_api.py)


@app.route('/api/images/batch-crop', methods=['POST'])
def batch_crop_images():
    """批量裁剪图片并打包下载

    Request:
        - files: 多个图片文件
        - crop_box: 裁剪区域 JSON 字符串，格式 "[left, top, right, bottom]"
          例如: "[240, 220, 535, 515]"

    Response:
        - 返回 zip 文件包含所有裁剪后的图片
    """
    try:
        # 获取上传的文件
        files = request.files.getlist('files')
        if not files:
            return jsonify({'success': False, 'error': '请上传至少一张图片'}), 400

        # 获取裁剪区域参数（可选，使用默认值）
        crop_box_str = request.form.get('crop_box', '[240, 220, 535, 515]')
        try:
            crop_box = tuple(json.loads(crop_box_str))
            if len(crop_box) != 4:
                return jsonify({'success': False, 'error': '裁剪区域必须包含4个值: [left, top, right, bottom]'}), 400
        except:
            return jsonify({'success': False, 'error': '无效的裁剪区域格式'}), 400

        print(f"[BatchCrop] 接收到 {len(files)} 个文件，裁剪区域: {crop_box}")

        # 创建内存中的zip文件
        memory_file = io.BytesIO()

        with zipfile.ZipFile(memory_file, 'w', zipfile.ZIP_DEFLATED) as zipf:
            processed_count = 0

            for file in files:
                try:
                    # 检查文件类型
                    if not file.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp', '.gif')):
                        print(f"[BatchCrop] 跳过非图片文件: {file.filename}")
                        continue

                    # 读取图片
                    img = Image.open(file.stream)

                    # 裁剪图片
                    cropped = img.crop(crop_box)

                    # 保存裁剪后的图片到内存
                    img_byte_arr = io.BytesIO()
                    # 保持原始格式
                    img_format = img.format if img.format else 'PNG'
                    cropped.save(img_byte_arr, format=img_format)
                    img_byte_arr.seek(0)

                    # 添加到zip
                    zipf.writestr(file.filename, img_byte_arr.getvalue())
                    processed_count += 1

                    print(f"[BatchCrop] [OK] {file.filename} 裁剪完成")

                except Exception as e:
                    print(f"[BatchCrop] [ERROR] {file.filename} 处理失败: {str(e)}")
                    continue

            if processed_count == 0:
                return jsonify({'success': False, 'error': '没有成功处理任何图片'}), 400

        # 重置指针到开头
        memory_file.seek(0)

        print(f"[BatchCrop] 成功处理 {processed_count} 张图片")

        # 返回zip文件
        return send_file(
            memory_file,
            mimetype='application/zip',
            as_attachment=True,
            download_name=f'cropped_images_{datetime.now().strftime("%Y%m%d_%H%M%S")}.zip'
        )

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 报价单模块 ====================


# 报价相关 Bitable 表 ID（从环境变量读取，与 .env / Railway 变量对应）
_ERP_APP_TOKEN  = site_config.get('ERP_APP_TOKEN')
_PRODUCT_TABLE  = site_config.get('PRODUCT_TABLE_ID')
_CUSTOMER_TABLE = site_config.get('CUSTOMER_TABLE_ID')
_COST_TABLE     = site_config.get('COST_TABLE_ID')
_QUOTE_TABLE    = site_config.get('QUOTE_TABLE_ID')


@reads_table('table_id')  # 主数据 6 张表交给 master_data(MASTER_READ),其他表照旧
def _bitable_list_records(table_id: str, token: str, page_size: int = 500) -> list:
    """拉取 Bitable 表的所有记录（自动翻页）"""
    items = []
    page_token = None
    while True:
        params = {'page_size': page_size}
        if page_token:
            params['page_token'] = page_token
        url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records"
        resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, params=params)
        data = resp.json().get('data', {})
        items.extend(data.get('items') or [])
        if not data.get('has_more'):
            break
        page_token = data.get('page_token')
    return items


def _bitable_create_record(table_id: str, fields: dict, token: str) -> dict:
    """在 Bitable 表中新建一条记录，返回完整 record"""
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table_id}/records"
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"fields": fields}
    )
    return resp.json()


def _generate_quote_number(token: str) -> str:
    """生成报价单号 ZZ-Q-YYMM-NNNN，当月流水号自增"""
    from datetime import datetime
    now = datetime.now()
    prefix = f"ZZ-Q-{now.strftime('%y%m')}-"
    records = _bitable_list_records(_QUOTE_TABLE, token)
    this_month = []
    for r in records:
        f = r.get('fields', {})
        qno = (extract_text_from_array(f.get('报价编号', ''))
               or extract_text_from_array(f.get('报价单号', '')))
        if isinstance(qno, str) and qno.startswith(prefix):
            this_month.append(qno)
    if not this_month:
        seq = 1
    else:
        seqs = []
        for qno in this_month:
            try:
                seqs.append(int(qno.split('-')[-1]))
            except (ValueError, IndexError):
                pass
        seq = (max(seqs) + 1) if seqs else 1
    return f"{prefix}{seq:04d}"


def _make_quote_pdf(ctx: dict) -> bytes:
    """
    用 WeasyPrint 渲染报价单 HTML 模板，返回 PDF bytes。
    ctx 包含模板所需的所有变量。
    """
    template_dir = os.path.join(backend_path, 'templates')
    env = Environment(loader=FileSystemLoader(template_dir))
    env.globals.update(site_config.template_globals())
    template = env.get_template('quotation.html')
    html_str = template.render(**ctx)

    # 字体路径提供给 WeasyPrint（CSS @font-face 会用到）
    font_path = os.path.join(backend_path, 'fonts')
    base_url = f"file://{font_path}/"

    pdf_bytes = WeasyHTML(string=html_str, base_url=base_url).write_pdf()
    return pdf_bytes


def _upload_quote_pdf(pdf_bytes: bytes, file_name: str, token: str) -> str:
    """上传 PDF 到飞书云盘（归属报价记录表），返回 file_token"""
    url = "https://open.feishu.cn/open-apis/drive/v1/medias/upload_all"
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}"},
        data={
            "file_name": file_name,
            "parent_type": "bitable_file",
            "parent_node": _ERP_APP_TOKEN,
            "size": str(len(pdf_bytes)),
        },
        files={"file": (file_name, pdf_bytes, "application/pdf")}
    )
    result = resp.json()
    if result.get('code') != 0:
        raise RuntimeError(f"飞书上传失败: {result.get('msg')}")
    return result['data']['file_token']


@app.route('/api/erp/customers', methods=['GET'])
def list_customers():
    """GET /api/erp/customers — 返回客户列表供前端下拉"""
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        records = _bitable_list_records(_CUSTOMER_TABLE, token)
        from master_data import disabled_ids, CUSTOMER
        off = disabled_ids(CUSTOMER)        # ERP 里停用的客户:开新单选不到
        customers = []
        for r in records:
            if r['record_id'] in off:
                continue
            f = r.get('fields', {})
            short_name = extract_text_from_array(f.get('简称', ''))
            full_name  = extract_text_from_array(f.get('全称', ''))
            display    = short_name or full_name or r['record_id']
            customers.append({
                'record_id': r['record_id'],
                'name':      display,
                'full_name': full_name or display,
            })
        customers.sort(key=lambda x: x['name'])
        return jsonify({'success': True, 'customers': customers})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/products', methods=['GET'])
def list_products():
    """GET /api/erp/products?customer_record_id=xxx — 返回产品列表（按客户过滤）"""
    customer_record_id = request.args.get('customer_record_id')
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        records = _bitable_list_records(_PRODUCT_TABLE, token)
        products = []
        for r in records:
            f = r.get('fields', {})
            # 按客户 SingleLink 过滤：客户字段格式 [{'record_ids': [...], 'text': '...'}]
            if customer_record_id:
                linked = f.get('客户', [])
                ids = []
                if isinstance(linked, list):
                    for lk in linked:
                        ids.extend(lk.get('record_ids') or [])
                if customer_record_id not in ids:
                    continue
            name = extract_text_from_array(f.get('产品名称', '')) or r['record_id']
            part = extract_text_from_array(f.get('产品料号', '')) \
                or str(f.get('手动料号', ''))
            label = f"{name}（{part}）" if part else name
            products.append({
                'record_id': r['record_id'],
                'name':      label,
                'part_number': part,
            })
        return jsonify({'success': True, 'products': products})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/quote/download/<file_token>', methods=['GET'])
def download_quote_pdf(file_token: str):
    """GET /api/erp/quote/download/<file_token> — 代理下载飞书 PDF

    飞书新 API：bitable 附件文件不能直接 GET medias/{token}/download，
    需要先 POST batch_get_tmp_download_url 拿临时 URL，再用那个 URL 取实际字节。
    """
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        extra = json.dumps({'bitablePerm': {'tableId': _QUOTE_TABLE, 'rev': 0}})
        tmp_resp = requests.get(
            'https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
            headers={'Authorization': f'Bearer {token}'},
            params={'file_tokens': file_token, 'extra': extra},
            timeout=30,
        )
        tmp_data = tmp_resp.json()
        if tmp_data.get('code') != 0:
            return jsonify({
                'success': False,
                'error': f"获取临时下载链接失败: {tmp_data.get('msg')}",
                'feishu_resp': tmp_data,
            }), 500
        urls = tmp_data.get('data', {}).get('tmp_download_urls', [])
        if not urls:
            return jsonify({'success': False, 'error': '飞书未返回下载链接（file_token 可能无效或已过期）'}), 500
        dl = requests.get(urls[0]['tmp_download_url'], timeout=60)
        if dl.status_code != 200:
            return jsonify({'success': False, 'error': f'下载实际文件失败 HTTP {dl.status_code}'}), 500
        return Response(
            dl.content,
            content_type='application/pdf',
            headers={'Content-Disposition': f'inline; filename="{file_token}.pdf"'},
        )
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/quote/product-cost', methods=['GET'])
def get_quote_product_cost():
    """
    GET /api/erp/quote/product-cost?product_record_id=xxx
    返回产品成本信息及建议报价（25/30/35%毛利）
    """
    product_record_id = request.args.get('product_record_id')
    if not product_record_id:
        return jsonify({'success': False, 'error': '缺少 product_record_id'}), 400

    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        records = _bitable_list_records(_COST_TABLE, token)
        cost_record = None
        for r in records:
            linked = r.get('fields', {}).get('产品', [])
            if isinstance(linked, list) and linked:
                link_ids = linked[0].get('record_ids') or []
                if product_record_id in link_ids:
                    cost_record = r['fields']
                    break

        if not cost_record:
            return jsonify({'success': False, 'error': '未找到该产品的成本记录'}), 404

        cost = float(cost_record.get('综合成本_含税') or 0)
        default_margin = float(cost_record.get('目标毛利率(%)') or 30)
        notes = cost_record.get('备注', '')

        def suggested(margin_pct):
            if cost <= 0:
                return 0
            return round(cost / (1 - margin_pct / 100), 2)

        return jsonify({
            'success': True,
            'cost_incl_tax': cost,
            'default_margin_pct': default_margin,
            'cost_notes': notes if isinstance(notes, str) else '',
            'suggested_25': suggested(25),
            'suggested_30': suggested(30),
            'suggested_35': suggested(35),
        })

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/erp/quotes', methods=['GET'])
def list_quotes():
    """GET /api/erp/quotes — 报价记录列表"""
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

    try:
        records = _bitable_list_records(_QUOTE_TABLE, token)
        from datetime import datetime, timedelta

        result = []
        for r in records:
            f = r.get('fields', {})

            # 有效期至
            quote_date_ms = f.get('报价日期')
            # 兼容老半角括号 / 新全角括号字段名
            validity_days = int(f.get('有效期(天)') or f.get('有效期（天）') or 30)
            if quote_date_ms:
                quote_dt = datetime.fromtimestamp(quote_date_ms / 1000)
                expires_dt = quote_dt + timedelta(days=validity_days)
                expires_str = expires_dt.strftime('%Y-%m-%d')
                is_valid = expires_dt > datetime.now()
            else:
                expires_str = ''
                is_valid = False

            # 客户名称
            customer_val = f.get('客户', [])
            customer_name = ''
            if isinstance(customer_val, list) and customer_val:
                customer_name = customer_val[0].get('text', '') or customer_val[0].get('name', '')

            # PDF file_token
            pdf_list = f.get('PDF附件', [])
            pdf_file_token = pdf_list[0].get('file_token', '') if isinstance(pdf_list, list) and pdf_list else ''

            # 报价产品 现在是 Link：取 link 第一个的 text
            product_val = f.get('报价产品', [])
            product_name = ''
            if isinstance(product_val, list) and product_val:
                product_name = product_val[0].get('text', '') or product_val[0].get('name', '')
            elif isinstance(product_val, str):
                product_name = product_val

            result.append({
                'record_id': r['record_id'],
                # 优先取「报价编号」(我们写入的字符串)，回退到 AutoNumber 「报价单号」
                'quote_number': extract_text_from_array(f.get('报价编号', '')) or
                                extract_text_from_array(f.get('报价单号', '')),
                'customer': customer_name,
                'product': product_name,
                'part_number': extract_text_from_array(f.get('产品料号', '')),
                'quote_date': datetime.fromtimestamp(quote_date_ms / 1000).strftime('%Y-%m-%d') if quote_date_ms else '',
                'expires_at': expires_str,
                'validity_days': validity_days,
                'is_valid': is_valid,
                'total_ref': f.get('总金额参考', 0),
                'pdf_file_token': pdf_file_token,
                'notes': extract_text_from_array(f.get('备注', '')),
                'creator': extract_text_from_array(f.get('创建人', '')),
                'tiers_json': extract_text_from_array(f.get('梯度报价JSON', '[]')),
            })

        result.sort(key=lambda x: x['quote_number'], reverse=True)
        return jsonify({'success': True, 'quotes': result})

    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# 报价方联系人 <-> 邮箱 一对一(报价单抬头用)
QUOTE_CONTACTS = site_config.get_json('QUOTE_CONTACTS', [])   # [{name, email, phone}]
QUOTE_DEFAULT_CONTACT = site_config.get('QUOTE_DEFAULT_CONTACT')


@app.route('/api/erp/quote/contacts', methods=['GET'])
def quote_contacts():
    """报价方联系人清单(人员与邮箱一对一),前端下拉用"""
    return jsonify({'success': True, 'items': QUOTE_CONTACTS, 'default': QUOTE_DEFAULT_CONTACT})


class QuoteValidationError(ValueError):
    """Pre-write input validation failure on quotation routes (no side effects committed)."""


def _build_quote_ctx(data, token, quote_number):
    """报价单模板上下文。支持多产品(items[])与旧单产品(product_record_id)两种入参。"""
    from datetime import datetime, timedelta

    customer_record_id = data.get('customer_record_id')
    seller_record_id = data.get('seller_record_id')
    validity_days = int(data.get('validity_days') or 30)
    notes = data.get('notes', '')
    terms = data.get('terms') or []
    if not terms:
        terms = [
            '以上报价均为含税价（增值税税率13%），不含运费，运费另行核算。',
            '本报价单有效期 %d 天，逾期请重新询价。' % validity_days,
            '如遇原材料价格大幅波动，本公司保留调整报价的权利，双方协商确认后执行。',
            '此报价包含关税与 DDP 运费，不再收取额外费用。',
        ]

    customer_url = "https://open.feishu.cn/open-apis/bitable/v1/apps/%s/tables/%s/records/%s" % (
        _ERP_APP_TOKEN, _CUSTOMER_TABLE, customer_record_id)
    cust_data = requests.get(customer_url, headers={"Authorization": "Bearer " + token}).json()
    if cust_data.get('code') != 0:
        raise QuoteValidationError("获取客户信息失败: %s" % cust_data.get('msg'))
    cust_fields = cust_data['data']['record']['fields']
    customer_name = (extract_text_from_array(cust_fields.get('全称', ''))
                     or extract_text_from_array(cust_fields.get('简称', '')) or '（客户名称）')
    # 客户联系人/电话:前端手填优先,其次客户表(表里常为空)
    contact_person = (str(data.get('contact_person') or '').strip()
                      or extract_text_from_array(cust_fields.get('联系人', '')) or '')
    contact_phone = (str(data.get('contact_phone') or '').strip()
                     or extract_text_from_array(cust_fields.get('联系电话', '')) or '')

    raw_items = data.get('items')
    if not raw_items:
        raw_items = [{'product_record_id': data.get('product_record_id'),
                      'tiers': data.get('tiers') or [], 'notes': ''}]
    items = []
    first_product = ''
    for it in raw_items:
        prid = it.get('product_record_id')
        if not prid:
            continue
        purl = "https://open.feishu.cn/open-apis/bitable/v1/apps/%s/tables/%s/records/%s" % (
            _ERP_APP_TOKEN, _PRODUCT_TABLE, prid)
        pdata = requests.get(purl, headers={"Authorization": "Bearer " + token}).json()
        if pdata.get('code') != 0:
            raise QuoteValidationError("获取产品信息失败: %s" % pdata.get('msg'))
        pf = pdata['data']['record']['fields']
        pname = extract_text_from_array(pf.get('产品名称', '')) or '（产品名称）'
        pno = extract_text_from_array(pf.get('产品料号', '')) or str(pf.get('手动料号', ''))
        first_product = first_product or pname
        items.append({
            'product_record_id': prid,
            'product_name': pname,
            'part_number': pno,
            'notes': it.get('notes') or '',
            'tiers': [{'qty_desc': t['qty_desc'], 'unit_price': float(t['unit_price'])}
                      for t in (it.get('tiers') or [])],
        })
    if not items:
        raise QuoteValidationError('至少需要一个产品')

    seller_info = {'name_cn': '', 'name_en': '', 'address_cn': '', 'address_en': '',
                   'phone': '', 'email': '', 'tax_no': '', 'contact': ''}
    if seller_record_id:
        seller_table_id = site_config.get('SELLER_TABLE_ID')
        surl = "https://open.feishu.cn/open-apis/bitable/v1/apps/%s/tables/%s/records/%s" % (
            _ERP_APP_TOKEN, seller_table_id, seller_record_id)
        sdata = requests.get(surl, headers={"Authorization": "Bearer " + token}).json()
        if sdata.get('code') == 0:
            sf = sdata.get('data', {}).get('record', {}).get('fields', {})
            seller_info = {
                'name_cn': extract_text_from_array(sf.get('公司名_中文', '')),
                'name_en': extract_text_from_array(sf.get('公司名_英文', '')),
                'address_cn': extract_text_from_array(sf.get('地址_中文', '')),
                'address_en': extract_text_from_array(sf.get('地址_英文', '')),
                'phone': extract_text_from_array(sf.get('电话', '')),
                'email': extract_text_from_array(sf.get('邮箱', '')),
                'tax_no': extract_text_from_array(sf.get('税号', '')),
                'contact': extract_text_from_array(sf.get('联系人', '')),
            }
    # 报价方联系人:可选,默认 QUOTE_DEFAULT_CONTACT;邮箱与人一对一(不跟主体表走)
    sel = str(data.get('seller_contact') or QUOTE_DEFAULT_CONTACT).strip()
    hit = None
    for c in QUOTE_CONTACTS:
        if c['name'] == sel:
            hit = c
            break
    if hit:
        seller_info['contact'] = hit['name']
        seller_info['email'] = hit['email']
        if hit.get('phone'):
            seller_info['phone'] = hit['phone']

    from inbound_api import _pick_seal, _seal_data_url
    seal_url = _seal_data_url(_pick_seal(seller_info.get('name_cn') or site_config.get('COMPANY_LEGAL_NAME')))

    today = datetime.now()
    expires_dt = today + timedelta(days=validity_days)
    ctx = {
        'quote_number': quote_number,
        'customer_name': customer_name,
        'contact_person': contact_person,
        'contact_phone': contact_phone,
        'quote_date': today.strftime('%Y-%m-%d'),
        'expires_at': expires_dt.strftime('%Y-%m-%d'),
        'validity_days': validity_days,
        'notes': notes,
        'terms': terms,
        'seller': seller_info,
        'seal_url': seal_url,
        'items': items,
    }
    meta = {
        'customer_short': extract_text_from_array(cust_fields.get('简称', '')) or customer_name,
        'first_product': first_product,
        'expires_at': expires_dt.strftime('%Y-%m-%d'),
        'today_ms': int(today.timestamp() * 1000),
        'validity_days': validity_days,
        'notes': notes,
        'items': items,
    }
    return ctx, meta


@app.route('/api/erp/quote/preview', methods=['POST'])
def preview_quote():
    """预览:同一套上下文渲染PDF直接回流,不写飞书、不占用单号"""
    if not WEASYPRINT_AVAILABLE:
        return jsonify({'success': False, 'error': 'WeasyPrint 未安装，无法生成 PDF', 'effect_state': 'not_started'}), 500
    data = request.get_json() or {}
    if not data.get('customer_record_id'):
        return jsonify({'success': False, 'error': '缺少客户', 'effect_state': 'not_started'}), 400
    if not data.get('items') and not data.get('product_record_id'):
        return jsonify({'success': False, 'error': '至少选择一个产品', 'effect_state': 'not_started'}), 400
    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token', 'effect_state': 'not_started'}), 500
    try:
        ctx, _ = _build_quote_ctx(data, token, '(预览)')
        pdf_bytes = _make_quote_pdf(ctx)
        from flask import Response
        return Response(pdf_bytes, mimetype='application/pdf',
                        headers={'Content-Disposition': 'inline; filename="quote-preview.pdf"'})
    except QuoteValidationError as e:
        return jsonify({'success': False, 'error': str(e), 'effect_state': 'not_started'}), 400
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e), 'effect_state': 'not_started'}), 500


@app.route('/api/erp/generate-quote', methods=['POST'])
@writes_tables('报价记录表')  # 写完把这几张表刷进副本(W2-1)
def generate_quote():
    """
    POST /api/erp/generate-quote
    Body:
      customer_record_id  必填
      items               [{product_record_id, tiers:[{qty_desc,unit_price}], notes}]  多产品
      product_record_id   兼容旧版单产品(与 tiers 搭配)
      seller_record_id / seller_contact / contact_person / contact_phone
      validity_days / notes / terms / creator
    """
    if not WEASYPRINT_AVAILABLE:
        return jsonify({'success': False, 'error': 'WeasyPrint 未安装，无法生成 PDF', 'effect_state': 'not_started'}), 500

    data = request.get_json() or {}
    creator = data.get('creator', '')
    if not data.get('customer_record_id'):
        return jsonify({'success': False, 'error': '缺少 customer_record_id', 'effect_state': 'not_started'}), 400
    if not data.get('items') and not data.get('product_record_id'):
        return jsonify({'success': False, 'error': '至少选择一个产品', 'effect_state': 'not_started'}), 400

    token = get_tenant_token()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token', 'effect_state': 'not_started'}), 500

    try:
        quote_number = _generate_quote_number(token)
        ctx, meta = _build_quote_ctx(data, token, quote_number)
        items = meta['items']

        pdf_bytes = _make_quote_pdf(ctx)

        safe_customer = meta['customer_short'].replace('/', '_').replace(' ', '')[:10]
        safe_product = meta['first_product'].replace('/', '_').replace(' ', '')[:15]
        if len(items) > 1:
            safe_product = '%s等%d款' % (safe_product, len(items))
        file_name = "%s_%s_%s.pdf" % (quote_number, safe_customer, safe_product)

        file_token = _upload_quote_pdf(pdf_bytes, file_name, token)

        # 写飞书报价记录:多产品时「报价产品」Link 写多个,料号/梯度JSON 汇总
        all_tiers = []
        for it in items:
            for t in it['tiers']:
                all_tiers.append({'product': it['product_name'],
                                  'qty_desc': t['qty_desc'], 'unit_price': t['unit_price']})
        first_price = items[0]['tiers'][0]['unit_price'] if items and items[0]['tiers'] else 0
        record_fields = {
            '报价编号': quote_number,
            '客户': [data['customer_record_id']],
            '报价产品': [it['product_record_id'] for it in items],
            '报价日期': meta['today_ms'],
            '有效期(天)': meta['validity_days'],
            '产品料号': ' / '.join(it['part_number'] for it in items if it['part_number']),
            '梯度报价JSON': json.dumps(all_tiers, ensure_ascii=False),
            '总金额参考': float(first_price),
            'PDF附件': [{'file_token': file_token}],
            '备注': meta['notes'],
            '创建人': creator,
        }
        create_resp = _bitable_create_record(_QUOTE_TABLE, record_fields, token)
        if create_resp.get('code') != 0:
            return jsonify({
                'success': False,
                'error': "写入报价记录失败: %s（PDF 已生成 file_token=%s，需手动关联或重试）" % (
                    create_resp.get('msg'), file_token),
                'file_token': file_token,
                'quote_number': quote_number,
            }), 500

        record_id = create_resp.get('data', {}).get('record', {}).get('record_id', '')
        return jsonify({
            'success': True,
            'quote_number': quote_number,
            'record_id': record_id,
            'file_token': file_token,
            'expires_at': meta['expires_at'],
            'file_name': file_name,
            'product_count': len(items),
        })

    except QuoteValidationError as e:
        return jsonify({'success': False, 'error': str(e), 'effect_state': 'not_started'}), 400
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 主函数 ====================

def main():
    """启动 Flask 服务器"""
    # 配置
    host = '0.0.0.0'  # Railway 需要监听所有接口
    port = int(os.environ.get('PORT', 6001))  # Railway 提供 PORT 环境变量
    # 调试模式只在本机明确打开(FLASK_DEBUG=1)。以前是"没设 FLASK_ENV=production 就开",
    # 线上没设,于是一直开着:出错时会把调用栈页面直接回给访问者。
    debug = os.environ.get('FLASK_DEBUG') == '1'

    print("=" * 80)
    print("SOAI Flask API Starting...")
    print("=" * 80)
    print(f"Address: http://{host}:{port}")
    print(f"Debug mode: {'ON' if debug else 'OFF'}")
    print(f"CORS: Enabled (Next.js frontend access)")
    print(f"DeepSeek API: {'[OK] Configured' if llm.configured() else '[X] Not configured'}")
    print("=" * 80)
    print("\n可用端点:")
    print("  GET  /api/health                    - 健康检查")
    print("  POST /api/recommend                 - 推荐智能默认值")
    print("  POST /api/optimize                  - 提交优化任务")
    print("  GET  /api/status/<run_id>           - 查询任务状态")
    print("  GET  /api/results/<run_id>          - 获取优化结果")
    print("  GET  /api/configs                   - 列出所有配置")
    print("  GET  /api/config/<name>             - 获取指定配置")
    print("  POST /api/chat                      - AI 对话（DeepSeek）")
    print("  POST /api/share/create              - 创建分享")
    print("  GET  /api/share/<code>              - 获取分享详情")
    print("  GET  /api/share/my-shares           - 我的分享列表")
    print("  DELETE /api/share/<share_id>        - 删除分享")
    print("  POST /api/designs/duplicate-result  - 复制结果到我的项目")
    print("\n按 Ctrl+C 停止服务器\n")

    # 后台定时任务：每小时同步产线数据+补序号，每天08:00出AI日报
    # 下面 app.run 用的是 use_reloader=False，单进程，不会起两份调度器。
    # （不按 debug 决定开不开定时任务：定时任务由 SCHEDULER_ENABLED 控制，与调试模式无关）
    try:
        import scheduler
        scheduler.start(app)
    except Exception as _e:
        print(f'[scheduler] 启动失败(不影响主服务): {_e}')

    # 启动服务器
    app.run(host=host, port=port, debug=debug, use_reloader=False)


if __name__ == '__main__':
    main()
