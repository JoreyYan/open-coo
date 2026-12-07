"""SOAI 助手用的 ERP 查询接口目录:实时列出后端所有 GET 接口及其说明。

助手不是一个模块接一个工具,而是先查这里知道"有哪些接口、各查什么",再用通用只读查询去调。
目录直接从 Flask 路由表生成,新加的接口自动出现,不用维护第二份清单;接口的 docstring 就是说明,
写清楚查询参数(如 "query: ?deployment_id=xxx")助手才会用。只认 coo 的服务密钥。
"""
import hmac
import inspect
import os

from flask import Blueprint, current_app, jsonify, request

erp_catalog_bp = Blueprint('erp_catalog', __name__)


@erp_catalog_bp.get('/api/erp/_catalog')
def erp_catalog():
    """ERP 全部 GET 接口(路径、路径参数、说明)。仅限带 X-COO-Key 的内部调用。"""
    expected = os.getenv('COO_KEY', '')
    if not expected or not hmac.compare_digest(expected, request.headers.get('X-COO-Key', '')):
        return jsonify(success=False, error='Service authentication required'), 401
    routes = []
    for rule in current_app.url_map.iter_rules():
        if 'GET' not in (rule.methods or ()) or not rule.rule.startswith('/api/') or rule.rule == '/api/erp/_catalog':
            continue
        view = current_app.view_functions.get(rule.endpoint)
        routes.append({'path': rule.rule, 'path_args': sorted(rule.arguments),
                       'doc': (inspect.getdoc(view) or '')[:600]})
    routes.sort(key=lambda r: r['path'])
    return jsonify(success=True, routes=routes)
