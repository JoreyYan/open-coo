# -*- coding: utf-8 -*-
"""新料号维护接口(基础物料清单 8 位料号 ↔ ZB 对照),给 /erp/material-list 的「新料号对照」用。

原列表与维护接口须真实登录,写入还须主数据维护权限。lookup仅新增真实登录或已核验COO身份的只读查询,不改变维护接口鉴权。
  GET  /api/erp/materials                               全部新料号 + 各自的 ZB 对照 + 我能不能改
  GET  /api/erp/materials/lookup?q=...                   正式新号/旧ZB/厂家型号反查,保留候选、来源与停用状态
  POST /api/erp/materials                               新建 {values: {code, name, description, unit, project, attr, maker, note}}
  POST /api/erp/materials/<code>                        修改 {values}
  POST /api/erp/materials/<code>/disable | enable       停用 / 启用 {reason?}
  POST /api/erp/materials/<code>/zb                     加对照 {zb_code, note?, confidence?}
  POST /api/erp/materials/<code>/zb/<zb>/confirm        较可能 → 核对无误
  POST /api/erp/materials/<code>/zb/<zb>/remove         去掉这条对照
表结构 sql/md_material.sql;表还没建时返回 503 + need_sql。
"""
import traceback
import hmac
import os
from functools import wraps
from urllib.parse import unquote

from flask import Blueprint, jsonify, request

import material_codes as mc

material_codes_bp = Blueprint('material_codes', __name__)


def _endpoint(write=False):
    def deco(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            from md_write_api import actor, can_edit
            try:
                who = actor()
                if write and not can_edit(who):
                    return jsonify(success=False, error='没有主数据维护权限(找管理员在权限页加「主数据维护」)'), 403
                return fn(who, *args, **kwargs)
            except PermissionError as e:
                return jsonify(success=False, error=str(e)), 401
            except mc.MaterialError as e:
                return jsonify(success=False, error=str(e), need_sql=e.status == 503), e.status
            except Exception as e:
                traceback.print_exc()
                return jsonify(success=False, error=f'{type(e).__name__}: {e}'[:300]), 500
        return wrapped
    return deco


def _body():
    return request.get_json(silent=True) or {}


def _code(code):
    code = str(code or '').strip()
    if not mc.CODE_RE.fullmatch(code):
        raise mc.MaterialError('新料号要 8 位数字', 404)
    return code


@material_codes_bp.route('/api/erp/materials', methods=['GET'])
@_endpoint()
def materials_list(who):
    """新料号、正式料号、8位料号与旧ZB/ZBR对照；完整主档仅真实登录可读。厂牌反查用/api/erp/materials/lookup?q=...；新号是否来自金蝶需另核实来源。"""
    from md_write_api import can_edit
    sb = mc._sb()
    items = mc.load_all(sb)
    names = mc.subitem_names([l['zb_code'] for m in items for l in m['zbs']], sb)
    for m in items:
        for l in m['zbs']:
            l['zb_name'] = names.get(l['zb_code'], '')
    resp = jsonify(success=True, items=items, can_edit=can_edit(who))
    resp.headers['Cache-Control'] = 'no-store'
    return resp


def _lookup_actor():
    """Verify this read only; service credentials never authorize a material write."""
    if request.headers.get('X-COO-Key') is not None:
        if request.headers.get('X-Actor-Surface') == 'system':
            expected = os.getenv('COO_KEY', '')
            if not expected or not hmac.compare_digest(expected, request.headers.get('X-COO-Key', '')):
                raise mc.MaterialError('SOAI服务认证失败', 401)
            configured = os.getenv('SOAI_ERP_SERVICE_EMAIL', '').strip().lower()
            email = unquote(request.headers.get('X-Actor-Email', '')).strip().lower()
            if not configured or email != configured or request.headers.get('X-SOAI-ERP-Principal') != 'david':
                raise mc.MaterialError('后台只读查询须使用服务器已配置的David身份', 403)
            return configured
        from subitem_ai_api import _actor, ApplicationError
        try:
            return _actor()['email']
        except ApplicationError as error:
            raise mc.MaterialError(str(error), error.status) from error
    from md_write_api import actor
    return actor()


@material_codes_bp.route('/api/erp/materials/lookup', methods=['GET'])
def materials_lookup():
    """正式料号/新料号/8位料号、旧ZB/ZBR、厂牌/厂家料号、名称及双料号对照反查。query: q=实值, offset=0, limit=1～100。金蝶料号是检索用语，新号来源未核实为金蝶。返回来源、原置信度/确认记录、候选、停用和多对多；短前缀不确认版本。complete表示所有来源读取成功；有next_offset须继续翻页。仅真实登录或已核验COO员工/David后台身份可读，不能写入或重新编码。"""
    try:
        _lookup_actor()
        try:
            offset, limit = int(request.args.get('offset', '0')), int(request.args.get('limit', '50'))
        except (TypeError, ValueError):
            raise mc.MaterialError('offset和limit须为整数') from None
        response = jsonify(mc.lookup(request.args.get('q'), offset=offset, limit=limit))
        response.headers['Cache-Control'] = 'no-store'
        return response
    except PermissionError as error:
        return jsonify(success=False, complete=False, error=str(error)), 401
    except mc.MaterialError as error:
        return jsonify(success=False, complete=False, error=str(error)), error.status
    except Exception:
        traceback.print_exc()
        return jsonify(success=False, complete=False, error='料号查询暂不可用，尚不能判断是否存在对照'), 503


@material_codes_bp.route('/api/erp/materials', methods=['POST'])
@_endpoint(write=True)
def materials_create(who):
    return jsonify(success=True, item=mc.create(_body().get('values') or {}, who))


@material_codes_bp.route('/api/erp/materials/<code>', methods=['POST'])
@_endpoint(write=True)
def materials_update(who, code):
    row, changed = mc.update(_code(code), _body().get('values') or {}, who)
    return jsonify(success=True, item=row, changed=changed)


@material_codes_bp.route('/api/erp/materials/<code>/<action>', methods=['POST'])
@_endpoint(write=True)
def materials_toggle(who, code, action):
    if action not in ('disable', 'enable'):
        return jsonify(success=False, error='不支持的操作'), 404
    return jsonify(success=True, item=mc.set_disabled(_code(code), action == 'disable', who, _body().get('reason')))


@material_codes_bp.route('/api/erp/materials/<code>/zb', methods=['POST'])
@_endpoint(write=True)
def materials_add_zb(who, code):
    d = _body()
    link = mc.add_zb(_code(code), d.get('zb_code'), who, note=d.get('note'), confidence=d.get('confidence') or '确定')
    link['zb_name'] = mc.subitem_names([link['zb_code']]).get(link['zb_code'], '')
    return jsonify(success=True, link=link)


@material_codes_bp.route('/api/erp/materials/<code>/zb/<zb>/<action>', methods=['POST'])
@_endpoint(write=True)
def materials_zb_action(who, code, zb, action):
    if action == 'confirm':
        return jsonify(success=True, link=mc.confirm_zb(_code(code), zb, who))
    if action == 'remove':
        return jsonify(success=True, link=mc.remove_zb(_code(code), zb, who))
    return jsonify(success=False, error='不支持的操作'), 404
