# -*- coding: utf-8 -*-
"""「AI 私聊回执」的只读入口:机器人私下跟谁说了什么、他回了没有、他名下的事还开着没有。

三件事,一件都不多:
  1. **认人**:身份只从登录态来(request.user),不读任何 X-Actor-* 请求头 —— 浏览器
     同源请求可以自带这些头,信它们等于把隔离交给攻击者。
  2. **挡人**:`role_api.is_admin` 闸门。这一页的内容是"某个人被私下说了什么",
     比 ERP 里其它接口敏感得多,不是"登录了就能看"。
  3. **转发**:把请求转给独立部署的 coo 服务,把它的 json 原样给前端。

**恒带 `dry=1`(写在代码里,不由前端传)。** coo 那边的 `/receipt` 是 POST 就真发私聊,
所以这个口**结构上不可能**发出一封私聊 —— 前端再怎么传参、传 body,都不会漏。
只有 coo 自己的 17:30 定时任务(`job_receipt`)会真发。
"""
import os

import requests as _rq
from flask import Blueprint, jsonify, request

import role_api
from middleware.auth_middleware import require_auth

coo_bp = Blueprint('coo', __name__)

COO_BASE = (os.getenv('COO_BASE') or os.getenv('COO_URL') or '').rstrip('/')
COO_KEY = os.getenv('COO_KEY', '')
TIMEOUT = (10, 120)        # (连接, 读):judge=0 时只读缓存,但读库那几跳不总是快


def _email():
    u = getattr(request, 'user', None) or {}
    return (u.get('email') or '').strip().lower()


@coo_bp.route('/api/erp/coo/tasks', methods=['GET'])
@require_auth
def coo_tasks():
    """Admin-only work board. Viewer roles come exclusively from authenticated ERP state."""
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    if not COO_BASE or not COO_KEY:
        return jsonify({'success': False, 'error': 'COO 服务未配置'}), 503
    from assistant_api import _coo_headers, _me
    try:
        response = _rq.get(f'{COO_BASE}/work/board', headers=_coo_headers(_me(), 'task-board'), timeout=(10, 120))
        response.raise_for_status()
        data = response.json()
        if not data.get('success'):
            raise ValueError('unsuccessful board response')
    except Exception:
        return jsonify({'success': False, 'error': '任务数据读取失败，请稍后刷新'}), 502
    from coo_projects import products, issue_products, order_products, decorate
    try:
        from harness_api import _sb
        catalog = products()
        try:
            issues = issue_products(data['items'], _sb(), catalog)
        except Exception:
            issues = {}
            data['scope_warning'] = '品质议题的产品关联暂未读全；无法确认的事项保留待确认。'
        try:
            orders = order_products(data['items'], _sb(), catalog)
        except Exception:
            orders = {}
        decorate(data, catalog, issues, orders)
    except Exception:
        decorate(data, [])
        data.update(products_ok=False, scope_warning='产品目录读取失败，无法确认的项目保留待确认，原任务仍完整保留。')
    result = jsonify(data)
    result.headers['Cache-Control'] = 'no-store'
    return result


@coo_bp.route('/api/erp/coo/matters', methods=['GET'])
@coo_bp.route('/api/erp/coo/matters/<task_no>', methods=['GET'])
@require_auth
def coo_matters(task_no=None):
    """Proxy recorded matter evidence for ERP administrators using server-owned identity only."""
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    if not COO_BASE or not COO_KEY:
        return jsonify({'success': False, 'error': 'COO 服务未配置'}), 503
    import re
    if task_no and not re.fullmatch(r'T-[0-9]{8}-[0-9]+', task_no):
        return jsonify({'success': False, 'error': '事项编号无效'}), 400
    params = {key: request.args.get(key, '').strip() for key in ('q', 'person')}
    if len(params['q']) > 200 or len(params['person']) > 100:
        return jsonify({'success': False, 'error': '查询条件过长'}), 400
    if task_no:
        offset = request.args.get('offset', '0')
        if not offset.isascii() or not offset.isdecimal():
            return jsonify({'success': False, 'error': '历史记录页码无效'}), 400
        params['offset'] = offset
    from assistant_api import _coo_headers, _me
    try:
        suffix = '/' + task_no if task_no else ''
        response = _rq.get(f'{COO_BASE}/work/matters{suffix}', params=params,
                           headers=_coo_headers(_me(), 'people-matters'), timeout=TIMEOUT)
        if response.status_code in (400, 403, 404):
            message = {400: '台账尚未就绪或查询条件无效', 403: '仅管理员可见', 404: '未找到该事项'}
            return jsonify({'success': False, 'error': message[response.status_code]}), response.status_code
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not data.get('success'):
            raise ValueError('Unsuccessful matter response')
    except Exception:
        return jsonify({'success': False, 'error': '人员与事项台账读取失败，请稍后重试'}), 502
    result = jsonify(data)
    result.headers['Cache-Control'] = 'no-store'
    return result


@coo_bp.route('/api/erp/coo/tasks', methods=['POST'])
@require_auth
def coo_task_create():
    """Register a task with an explicit business category and an active Feishu assignee."""
    if not role_api.is_admin(_email()):
        return jsonify({'success': False, 'error': '仅管理员可登记任务'}), 403
    if not COO_BASE or not COO_KEY:
        return jsonify({'success': False, 'error': 'COO 服务未配置'}), 503
    from assistant_api import _coo_headers, _me
    from coo_tasks import create_task
    from harness_api import _sb, task_add
    try:
        me = _me()
        response = _rq.get(f'{COO_BASE}/work/board/people', headers=_coo_headers(me, 'task-board-create'), timeout=(10, 45))
        response.raise_for_status()
        directory = response.json()
        if not directory.get('success'):
            raise RuntimeError('通讯录读取失败')
        from coo_projects import products
        body = request.get_json(silent=True)
        catalog = products() if isinstance(body, dict) and body.get('scope_kind') == 'product' else []
        row = create_task(body, directory['people'], me, _sb(), task_add, catalog)
        return jsonify({'success': True, 'task': row})
    except ValueError as error:
        return jsonify({'success': False, 'error': str(error)}), 400
    except Exception:
        return jsonify({'success': False, 'uncertain': True,
                        'error': '登记暂未确认，请保留当前表单，用同一次提交重试以避免重复任务'}), 503


@coo_bp.route('/api/erp/coo/receipt', methods=['GET'])
@require_auth
def coo_receipt():
    """近 24 小时发出去的私聊 + 对方的回复 + 他名下任务的 ERP 登记状态。

    查询参数(都可省):
      * `judge=0` 右栏**只认缓存、不调模型**(不花模型钱;默认 1 = 缓存变了才重读)
      * `force=1` 无视缓存重读一遍右栏(会调模型,慢且花钱 —— 手动点「重读」才传)

    返回的是**结构化数据**(人的、发的原文、他回的原文、群里的话、左栏状态、右栏判断
    与判断时间),不是渲染好的文本 —— 渲染在 coo 那边是给飞书私聊用的,网页自己排版。
    `text` 字段同时给一份,方便对照"发出去的原样"。

    **没有 `date` 参数。** 窗口是 coo 里写死的"近 24 小时"(昨天 17:30 的收工提醒 +
    今天的早派工,以及它们的回复)—— 按任意日期回溯要改 coo 的取数,不是这一版的事。
    这里不接一个"收了但没用"的参数:那会让人以为挑日期生效了。
    """
    email = _email()
    if not role_api.is_admin(email):
        # 明确的 403,不是"查出来过滤掉" —— 这一页整页都是别人的私聊记录。
        return jsonify({'success': False, 'error': '仅管理员可见'}), 403
    if not COO_BASE:
        return jsonify({'success': False, 'error': 'COO_BASE 未配置(回执页需要指向 coo 服务)'}), 503
    params = {'dry': '1',                       # 写死:这个口永远不发消息
              'judge': '0' if request.args.get('judge') == '0' else '1'}
    if request.args.get('force') == '1':
        params['force'] = '1'
    try:
        r = _rq.get(f'{COO_BASE}/receipt', params=params, timeout=TIMEOUT,
                    headers={'X-COO-Key': COO_KEY} if COO_KEY else {})
    except Exception as e:
        return jsonify({'success': False, 'error': f'连不上 coo 服务:{str(e)[:200]}'}), 502
    try:
        data = r.json()
    except Exception:
        return jsonify({'success': False,
                        'error': f'coo 返回的不是 json(HTTP {r.status_code}):{r.text[:200]}'}), 502
    if r.status_code >= 300 or not data.get('success'):
        return jsonify({'success': False,
                        'error': data.get('error') or f'coo 返回 HTTP {r.status_code}'}), 502
    # dry 与 judged 如实带出去:前端据此说明"这一页看的是预览/缓存",不假装是实时全量。
    return jsonify({'success': True, 'viewer': email,
                    'dry': bool(data.get('dry')), 'judged': bool(data.get('judged')),
                    'date': data.get('date'), 'window_hours': data.get('window_hours'),
                    'p2p_map': data.get('p2p_map'), 'unreachable': data.get('unreachable') or [],
                    'people': data.get('people') or [], 'text': data.get('text') or ''})
