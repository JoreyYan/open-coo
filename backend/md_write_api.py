# -*- coding: utf-8 -*-
"""主数据维护接口(停用飞书多维表 · W1 · PR-A):给 ERP 的客户 / 地址 / 出货主体 / 产品 / 供应商 / 子件 编辑页用。

都要登录(Authorization: Bearer <Supabase 登录 token>,后端自己核验,不信前端传来的名字)。
读:登录即可。写:管理员,或权限页「主数据维护」(master_data)角色里的人;名单为空 = 只有管理员。
新建子件不在这里,走子件申请审批;子件改名也不在这里,走申请页的改名(子件管理角色、写原因、留改名记录)。
  GET  /api/erp/master/meta                      选项 + 我能不能改
  GET  /api/erp/master/<kind>                    整表(含已停用,disabled 标出来)
  GET  /api/erp/master/<kind>/<id>               一条 + 最近的修改记录
  POST /api/erp/master/<kind>                    新建 {values, operation_id?}
  POST /api/erp/master/<kind>/<id>               修改 {values, base_updated_at?, operation_id?}
  POST /api/erp/master/<kind>/<id>/disable       停用 {reason?, operation_id?}
  POST /api/erp/master/<kind>/<id>/enable        启用 {operation_id?}
  POST /api/erp/master/product/preview           产品料号预览 {values, id?}(只算不写,登录即可)
kind: customer / address / seller / supplier / product / subitem
md 主库下 operation_id 为 UUID，同一请求重试沿用它；成功回执返回该 ID。
"""
import traceback
from functools import wraps

from flask import Blueprint, jsonify, request

import md_model as mm
import md_sync
import md_write as mw

md_write_bp = Blueprint('md_write', __name__)

_SORT = {'客户列表': 'code', '客户收货地址': 'customer_id', '出货主体': 'short_name',
         '供应商建档': 'code', '产品型号': 'serial_no', '子件建档': 'zb_code'}


def actor():
    """登录邮箱(Supabase 核验)"""
    from erp_write_context import delegated_actor
    delegated = delegated_actor()
    if delegated:
        return delegated['email']
    parts = request.headers.get('Authorization', '').split()
    if len(parts) != 2 or parts[0].lower() != 'bearer':
        raise PermissionError('请先登录')
    try:
        user = mw._sb().auth.get_user(parts[1]).user
    except Exception as e:
        if getattr(e, 'status', None) in (400, 401, 403):
            raise PermissionError('登录已过期,请重新登录') from None
        raise RuntimeError('身份服务暂不可用') from None
    if not user or not user.email:
        raise PermissionError('登录已过期,请重新登录')
    return user.email.strip().lower()


def can_edit(email):
    from role_api import get_role, is_admin
    e = str(email or '').strip().lower()
    return bool(e) and (is_admin(e) or e in get_role('master_data'))


def endpoint(write=False):
    def deco(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            try:
                who = actor()
                if write and not can_edit(who):
                    return jsonify(success=False, error='没有主数据维护权限(找管理员在权限页加「主数据维护」)'), 403
                return fn(who, *args, **kwargs)
            except PermissionError as e:
                return jsonify(success=False, error=str(e)), 401
            except mw.MdWriteError as e:
                return jsonify(success=False, error=str(e), need_sql=e.status == 503), e.status
            except Exception as e:
                traceback.print_exc()
                return jsonify(success=False, error=f'{type(e).__name__}: {e}'[:300]), 500
        return wrapped
    return deco


def _body():
    return request.get_json(silent=True) or {}


@md_write_bp.route('/api/erp/master/meta', methods=['GET'])
@endpoint()
def master_meta(who):
    cats = mw._categories(mw._sb())
    return jsonify(success=True, can_edit=can_edit(who), authority=mw.authority(),
                   kinds=mw.KINDS, choices={
                       'payment_method': list(mm.PAYMENT_METHODS), 'form': list(mm.FORM_CODE),
                       'winding': list(mm.WINDING_CODE), 'status': list(mm.PRODUCT_STATUS),
                       'self_procured': list(mm.SELF_PROCURED),
                       'supplier_category': sorted(cats, key=lambda k: cats[k] or '')},
                   fields={k: {c: {'label': s['label'], 'type': s['t'], 'required': bool(s.get('required'))}
                               for c, s in mw.SPEC[n].items()} for k, n in mw.KINDS.items()})


@md_write_bp.route('/api/erp/master/<kind>', methods=['GET'])
@endpoint()
def master_list(who, kind):
    name = mw.name_of(kind)
    rows = [r for r in md_sync._all(mw._sb(), mm.TARGET[name], '*') if r.get('active') is not False]
    key = _SORT[name]

    def order(r):
        v = r.get(key)
        return (v is None, v if isinstance(v, (int, float)) else str(v or ''), r['id'])
    rows.sort(key=order)
    return jsonify(success=True, items=rows, can_edit=can_edit(who))


@md_write_bp.route('/api/erp/master/<kind>/<rid>', methods=['GET'])
@endpoint()
def master_get(who, kind, rid):
    name = mw.name_of(kind)
    sb = mw._sb()
    rows = sb.table(mm.TARGET[name]).select('*').eq('id', rid).limit(1).execute().data or []
    if not rows:
        return jsonify(success=False, error='找不到这条记录'), 404
    try:
        log = (sb.table('md_change_log').select('*').eq('table_name', name).eq('record_id', rid)
               .order('at', desc=True).limit(30).execute().data or [])
    except Exception:
        log = []
    return jsonify(success=True, item=rows[0], log=log, can_edit=can_edit(who))


@md_write_bp.route('/api/erp/master/product/preview', methods=['POST'])
@endpoint()
def master_product_preview(who):
    d = _body()
    return jsonify(success=True, **mw.preview_product(d.get('values') or {}, rid=d.get('id') or None))


@md_write_bp.route('/api/erp/master/<kind>', methods=['POST'])
@endpoint(write=True)
def master_create(who, kind):
    d = _body()
    res = mw.create(kind, d.get('values') or {}, actor=who, via='master-api', operation_id=d.get('operation_id'))
    return jsonify(success=True, **res)


@md_write_bp.route('/api/erp/master/<kind>/<rid>', methods=['POST'])
@endpoint(write=True)
def master_update(who, kind, rid):
    d = _body()
    if mw.name_of(kind) == '子件建档' and 'name' in (d.get('values') or {}):
        return jsonify(success=False, error='子件改名请到「原材料子件承认申请」走改名(要写原因,留改名记录)'), 400
    res = mw.update(kind, rid, d.get('values') or {}, actor=who, via='master-api',
                    base_updated_at=d.get('base_updated_at'), operation_id=d.get('operation_id'))
    return jsonify(success=True, **res)


@md_write_bp.route('/api/erp/master/<kind>/<rid>/disable', methods=['POST'])
@endpoint(write=True)
def master_disable(who, kind, rid):
    d = _body()
    res = mw.set_disabled(kind, rid, True, actor=who, via='master-api',
                          reason=str(d.get('reason') or '').strip() or None, operation_id=d.get('operation_id'))
    return jsonify(success=True, **res)


@md_write_bp.route('/api/erp/master/<kind>/<rid>/enable', methods=['POST'])
@endpoint(write=True)
def master_enable(who, kind, rid):
    res = mw.set_disabled(kind, rid, False, actor=who, via='master-api', operation_id=_body().get('operation_id'))
    return jsonify(success=True, **res)
