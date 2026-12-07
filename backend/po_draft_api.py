# -*- coding: utf-8 -*-
"""采购请购草稿(Supabase独立存储)
架构:草稿/待审批/已驳回 全部住 Supabase po_draft 表。
审批后按 PO_TARGET 落 ERP 自建采购单或历史采购表；研发采购始终走自建单。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import threading
import requests
from datetime import datetime, timezone, timedelta
from flask import Blueprint, request, jsonify

podraft_bp = Blueprint('po_draft', __name__)
_CN = timezone(timedelta(hours=8))
_APP = site_config.get('ERP_APP_TOKEN')
_PO_TABLE = site_config.get('PURCHASE_TABLE_ID')
# 批准后采购单落在哪:feishu=写飞书采购表(现状) supabase=落 ERP 自建单(不碰飞书)。
# 研发物料采购不受这个开关约束,始终走自建单。
PO_TARGET = os.getenv('PO_TARGET', 'feishu')

# 草稿的可编辑字段(前端传什么存什么,展示也用这份清单)
_FIELDS = ['item_desc', 'zb_code', 'supplier_rid', 'supplier_name', 'qty', 'unit', 'price',
           'requester', 'service_project', 'purpose', 'buyer', 'tax_rate',
           'amount_incl_tax', 'currency', 'ship_addr', 'receiver', 'remark', 'required_date']


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _tok():
    r = requests.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                      json={'app_id': os.getenv('FEISHU_APP_ID'),
                            'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15)
    return r.json().get('tenant_access_token')


def _write_drop_missing(write_fn, row):
    """Supabase列不存在(PGRST204,迁移SQL还没跑)时自动去掉该列重试——新字段缺列绝不挡保存"""
    import re as _re
    for _ in range(4):
        try:
            return write_fn(dict(row))
        except Exception as e:
            m = _re.search(r"Could not find the '(\w+)' column", str(e))
            if m and m.group(1) in row:
                row.pop(m.group(1))
                continue
            raise


@podraft_bp.route('/api/erp/podraft/save', methods=['POST'])
def podraft_save():
    """建/改草稿。body: {_FIELDS..., id?, by}。已批准的不能改"""
    d = request.get_json() or {}
    row = {k: d.get(k) for k in _FIELDS if k in d}
    for k in ('qty', 'price'):
        if k in row and row[k] not in (None, ''):
            try:
                row[k] = float(str(row[k]).replace(',', ''))
            except (ValueError, TypeError):
                row[k] = None
    row['updated_at'] = datetime.now(_CN).isoformat()
    try:
        sb = _sb()
        if d.get('id'):
            rows = sb.table('po_draft').select('status').eq('id', d['id']).execute().data or []
            if not rows:
                return jsonify({'success': False, 'error': '草稿不存在'}), 404
            cur = rows[0]
            if cur.get('status') == '已批准':
                return jsonify({'success': False, 'error': '已批准的草稿不能再改'}), 400
            # 草稿编辑器必须仍处于加载时的可编辑状态；审批中心保留原有编辑流程。
            if 'expected_status' in d:
                expected = d['expected_status']
                if expected not in ('草稿', '已驳回') or cur.get('status') != expected:
                    return jsonify({'success': False, 'error': '草稿状态已变化，请刷新后重试'}), 409
                result = sb.table('po_draft').update(row).eq('id', d['id']).eq('status', expected).execute()
                if not result.data:
                    return jsonify({'success': False, 'error': '草稿状态已变化，请刷新后重试'}), 409
                return jsonify({'success': True, 'id': d['id'], 'message': '草稿已更新'})
            sb.table('po_draft').update(row).eq('id', d['id']).execute()
            return jsonify({'success': True, 'id': d['id'], 'message': '草稿已更新'})
        row['created_by'] = str(d.get('by') or '').strip().lower()
        row['status'] = '草稿'
        res = sb.table('po_draft').insert(row).execute()
        return jsonify({'success': True, 'id': (res.data or [{}])[0].get('id'), 'message': '草稿已创建'})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@podraft_bp.route('/api/erp/podraft/detail', methods=['GET'])
def podraft_detail():
    """按 ID 恢复完整草稿，不受列表最近 200 条限制，不修改业务数据。"""
    from uuid import UUID
    pid = request.args.get('id', '')
    try:
        UUID(pid)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': '无效的草稿 ID'}), 400
    try:
        rows = _sb().table('po_draft').select('*').eq('id', pid).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '草稿不存在'}), 404
        return jsonify({'success': True, 'item': rows[0]})
    except Exception:
        return jsonify({'success': False, 'error': '草稿读取失败，请稍后重试'}), 500


@podraft_bp.route('/api/erp/podraft/list', methods=['GET'])
def podraft_list():
    """?status=待审批 或省略(全部,近200条)。
    已批准的单如果在采购表被撤销([已取消]) → 自愈翻成已撤销(读po_sync镜像,毫秒级)"""
    try:
        sb = _sb()
        q = sb.table('po_draft').select('*')
        st = (request.args.get('status') or '').strip()
        if st:
            q = q.eq('status', st)
        rows = q.order('created_at', desc=True).limit(200).execute().data or []
        try:
            appr = [r for r in rows if r.get('status') == '已批准' and r.get('order_no')]
            if appr:
                mir = sb.table('purchase_order').select('order_no,cancelled') \
                    .in_('order_no', [r['order_no'] for r in appr]).execute().data or []
                cancelled_nos = {m['order_no'] for m in mir if m.get('cancelled')}
                for r in appr:
                    if r['order_no'] in cancelled_nos:
                        r['status'] = '已撤销'
                        sb.table('po_draft').update({'status': '已撤销'}).eq('id', r['id']).execute()
        except Exception:
            pass
        return jsonify({'success': True, 'items': rows})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _submit_draft(pid):
    """草稿/已驳回 → 待审批:先过采购门禁(未承认子件不得请购),再尽力私聊审批人。
    返回 (响应dict, http状态码);请购页提交和子件页一键请购共用。"""
    sb = _sb()
    rows = sb.table('po_draft').select('*').eq('id', pid).execute().data or []
    if not rows:
        return {'success': False, 'error': '草稿不存在'}, 404
    r = rows[0]
    if r.get('status') not in ('草稿', '已驳回'):
        return {'success': False, 'error': f"当前状态[{r.get('status')}]不能提交"}, 400
    token = None
    # 采购门禁(与旧流程同一函数,伪造飞书字段形态)
    try:
        from api import _po_subitem_gate
        token = _tok()
        allowed, gate_err = _po_subitem_gate(
            {'采购标的': r.get('item_desc') or '', '供应商': r.get('supplier_name') or ''}, token)
        if not allowed:
            return {'success': False, 'error': gate_err}, 400
    except ImportError:
        pass
    sb.table('po_draft').update({'status': '待审批',
                                 'updated_at': datetime.now(_CN).isoformat()}).eq('id', pid).execute()
    # Approval notifications go only to the actual procurement reviewers privately.
    notified = False
    try:
        from role_api import get_role
        from project_api import _notify
        reviewers = get_role('procurement') or get_role('admin')
        if reviewers:
            msg = (f"[请购待审批] {r.get('item_desc') or ''} ×{r.get('qty') or ''} "
                   f"{r.get('supplier_name') or ''} · 请购人 {r.get('requester') or ''} · "
                   f"需求到料 {r.get('required_date') or '未填'} · ERP审批中心处理")
            notified = bool(_notify(reviewers, msg))
    except Exception:
        pass
    return {'success': True, 'message': '已提交审批', 'notified': notified}, 200


@podraft_bp.route('/api/erp/podraft/submit', methods=['POST'])
def podraft_submit():
    """提交审批:草稿/已驳回 → 待审批,并过一遍采购门禁(未承认子件不得请购)"""
    d = request.get_json() or {}
    pid = d.get('id')
    if not pid:
        return jsonify({'success': False, 'error': '缺少 id'}), 400
    try:
        body, code = _submit_draft(pid)
        return jsonify(body), code
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


_SUBITEM_TABLE = site_config.get('SUBITEM_TABLE_ID')   # 飞书子件建档


def _rtxt(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return ''.join((x.get('text') or x.get('name') or '') if isinstance(x, dict) else str(x) for x in v)
    if isinstance(v, dict):
        return v.get('text') or v.get('name') or ''
    return str(v)


def _erp_po_defaults(sb, zb):
    """飞书镜像里没有这个子件的采购记录时,退回看 ERP 自建采购单(新单都落这儿)"""
    try:
        lines = (sb.table('erp_po_item').select('po_id,unit,unit_price,item_name')
                 .eq('zb_code', zb).execute().data or [])
        if not lines:
            return {}
        pos = {p['id']: p for p in (sb.table('erp_po').select(
            'id,order_no,cancelled,supplier_name,supplier_rid,service_project,buyer,'
            'ship_addr,receiver,tax_rate,currency,created_at')
            .in_('id', list({x['po_id'] for x in lines})).execute().data or [])}
        best = None
        for it in lines:
            po = pos.get(it['po_id'])
            if not po or po.get('cancelled'):
                continue
            key = str(po.get('created_at') or '')
            if best is None or key > best[0]:
                best = (key, it, po)
        if not best:
            return {}
        _, it, po = best
        return {
            'from_po': po.get('order_no') or '', 'item_name': it.get('item_name') or '',
            'supplier_name': po.get('supplier_name') or '', 'supplier_rid': po.get('supplier_rid') or '',
            'service_project': po.get('service_project') or '', 'buyer': po.get('buyer') or '',
            'ship_addr': po.get('ship_addr') or '', 'receiver': po.get('receiver') or '',
            'unit': it.get('unit') or '', 'price': it.get('unit_price'),
            'tax_rate': po.get('tax_rate') or '', 'currency': po.get('currency') or '',
        }
    except Exception:
        import traceback; traceback.print_exc()
        return {}


def _latest_po_defaults(sb, zb):
    """同一子件最近一张未取消采购单的供应商/单价/单位/服务项目/采购主体/收货信息(读 po_sync 镜像)"""
    items = sb.table('purchase_order_item').select('po_id,unit,unit_price,item_name') \
        .eq('zb_code', zb).execute().data or []
    if not items:
        return _erp_po_defaults(sb, zb)
    pos = {x['id']: x for x in sb.table('purchase_order').select('id,order_no,cancelled,supplier,order_date_ms,raw')
           .in_('id', list({i['po_id'] for i in items})).execute().data or []}
    best = None
    for it in items:
        po = pos.get(it['po_id'])
        if not po or po.get('cancelled'):
            continue
        key = (po.get('order_date_ms') or 0, po.get('order_no') or '')
        if best is None or key > best[0]:
            best = (key, it, po)
    if not best:
        return {}
    _, it, po = best
    raw = po.get('raw') or {}
    sup = raw.get('供应商')
    sup_rid = ''
    if isinstance(sup, list) and sup and isinstance(sup[0], dict):
        sup_rid = (sup[0].get('record_ids') or [''])[0]
    return {
        'from_po': po.get('order_no') or '',
        'item_name': it.get('item_name') or '',
        'supplier_name': _rtxt(sup).strip() or (po.get('supplier') or ''),
        'supplier_rid': sup_rid,
        'service_project': _rtxt(raw.get('服务项目')).strip(),
        'buyer': _rtxt(raw.get('采购主体')).strip(),
        'ship_addr': _rtxt(raw.get('收货地址')).strip(),
        'receiver': _rtxt(raw.get('收货联系人')).strip(),
        'unit': (it.get('unit') or _rtxt(raw.get('单位'))).strip(),
        'price': it.get('unit_price'),
        'tax_rate': _rtxt(raw.get('税率')).strip(),
        'currency': _rtxt(raw.get('交易币种')).strip(),
    }


def _subitem_feishu_name(zb, token):
    """ZB → 飞书子件建档「产品名称」。采购标的按这个名字关联子件,也按它过门禁,不能用申请表里的旧名"""
    try:
        page = None
        for _ in range(5):
            params = {'page_size': 500}
            if page:
                params['page_token'] = page
            dd = (requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_SUBITEM_TABLE}/records',
                headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30).json().get('data') or {})
            for rec in dd.get('items') or []:
                f = rec.get('fields') or {}
                if _rtxt(f.get('物料编号')).strip() == zb:
                    return _rtxt(f.get('产品名称')).strip()
            page = dd.get('page_token')
            if not dd.get('has_more'):
                break
    except Exception:
        pass
    return ''


def _bom_product(sb, zb):
    """没采购过的子件:服务项目取它挂的 BOM 产品"""
    try:
        subs = sb.table('bom_position_subitem').select('position_id').eq('subitem_code', zb).limit(10).execute().data or []
        if subs:
            pos = sb.table('bom_position').select('product_name') \
                .in_('id', [x['position_id'] for x in subs]).limit(1).execute().data or []
            if pos:
                return pos[0].get('product_name') or ''
    except Exception:
        pass
    return ''


@podraft_bp.route('/api/erp/podraft/defaults', methods=['GET'])
def podraft_defaults():
    """?zb_code= → 该子件最近一张未取消采购单带出来的默认值
    (供应商/单价/单位/服务项目/采购主体/收货地址/收货人/税率/币种)。
    采购下单页和一键请购共用同一份口径,省得人从头填一遍。"""
    zb = str(request.args.get('zb_code') or '').strip()
    if not zb:
        return jsonify({'success': False, 'error': '缺少 zb_code'}), 400
    try:
        return jsonify({'success': True, 'defaults': _latest_po_defaults(_sb(), zb) or {}})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@podraft_bp.route('/api/erp/podraft/quick', methods=['POST'])
def podraft_quick():
    """子件页一键请购:填数量 → 建请购草稿并直接提交审批(过同一个采购门禁)。
    body: {zb_code*, qty*, by*(登录邮箱), supplier_rid?, supplier_name?, service_project?, required_date?, price?}
    其余按同一子件最近一张未取消采购单带出:供应商/单价/单位/服务项目/采购主体/收货地址/收货人/税率/币种。
    缺供应商、服务项目,或研发子件没填需求到料时间 → 不建单,返回 need + 已带出的默认值,前端补齐再调。"""
    d = request.get_json() or {}
    zb = str(d.get('zb_code') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    try:
        qty = float(str(d.get('qty') or '').replace(',', ''))
    except ValueError:
        qty = 0
    if not zb:
        return jsonify({'success': False, 'error': '缺少子件编码'}), 400
    if qty <= 0:
        return jsonify({'success': False, 'error': '请购数量必须大于 0'}), 400
    if not by:
        return jsonify({'success': False, 'error': '未登录,请先登录(请购人取登录账号)'}), 400
    try:
        sb = _sb()
        apps = sb.table('subitem_application').select('name,apply_type,status').eq('zb_code', zb).execute().data or []
        app_row = next((x for x in apps if x.get('status') == '已批准'), apps[0] if apps else {})
        dft = _latest_po_defaults(sb, zb)
        name = _subitem_feishu_name(zb, _tok()) or dft.get('item_name') or app_row.get('name') or ''
        if not name:
            return jsonify({'success': False, 'error': f'找不到子件 {zb}'}), 404
        research = (app_row.get('apply_type') or '量产') == '研发'

        sup_name = str(d.get('supplier_name') or '').strip()
        sup_rid = str(d.get('supplier_rid') or '').strip()
        if not sup_name:
            sup_name, sup_rid = dft.get('supplier_name') or '', dft.get('supplier_rid') or ''
        price = d.get('price') if str(d.get('price') or '').strip() else dft.get('price')
        try:
            price = float(str(price).replace(',', '')) if price not in (None, '') else None
        except ValueError:
            price = None
        tax_rate = dft.get('tax_rate') or '0.13'
        try:
            names = __import__('role_api').get_names() or {}
        except Exception:
            names = {}
        row = {
            'item_desc': name,
            # 请购这一刻 ZB 就是已知的(用户就是从这个子件点进来的),一路带到落单,
            # 省得落单时再拿物料名反查——子件里有同名不同 ZB 的,反查会挂错子件
            'zb_code': zb,
            'supplier_rid': sup_rid or None,
            'supplier_name': sup_name,
            'qty': qty,
            'unit': dft.get('unit') or 'pcs',
            'price': price,
            'requester': f"{names.get(by, '')} {by}".strip(),
            'service_project': str(d.get('service_project') or '').strip() or dft.get('service_project') or _bom_product(sb, zb),
            'purpose': '研发样品' if research else '批量',
            'required_date': str(d.get('required_date') or '').strip() or None,
            'buyer': dft.get('buyer') or site_config.get('COMPANY_LEGAL_NAME'),
            'tax_rate': tax_rate,
            'currency': dft.get('currency') or 'CNY',
            'ship_addr': dft.get('ship_addr') or '',
            'receiver': dft.get('receiver') or '',
            'remark': f'子件页一键请购({zb})' + (f"，参考上次采购单 {dft['from_po']}" if dft.get('from_po') else ''),
        }
        if price is not None:
            try:
                row['amount_incl_tax'] = f"{qty * price * (1 + float(tax_rate)):.2f}"
            except ValueError:
                pass
        used = {k: row.get(k) for k in ('item_desc', 'supplier_name', 'price', 'unit', 'service_project',
                                        'purpose', 'buyer', 'receiver', 'required_date', 'tax_rate')}
        need = [k for k, miss in (('supplier', not row['supplier_name']),
                                  ('service_project', not row['service_project']),
                                  ('required_date', research and not row['required_date'])) if miss]
        if need:
            label = {'supplier': '供应商', 'service_project': '服务项目', 'required_date': '需求到料时间'}
            return jsonify({'success': False, 'need': need, 'defaults': used, 'from_po': dft.get('from_po') or '',
                            'error': '还差: ' + '、'.join(label[x] for x in need)})

        now = datetime.now(_CN).isoformat()
        row.update({'status': '草稿', 'created_by': by, 'updated_at': now})
        res = _write_drop_missing(lambda x: sb.table('po_draft').insert(x).execute(), row)
        pid = (res.data or [{}])[0].get('id')
        body, code = _submit_draft(pid)
        if not body.get('success'):
            return jsonify({'success': False, 'id': pid, 'used': used,
                            'error': f"{body.get('error')}(已存为草稿,可到请购页修改后再提交)"}), code
        return jsonify({'success': True, 'id': pid, 'status': '待审批', 'used': used,
                        'from_po': dft.get('from_po') or '', 'notified': body.get('notified')})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@podraft_bp.route('/api/erp/podraft/approve', methods=['POST'])
def podraft_approve():
    """审批。body: {id, action: approve|reject, comment, by}
    reject → 状态已驳回(不碰飞书)。approve → 写入飞书采购表(自动化随即发订单号/PDF) → 已批准"""
    d = request.get_json() or {}
    pid, action = d.get('id'), d.get('action')
    by = str(d.get('by') or '').strip().lower()
    if not pid or action not in ('approve', 'reject'):
        return jsonify({'success': False, 'error': '缺少 id 或 action 非法'}), 400
    try:
        from role_api import get_role
        proc = get_role('procurement')
        if proc and by not in proc and by not in get_role('admin'):
            return jsonify({'success': False, 'error': '仅采购角色可审批(权限管理页配置)'}), 403
    except ImportError:
        pass
    try:
        sb = _sb()
        rows = sb.table('po_draft').select('*').eq('id', pid).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '草稿不存在'}), 404
        r = rows[0]
        if r.get('status') != '待审批':
            return jsonify({'success': False, 'error': f"当前状态[{r.get('status')}]不能审批"}), 400
        now = datetime.now(_CN).isoformat()
        if action == 'reject':
            sb.table('po_draft').update({
                'status': '已驳回', 'approval_comment': str(d.get('comment') or ''),
                'approved_by': by, 'approved_at': now, 'updated_at': now,
            }).eq('id', pid).execute()
            return jsonify({'success': True, 'message': '已驳回', 'status': '已驳回'})

        # 落 ERP 自建采购单(Supabase),不写飞书采购表,也不走飞书自动化。
        # 研发物料采购始终走这条;量产由 PO_TARGET=supabase 打开
        _is_rd = (r.get('source') or '') == 'rd' or '[研发物料采购' in str(r.get('remark') or '')
        if _is_rd or PO_TARGET == 'supabase':
            try:
                from rd_purchase_api import create_po_from_draft
                order_no, po_id = create_po_from_draft(r, by)
            except Exception as e:
                import traceback; traceback.print_exc()
                return jsonify({'success': False,
                                'error': f'生成自建采购单失败: {e}(表没建就先跑 backend/sql/rd_purchase.sql)'}), 500
            sb.table('po_draft').update({
                'status': '已批准', 'approval_comment': str(d.get('comment') or ''),
                'approved_by': by, 'approved_at': now, 'updated_at': now,
                'order_no': order_no,
            }).eq('id', pid).execute()
            # PDF 在 create_po_from_draft 里同步渲染过,如实告诉前端有没有(原来写死 False)
            try:
                _pdf = ((sb.table('erp_po').select('pdf_url').eq('id', po_id).execute().data or [{}])[0]
                        .get('pdf_url') or '')
            except Exception:
                _pdf = ''
            return jsonify({'success': True, 'status': '已批准', 'order_no': order_no,
                            'erp_po_id': po_id, 'pdf_ready': bool(_pdf), 'pdf_url': _pdf,
                            'message': f"已批准,生成{'研发' if _is_rd else ''}采购单 {order_no}"
                                       f"(ERP自建,不写飞书;采购看板可跟交期)"})

        token = _tok()
        # 批准前再过门禁(提交后子件状态可能变化)
        try:
            from api import _po_subitem_gate
            allowed, gate_err = _po_subitem_gate(
                {'采购标的': r.get('item_desc') or '', '供应商': r.get('supplier_name') or ''}, token)
            if not allowed:
                return jsonify({'success': False, 'error': gate_err}), 400
        except ImportError:
            pass
        # 组装飞书字段并清洗 → 写入采购表(此刻飞书自动化会发订单号/生成PDF)
        fields = {
            '采购标的': r.get('item_desc') or '',
            '供应商': [r['supplier_rid']] if r.get('supplier_rid') else (r.get('supplier_name') or ''),
            '数量': str(r.get('qty') if r.get('qty') is not None else ''),
            '单位': r.get('unit') or '',
            '单价': str(r.get('price') if r.get('price') is not None else ''),
            # 请购人不再写"额外描述"(会脏PDF描述列):人员字段在_post_approve_fixups里补写
            '服务项目': r.get('service_project') or '',
            '采购目的': r.get('purpose') or '批量',
            '备注': r.get('remark') or '',
            '采购主体': r.get('buyer') or '',
            '税率': r.get('tax_rate') or '',
            '金额(含税)': r.get('amount_incl_tax') or '',
            '收货地址': r.get('ship_addr') or '',
            '收货联系人': r.get('receiver') or '',
            '草单状态': '已审批',
        }
        if r.get('required_date'):
            fields['备注'] = (str(fields.get('备注') or '') + f" [需求到料 {r['required_date']}]").strip()
        fields = {k: v for k, v in fields.items() if v not in ('', None, [])}
        # ERP自主发号:镜像(含飞书已删记录,号码永久占用)∪草稿表 最大号+1。
        # 飞书自动化按记录数编号,删过记录就复用旧号(369重号事故),从此绕开它
        order_no = _next_order_no(sb)
        if order_no:
            fields['订单号'] = order_no
        # 人员字段并进创建这一次(创建后多次PUT会让飞书自动化每次都建执行行):
        #   请购人=请购者 采购=审批人;解析不到的请购人放备注
        try:
            import re as _re
            nm_map = _name_to_openid_map(token)
            try:
                from role_api import get_names
                names_map = get_names() or {}
            except Exception:
                names_map = {}
            req_text = r.get('requester') or ''
            m = _re.search(r'[\w.+-]+@[\w-]+\.[\w.]+', req_text)
            req_email = m.group(0).lower() if m else ''
            req_name = req_text.split()[0].strip() if req_text else ''
            oid = _resolve_openid(req_email, req_name, token, nm_map)
            if oid:
                fields['请购人'] = [{'id': oid}]
            elif req_text:
                fields['备注'] = (str(fields.get('备注') or '') + f' 请购人: {req_text}').strip()
            oid2 = _resolve_openid(by, names_map.get(by, ''), token, nm_map)
            if oid2:
                fields['采购'] = [{'id': oid2}]
        except Exception:
            import traceback; traceback.print_exc()
        from po_field_clean import clean_po_fields
        fields, clean_err = clean_po_fields(fields, token)
        resp = requests.post(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PO_TABLE}/records',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json; charset=utf-8'},
            json={'fields': fields}, timeout=30).json()
        if resp.get('code') != 0:
            return jsonify({'success': False, 'error': f"写入采购表失败: {resp.get('msg')}",
                            'clean_error': clean_err}), 500
        feishu_rid = resp.get('data', {}).get('record', {}).get('record_id')
        sb.table('po_draft').update({
            'status': '已批准', 'approval_comment': str(d.get('comment') or ''),
            'approved_by': by, 'approved_at': now, 'updated_at': now,
            'feishu_record_id': feishu_rid, 'order_no': order_no or None,
        }).eq('id', pid).execute()
        try:
            from po_sync import kick
            kick('podraft-approve')
        except Exception:
            pass
        # 收尾:守号(自动化若改我们的订单号就改回来)+执行行+PDF。
        # 默认同步做完再返回(批准键多转约10秒),换来"返回时PDF已就绪",
        # 不会再出现批准后手快点PDF撞上生成中、甚至印到中间态单号的情况。
        # 要回到异步(批准秒返回)把 PO_APPROVE_SYNC_PDF 设成 0。
        pdf_ready = False
        if os.getenv('PO_APPROVE_SYNC_PDF', '1') == '1':
            try:
                _post_approve_fixups(feishu_rid, r, by, order_no)
                pdf_ready = bool(_attached_token(feishu_rid, _tok()))
            except Exception:
                import traceback; traceback.print_exc()
        else:
            try:
                threading.Thread(target=_post_approve_fixups,
                                 args=(feishu_rid, r, by, order_no),
                                 daemon=True).start()
            except Exception:
                pass
        return jsonify({'success': True,
                        'message': f'已批准并写入采购表({order_no})' + ('，采购单PDF已生成' if pdf_ready else '，PDF生成中'),
                        'feishu_record_id': feishu_rid, 'order_no': order_no,
                        'pdf_ready': pdf_ready, 'status': '已批准'})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _record_fields(rid, token):
    """直接取记录fields(注意:api.get_record返回的是整包响应{'data':{'record':...}},别读错层)"""
    try:
        rr = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PO_TABLE}/records/{rid}',
            headers={'Authorization': f'Bearer {token}'}, timeout=15).json()
        return ((rr.get('data') or {}).get('record') or {}).get('fields') or {}
    except Exception:
        return {}


def _order_no_of(fields):
    v = fields.get('订单号')
    if isinstance(v, dict):
        v = v.get('text')
    if isinstance(v, list):
        v = ''.join(x.get('text', '') if isinstance(x, dict) else str(x) for x in v)
    return str(v or '').strip()


def _name_to_openid_map(token):
    """免通讯录权限的兜底:扫采购表已有人员字段值,收集 姓名→open_id(采购、收货等常用人都在)"""
    m = {}
    try:
        pt = None
        while True:
            p = {'page_size': 500}
            if pt:
                p['page_token'] = pt
            d = requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PO_TABLE}/records',
                headers={'Authorization': f'Bearer {token}'}, params=p, timeout=60).json().get('data') or {}
            for rec in d.get('items') or []:
                for v in (rec.get('fields') or {}).values():
                    if isinstance(v, list):
                        for x in v:
                            if isinstance(x, dict) and str(x.get('id', '')).startswith('ou_') and x.get('name'):
                                m.setdefault(x['name'], x['id'])
            if not d.get('has_more'):
                break
            pt = d.get('page_token')
            if not pt:
                break
    except Exception:
        pass
    return m


def _resolve_openid(email, name, token, name_map=None):
    """邮箱→open_id(通讯录接口,需权限);失败按姓名从既有人员值兜底"""
    if email:
        try:
            rr = requests.post(
                'https://open.feishu.cn/open-apis/contact/v3/users/batch_get_id?user_id_type=open_id',
                headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                json={'emails': [email]}, timeout=15).json()
            ul = ((rr.get('data') or {}).get('user_list')) or []
            oid = (ul[0].get('user_id') if ul else '') or ''
            if oid:
                return oid
        except Exception:
            pass
    if name and name_map:
        return name_map.get(name) or ''
    return ''


def _next_order_no(sb):
    """ERP自主发号:镜像purchase_order(含飞书已删记录,号码永久占用)∪po_draft 的最大号+1。
    被删过的号不会复用——这正是飞书自动化按记录数编号做不到的"""
    import re as _re
    mx = 0
    # erp_po 必须算进来:直接建单(/api/erp/po/direct)不经过 po_draft,没人替它回写占号,
    # 漏掉它第二次直接建单就会拿到同一个号,撞 erp_po.order_no 唯一约束而失败。
    # try 放进循环内:某张表不存在时只跳过它,不连累其他表(漏表会导致发重号)。
    for t in ('purchase_order', 'po_draft', 'erp_po'):
        try:
            for r_ in sb.table(t).select('order_no').execute().data or []:
                m = _re.match(r'0*(\d+)', str(r_.get('order_no') or '').strip())
                if m:
                    mx = max(mx, int(m.group(1)))
        except Exception:
            import traceback; traceback.print_exc()
    return f'{mx + 1:08d}-PO' if mx else ''


_EXEC_TABLE = site_config.get('PROCUREMENT_EXEC_TABLE_ID')


def _create_exec_row(token, order_no, draft):
    """Create a legacy execution row; local ERP storage cannot rely on Feishu automation.

    Native erp_po orders already have virtual execution rows. In local mode a
    retry first checks all existing legacy rows for the exact order number.
    Lookup fields remain computed from the authoritative purchase data.
    """
    local = os.getenv('ERP_TABLES_WRITE', '').strip().lower() == 'local'
    if not local and os.getenv('EXEC_ROW_BY_ERP', '0') != '1':
        return   # 默认关:执行行由飞书'仅新增记录'自动化负责
    if not str(order_no or '').strip():
        raise ValueError('创建采购执行行必须有订单号')
    try:
        if local:
            params = {'page_size': 500}
            while True:
                result = requests.get(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_EXEC_TABLE}/records',
                    headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30)
                result.raise_for_status()
                payload = result.json()
                if payload.get('code') != 0:
                    raise RuntimeError('采购执行记录读取失败，未新建执行行')
                page = payload.get('data') or {}
                if any(_rtxt((r.get('fields') or {}).get('订单号')).strip() == str(order_no).strip()
                       for r in page.get('items') or []):
                    return
                if not page.get('has_more'):
                    break
                next_page = page.get('page_token')
                if not next_page or next_page == params.get('page_token'):
                    raise RuntimeError('采购执行记录分页异常，未新建执行行')
                params = {'page_size': 500, 'page_token': next_page}
        fr = requests.get(
            f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_EXEC_TABLE}/fields',
            headers={'Authorization': f'Bearer {token}'}, timeout=30)
        fr.raise_for_status()
        fr = fr.json()
        if fr.get('code') != 0:
            raise RuntimeError('采购执行字段读取失败，未新建执行行')
        defs = {f.get('field_name'): f for f in (fr.get('data') or {}).get('items') or []}
        cand = {
            '订单号': order_no,
            '采购标的': draft.get('item_desc') or '',
            '物料名称': draft.get('item_desc') or '',
            '服务项目': draft.get('service_project') or '',
            '采购数量': str(draft.get('qty') if draft.get('qty') is not None else ''),
            '采购时间': int(datetime.now(_CN).timestamp() * 1000),
        }
        fields = {}
        for k, v in cand.items():
            t = (defs.get(k) or {}).get('type')
            if t is None or t in (19, 20, 1001, 1002, 1003, 1004, 1005):
                continue   # 不存在/不可写(引用公式系统字段)
            if t == 2:
                try:
                    v = float(str(v))
                except (ValueError, TypeError):
                    continue
            if t == 5 and not isinstance(v, (int, float)):
                continue
            if t == 1:
                v = str(v)
            if v in ('', None):
                continue
            fields[k] = v
        if fields:
            created = requests.post(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_EXEC_TABLE}/records',
                headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json; charset=utf-8'},
                json={'fields': fields}, timeout=30)
            created.raise_for_status()
            if created.json().get('code') != 0:
                raise RuntimeError('采购执行行创建失败')
    except Exception:
        import traceback; traceback.print_exc()


def _post_approve_fixups(feishu_rid, draft, approver_email, expected_no=''):
    """批准后台收尾(线程):守号(自动化敢改ERP发的号就改回) → 执行行(默认关,由飞书
    '仅新增记录'自动化负责;彻底关自动化后设 EXEC_ROW_BY_ERP=1 切到ERP建) → 生成PDF。
    人员字段已并入创建那一次,这里不再PUT(创建后每次PUT曾诱发自动化重复建执行行)"""
    try:
        import time as _t
        token = _tok()
        # 守号:观察9秒,自动化敢改就改回
        order_no = expected_no
        for _ in range(3):
            _t.sleep(3)
            cur = _order_no_of(_record_fields(feishu_rid, token))
            if expected_no and cur != expected_no:
                requests.put(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PO_TABLE}/records/{feishu_rid}',
                    headers={'Authorization': f'Bearer {token}',
                             'Content-Type': 'application/json; charset=utf-8'},
                    json={'fields': {'订单号': expected_no}}, timeout=30)
            elif not expected_no and cur:
                order_no = cur   # ERP没发出号(异常兜底),用自动化的
                break
        _create_exec_row(token, order_no, draft or {})
        if order_no:
            try:
                _sb().table('po_draft').update({'order_no': order_no}) \
                    .eq('feishu_record_id', feishu_rid).execute()
            except Exception:
                pass
        _gen_pdf_for_record(feishu_rid, token)
    except Exception:
        import traceback; traceback.print_exc()


# 每条记录一把锁:后台收尾线程与用户手动点PDF曾同时渲染,
# 各自上传一份、还可能带着不同阶段的订单号(先看到380、后变381)
_PDF_LOCKS = {}
_PDF_LOCKS_GUARD = threading.Lock()


def _pdf_lock(rid):
    with _PDF_LOCKS_GUARD:
        lk = _PDF_LOCKS.get(rid)
        if lk is None:
            lk = _PDF_LOCKS[rid] = threading.Lock()
        return lk


def _attached_token(rid, token):
    """已挂在采购表附件字段上的PDF file_token(没有返回None)"""
    try:
        f = _record_fields(rid, token)
        att = f.get(os.getenv('FEISHU_PDF_FIELD_NAME', '采购单'))
        if isinstance(att, list) and att and isinstance(att[0], dict):
            return att[0].get('file_token')
    except Exception:
        pass
    return None


def _settled_order_no(rid, token, tries=8):
    """等订单号定稿:连续两次读到同一个非空号才算数。
    守号线程可能正在把自动化改过的号改回来,这期间读到的是中间态"""
    import time as _t
    prev = ''
    for _ in range(tries):
        cur = _order_no_of(_record_fields(rid, token))
        if cur and cur == prev:
            return cur
        prev = cur
        _t.sleep(3)
    return prev


def _gen_pdf_for_record(feishu_rid, token=None):
    """给采购表记录生成采购单PDF并挂回附件字段。返回 file_token|None(失败只打日志)
    同一记录串行:拿不到锁就等;等到后若别人已经生成好,直接复用不重复渲染"""
    lk = _pdf_lock(feishu_rid)
    with lk:
        return _gen_pdf_locked(feishu_rid, token)


def _gen_pdf_locked(feishu_rid, token=None):
    try:
        from api import make_po_pdf_v2, upload_to_feishu, get_record, patch_record, get_tenant_token
        import time as _t
        token = token or get_tenant_token()
        # 进锁后再看一眼:并发的另一方可能刚生成完
        exist = _attached_token(feishu_rid, token)
        if exist:
            return exist
        order_no = _settled_order_no(feishu_rid, token)
        rec = get_record(_APP, _PO_TABLE, feishu_rid, token)   # 整包响应,PDF生成器认这个形态
        if not rec:
            return None
        pdf = make_po_pdf_v2(rec, token)
        ftoken = upload_to_feishu(pdf, f'采购单_{order_no or feishu_rid}.pdf', token, _APP, _PO_TABLE)
        if ftoken:
            field = os.getenv('FEISHU_PDF_FIELD_NAME', '采购单')
            patch_record(_APP, _PO_TABLE, feishu_rid, {field: [{'file_token': ftoken}]}, token)
        if order_no:
            try:
                _sb().table('po_draft').update({'order_no': order_no}) \
                    .eq('feishu_record_id', feishu_rid).execute()
            except Exception:
                pass
        return ftoken
    except Exception:
        import traceback; traceback.print_exc()
        return None


@podraft_bp.route('/api/erp/podraft/gen-pdf', methods=['POST'])
def podraft_gen_pdf():
    """已批准草稿的PDF:已有附件直接返回file_token;没有(或force)则生成。body:{id, force?}"""
    d = request.get_json() or {}
    pid = d.get('id')
    if not pid:
        return jsonify({'success': False, 'error': '缺少 id'}), 400
    try:
        sb = _sb()
        rows = sb.table('po_draft').select('feishu_record_id,status,order_no').eq('id', pid).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '草稿不存在'}), 404
        # 切 PO_TARGET=supabase 后,研发和量产批准都落 ERP 自建单(erp_po),根本没有飞书采购表记录。
        # 自建单的 PDF 批准时就渲染好存进 storage(erp_po.pdf_url),直接给直链;缺了(或 force)现生成一版
        if not rows[0].get('feishu_record_id'):
            ono = rows[0].get('order_no') or ''
            pos = (sb.table('erp_po').select('id,pdf_url').eq('order_no', ono).execute().data or []) if ono else []
            if not pos:
                return jsonify({'success': False, 'error': '该草稿还没批准,或批准时没生成采购单'}), 400
            url = pos[0].get('pdf_url') or ''
            if d.get('force') or not url:
                try:
                    from rd_purchase_api import build_po_pdf
                    build_po_pdf(pos[0]['id'])
                except Exception:
                    import traceback; traceback.print_exc()
                url = ((sb.table('erp_po').select('pdf_url').eq('id', pos[0]['id']).execute().data or [{}])[0]
                       .get('pdf_url') or '')
            if not url:
                return jsonify({'success': False, 'error': '采购单PDF生成失败,看Railway日志'}), 500
            return jsonify({'success': True, 'pdf_url': url, 'erp_po': True})
        rid = rows[0]['feishu_record_id']
        token = _tok()
        if not d.get('force'):
            f = _record_fields(rid, token)
            att = f.get(os.getenv('FEISHU_PDF_FIELD_NAME', '采购单'))
            if isinstance(att, list) and att and isinstance(att[0], dict) and att[0].get('file_token'):
                ono = _order_no_of(f)
                if ono:
                    try:
                        sb.table('po_draft').update({'order_no': ono}).eq('id', pid).execute()
                    except Exception:
                        pass
                return jsonify({'success': True, 'file_token': att[0]['file_token'], 'cached': True})
        # 后台收尾线程可能正在生成:别再排队干等30秒,告诉前端稍后再取
        lk = _pdf_lock(rid)
        if not lk.acquire(blocking=False):
            return jsonify({'success': True, 'pending': True,
                            'message': 'PDF正在生成(单号定稿后出图),稍候自动刷新'})
        try:
            ftoken = _gen_pdf_locked(rid, token)
        finally:
            lk.release()
        if not ftoken:
            return jsonify({'success': False, 'error': 'PDF生成失败,看Railway日志'}), 500
        return jsonify({'success': True, 'file_token': ftoken, 'cached': False})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@podraft_bp.route('/api/erp/podraft/download-pdf', methods=['GET'])
def podraft_download_pdf():
    """下载采购单PDF。附件挂在采购表,bitablePerm须指向采购表(仓库表的下载端点权限对不上)"""
    import io as _io
    import json as _json
    from flask import send_file
    file_token = request.args.get('file_token')
    if not file_token:
        return jsonify({'success': False, 'error': '缺少 file_token'}), 400
    token = _tok()
    if not token:
        return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500
    try:
        extra = _json.dumps({'bitablePerm': {'tableId': _PO_TABLE, 'rev': 0}})
        tmp = requests.get(
            'https://open.feishu.cn/open-apis/drive/v1/medias/batch_get_tmp_download_url',
            headers={'Authorization': f'Bearer {token}'},
            params={'file_tokens': file_token, 'extra': extra}, timeout=30).json()
        urls = (tmp.get('data') or {}).get('tmp_download_urls') or []
        if not urls:
            return jsonify({'success': False, 'error': '下载失败', 'tmp': tmp}), 500
        dl = requests.get(urls[0]['tmp_download_url'], timeout=60)
        if dl.status_code != 200:
            return jsonify({'success': False, 'error': f'下载失败 HTTP {dl.status_code}'}), 500
        return send_file(_io.BytesIO(dl.content), mimetype='application/pdf',
                         as_attachment=False, download_name='采购单.pdf')
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@podraft_bp.route('/api/erp/podraft/delete', methods=['POST'])
def podraft_delete():
    """删草稿(仅 草稿/已驳回)。body: {id}"""
    d = request.get_json() or {}
    pid = d.get('id')
    if not pid:
        return jsonify({'success': False, 'error': '缺少 id'}), 400
    try:
        sb = _sb()
        rows = sb.table('po_draft').select('status').eq('id', pid).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '草稿不存在'}), 404
        if rows[0].get('status') not in ('草稿', '已驳回'):
            return jsonify({'success': False, 'error': '只有草稿/已驳回可删除'}), 400
        result = sb.table('po_draft').delete().eq('id', pid).eq('status', rows[0]['status']).execute()
        if not result.data:
            return jsonify({'success': False, 'error': '记录已删除或状态已变化，请刷新后重试'}), 409
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@podraft_bp.route('/api/erp/podraft/pending-count', methods=['GET'])
def podraft_pending_count():
    """待审批数——导航采购系统/审批中心红色角标(Supabase,毫秒级)"""
    try:
        rows = _sb().table('po_draft').select('id').eq('status', '待审批').execute().data or []
        return jsonify({'success': True, 'count': len(rows)})
    except Exception as e:
        return jsonify({'success': False, 'count': 0, 'error': str(e)}), 200


@podraft_bp.route('/api/erp/podraft/migrate-from-feishu', methods=['POST'])
def podraft_migrate():
    """一次性迁移:飞书采购表里 草单状态∈(草稿,待审批,已驳回) 的记录搬进 po_draft,
    然后删除飞书原记录(草稿本就不该在采购表里)。body: {dry_run?: true}"""
    dry = bool((request.get_json(silent=True) or {}).get('dry_run'))
    try:
        sb = _sb()
        token = _tok()
        out, page = [], ''
        while True:
            params = {'page_size': 500}
            if page:
                params['page_token'] = page
            rr = requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PO_TABLE}/records',
                headers={'Authorization': f'Bearer {token}'}, params=params, timeout=60).json()
            data = rr.get('data') or {}
            out += data.get('items') or []
            if not data.get('has_more'):
                break
            page = data.get('page_token') or ''

        def t(f, k):
            v = f.get(k)
            if isinstance(v, dict):
                return str(v.get('text') or '')
            if isinstance(v, list):
                return ''.join((x.get('text') or '') if isinstance(x, dict) else str(x) for x in v)
            return str(v) if v is not None else ''

        migrated, deleted, kept = [], 0, 0
        for rec in out:
            f = rec.get('fields', {})
            st = t(f, '草单状态')
            if st not in ('草稿', '待审批', '已驳回'):
                kept += 1
                continue
            sup_ids = []
            sv = f.get('供应商')
            if isinstance(sv, list):
                for x in sv:
                    if isinstance(x, dict):
                        sup_ids += x.get('record_ids') or []
            row = {
                'status': st,
                'item_desc': t(f, '采购标的') or t(f, '额外描述'),
                'supplier_rid': sup_ids[0] if sup_ids else None,
                'supplier_name': t(f, '供应商'),
                'qty': None, 'price': None,
                'unit': t(f, '单位'),
                'requester': t(f, '额外描述'),
                'service_project': t(f, '服务项目'),
                'purpose': t(f, '采购目的') or '批量',
                'buyer': t(f, '采购主体'),
                'ship_addr': t(f, '收货地址'),
                'receiver': t(f, '收货联系人') or t(f, '收获联系人'),
                'remark': (t(f, '备注') + ' [迁移自飞书 ' + rec['record_id'] + ']').strip(),
                'approval_comment': t(f, '审批意见'),
                'created_at': datetime.now(_CN).isoformat(),
            }
            try:
                row['qty'] = float(t(f, '数量') or 0) or None
            except ValueError:
                pass
            try:
                row['price'] = float(t(f, '单价') or 0) or None
            except ValueError:
                pass
            migrated.append({'record_id': rec['record_id'], 'status': st,
                             'item': row['item_desc'][:30], 'order_no': t(f, '订单号')})
            if not dry:
                sb.table('po_draft').insert(row).execute()
                dr = requests.delete(
                    f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_PO_TABLE}/records/{rec["record_id"]}',
                    headers={'Authorization': f'Bearer {token}'}, timeout=30).json()
                if dr.get('code') == 0:
                    deleted += 1
        return jsonify({'success': True, 'dry_run': dry, 'to_migrate': migrated,
                        'migrated': 0 if dry else len(migrated), 'deleted': deleted, 'kept_formal': kept})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
