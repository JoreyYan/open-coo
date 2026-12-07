# -*- coding: utf-8 -*-
"""研发物料采购(全 Supabase,不碰飞书)

一条路走到底:
  项目(product_project,一个料号一个项目)
    → 研发子件(rd_subitem,ZBR 独立序列,提交即批准,不进飞书子件建档)
    → 请购(po_draft,和量产请购同一张表、同一个审批中心)
    → 批准后落 ERP 自建采购单(erp_po/erp_po_item,单号自己发,不写飞书采购表)

自建采购单靠 erp_virtual_pos() 伪装成飞书采购表记录的形状,读方(采购看板)后面
加一行就看得见——和 inv_ledger_api.erp_virtual_batches 是同一套路子。

表没建时所有接口返回「请先执行 backend/sql/rd_purchase.sql」,不报 500。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
from datetime import datetime, timezone, timedelta

from flask import Blueprint, request, jsonify

rd_purchase_bp = Blueprint('rd_purchase', __name__)
_CN = timezone(timedelta(hours=8))

# 研发件下单时通常还没定供应商,收货人先按默认,采购可改
RD_RECEIVER = site_config.get('RD_DEFAULT_RECEIVER')
RD_BUYER = site_config.get('RD_DEFAULT_BUYER')
_NO_TABLE = '研发采购数据表还没建,请先在 Supabase 执行 backend/sql/rd_purchase.sql'
_PDF_BUCKET = os.getenv('RD_PDF_BUCKET', 'tech-docs')   # 采购单PDF存这儿(与技术文档同桶)


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _missing_table(e):
    s = str(e)
    return 'does not exist' in s or 'schema cache' in s or 'PGRST205' in s


def _now():
    return datetime.now(_CN).isoformat()


def _names():
    try:
        from role_api import get_names
        return get_names() or {}
    except Exception:
        return {}


def _requester(by):
    """请购人写成「姓名 邮箱」,和请购页一致(批准落单时靠邮箱解析人员字段)"""
    nm = _names().get((by or '').lower(), '')
    return f'{nm} {by}'.strip()


def _next_rd_code(sb):
    """ZBR-000001 起,自己发号(和飞书 ZB 两套序列,互不影响)"""
    mx = 0
    for r in sb.table('rd_subitem').select('code').execute().data or []:
        m = re.match(r'ZBR-(\d+)', str(r.get('code') or '').strip())
        if m:
            mx = max(mx, int(m.group(1)))
    return f'ZBR-{mx + 1:06d}'


def _write_drop_missing(write_fn, row):
    """po_draft 的 project_id/rd_code/source 列还没建时自动去掉重试,不挡主流程"""
    for _ in range(4):
        try:
            return write_fn(dict(row))
        except Exception as e:
            m = re.search(r"Could not find the '(\w+)' column", str(e))
            if m and m.group(1) in row:
                row.pop(m.group(1))
                continue
            raise


def _project(sb, pid):
    rows = sb.table('product_project').select('*').eq('id', pid).execute().data or []
    return rows[0] if rows else None


# ==================== 项目 ====================

@rd_purchase_bp.route('/api/erp/rd/projects', methods=['GET'])
def rd_projects():
    """研发物料采购首页:一个个带料号的项目。研发阶段的排前面"""
    try:
        sb = _sb()
        projs = sb.table('product_project').select('*').order('created_at').execute().data or []
        subs, drafts = [], []
        try:
            subs = sb.table('rd_subitem').select('project_id,code,name,created_at').execute().data or []
        except Exception as e:
            if not _missing_table(e):
                raise
        try:
            drafts = sb.table('po_draft').select('project_id,status,created_at').execute().data or []
        except Exception:
            pass
        n_sub, n_req, n_open, last = {}, {}, {}, {}
        for s in subs:
            k = s.get('project_id')
            if k:
                n_sub[k] = n_sub.get(k, 0) + 1
                last[k] = max(last.get(k, ''), str(s.get('created_at') or ''))
        for d in drafts:
            k = d.get('project_id')
            if k:
                n_req[k] = n_req.get(k, 0) + 1
                if d.get('status') in ('草稿', '待审批'):
                    n_open[k] = n_open.get(k, 0) + 1
                last[k] = max(last.get(k, ''), str(d.get('created_at') or ''))
        out = []
        for p in projs:
            out.append({**p,
                        'rd_subitem_count': n_sub.get(p['id'], 0),
                        'req_count': n_req.get(p['id'], 0),
                        'req_open': n_open.get(p['id'], 0),
                        'last_activity': last.get(p['id'], '')})
        # 立项研发/DVT 在前,其次按最近活动
        order = {'立项研发': 0, 'DVT': 1, '量产': 2, '停产': 3}
        out.sort(key=lambda x: (order.get(x.get('stage'), 9), -len(x.get('last_activity') or ''),
                                x.get('last_activity') or '', x.get('part_no') or ''), reverse=False)
        return jsonify({'success': True, 'items': out})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@rd_purchase_bp.route('/api/erp/rd/project/<pid>', methods=['GET'])
def rd_project_detail(pid):
    """项目详情:归属的研发子件 + 每一笔请购(谁/什么时候/请购了什么/批没批/有没有采购单/交期)"""
    try:
        sb = _sb()
        proj = _project(sb, pid)
        if not proj:
            return jsonify({'success': False, 'error': '项目不存在'}), 404
        try:
            subs = sb.table('rd_subitem').select('*').eq('project_id', pid) \
                .order('created_at', desc=True).execute().data or []
        except Exception as e:
            if _missing_table(e):
                return jsonify({'success': False, 'error': _NO_TABLE, 'need_sql': True}), 200
            raise

        # 请购:优先按 project_id;老数据/列没建时按备注里的项目标记兜底
        drafts = []
        try:
            drafts = sb.table('po_draft').select('*').eq('project_id', pid) \
                .order('created_at', desc=True).execute().data or []
        except Exception:
            pass
        if not drafts:
            mark = f"[研发物料采购 · 项目 {proj.get('part_no') or ''}]"
            drafts = [r for r in (sb.table('po_draft').select('*')
                                  .order('created_at', desc=True).limit(500).execute().data or [])
                      if mark and mark in str(r.get('remark') or '')]

        # 自建采购单(交期/到货)按草稿号挂回去
        pos = {}
        try:
            for p in sb.table('erp_po').select('*').eq('project_id', pid).execute().data or []:
                if p.get('draft_id'):
                    pos[p['draft_id']] = p
        except Exception as e:
            if not _missing_table(e):
                raise
        reqs = []
        for d in drafts:
            po = pos.get(d['id']) or {}
            reqs.append({
                'id': d['id'], 'created_at': d.get('created_at'), 'requester': d.get('requester'),
                'created_by': d.get('created_by'), 'item_desc': d.get('item_desc'),
                'rd_code': d.get('rd_code'), 'qty': d.get('qty'), 'unit': d.get('unit'),
                'price': d.get('price'), 'supplier_name': d.get('supplier_name'),
                'status': d.get('status'), 'approved_at': d.get('approved_at'),
                'approved_by': d.get('approved_by'), 'approval_comment': d.get('approval_comment'),
                'order_no': d.get('order_no') or po.get('order_no'),
                'due_ms': po.get('due_ms'), 'delivery_progress': po.get('delivery_progress'),
                'arrival_status': po.get('arrival_status'),
                'received_qty': po.get('received_qty'),
                'po_id': po.get('id'),
            })
        return jsonify({'success': True, 'project': proj, 'subitems': subs, 'requisitions': reqs})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 研发子件 + 请购 ====================

def _make_draft(sb, *, name, qty, by, proj, rd_code='', unit='pcs', price=None,
                supplier_name='', supplier_rid='', required_date='', remark_extra=''):
    """建请购草稿并提交审批。研发件:用途=研发样品,供应商留空由采购定,收货人默认 RD_DEFAULT_RECEIVER"""
    mark = f"[研发物料采购 · 项目 {proj.get('part_no') or proj.get('product_name') or ''}]"
    row = {
        'item_desc': name,
        'supplier_name': supplier_name or '',
        'supplier_rid': supplier_rid or None,
        'qty': float(qty), 'unit': unit or 'pcs',
        'price': price,
        'requester': _requester(by),
        'service_project': proj.get('product_name') or '',
        'purpose': '研发样品',
        'required_date': required_date or None,
        'buyer': RD_BUYER, 'tax_rate': '0.13', 'currency': 'CNY',
        'ship_addr': '', 'receiver': RD_RECEIVER,
        'remark': (mark + (' ' + remark_extra if remark_extra else '')).strip(),
        'status': '草稿', 'created_by': by, 'updated_at': _now(),
        'project_id': proj['id'], 'rd_code': rd_code, 'source': 'rd',
    }
    res = _write_drop_missing(lambda x: sb.table('po_draft').insert(x).execute(), row)
    did = (res.data or [{}])[0].get('id')
    from po_draft_api import _submit_draft
    body, code = _submit_draft(did)
    return did, body, code


@rd_purchase_bp.route('/api/erp/po/direct', methods=['POST'])
def po_direct_create():
    """采购下单页:直接建一张正式采购单,不走请购审批(替代飞书「采购表→表单」收集表)。
    发号/落表/出 PDF 全部复用 create_po_from_draft —— 它收的是普通 dict,不必真有草稿行。
    body: {item_desc*, qty*, by*, supplier_name*, supplier_rid?, price?, unit?, zb_code?,
           model_spec?, extra_desc?, service_project?, purpose?, buyer?, ship_addr?, receiver?,
           requester?, tax_rate?, currency?, remark?, due_ms?, freight_addr?,
           payment_method?, payment_status?, eng_fee?, fixture_fee?, test_fixture_fee?}
    供应商代码/电话/联系人/付款方式没传时从 supplier_profile 带出并留痕。"""
    d = request.get_json() or {}
    name = str(d.get('item_desc') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    try:
        qty = float(str(d.get('qty') or '').replace(',', ''))
    except ValueError:
        qty = 0
    if not name:
        return jsonify({'success': False, 'error': '缺少采购标的'}), 400
    if qty <= 0:
        return jsonify({'success': False, 'error': '数量必须大于 0'}), 400
    if not by:
        return jsonify({'success': False, 'error': '未登录'}), 400
    if not str(d.get('supplier_name') or '').strip():
        return jsonify({'success': False, 'error': '缺少供应商'}), 400
    try:
        # 采购门禁:未承认子件不得采购(和请购同一把闸,直接建单不能绕过去)
        try:
            from api import _po_subitem_gate
            from po_draft_api import _tok
            ok, gate_err = _po_subitem_gate(
                {'采购标的': name, '供应商': d.get('supplier_name') or ''}, _tok())
            if not ok:
                return jsonify({'success': False, 'error': gate_err}), 400
        except ImportError:
            pass

        sb = _sb()
        prof = {}
        rid = str(d.get('supplier_rid') or '').strip()
        try:
            q = sb.table('supplier_profile').select('code,phone,contact,payment_method')
            rows = (q.eq('feishu_record_id', rid).execute().data if rid
                    else q.eq('name', d.get('supplier_name')).execute().data) or []
            prof = rows[0] if rows else {}
        except Exception:
            pass

        draft = {
            'item_desc': name, 'qty': qty, 'price': d.get('price'),
            'unit': d.get('unit') or 'pcs', 'zb_code': str(d.get('zb_code') or '').strip(),
            'supplier_name': d.get('supplier_name'), 'supplier_rid': rid or None,
            'buyer': d.get('buyer'), 'purpose': d.get('purpose') or '批量',
            'service_project': d.get('service_project') or '',
            'ship_addr': d.get('ship_addr') or '', 'receiver': d.get('receiver') or '',
            'requester': d.get('requester') or by,
            'tax_rate': d.get('tax_rate') or '0.13', 'currency': d.get('currency') or 'CNY',
            'remark': d.get('remark') or '', 'source': 'po', 'created_by': by,
        }
        order_no, po_id = create_po_from_draft(draft, by)

        # 抬头补充项 + 行上的规格/额外描述:create_po_from_draft 不认这些,建完再补一次
        head = {
            'supplier_code': d.get('supplier_code') or prof.get('code') or None,
            'supplier_phone': d.get('supplier_phone') or prof.get('phone') or None,
            'contact_person': d.get('contact_person') or prof.get('contact') or None,
            'payment_method': d.get('payment_method') or prof.get('payment_method') or None,
            'payment_status': d.get('payment_status') or '待开单',
            'freight_addr': d.get('freight_addr') or None,
            'eng_fee': d.get('eng_fee') or None,
            'fixture_fee': d.get('fixture_fee') or None,
            'test_fixture_fee': d.get('test_fixture_fee') or None,
            'due_ms': int(d['due_ms']) if str(d.get('due_ms') or '').strip().isdigit() else None,
        }
        head = {k: v for k, v in head.items() if v not in (None, '')}
        if head:
            _write_drop_missing(
                lambda x: sb.table('erp_po').update(x).eq('id', po_id).execute(), head)
        line = {k: v for k, v in (('model_spec', d.get('model_spec')),
                                  ('extra_desc', d.get('extra_desc'))) if v}
        if line:
            _write_drop_missing(
                lambda x: sb.table('erp_po_item').update(x).eq('po_id', po_id).execute(), line)

        # 抬头补完再出一版 PDF,否则新填的那几格还是空的
        try:
            build_po_pdf(po_id)
        except Exception:
            import traceback; traceback.print_exc()
        po = (sb.table('erp_po').select('pdf_url').eq('id', po_id).execute().data or [{}])[0]
        return jsonify({'success': True, 'order_no': order_no, 'erp_po_id': po_id,
                        'pdf_url': po.get('pdf_url') or '',
                        'message': f'已下单 {order_no}(ERP 自建,不写飞书)'})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _upload_rd_files(sb, code, req, green_date=''):
    """研发子件的资料文件:传 Supabase storage,元数据按 subitem_application 的形态
    记进 rd_subitem.files。研发子件不进飞书子件建档,所以不归档技术文档中心
    (那套按 ZB 码挂,ZBR 挂不上去),等转量产时再随承认流程归档。"""
    out = []
    try:
        from tech_docs_api import APPLY_FILE_SLOTS, _BUCKET
    except ImportError:
        return out
    import mimetypes
    import os as _os
    import uuid as _uuid
    for slot, dtype in APPLY_FILE_SLOTS.items():
        for fl in req.files.getlist(slot):          # 一个槽位可以多传几个
            if not fl or not fl.filename:
                continue
            ext = _os.path.splitext(fl.filename)[1][:10] or '.bin'
            path = f'rd_subitem/{code}/{slot}_{_uuid.uuid4().hex[:6]}{ext}'
            mime = fl.mimetype or mimetypes.guess_type(fl.filename)[0] or 'application/octet-stream'
            try:
                sb.storage.from_(_BUCKET).upload(path, fl.read(), {'content-type': mime})
            except Exception:
                import traceback; traceback.print_exc()
                continue
            entry = {'doc_type': dtype, 'title': fl.filename,
                     'file_url': sb.storage.from_(_BUCKET).get_public_url(path)}
            if dtype == '綠料报告' and green_date:
                entry['report_date'] = green_date
            out.append(entry)
    return out


@rd_purchase_bp.route('/api/erp/rd/subitem', methods=['POST'])
def rd_subitem_create():
    """新建研发子件:提交即批准,顺手把首次购买数量开成请购单(直接进审批中心)。
    JSON 和 multipart 都收(带资料附件时前端发 multipart)。字段与「子件承认申请」对齐:
    {project_id*, name*, qty*(首次购买数量), by*, spec?, maker?, maker_part_no?, category?,
     industry_name?, ul_cert_no?, other_cert_no?, green_report_date?, required_date?, note?}
    资料槽位同申请页:f_datasheet/f_drawing/f_layout/f_ul/f_green_ds/f_green_report/f_sop"""
    d = request.get_json(silent=True) or request.form or {}
    pid = str(d.get('project_id') or '').strip()
    name = str(d.get('name') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    try:
        qty = float(str(d.get('qty') or '').replace(',', ''))
    except ValueError:
        qty = 0
    if not pid or not name:
        return jsonify({'success': False, 'error': '缺少项目或子件名称'}), 400
    if not by:
        return jsonify({'success': False, 'error': '未登录,请先登录(申请人取登录账号)'}), 400
    if qty <= 0:
        return jsonify({'success': False, 'error': '首次购买数量必须大于 0'}), 400
    try:
        sb = _sb()
        proj = _project(sb, pid)
        if not proj:
            return jsonify({'success': False, 'error': '项目不存在'}), 404
        try:
            code = _next_rd_code(sb)
            _files = _upload_rd_files(sb, code, request,
                                      str(d.get('green_report_date') or '').strip())
            # 新列(industry_name/ul_cert_no/other_cert_no/files)没跑 DDL 时自动丢弃,不挡建档
            sub = (_write_drop_missing(lambda x: sb.table('rd_subitem').insert(x).execute(), {
                'code': code, 'name': name,
                'spec': str(d.get('spec') or '').strip() or None,
                'maker': str(d.get('maker') or '').strip() or None,
                'maker_part_no': str(d.get('maker_part_no') or '').strip() or None,
                'category': str(d.get('category') or '').strip() or None,
                'industry_name': str(d.get('industry_name') or '').strip() or None,
                'ul_cert_no': str(d.get('ul_cert_no') or '').strip() or None,
                'other_cert_no': str(d.get('other_cert_no') or '').strip() or None,
                'files': _files,
                'project_id': pid, 'project_part_no': proj.get('part_no') or '',
                'project_name': proj.get('product_name') or '',
                'first_buy_qty': qty, 'status': '已批准',
                'note': str(d.get('note') or '').strip() or None,
                'created_by': by, 'approved_at': _now(),
            }).data or [{}])[0]
        except Exception as e:
            if _missing_table(e):
                return jsonify({'success': False, 'error': _NO_TABLE, 'need_sql': True}), 200
            raise

        did, body, _ = _make_draft(sb, name=name, qty=qty, by=by, proj=proj, rd_code=code,
                                   required_date=str(d.get('required_date') or '').strip(),
                                   remark_extra=f'{code} 首次购买')
        return jsonify({'success': True, 'subitem': sub, 'rd_code': code,
                        'files_uploaded': len(_files),
                        'files_saved': len(sub.get('files') or []),
                        'draft_id': did, 'submitted': bool(body.get('success')),
                        'submit_error': None if body.get('success') else body.get('error')})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@rd_purchase_bp.route('/api/erp/rd/requisition', methods=['POST'])
def rd_requisition():
    """已有研发子件再次请购。body: {subitem_id*|rd_code*, qty*, by*, required_date?, price?, supplier_name?}"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip().lower()
    try:
        qty = float(str(d.get('qty') or '').replace(',', ''))
    except ValueError:
        qty = 0
    if qty <= 0:
        return jsonify({'success': False, 'error': '请购数量必须大于 0'}), 400
    if not by:
        return jsonify({'success': False, 'error': '未登录,请先登录'}), 400
    try:
        sb = _sb()
        q = sb.table('rd_subitem').select('*')
        if d.get('subitem_id'):
            q = q.eq('id', str(d['subitem_id']))
        else:
            q = q.eq('code', str(d.get('rd_code') or '').strip())
        try:
            rows = q.execute().data or []
        except Exception as e:
            if _missing_table(e):
                return jsonify({'success': False, 'error': _NO_TABLE, 'need_sql': True}), 200
            raise
        if not rows:
            return jsonify({'success': False, 'error': '研发子件不存在'}), 404
        sub = rows[0]
        proj = _project(sb, sub.get('project_id')) or {}
        if not proj:
            return jsonify({'success': False, 'error': '该子件没有归属项目'}), 400
        price = d.get('price')
        try:
            price = float(str(price).replace(',', '')) if str(price or '').strip() else None
        except ValueError:
            price = None
        did, body, _ = _make_draft(sb, name=sub['name'], qty=qty, by=by, proj=proj,
                                   rd_code=sub.get('code') or '', price=price,
                                   supplier_name=str(d.get('supplier_name') or '').strip(),
                                   required_date=str(d.get('required_date') or '').strip(),
                                   remark_extra=f"{sub.get('code') or ''} 再次请购")
        return jsonify({'success': True, 'draft_id': did, 'submitted': bool(body.get('success')),
                        'submit_error': None if body.get('success') else body.get('error')})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== ERP 自建采购单 ====================

_ZB_CACHE = {'map': None, 'exp': 0}
_ZB_RANK = {'data': None, 'exp': 0}


def _name_to_zb_map():
    """飞书子件建档「产品名称→ZB」映射(只读,5分钟缓存),值是**列表**——
    子件里存在同名不同 ZB 的(实测 17 组,「PCB」一个名字对应 4 个),
    早先这里用 out[name]=zb 直接赋值,后一条会盖掉前一条,重名时等于闷头取最后一个。"""
    import time
    if _ZB_CACHE['map'] is not None and time.time() < _ZB_CACHE['exp']:
        return _ZB_CACHE['map']
    out = {}
    try:
        import requests
        from po_draft_api import _tok, _APP, _SUBITEM_TABLE, _rtxt
        token = _tok()
        page = None
        while True:
            params = {'page_size': 500}
            if page:
                params['page_token'] = page
            dd = (requests.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_APP}/tables/{_SUBITEM_TABLE}/records',
                headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30
            ).json().get('data') or {})
            for rec in dd.get('items') or []:
                f = rec.get('fields') or {}
                nm = _rtxt(f.get('产品名称')).strip()
                zb = _rtxt(f.get('物料编号')).strip()
                if nm and zb:
                    for k in (re.sub(r'\s+', '', nm).lower(),
                              re.sub(r'\s+', '', zb).lower()):   # 文本里直接写 ZB 码也认
                        lst = out.setdefault(k, [])
                        if zb not in lst:
                            lst.append(zb)
            page = dd.get('page_token')
            if not dd.get('has_more'):
                break
        _ZB_CACHE['map'] = out
        _ZB_CACHE['exp'] = time.time() + 300
    except Exception:
        import traceback; traceback.print_exc()
    return out


def _zb_rank_data():
    """打破重名平局的旁证(5分钟缓存):谁真被采购过、谁已批准、谁是量产件"""
    import time
    if _ZB_RANK['data'] is not None and time.time() < _ZB_RANK['exp']:
        return _ZB_RANK['data']
    hist, meta = set(), {}
    try:
        sb = _sb()
        # 只认飞书时代的采购行:那时「采购标的」是 link 字段,ZB 身份可靠。
        # 故意不扫 erp_po_item——自建单的 zb_code 本身就是这里猜出来的,
        # 拿它当证据就成了循环论证:猜错一次,那条错数据反过来把平局搅浑(实测踩过)。
        for r in (sb.table('purchase_order_item').select('zb_code').execute().data or []):
            if r.get('zb_code'):
                hist.add(r['zb_code'])
        for r in (sb.table('subitem_application').select('zb_code,status,apply_type').execute().data or []):
            z = r.get('zb_code')
            if not z:
                continue
            cur = meta.get(z) or (False, False)
            meta[z] = (cur[0] or r.get('status') == '已批准',
                       cur[1] or (r.get('apply_type') or '量产') == '量产')
        _ZB_RANK['data'] = (hist, meta)
        _ZB_RANK['exp'] = time.time() + 300
    except Exception:
        import traceback; traceback.print_exc()
        return hist, meta
    return _ZB_RANK['data']


def _zb_of(name):
    """物料名 → ZB 码(去空格大小写归一化)。这是**兜底**路径——正常应该用草稿上的 zb_code。
    同名不同 ZB 时按「被采购过 > 已批准 > 量产」打破平局;仍分不清就返回空:
    在途少算一笔,也好过把量算到别的子件头上。"""
    key = re.sub(r'\s+', '', str(name or '')).lower()
    if not key:
        return ''
    m = _name_to_zb_map()
    cands = m.get(key)
    if not cands:
        hit = re.search(r'ZB-\d{4,6}', str(name or ''), re.I)
        cands = m.get(hit.group(0).lower()) if hit else None
    if not cands:
        return ''
    if len(cands) == 1:
        return cands[0]
    hist, meta = _zb_rank_data()

    def _score(z):
        approved, mass = meta.get(z, (False, False))
        return (z in hist, approved, mass)

    ranked = sorted(cands, key=_score, reverse=True)
    if len(ranked) > 1 and _score(ranked[0]) == _score(ranked[1]):
        return ''      # 分不清就不猜
    return ranked[0]


def create_po_from_draft(draft, by=''):
    """请购批准时调用(po_draft_api):把草稿落成 ERP 自建采购单,不写飞书。
    返回 (order_no, po_id);表没建时抛异常由调用方兜回飞书流程。"""
    sb = _sb()
    from po_draft_api import _next_order_no
    rd_spec = ''
    if draft.get('source') == 'rd' and draft.get('rd_code'):
        subs = sb.table('rd_subitem').select('spec').eq('code', draft['rd_code']).execute().data or []
        rd_spec = (subs[0].get('spec') or '') if subs else ''
    order_no = _next_order_no(sb) or datetime.now(_CN).strftime('%Y%m%d%H%M%S')
    qty = draft.get('qty')
    price = draft.get('price')
    try:
        tax = float(str(draft.get('tax_rate') or '0') or 0)
    except ValueError:
        tax = 0.0
    amount = (float(qty) * float(price) * (1 + tax)) if (qty is not None and price is not None) else None
    po = (sb.table('erp_po').insert({
        'order_no': order_no, 'source': draft.get('source') or 'po',
        'draft_id': draft.get('id'), 'project_id': draft.get('project_id'),
        'supplier_name': draft.get('supplier_name') or '', 'supplier_rid': draft.get('supplier_rid'),
        'buyer': draft.get('buyer') or RD_BUYER, 'purpose': draft.get('purpose') or '批量',
        'service_project': draft.get('service_project') or '',
        'ship_addr': draft.get('ship_addr') or '', 'receiver': draft.get('receiver') or RD_RECEIVER,
        'requester': draft.get('requester') or '', 'tax_rate': draft.get('tax_rate') or '',
        'currency': draft.get('currency') or 'CNY', 'remark': draft.get('remark') or '',
        'created_by': by or draft.get('created_by') or '', 'updated_at': _now(),
    }).execute().data or [{}])[0]
    # 研发件没有 ZB(不进飞书子件建档)。量产件的 ZB 按可靠性排序取:
    # ①草稿上带下来的(请购时就知道,最准) ②名字反查(重名会分不清) ③一键请购备注里的
    _zb = ''
    if (draft.get('source') or '') != 'rd':
        _zb = str(draft.get('zb_code') or '').strip()
        if not _zb:
            _zb = _zb_of(draft.get('item_desc') or '')
        if not _zb:
            _m = re.search(r'一键请购\((ZB-\d{4,6})\)', str(draft.get('remark') or ''), re.I)
            _zb = _m.group(1) if _m else ''
    sb.table('erp_po_item').insert({
        'po_id': po['id'], 'line_no': 1, 'item_name': draft.get('item_desc') or '',
        'rd_code': draft.get('rd_code') or '', 'zb_code': _zb or None,
        'model_spec': rd_spec or None,
        'qty': qty, 'unit': draft.get('unit') or 'pcs',
        'unit_price': price, 'amount': round(amount, 2) if amount is not None else None,
    }).execute()
    try:      # 顺手出一版采购单PDF;出不来不挡批准,页面上点一下还能重生成
        build_po_pdf(po['id'])
    except Exception:
        import traceback; traceback.print_exc()
    return order_no, po['id']


def _po_fields(p, lines):
    """自建采购单 → 飞书采购表记录的 fields 形态(读方解析和 PDF 渲染共用同一份)"""
    from po_references import kingdee_order_nos
    names = ','.join(str(x.get('item_name') or '') for x in lines)
    qtys = ','.join(('' if x.get('qty') is None else f"{float(x['qty']):g}") for x in lines)
    prices = ','.join(('' if x.get('unit_price') is None else f"{float(x['unit_price']):g}") for x in lines)
    amt = sum(float(x.get('amount') or 0) for x in lines)
    created_ms = None
    try:
        created_ms = int(datetime.fromisoformat(
            str(p.get('created_at')).replace('Z', '+00:00')).timestamp() * 1000)
    except Exception:
        pass
    remark = p.get('remark') or ''
    if p.get('cancelled'):
        remark = '[已取消] ' + remark
    # PDF 渲染器(generate_po_pdf)真正会读的字段,以前这里一个都没给,
    # 导致自建单 PDF 上「供应商代码/电话/联系人/付款方式/采购员/型号规格/
    # 额外描述/工程费·治具费·测试架」全是空格子。数据大多有现成来源:
    # 前四项下单时从 supplier_profile 带出并留痕,型号规格/额外描述在行上。
    specs = ','.join(str(x.get('model_spec') or '') for x in lines)
    extras = ','.join(str(x.get('extra_desc') or '') for x in lines)
    _buyer_person = p.get('created_by') or p.get('requester') or ''
    return {
                '订单号': p.get('order_no') or '',
                '金蝶订单号': ','.join(kingdee_order_nos(p.get('kingdee_order_nos'))),
                '采购标的': names,
                '数量': qtys,
                '单位': (lines[0].get('unit') if lines else '') or 'pcs',
                '单价': prices,
                '型号规格': specs if specs.strip(',') else '',
                '额外描述': extras if extras.strip(',') else '',
                '供应商': p.get('supplier_name') or '',
                '供应商代码': p.get('supplier_code') or '',
                '供应商电话': p.get('supplier_phone') or '',
                '联系人': p.get('contact_person') or '',
                '付款方式': p.get('payment_method') or '',
                '付款状态': p.get('payment_status') or '待开单',
                '地址或货带商': p.get('freight_addr') or '',
                '工程费': p.get('eng_fee') or 0,
                '治具费': p.get('fixture_fee') or 0,
                '测试架费': p.get('test_fixture_fee') or 0,
                # PDF 取 采购[0]['name'] 当采购员,照飞书人员字段的形态给
                '采购': ([{'name': _buyer_person}] if _buyer_person else []),
                '服务项目': p.get('service_project') or '',
                '采购目的': p.get('purpose') or '研发样品',
                '是否到货': p.get('arrival_status') or '未到货',
                '备注': remark,
                '草单状态': '已审批',
                '交货日期': p.get('due_ms'),
                '交期进展': p.get('delivery_progress') or '',
                '采购主体': p.get('buyer') or '',
                '收货地址': p.get('ship_addr') or '',
                '收货联系人': p.get('receiver') or '',
                '采购时间': created_ms,
                '税率': p.get('tax_rate') or '',
                '金额(含税)': f'{amt:.2f}' if amt else '',
        '实际到货数量': p.get('received_qty') or 0,
        '_erp_po': True,           # 读方想区分自建单时看这个
        '_pdf_lines': [dict(x) for x in lines],  # 保留逐行身份及含逗号的规格型号
        '_erp_po_id': p.get('id'),
        '_supplier_rid': p.get('supplier_rid') or '',
        '_unit_price': (lines[0].get('unit_price') if lines else None),
        '_zb_codes': [x.get('zb_code') for x in lines if x.get('zb_code')],
        '_qtys': [float(x.get('qty') or 0) for x in lines],
        '_pdf_url': p.get('pdf_url') or '',
    }


def erp_virtual_pos():
    """ERP 自建采购单伪装成飞书采购表记录(同样的字段名/形态),
    读方在 _list_records(采购表) 结果后面 + 这个即可,解析代码一行不改。"""
    try:
        sb = _sb()
        pos = sb.table('erp_po').select('*').execute().data or []
        if not pos:
            return []
        items = {}
        for it in sb.table('erp_po_item').select('*').order('line_no').execute().data or []:
            items.setdefault(it['po_id'], []).append(it)
        return [{'record_id': 'erp:' + str(p.get('order_no') or p['id']),
                 'fields': _po_fields(p, items.get(p['id']) or [])} for p in pos]
    except Exception:
        import traceback; traceback.print_exc()
        return []


# ==================== 采购单 PDF(自己渲染,存 Supabase) ====================

def build_po_pdf(po_id, force=False):
    """给自建采购单出 PDF(复用采购单渲染器,它认飞书整包响应形态) → 传 Supabase storage
    → 回写 erp_po.pdf_url。返回 url;已有且没 force 就直接返回旧的。"""
    from pathlib import Path
    sb = _sb()
    rows = sb.table('erp_po').select('*').eq('id', po_id).execute().data or []
    if not rows:
        return None, '采购单不存在'
    po = rows[0]
    if po.get('pdf_url') and not force:
        return po['pdf_url'], None
    lines = sb.table('erp_po_item').select('*').eq('po_id', po_id).order('line_no').execute().data or []
    # 老研发单尚未保存型号快照时，按唯一研发编码补齐；不改写历史采购数据。
    rd_codes = list({x['rd_code'] for x in lines if x.get('rd_code')})
    if rd_codes:
        subs = sb.table('rd_subitem').select('code,spec,maker,maker_part_no').in_('code', rd_codes).execute().data or []
        by_code = {s['code']: s for s in subs}
        lines = [dict(x) for x in lines]
        for line in lines:
            sub = by_code.get(line.get('rd_code'), {})
            if not line.get('model_spec'):
                line['model_spec'] = sub.get('spec') or ''
            line['maker'] = sub.get('maker') or ''
            line['maker_part_no'] = sub.get('maker_part_no') or ''
    rec = {'code': 0, 'data': {'record': {'fields': _po_fields(po, lines)}}}
    from po_prices import tax
    rec['data']['record']['fields']['税率'] = float(tax(po.get('tax_rate')))
    from generate_po_pdf_table import generate_po_pdf
    pdf = generate_po_pdf(rec, Path(__file__).resolve().parent, None)
    no = str(po.get('order_no') or po_id)
    from uuid import uuid4
    path = f"po/{no}_{uuid4().hex}.pdf"
    sb.storage.from_(_PDF_BUCKET).upload(path, pdf, {'content-type': 'application/pdf'})
    url = sb.storage.from_(_PDF_BUCKET).get_public_url(path)
    update = sb.table('erp_po').update({'pdf_url': url}).eq('id', po_id)
    update = update.eq('updated_at', po['updated_at']) if po.get('updated_at') else update.is_('updated_at', 'null')
    saved = update.execute().data
    if not saved:
        return None, '采购单已修改，请重新生成PDF'
    return url, None


def get_erp_po(key):
    """按 'erp:<单号>' 或 erp_po.id 取自建单 → (po, lines);取不到返回 (None, [])。
    读方拿到的 record_id 是 'erp:' 前缀的,入库/门户都靠这个把单认回来。"""
    try:
        sb = _sb()
        k = str(key or '')
        q = sb.table('erp_po').select('*')
        rows = (q.eq('order_no', k[4:]).execute().data if k.startswith('erp:')
                else q.eq('id', k).execute().data) or []
        if not rows:
            return None, []
        po = rows[0]
        lines = sb.table('erp_po_item').select('*').eq('po_id', po['id']).order('line_no').execute().data or []
        return po, lines
    except Exception:
        import traceback; traceback.print_exc()
        return None, []


@rd_purchase_bp.route('/api/erp/rd/po/<po_id>/pdf', methods=['GET'])
def rd_po_pdf(po_id):
    """取自建采购单 PDF:没生成过就现生成。?force=1 重出一版"""
    try:
        url, err = build_po_pdf(po_id, force=request.args.get('force') in ('1', 'true'))
        if err:
            return jsonify({'success': False, 'error': err}), 404
        if request.args.get('json'):
            return jsonify({'success': True, 'url': url})
        from flask import redirect
        return redirect(url)
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def update_po(po_key, data):
    """改自建采购单。po_key 可以是 erp_po.id、'erp:<单号>' 或纯单号。
    单价存在行表上(erp_po_item),改价要连带重算金额;其余字段写 erp_po。
    返回 (ok, err, updated_keys)"""
    if 'unit_price' in data:
        return False, '请到采购供应 → 单价列表按物料行修改单价并填写原因', []
    if 'kingdee_order_nos' in data:
        from ww_kitting_api import actor
        actor()
        from po_references import kingdee_order_nos, PoReferenceConflict
        try:
            if data.get('expected_kingdee_order_nos') is None:
                return False, '修改金蝶订单号必须提供页面原编号快照，请刷新后重试', []
            data = {**data, 'kingdee_order_nos': kingdee_order_nos(data['kingdee_order_nos']),
                    'expected_kingdee_order_nos': kingdee_order_nos(data['expected_kingdee_order_nos'])}
        except ValueError as exc:
            return False, str(exc), []
    sb = _sb()
    k = str(po_key or '')
    if k.startswith('erp:'):
        k = k[4:]
    # id 是 uuid 列,拿单号去查 id 会直接抛 22P02,所以只在像 uuid 时才按 id 找
    rows = []
    if len(k) == 36 and k.count('-') == 4:
        rows = sb.table('erp_po').select('*').eq('id', k).execute().data or []
    if not rows:
        rows = sb.table('erp_po').select('*').eq('order_no', k).execute().data or []
    if not rows:
        return False, '采购单不存在', []
    po = rows[0]
    if 'kingdee_order_nos' in data and kingdee_order_nos(po.get('kingdee_order_nos')) != data['expected_kingdee_order_nos']:
        raise PoReferenceConflict('金蝶订单号已被其他操作修改，请刷新后重新核对；尚未修改')
    allow = ('due_ms', 'delivery_progress', 'supplier_name', 'supplier_rid',
             'arrival_status', 'received_qty', 'ship_addr', 'receiver', 'remark', 'cancelled',
             'kingdee_order_nos')
    upd = {kk: data[kk] for kk in allow if kk in data}
    if 'due_ms' in upd and upd['due_ms'] not in (None, ''):
        try:
            upd['due_ms'] = int(upd['due_ms'])
        except (ValueError, TypeError):
            upd.pop('due_ms')
    done = []
    if upd:
        upd['updated_at'] = _now()
        query = sb.table('erp_po').update(upd).eq('id', po['id'])
        if 'kingdee_order_nos' in upd:
            if not po.get('updated_at'):
                return False, '采购单缺少版本信息，请刷新核对', []
            query = query.eq('updated_at', po['updated_at'])
        result = query.execute()
        if 'kingdee_order_nos' in upd and not result.data:
            raise PoReferenceConflict('采购单已变化，请刷新后重新确认金蝶订单号；尚未修改')
        done += [kk for kk in upd if kk != 'updated_at']
    if not done:
        return False, '没有要更新的字段', []
    return True, '', done


@rd_purchase_bp.route('/api/erp/rd/po/<po_id>', methods=['PUT'])
def rd_po_update(po_id):
    """采购在看板上改自建单的交期/进展/供应商/到货状态。body: 任意字段子集"""
    d = request.get_json() or {}
    try:
        ok, err, done = update_po(po_id, d)
        if not ok:
            return jsonify({'success': False, 'error': err}), 400
        return jsonify({'success': True, 'updated': done})
    except PermissionError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 401
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as e:
        if _missing_table(e):
            return jsonify({'success': False, 'error': _NO_TABLE, 'need_sql': True}), 200
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
