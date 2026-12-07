# -*- coding: utf-8 -*-
"""
技术文档中心:承认书/图纸/DataSheet/UL/绿料 等文件的提交与完整度管理
  - 两级归属: product(产品型号) / subitem(子件ZB编码)
  - 文件上传到 Supabase Storage(bucket: tech-docs);也可留飞书链接(备选)
  - 子件分类(subitem_profile.category)驱动必备资料矩阵;绿料报告按日期追有效期
  - 同归属+同类型提交新版 → 旧版自动标作废(历史保留)
需要 Supabase: 表 tech_doc / subitem_profile, 存储桶 tech-docs(public)
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import json
import uuid
import mimetypes
import requests as _rq
from datetime import datetime, timezone, timedelta, date
from flask import Blueprint, request, jsonify

_ERP_APP_TOKEN = site_config.get('ERP_APP_TOKEN')
_SUBITEM_TABLE = site_config.get('SUBITEM_TABLE_ID')   # 飞书子件建档

techdocs_bp = Blueprint('techdocs', __name__)
_CN = timezone(timedelta(hours=8))
_BUCKET = 'tech-docs'

# 分类 → 必备资料('A|B'=二选一满足)
# 必备三件套 = 图纸/DataSheet + UL + 綠料报告(綠料DataSheet可传但不必备);
# 鐵芯/其他類 不要求UL;PCB额外要Layout;组合加工是代工厂的加工服务(不是原材),资料只认 SOP
REQ_BY_CATEGORY = {
    'PCB':              ['图纸|DataSheet', 'PCB-Layout', 'UL安规档案', '綠料报告'],
    '線架Bobbin':       ['图纸|DataSheet', 'UL安规档案', '綠料报告'],
    '線材Wire':         ['图纸|DataSheet', 'UL安规档案', '綠料报告'],
    '膠帶Tape':         ['图纸|DataSheet', 'UL安规档案', '綠料报告'],
    '絕緣物Insulation': ['图纸|DataSheet', 'UL安规档案', '綠料报告'],
    '套管Tube':         ['图纸|DataSheet', 'UL安规档案', '綠料报告'],
    '鐵芯Core':         ['图纸|DataSheet', '綠料报告'],
    '膠Epoxy':          ['DataSheet', 'UL安规档案', '綠料报告'],
    '凡立水Varnish':    ['DataSheet', 'UL安规档案', '綠料报告'],
    '其他類Other':      ['图纸|DataSheet', '綠料报告'],
    '组合加工':         ['SOP'],
}
REQ_PRODUCT = ['整体承认书', '3D图']
CATEGORIES = list(REQ_BY_CATEGORY.keys())
DOC_TYPES_SUB = ['图纸', 'DataSheet', 'PCB-Layout', 'UL安规档案', '綠料DataSheet',
                 '綠料报告', '成份調查表', '子件承认书', 'SOP', '其他']
# 这三个是转 DVT 的门禁条件(见 project_api._gate_check);「需求文档」是立项批准时自动归档的。
# 只加进这里(文档中心的类型下拉),**不加进 REQ_PRODUCT** —— REQ_PRODUCT 同时驱动量产门禁的
# 「文档完整度」和文档中心的必备清单,加进去会把已量产的老项目一律标成缺项。
DOC_TYPES_PROD = ['整体承认书', '3D图', '结构图纸', '零件图纸', 'CAD源文件',
                  '设计变更影响分析', '规格书', 'DFMEA', '品质评审报告', '试产报告', '测试报告',
                  'PCB信赖报告', '客户测试报告', '整体产品信赖性试验报告', '需求文档',
                  '会议纪要', '材料评估资料', '其他']
# 公司级:不跟随任何产品的规范类文件。owner_key 用文件编号(如 SOAI-QS-001),
# 这样"同归属+同类型一份有效"的升版规则天然按编号隔离
DOC_TYPES_COMPANY = ['技术规范', '管理制度', '标准模板', '其他']
GREEN_VALID_DAYS = 365     # 绿料报告有效期


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


@techdocs_bp.route('/api/erp/techdocs/meta', methods=['GET'])
def techdocs_meta():
    return jsonify({'success': True, 'categories': CATEGORIES,
                    'req_by_category': REQ_BY_CATEGORY,   # 各分类必备资料,前端照这个提示,别写死
                    'doc_types_sub': DOC_TYPES_SUB, 'doc_types_prod': DOC_TYPES_PROD,
                    'doc_types_company': DOC_TYPES_COMPANY})


@techdocs_bp.route('/api/erp/techdocs/profile', methods=['POST'])
def upsert_profile():
    """子件分类/厂牌等元数据。body: {zb_code, category?, maker?, maker_part_no?, industry_name?, ul_cert_no?, other_cert_no?}"""
    d = request.get_json() or {}
    zb = str(d.get('zb_code') or '').strip()
    if not zb:
        return jsonify({'success': False, 'error': '缺少 zb_code'}), 400
    row = {k: d.get(k) for k in ('category', 'maker', 'maker_part_no', 'industry_name',
                                 'ul_cert_no', 'other_cert_no') if k in d}
    try:
        sb = _sb()
        exist = sb.table('subitem_profile').select('id').eq('zb_code', zb).execute().data
        if exist:
            sb.table('subitem_profile').update(row).eq('zb_code', zb).execute()
        else:
            row['zb_code'] = zb
            sb.table('subitem_profile').insert(row).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/techdocs/upload', methods=['POST'])
def upload_doc():
    """提交文档(multipart)。fields: owner_type(product|subitem), owner_key, doc_type,
    title?, rev?, uploaded_by?, report_date?(YYYY-MM-DD,绿料报告用), link_url?(备选),
    sync_approval?(1: 承认书同步到承认管理)。file: 文件(可选,与link_url至少一个)"""
    f = request.form
    owner_type = f.get('owner_type'); owner_key = str(f.get('owner_key') or '').strip()
    doc_type = f.get('doc_type'); rev = str(f.get('rev') or '').strip()
    if owner_type not in ('product', 'subitem', 'company') or not owner_key or not doc_type:
        return jsonify({'success': False, 'error': '缺少 owner_type/owner_key/doc_type'}), 400
    file = request.files.get('file')
    link_url = str(f.get('link_url') or '').strip()
    if not file and not link_url:
        return jsonify({'success': False, 'error': '请上传文件(或至少留一个链接)'}), 400
    try:
        sb = _sb()
        # 升级判定:同归属+同类型已有「有效」版 → 必须填 变更内容 和 新版本号
        prev = sb.table('tech_doc').select('id,rev,title') \
            .eq('owner_type', owner_type).eq('owner_key', owner_key) \
            .eq('doc_type', doc_type).eq('status', '有效').execute().data or []
        change_note = str(f.get('note') or '').strip()
        if prev:
            if not change_note:
                return jsonify({'success': False,
                                'error': f'该{doc_type}已有有效版本({prev[0].get("rev") or "无版本号"}),升级必须填写「变更内容」'}), 400
            if not rev:
                return jsonify({'success': False, 'error': '升级必须填写新版本号(REV)'}), 400
            if rev == (prev[0].get('rev') or ''):
                return jsonify({'success': False, 'error': f'新版本号不能与现行版本相同({rev})'}), 400

        file_url = ''
        if file:
            ext = os.path.splitext(file.filename or '')[1][:10] or '.bin'
            safe_key = re.sub(r'[^0-9A-Za-z_-]+', '_', owner_key)[:40]
            path = f"{owner_type}/{safe_key}/{datetime.now(_CN).strftime('%Y%m%d')}_{uuid.uuid4().hex[:8]}{ext}"
            data = file.read()
            mime = file.mimetype or mimetypes.guess_type(file.filename or '')[0] or 'application/octet-stream'
            sb.storage.from_(_BUCKET).upload(path, data, {'content-type': mime})
            file_url = sb.storage.from_(_BUCKET).get_public_url(path)

        # 同归属+同类型的旧「有效」版 → 作废
        sb.table('tech_doc').update({'status': '作废'}) \
            .eq('owner_type', owner_type).eq('owner_key', owner_key) \
            .eq('doc_type', doc_type).eq('status', '有效').execute()

        row = {
            'owner_type': owner_type, 'owner_key': owner_key, 'doc_type': doc_type,
            # 三元优先级低于 or:原写法 str(A or B if file else '') 会在「只给链接不传文件」时
            # 整体求值成 '',把用户填的标题吞掉,只剩 doc_type。链接类文档永远丢标题。
            'title': (str(f.get('title') or '').strip()
                      or (file.filename if file else '')
                      or doc_type),
            'rev': rev, 'file_url': file_url, 'link_url': link_url,
            'status': '有效', 'uploaded_by': str(f.get('uploaded_by') or ''),
            'note': change_note + (f' (替代 {prev[0].get("rev") or "旧版"})' if prev and change_note else ''),
        }
        rd = str(f.get('report_date') or '').strip()
        if rd:
            row['report_date'] = rd
        res = sb.table('tech_doc').insert(row).execute()

        # 承认书同步到承认管理
        synced = False
        if f.get('sync_approval') == '1':
            if owner_type == 'product' and doc_type == '整体承认书':
                sb.table('product_approval').insert({
                    'product_name': owner_key, 'rev': rev or None, 'status': '已承认',
                    'doc_url': file_url or link_url,
                    'note': '由技术文档中心提交同步'}).execute()
                synced = True
            elif owner_type == 'subitem' and doc_type == '子件承认书':
                sb.table('bom_position_subitem').update({
                    'approval_url': file_url or link_url,
                    'approval_no': rev or None}) \
                    .eq('subitem_code', owner_key).execute()
                synced = True
        return jsonify({'success': True, 'doc': (res.data or [{}])[0], 'synced': synced})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/techdocs/company', methods=['GET'])
def company_docs():
    """公司级文档(技术规范/制度/模板):按 owner_key(文件编号)分组,
    现行有效版 + 历史版本数。"""
    try:
        sb = _sb()
        rows = (sb.table('tech_doc').select('*').eq('owner_type', 'company')
                .order('created_at', desc=True).execute().data or [])
        groups = {}
        for r in rows:
            g = groups.setdefault(r['owner_key'], {'owner_key': r['owner_key'],
                                                   'doc_type': r['doc_type'],
                                                   'current': None, 'history': 0})
            if r['status'] == '有效' and g['current'] is None:
                g['current'] = r
            else:
                g['history'] += 1
        out = sorted(groups.values(), key=lambda x: x['owner_key'])
        return jsonify({'success': True, 'items': out, 'count': len(out)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _doc_state(docs, owner_type, owner_key, dtype_expr):
    """'A|B'二选一;返回 (state, doc) state: ok/expiring/expired/missing"""
    cands = dtype_expr.split('|')
    hit = None
    for d in docs:
        if d['owner_type'] == owner_type and d['owner_key'] == owner_key \
                and d['status'] == '有效' and d['doc_type'] in cands:
            hit = d
            break
    if not hit:
        return 'missing', None
    if '綠料报告' in cands and hit.get('report_date'):
        try:
            rd = date.fromisoformat(str(hit['report_date'])[:10])
            age = (datetime.now(_CN).date() - rd).days
            if age > GREEN_VALID_DAYS:
                return 'expired', hit
            if age > GREEN_VALID_DAYS - 60:
                return 'expiring', hit
        except ValueError:
            pass
    return 'ok', hit


@techdocs_bp.route('/api/erp/techdocs/overview', methods=['GET'])
def overview():
    """query: product=产品名 → 产品级文档+完整度 / BOM子件列表(分类+各必备项状态+文档)"""
    product = (request.args.get('product') or '').strip()
    if not product:
        return jsonify({'success': False, 'error': '缺少 product'}), 400
    try:
        sb = _sb()
        # BOM子件
        pos = sb.table('bom_position').select('*').eq('product_name', product).execute().data or []
        pids = [p['id'] for p in pos]
        subs = []
        if pids:
            subs = sb.table('bom_position_subitem').select('*').in_('position_id', pids).execute().data or []
        zbs = sorted({s['subitem_code'] for s in subs})
        name_by_zb = {s['subitem_code']: s.get('subitem_name') for s in subs}

        profiles = {}
        if zbs:
            for r in sb.table('subitem_profile').select('*').in_('zb_code', zbs).execute().data or []:
                profiles[r['zb_code']] = r

        keys = [product] + zbs
        docs = []
        for r in sb.table('tech_doc').select('*').in_('owner_key', keys) \
                .order('created_at', desc=True).execute().data or []:
            docs.append(r)

        prod_req = []
        for t in REQ_PRODUCT:
            st, hit = _doc_state(docs, 'product', product, t)
            prod_req.append({'type': t, 'state': st, 'doc': hit})
        prod_docs = [d for d in docs if d['owner_type'] == 'product' and d['owner_key'] == product]

        sub_rows = []
        for zb in zbs:
            prof = profiles.get(zb) or {}
            cat = prof.get('category') or ''
            reqs = []
            for t in REQ_BY_CATEGORY.get(cat, ['图纸|DataSheet', '綠料报告']):
                st, hit = _doc_state(docs, 'subitem', zb, t)
                reqs.append({'type': t, 'state': st, 'doc': hit})
            sub_rows.append({
                'zb_code': zb, 'name': name_by_zb.get(zb, ''),
                'category': cat, 'profile': prof,
                'requirements': reqs,
                'docs': [d for d in docs if d['owner_type'] == 'subitem' and d['owner_key'] == zb],
                'missing': sum(1 for r in reqs if r['state'] == 'missing'),
            })
        return jsonify({'success': True, 'product': product,
                        'product_requirements': prod_req, 'product_docs': prod_docs,
                        'subitems': sub_rows})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 子件承认申请:申请→品质批准→飞书建档→可绑BOM ====================

def _feishu_token():
    r = _rq.post('https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal',
                 json={'app_id': os.getenv('FEISHU_APP_ID'),
                       'app_secret': os.getenv('FEISHU_APP_SECRET')}, timeout=15).json()
    return r.get('tenant_access_token')


APPLY_FILE_SLOTS = {          # 表单文件槽 → 文档类型
    'f_datasheet': 'DataSheet',
    'f_drawing': '图纸',
    'f_green_ds': '綠料DataSheet',
    'f_green_report': '綠料报告',
    'f_ul': 'UL安规档案',
    'f_layout': 'PCB-Layout',
    'f_sop': 'SOP',               # 组合加工
}


@techdocs_bp.route('/api/erp/subitem-apply', methods=['POST'])
def subitem_apply():
    """员工提交子件承认申请(multipart)。fields: name*, category, maker, maker_part_no,
    industry_name, ul_cert_no, other_cert_no, applicant(登录邮箱), note,
    green_report_date; files: f_datasheet/f_drawing/f_green_ds/f_green_report/f_ul/f_layout/f_sop"""
    f = request.form
    name = str(f.get('name') or '').strip()
    if not name:
        return jsonify({'success': False, 'error': '缺少子件名称'}), 400
    try:
        sb = _sb()
        app_id = uuid.uuid4().hex[:12]
        files = []
        for slot, dtype in APPLY_FILE_SLOTS.items():
            for fl in request.files.getlist(slot):   # 一个槽位可传多个文件
                if not fl or not fl.filename:
                    continue
                ext = os.path.splitext(fl.filename or '')[1][:10] or '.bin'
                path = f"application/{app_id}/{slot}_{uuid.uuid4().hex[:6]}{ext}"
                mime = fl.mimetype or mimetypes.guess_type(fl.filename or '')[0] or 'application/octet-stream'
                sb.storage.from_(_BUCKET).upload(path, fl.read(), {'content-type': mime})
                entry = {'doc_type': dtype, 'title': fl.filename or dtype,
                         'file_url': sb.storage.from_(_BUCKET).get_public_url(path)}
                if dtype == '綠料报告' and f.get('green_report_date'):
                    entry['report_date'] = f.get('green_report_date')
                files.append(entry)
        row = {
            'name': name,
            'category': f.get('category') or None,
            'maker': f.get('maker') or None,
            'maker_part_no': f.get('maker_part_no') or None,
            'industry_name': f.get('industry_name') or None,
            'ul_cert_no': f.get('ul_cert_no') or None,
            'other_cert_no': f.get('other_cert_no') or None,
            'applicant': f.get('applicant') or '',
            'note': f.get('note') or None,
            'files': files,
            # 研发子件走研发审批人,量产子件走品质;研发批准后可转量产
            'apply_type': f.get('apply_type') if f.get('apply_type') in ('研发', '量产') else '量产',
        }
        res = sb.table('subitem_application').insert(row).execute()
        return jsonify({'success': True, 'application': (res.data or [{}])[0]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# 品质角色白名单(量产子件审批)。Railway 设 QUALITY_REVIEWERS=a@x.com,b@x.com 维护。
_QUALITY_REVIEWERS = [e.strip().lower() for e in site_config.get('QUALITY_REVIEWERS').split(',') if e.strip()]

# 研发子件审批人(研发物料由研发负责人审;管理员兜底)。Railway 设 RND_REVIEWERS 维护。
_RND_REVIEWERS = [e.strip().lower() for e in site_config.get('RND_REVIEWERS').split(',') if e.strip()]


def _notify_reject(app_row, reviewer, note):
    """驳回后发飞书通知:优先发群(SUBITEM_NOTIFY_CHAT_ID),否则按申请人邮箱找人发私聊。
    发送失败只打日志,绝不阻塞审批。"""
    try:
        token = _feishu_token()
        zb = app_row.get('zb_code') or ''
        text = (f"❌ 子件承认申请被驳回\n\n"
                f"子件: {app_row.get('name')}" + (f"（{zb}）" if zb else '') + "\n"
                f"申请人: {app_row.get('applicant') or '-'}\n"
                f"审批人: {reviewer}\n"
                f"驳回原因: {note or '未填写'}\n\n"
                f"请补资料后重新提交: {site_config.get('PUBLIC_SITE_URL')}/erp/subitem-apply")
        def _send(receive_id, id_type):
            r = _rq.post(
                f'https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type={id_type}',
                headers={'Authorization': f'Bearer {token}',
                         'Content-Type': 'application/json; charset=utf-8'},
                json={'receive_id': receive_id, 'msg_type': 'text',
                      'content': json.dumps({'text': text}, ensure_ascii=False)},
                timeout=15).json()
            if r.get('code') != 0:
                print(f'⚠️ 驳回通知发送失败({id_type}): {r}')
            return r.get('code') == 0

        chat_id = os.getenv('SUBITEM_NOTIFY_CHAT_ID', '').strip()
        if chat_id:
            _send(chat_id, 'chat_id')
            return
        # 无群配置:按申请人邮箱查 open_id 发私聊
        email = (app_row.get('applicant') or '').strip()
        if email and '@' in email:
            r = _rq.post(
                'https://open.feishu.cn/open-apis/contact/v3/users/batch_get_id?user_id_type=open_id',
                headers={'Authorization': f'Bearer {token}',
                         'Content-Type': 'application/json'},
                json={'emails': [email]}, timeout=15).json()
            ulist = ((r.get('data') or {}).get('user_list')) or []
            oid = (ulist[0].get('user_id') if ulist else '') or ''
            if oid:
                _send(oid, 'open_id')
                return
            print(f'⚠️ 驳回通知:邮箱{email}未查到open_id({r.get("msg")})')
    except Exception as e:
        print(f'⚠️ 驳回通知异常: {e}')


@techdocs_bp.route('/api/erp/subitem-apply/list', methods=['GET'])
def subitem_apply_list():
    status = (request.args.get('status') or '').strip()
    try:
        q = _sb().table('subitem_application').select('*')
        if status:
            q = q.eq('status', status)
        rows = q.order('created_at', desc=True).limit(1000).execute().data or []
        from role_api import get_role
        return jsonify({'success': True, 'items': rows,
                        'quality_reviewers': get_role('quality'),
                        'rnd_reviewers': get_role('rnd'),
                        'subitem_admins': sorted(set(get_role('subitem_admin')) | set(get_role('admin')))})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/update-fields', methods=['POST'])
def subitem_apply_update_fields(app_id):
    """补/改申请的结构化字段(批量资料回填用)。仅 待审/已驳回。
    Body: {by, fields: {category,maker,maker_part_no,industry_name,ul_cert_no,other_cert_no,note},
           refile: [{title_contains, doc_type}]  # 按标题关键词改已传文件的类型
           }"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip().lower()
    from role_api import get_role
    if by not in set(get_role('quality')) | set(get_role('rnd')) | set(get_role('admin')):
        return jsonify({'success': False, 'error': '仅审批人可批量补字段'}), 403
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        app_row = rows[0]
        if app_row.get('status') not in ('待审', '已驳回'):
            return jsonify({'success': False, 'error': f"状态[{app_row.get('status')}]不可改"}), 400
        upd = {}
        allow = ('category', 'maker', 'maker_part_no', 'industry_name',
                 'ul_cert_no', 'other_cert_no', 'note')
        for k, v in (d.get('fields') or {}).items():
            if k in allow and str(v or '').strip():
                upd[k] = str(v).strip()
        refile = d.get('refile') or []
        if refile:
            files = list(app_row.get('files') or [])
            changed = False
            for r in refile:
                kw = str(r.get('title_contains') or '').lower()
                dt = r.get('doc_type')
                if not kw or dt not in set(APPLY_FILE_SLOTS.values()):
                    continue
                for x in files:
                    if kw in str(x.get('title') or '').lower() and x.get('doc_type') != dt:
                        x['doc_type'] = dt
                        changed = True
            if changed:
                upd['files'] = files
        if not upd:
            return jsonify({'success': False, 'error': '没有有效改动'}), 400
        sb.table('subitem_application').update(upd).eq('id', app_id).execute()
        return jsonify({'success': True, 'updated': [k for k in upd]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _can_manage_subitem(email):
    """子件管理角色:删除待审子件 / 给已批准子件补资料。权限管理员默认也有。"""
    from role_api import get_role, is_admin
    em = str(email or '').strip().lower()
    return bool(em) and (em in get_role('subitem_admin') or is_admin(em))


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/delete', methods=['POST'])
def subitem_apply_delete(app_id):
    """删除待审子件(子件管理角色)。body: {by, reason}
    软删:状态改「已删除」,不真删行——存量导入的行真删了,下次「导入存量建档」会被重新灌回来;
    飞书子件建档记录不动(采购单/BOM 可能还挂着它)。"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip()
    if not _can_manage_subitem(by):
        return jsonify({'success': False, 'error': '仅「子件管理」角色可删除(权限管理页可加人)'}), 403
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('id,status').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        if rows[0].get('status') != '待审':
            return jsonify({'success': False, 'error': f"只能删除待审的子件,当前[{rows[0].get('status')}]"}), 400
        sb.table('subitem_application').update({
            'status': '已删除', 'reviewer': by,
            'review_note': str(d.get('reason') or '').strip() or '删除',
            'reviewed_at': datetime.now(_CN).isoformat(),
        }).eq('id', app_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/rename', methods=['POST'])
def subitem_apply_rename(app_id):
    """给已批准的子件改名(子件管理角色)。body: {by, new_name, reason}

    ZB 编码(飞书「物料编号」)绝不改动——它是采购单/BOM/库存共用的唯一 key;
    改的只有两处显示名:飞书子件建档「产品名称」和 subitem_application.name。

    改名前先往 subitem_rename_log 写一行留痕,写不进去(表还没建)就直接拒绝,
    宁可不改也不能改完查不出是谁改的。飞书那一步失败会把刚写的记录撤掉。
    """
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip()
    if not _can_manage_subitem(by):
        return jsonify({'success': False, 'error': '仅「子件管理」角色可改名(权限管理页可加人)'}), 403
    new_name = str(d.get('new_name') or '').strip()
    reason = str(d.get('reason') or '').strip()
    if not new_name:
        return jsonify({'success': False, 'error': '缺少新名称'}), 400
    if len(new_name) > 120:
        return jsonify({'success': False, 'error': '名称太长(上限 120 字)'}), 400
    if not reason:
        return jsonify({'success': False, 'error': '改名必须填原因'}), 400

    def _t(v):
        if isinstance(v, str):
            return v
        if isinstance(v, list):
            return ''.join(_t(x) for x in v)
        if isinstance(v, dict):
            return v.get('text', '')
        return str(v or '')

    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('id,name,zb_code,status') \
            .eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        row = rows[0]
        if row.get('status') != '已批准':
            return jsonify({'success': False,
                            'error': f"只能给已批准的子件改名,当前[{row.get('status')}]"}), 400
        zb = str(row.get('zb_code') or '').strip()
        if not zb:
            return jsonify({'success': False, 'error': '这条申请还没有 ZB 编码,无法定位建档记录'}), 400
        if new_name == str(row.get('name') or '').strip():
            return jsonify({'success': False, 'error': '新名称和现名一样'}), 400

        # 飞书子件建档:按 ZB 定位记录,同时查新名是否已被别的子件占用
        token = _feishu_token()
        base = f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_SUBITEM_TABLE}/records'
        rec_id, fs_name, dup_zb = None, '', ''
        page = None
        while True:
            params = {'page_size': 500}
            if page:
                params['page_token'] = page
            lr = _rq.get(base, headers={'Authorization': f'Bearer {token}'},
                         params=params, timeout=30).json()
            data = lr.get('data') or {}
            for r in data.get('items') or []:
                f = r.get('fields') or {}
                code = _t(f.get('物料编号', '')).strip()
                nm = _t(f.get('产品名称', '')).strip()
                if code == zb:
                    rec_id, fs_name = r.get('record_id'), nm
                elif nm and nm == new_name:
                    dup_zb = code or r.get('record_id') or '?'
            page = data.get('page_token')
            if not data.get('has_more'):
                break
        if not rec_id:
            return jsonify({'success': False, 'error': f'飞书子件建档里找不到 {zb}'}), 404
        if dup_zb:
            return jsonify({'success': False,
                            'error': f'已经有子件叫「{new_name}」({dup_zb}),换个名字'}), 400
        old_name = fs_name or str(row.get('name') or '').strip()
        if new_name == old_name:
            return jsonify({'success': False, 'error': '新名称和建档里的现名一样'}), 400

        # 先留痕:没有变更记录就不改名
        try:
            ins = sb.table('subitem_rename_log').insert({
                'zb_code': zb, 'old_name': old_name, 'new_name': new_name,
                'reason': reason, 'changed_by': by,
                'feishu_record_id': rec_id, 'application_id': str(app_id),
            }).execute()
            log_id = ((ins.data or [{}])[0] or {}).get('id')
        except Exception as e:
            return jsonify({'success': False,
                            'error': f'变更记录写不进去,已取消改名(先执行 backend/sql/subitem_rename.sql):{e}'}), 500

        # 只改「产品名称」,不碰「物料编号」;经 md_write 写主数据(现在:先写飞书,再刷镜像和正式表)
        import md_write
        try:
            md_write.update('子件建档', rec_id, {'name': new_name}, actor=by, via='subitem-rename')
        except Exception as e:
            if log_id:
                try:
                    sb.table('subitem_rename_log').delete().eq('id', log_id).execute()
                except Exception:
                    pass
            status = e.status if isinstance(e, md_write.MdWriteError) else 500
            return jsonify({'success': False, 'error': f"改名失败: {e}"}), status

        sb.table('subitem_application').update({'name': new_name}).eq('id', app_id).execute()
        return jsonify({'success': True, 'zb_code': zb,
                        'old_name': old_name, 'new_name': new_name})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/add-files', methods=['POST'])
def subitem_apply_add_files(app_id):
    """给待审/已驳回的申请追加资料文件(multipart,槽位同apply,可多文件)。
    状态不变;批量补资料用。form: by(操作人)
    已批准的子件也能补,但只给子件管理角色,文件同时归档进技术文档中心(有效)。"""
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        app_row = rows[0]
        by = str(request.form.get('by') or '').strip()
        approved = app_row.get('status') == '已批准'
        if approved:
            if not _can_manage_subitem(by):
                return jsonify({'success': False,
                                'error': '已批准子件补充资料仅「子件管理」角色可操作(权限管理页可加人)'}), 403
            if not str(app_row.get('zb_code') or '').strip():
                return jsonify({'success': False, 'error': '该申请没有ZB编码,无法归档'}), 400
        elif app_row.get('status') not in ('待审', '已驳回'):
            return jsonify({'success': False,
                            'error': f"状态[{app_row.get('status')}]不能追加文件"}), 400
        files = list(app_row.get('files') or [])
        added = 0
        new_entries = []
        for slot, dtype in APPLY_FILE_SLOTS.items():
            for fl in request.files.getlist(slot):
                if not fl or not fl.filename:
                    continue
                ext = os.path.splitext(fl.filename or '')[1][:10] or '.bin'
                path = f"application/{app_id}/{slot}_{uuid.uuid4().hex[:6]}{ext}"
                mime = fl.mimetype or mimetypes.guess_type(fl.filename or '')[0] or 'application/octet-stream'
                sb.storage.from_(_BUCKET).upload(path, fl.read(), {'content-type': mime})
                entry = {'doc_type': dtype, 'title': fl.filename or dtype,
                         'file_url': sb.storage.from_(_BUCKET).get_public_url(path)}
                if dtype == '綠料报告' and request.form.get('green_report_date'):
                    entry['report_date'] = request.form.get('green_report_date')
                # 同名同类型去重(重复补传不叠加)
                if any(x.get('title') == entry['title'] and x.get('doc_type') == dtype for x in files):
                    continue
                files.append(entry)
                new_entries.append(entry)
                added += 1
        if added:
            sb.table('subitem_application').update({'files': files}).eq('id', app_id).execute()
        archived = 0
        if approved:
            # 和批准时转入的方式一致:追加为有效文档,不作废同类型旧档(补的是资料,不是升版)
            zb = str(app_row.get('zb_code')).strip()
            for fl in new_entries:
                sb.table('tech_doc').insert({
                    'owner_type': 'subitem', 'owner_key': zb,
                    'doc_type': fl.get('doc_type'), 'title': fl.get('title'),
                    'file_url': fl.get('file_url'), 'status': '有效',
                    'report_date': fl.get('report_date'),
                    'uploaded_by': by,
                    'note': f'已批准后补充资料({by})',
                }).execute()
                archived += 1
        return jsonify({'success': True, 'added': added, 'archived': archived, 'files_count': len(files)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/remove-file', methods=['POST'])
def subitem_apply_remove_file(app_id):
    """删申请里传错/传多的文件。仅 待审/已驳回 状态;申请人本人或审批人可删。
    Body: {file_url, by}"""
    d = request.get_json() or {}
    url = str(d.get('file_url') or '').strip()
    by = str(d.get('by') or '').strip().lower()
    if not url or not by:
        return jsonify({'success': False, 'error': '缺少 file_url/by'}), 400
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        app_row = rows[0]
        if app_row.get('status') not in ('待审', '已驳回'):
            return jsonify({'success': False,
                            'error': f"状态[{app_row.get('status')}]的申请不能删文件(已批准的资料已归档)"}), 400
        from role_api import get_role
        allowed = (by == str(app_row.get('applicant') or '').strip().lower()
                   or by in set(get_role('quality')) | set(get_role('rnd')) | set(get_role('admin')))
        if not allowed:
            return jsonify({'success': False, 'error': '仅申请人本人或审批人可删文件'}), 403
        files = list(app_row.get('files') or [])
        kept = [x for x in files if x.get('file_url') != url]
        if len(kept) == len(files):
            return jsonify({'success': False, 'error': '文件不在该申请里'}), 404
        sb.table('subitem_application').update({'files': kept}).eq('id', app_id).execute()
        return jsonify({'success': True, 'files_count': len(kept)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/set-type', methods=['POST'])
def subitem_apply_set_type(app_id):
    """改申请类型(研发/量产)——存量归类用。已批准的同步改档案grade。
    Body: {apply_type: 研发|量产, by(操作人,须在品质或研发审批名单)}"""
    d = request.get_json() or {}
    t = d.get('apply_type')
    by = str(d.get('by') or '').strip().lower()
    if t not in ('研发', '量产'):
        return jsonify({'success': False, 'error': 'apply_type须为 研发/量产'}), 400
    from role_api import get_role
    if by not in set(get_role('quality')) | set(get_role('rnd')) | set(get_role('admin')):
        return jsonify({'success': False, 'error': '仅审批人可改类型'}), 403
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        app_row = rows[0]
        sb.table('subitem_application').update({'apply_type': t}).eq('id', app_id).execute()
        zb = app_row.get('zb_code')
        if zb and app_row.get('status') == '已批准':
            exist = sb.table('subitem_profile').select('id').eq('zb_code', zb).execute().data
            if exist:
                sb.table('subitem_profile').update({'grade': t}).eq('zb_code', zb).execute()
            else:
                sb.table('subitem_profile').insert({'zb_code': zb, 'grade': t}).execute()
        return jsonify({'success': True, 'apply_type': t, 'zb_code': zb})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/convert-to-mp', methods=['POST'])
def subitem_apply_convert(app_id):
    """研发子件转量产:基于已批准的研发申请生成一条新的量产申请(同ZB,资料带过来),
    走品质审批;批准后档案 grade 升为量产。Body: {by(申请人邮箱)}"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip()
    if not by:
        return jsonify({'success': False, 'error': '缺少申请人(请先登录)'}), 400
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        src = rows[0]
        if src.get('status') != '已批准' or (src.get('apply_type') or '量产') != '研发':
            return jsonify({'success': False, 'error': '只有[已批准的研发子件]才能转量产'}), 400
        zb = src.get('zb_code')
        if zb:
            dup = sb.table('subitem_application').select('id').eq('zb_code', zb) \
                .eq('apply_type', '量产').in_('status', ['待审', '已批准']).execute().data or []
            if dup:
                return jsonify({'success': False, 'error': f'{zb} 已有量产申请(待审或已批准)'}), 400
        row = {k: src.get(k) for k in ('name', 'category', 'maker', 'maker_part_no',
                                       'industry_name', 'ul_cert_no', 'other_cert_no',
                                       'zb_code', 'files')}
        row.update({'apply_type': '量产', 'applicant': by, 'status': '待审',
                    'note': f'研发转量产(源申请{app_id[:8]})'})
        res = sb.table('subitem_application').insert(row).execute()
        return jsonify({'success': True, 'application': (res.data or [{}])[0]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/review', methods=['POST'])
def subitem_apply_review(app_id):
    """品质审批。body: {action: approve|reject, reviewer(邮箱), review_note}
    批准 → 飞书子件建档新建记录(拿到ZB编码) → subitem_profile + 申请资料转入tech_doc"""
    d = request.get_json() or {}
    action = d.get('action')
    reviewer = str(d.get('reviewer') or '').strip()
    if action not in ('approve', 'reject'):
        return jsonify({'success': False, 'error': 'action须为approve/reject'}), 400
    if not reviewer:
        return jsonify({'success': False, 'error': '缺少审批人(请先登录)'}), 400
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        app_row = rows[0]
        # 研发子件→研发审批人;量产子件→品质。名单动态读 role_member(权限管理页可改)
        from role_api import get_role
        _rnd_now = get_role('rnd')
        _q_now = get_role('quality')
        if (app_row.get('apply_type') or '量产') == '研发':
            if _rnd_now and reviewer.lower() not in _rnd_now:
                return jsonify({'success': False,
                                'error': '研发子件仅研发审批人可审(RND_REVIEWERS配置)'}), 403
        else:
            if _q_now and reviewer.lower() not in _q_now:
                return jsonify({'success': False,
                                'error': f'量产子件仅品质角色可审批(当前{len(_q_now)}人),权限管理页可加人'}), 403
        if app_row['status'] != '待审':
            return jsonify({'success': False, 'error': f"当前状态[{app_row['status']}]不可再审"}), 400

        now = datetime.now(_CN).isoformat()
        if action == 'reject':
            note = str(d.get('review_note') or '')
            sb.table('subitem_application').update({
                'status': '已驳回', 'reviewer': reviewer,
                'review_note': note, 'reviewed_at': now,
            }).eq('id', app_id).execute()
            _notify_reject(app_row, reviewer, note)
            return jsonify({'success': True, 'status': '已驳回'})

        # ---- 批准 ----
        zb = str(app_row.get('zb_code') or '').strip()
        if zb:
            # 存量导入的申请:飞书建档已存在(ZB已有),不再新建,只补档案/文档
            rec_id = None
        else:
            # 经 md_write 建档:飞书副本发 ZB 号(自动编号),取回来写进正式表
            import md_write
            try:
                res = md_write.create('子件建档', {'name': app_row['name']}, actor=reviewer,
                                      via='subitem-review', allow_subitem=True)
            except md_write.MdWriteError as e:
                return jsonify({'success': False, 'error': f"建档失败: {e}"}), e.status
            rec_id = res['id']
            zb = str((res.get('row') or {}).get('zb_code') or '').strip()
            if not zb:
                return jsonify({'success': False,
                                'error': f'飞书已建档({rec_id})但没拿到 ZB 编码,请找管理员核对'}), 500

        # 分类档案 + 申请资料转入 tech_doc(归属=新子件)
        prof = {k: app_row.get(k) for k in ('category', 'maker', 'maker_part_no',
                                            'industry_name', 'ul_cert_no', 'other_cert_no')}
        prof = {k: v for k, v in prof.items() if v}
        prof['grade'] = app_row.get('apply_type') or '量产'   # 研发/量产等级记入档案
        if prof:
            prof['zb_code'] = zb
            exist = sb.table('subitem_profile').select('id').eq('zb_code', zb).execute().data
            if exist:
                sb.table('subitem_profile').update(prof).eq('zb_code', zb).execute()
            else:
                sb.table('subitem_profile').insert(prof).execute()
        for fl in (app_row.get('files') or []):
            sb.table('tech_doc').insert({
                'owner_type': 'subitem', 'owner_key': zb,
                'doc_type': fl.get('doc_type'), 'title': fl.get('title'),
                'file_url': fl.get('file_url'), 'status': '有效',
                'report_date': fl.get('report_date'),
                'uploaded_by': app_row.get('applicant') or '',
                'note': f'子件承认申请转入(审批人{reviewer})',
            }).execute()

        sb.table('subitem_application').update({
            'status': '已批准', 'reviewer': reviewer,
            'review_note': str(d.get('review_note') or ''), 'reviewed_at': now,
            'zb_code': zb,
        }).eq('id', app_id).execute()
        msg = (f'已批准 {zb}(存量档案,资料已补入)' if rec_id is None
               else f'已建档 {zb},现在可在BOM绑定挂用')
        return jsonify({'success': True, 'status': '已批准', 'zb_code': zb, 'msg': msg})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/import-existing', methods=['POST'])
def subitem_apply_import_existing():
    """把飞书[子件建档]现有全部记录灌进审批列表(状态=待审,带ZB码)。
    已有同ZB申请的跳过。品质在列表里逐个驳回→打回补资料→重新提交→再审。"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip() or '存量导入'
    def _t(v):
        if isinstance(v, str):
            return v
        if isinstance(v, list):
            return ''.join(_t(x) for x in v)
        if isinstance(v, dict):
            return v.get('text', '')
        return str(v or '')
    try:
        sb = _sb()
        token = _feishu_token()
        recs, page = [], None
        while True:
            params = {'page_size': 500}
            if page:
                params['page_token'] = page
            lr = _rq.get(
                f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_SUBITEM_TABLE}/records',
                headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30).json()
            data = lr.get('data') or {}
            recs += data.get('items') or []
            page = data.get('page_token')
            if not data.get('has_more'):
                break

        app_by_zb = {r['zb_code']: r for r in
                     sb.table('subitem_application').select('id,zb_code,category')
                     .not_.is_('zb_code', 'null').execute().data or [] if r.get('zb_code')}
        existing_zb = set(app_by_zb)
        profiles = {r['zb_code']: r for r in
                    sb.table('subitem_profile').select('*').execute().data or []}
        created, skipped, enriched = [], 0, 0
        for rec in recs:
            f = rec.get('fields') or {}
            zb = _t(f.get('物料编号', '')).strip()
            name = _t(f.get('产品名称') or f.get('名称') or '').strip()
            cat = _t(f.get('类型', '')).replace(' ', '').strip() or None
            if not zb or zb in existing_zb:
                skipped += 1
                # 已导入的行:分类为空且飞书有[类型] → 回填,让列表可读
                old = app_by_zb.get(zb)
                if old and not old.get('category') and cat:
                    sb.table('subitem_application').update({'category': cat}).eq('id', old['id']).execute()
                    enriched += 1
                continue
            prof = profiles.get(zb) or {}
            sb.table('subitem_application').insert({
                'name': name or zb,
                'category': prof.get('category') or cat,
                'maker': prof.get('maker'),
                'maker_part_no': prof.get('maker_part_no'),
                'industry_name': prof.get('industry_name'),
                'ul_cert_no': prof.get('ul_cert_no'),
                'other_cert_no': prof.get('other_cert_no'),
                'applicant': by,
                'note': '子件建档存量导入:资料待补齐,品质审核(缺资料请驳回)',
                'status': '待审',
                'zb_code': zb,
            }).execute()
            existing_zb.add(zb)
            created.append(zb)
        return jsonify({'success': True, 'created_count': len(created),
                        'skipped_count': skipped, 'enriched_count': enriched,
                        'created': created})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/detail', methods=['GET'])
def subitem_apply_detail(app_id):
    """审批详情:申请行 + 飞书子件建档档案字段 + 分类档案 + 已有技术文档 + BOM使用位置。
    品质审批要看全貌,不是只看名字。"""
    def _t(v):
        if isinstance(v, str):
            return v
        if isinstance(v, list):
            return ','.join(x for x in (_t(i) for i in v) if x)
        if isinstance(v, dict):
            if v.get('text_arr'):
                return ','.join(v['text_arr'])
            return v.get('text', '') or v.get('name', '')
        return str(v) if v is not None else ''
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        app_row = rows[0]
        zb = str(app_row.get('zb_code') or '').strip()

        feishu, profile, docs, where_used = {}, None, [], []
        if zb:
            # 飞书档案(全字段文本化)
            try:
                token = _feishu_token()
                page = None
                while True:
                    params = {'page_size': 500}
                    if page:
                        params['page_token'] = page
                    lr = _rq.get(
                        f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_SUBITEM_TABLE}/records',
                        headers={'Authorization': f'Bearer {token}'}, params=params, timeout=30).json()
                    data = lr.get('data') or {}
                    for r in data.get('items') or []:
                        f = r.get('fields') or {}
                        if _t(f.get('物料编号', '')).strip() == zb:
                            LABELS = [('类型', '类型'), ('关联产品', '关联产品'),
                                      ('生产厂商list', '生产厂商'), ('产品供应商', '规格/所属料号'),
                                      ('是否自采', '是否自采'), ('UL FILE NO', 'UL FILE NO'),
                                      ('温度|阻燃等级', '温度|阻燃等级'), ('工艺说明', '工艺说明'),
                                      ('备料周期（周）', '备料周期(周)'), ('在库数量', '在库数量'),
                                      ('代工厂流转料号', '代工厂流转料号'), ('生产厂家料号', '生产厂家料号')]
                            for k, lab in LABELS:
                                v = _t(f.get(k, '')).strip()
                                if v:
                                    feishu[lab] = v
                            page = None
                            break
                    else:
                        page = data.get('page_token')
                        if not data.get('has_more'):
                            break
                        continue
                    break
            except Exception:
                pass
            prof_rows = sb.table('subitem_profile').select('*').eq('zb_code', zb).execute().data or []
            profile = prof_rows[0] if prof_rows else None
            docs = sb.table('tech_doc').select('doc_type,title,file_url,rev,status,report_date,uploaded_by,created_at') \
                .eq('owner_type', 'subitem').eq('owner_key', zb).order('created_at', desc=True).execute().data or []
            subs = sb.table('bom_position_subitem').select('position_id,approval_status,is_active') \
                .eq('subitem_code', zb).execute().data or []
            pids = [s['position_id'] for s in subs]
            pos_map = {}
            if pids:
                for p in sb.table('bom_position').select('id,product_name,position_name').in_('id', pids).execute().data or []:
                    pos_map[p['id']] = p
            for s in subs:
                p = pos_map.get(s['position_id']) or {}
                where_used.append({'product': p.get('product_name'), 'position': p.get('position_name'),
                                   'approval_status': s.get('approval_status'), 'is_active': s.get('is_active')})
        return jsonify({'success': True, 'application': app_row, 'feishu': feishu,
                        'profile': profile, 'docs': docs, 'where_used': where_used})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@techdocs_bp.route('/api/erp/subitem-apply/<app_id>/resubmit', methods=['POST'])
def subitem_apply_resubmit(app_id):
    """被驳回后补资料重新提交(multipart,同 apply 的字段/文件槽)。
    新上传文件追加进 files;状态回到 待审。"""
    try:
        sb = _sb()
        rows = sb.table('subitem_application').select('*').eq('id', app_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        app_row = rows[0]
        if app_row['status'] != '已驳回':
            return jsonify({'success': False, 'error': f"当前状态[{app_row['status']}]不可重新提交,只有已驳回可以"}), 400
        f = request.form
        files = list(app_row.get('files') or [])
        for slot, dtype in APPLY_FILE_SLOTS.items():
            new_entries = []
            for fl in request.files.getlist(slot):   # 一个槽位可传多个文件
                if not fl or not fl.filename:
                    continue
                ext = os.path.splitext(fl.filename or '')[1][:10] or '.bin'
                path = f"application/{app_id}/{slot}_{uuid.uuid4().hex[:6]}{ext}"
                mime = fl.mimetype or mimetypes.guess_type(fl.filename or '')[0] or 'application/octet-stream'
                sb.storage.from_(_BUCKET).upload(path, fl.read(), {'content-type': mime})
                entry = {'doc_type': dtype, 'title': fl.filename or dtype,
                         'file_url': sb.storage.from_(_BUCKET).get_public_url(path)}
                if dtype == '綠料报告' and f.get('green_report_date'):
                    entry['report_date'] = f.get('green_report_date')
                new_entries.append(entry)
            if new_entries:
                # 该类型有新文件 → 整组替换旧文件(补资料就是替换该类全部)
                files = [x for x in files if x.get('doc_type') != dtype]
                files.extend(new_entries)
        upd = {'files': files, 'status': '待审'}
        for k in ('name', 'category', 'maker', 'maker_part_no', 'industry_name',
                  'ul_cert_no', 'other_cert_no', 'note'):
            v = f.get(k)
            if v is not None and str(v).strip() != '':
                upd[k] = str(v).strip()
        if f.get('applicant'):
            upd['applicant'] = str(f.get('applicant'))
        sb.table('subitem_application').update(upd).eq('id', app_id).execute()
        return jsonify({'success': True, 'status': '待审', 'files_count': len(files)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
