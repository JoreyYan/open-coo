# -*- coding: utf-8 -*-
"""
项目管理:一个料号=一个项目,阶段状态机+门禁
  立项研发 ──[DVT门禁: DFMEA+整体承认书+BOM绑定完整]──→ DVT
  DVT ──[量产门禁: 试产/测试报告+全部启用子件已承认+文档完整度无缺]──→ 量产
  订单闸门: 阶段≠量产的料号,单笔订单金额>MP_ORDER_LIMIT(默认10万元)不允许创建
门禁是实时计算的(查tech_doc/BOM/子件承认/完整度),不是人工勾选。
需要 Supabase 表 product_project。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
import json
from datetime import datetime, timezone, timedelta
import requests as _rq
from flask import Blueprint, request, jsonify

project_bp = Blueprint('project', __name__)
_CN = timezone(timedelta(hours=8))

MP_ORDER_LIMIT = float(os.getenv('MP_ORDER_LIMIT', '100000'))   # 未量产单笔订单金额上限(元)
STAGES = ['立项研发', 'DVT', '量产', '停产']


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _doc_ref(row):
    """门禁项要能直接点开对应文件,给前端一个 {title, rev, url}。"""
    if not row:
        return None
    return {'title': row.get('title') or row.get('doc_type'),
            'doc_type': row.get('doc_type'),
            'rev': row.get('rev'),
            'url': row.get('link_url') or row.get('file_url')}


def _doc_item(docs, product_name, expr, label, hint):
    """一个"交某份文件"的门禁项。expr 支持 'A|B' 二选一。
    匹配口径直接复用 tech_docs_api._doc_state,别在门禁里另写一套,否则
    文档中心说合格、门禁说缺项,又得靠人肉对账。"""
    from tech_docs_api import _doc_state
    st, row = _doc_state(docs, 'product', product_name, expr)
    ok = st in ('ok', 'expiring')
    return {'name': label, 'ok': ok, 'hint': hint, 'doc': _doc_ref(row) if ok else None}


def _gate_check(product_name):
    """计算某产品当前各门禁达成情况。返回 {dvt: {ok, items:[...]}, mp: {...}}
    每个 item 带 doc({title,rev,url}),前端在门禁区就能直接点开文件。"""
    sb = _sb()
    docs = sb.table('tech_doc').select(
        'doc_type,title,status,rev,report_date,owner_type,owner_key,link_url,file_url') \
        .eq('owner_type', 'product').eq('owner_key', product_name).eq('status', '有效') \
        .execute().data or []

    pos = sb.table('bom_position').select('*').eq('product_name', product_name).execute().data or []
    pids = [p['id'] for p in pos]
    subs = []
    if pids:
        subs = sb.table('bom_position_subitem').select('*').in_('position_id', pids).execute().data or []
    subs_by_pos = {}
    for s in subs:
        subs_by_pos.setdefault(s['position_id'], []).append(s)
    bom_ok = bool(pos) and all(subs_by_pos.get(p['id']) for p in pos)

    # DVT 门禁
    dvt_items = [
        _doc_item(docs, product_name, 'DFMEA', 'DFMEA',
                  '技术文档中心提交 DFMEA'),
        _doc_item(docs, product_name, '品质评审报告', '品质评审',
                  '技术文档中心提交 品质评审报告'),
        _doc_item(docs, product_name, '整体承认书', '整体承认书',
                  '技术文档中心提交 整体承认书'),
        # 转 DVT 新增三份(2026-10):PCB 信赖 / 客户测试 / 整体产品信赖性试验。
        # 名字与 tech_doc.doc_type 一字不差,否则文档中心传了门禁也认不出。
        _doc_item(docs, product_name, 'PCB信赖报告', 'PCB信赖报告',
                  '技术文档中心提交 PCB信赖报告'),
        _doc_item(docs, product_name, '客户测试报告', '客户测试报告',
                  '技术文档中心提交 客户测试报告'),
        _doc_item(docs, product_name, '整体产品信赖性试验报告', '整体产品信赖性试验报告',
                  '技术文档中心提交 整体产品信赖性试验报告'),
        {'name': 'BOM绑定完整', 'ok': bom_ok, 'doc': None,
         'hint': 'BOM绑定页:每个位置至少挂一个子件'},
    ]

    # 量产 门禁
    active_subs = [s for s in subs if s.get('is_active')]
    unapproved = [s['subitem_code'] for s in active_subs if s.get('approval_status') != '已承认']

    # 完整度:子件必备矩阵(缺项数)
    from tech_docs_api import REQ_BY_CATEGORY, REQ_PRODUCT, _doc_state
    zbs = sorted({s['subitem_code'] for s in subs})
    all_docs = []
    if zbs or product_name:
        keys = [product_name] + zbs
        for r in sb.table('tech_doc').select('*').in_('owner_key', keys).execute().data or []:
            all_docs.append(r)
    profiles = {}
    if zbs:
        for r in sb.table('subitem_profile').select('zb_code,category').in_('zb_code', zbs).execute().data or []:
            profiles[r['zb_code']] = r.get('category') or ''
    missing = []
    for t in REQ_PRODUCT:
        st, _ = _doc_state(all_docs, 'product', product_name, t)
        if st == 'missing':
            missing.append(f'产品:{t}')
    for zb in zbs:
        cat = profiles.get(zb, '')
        for t in REQ_BY_CATEGORY.get(cat, ['图纸|DataSheet', '綠料报告']):
            st, _ = _doc_state(all_docs, 'subitem', zb, t)
            if st == 'missing':
                missing.append(f'{zb}:{t.replace("|", "/")}')

    mp_items = [
        _doc_item(docs, product_name, '试产报告|测试报告', '试产/测试报告',
                  '技术文档中心提交 试产报告或测试报告'),
        {'name': '全部启用子件已承认', 'ok': not unapproved, 'doc': None,
         'hint': ('待承认: ' + ','.join(unapproved[:6])) if unapproved else ''},
        {'name': '文档完整度无缺项', 'ok': not missing, 'doc': None,
         'hint': (f'缺{len(missing)}项: ' + '; '.join(missing[:8])) if missing else ''},
    ]
    return {
        'dvt': {'ok': all(i['ok'] for i in dvt_items), 'items': dvt_items},
        'mp': {'ok': all(i['ok'] for i in mp_items), 'items': mp_items},
    }


@project_bp.route('/api/erp/project/list', methods=['GET'])
def project_list():
    try:
        sb = _sb()
        rows = sb.table('product_project').select('*').order('created_at').execute().data or []
        out = []
        for r in rows:
            gates = _gate_check(r['product_name'])
            nxt = None
            if r['stage'] == '立项研发':
                nxt = {'to': 'DVT', 'gate': gates['dvt']}
            elif r['stage'] == 'DVT':
                nxt = {'to': '量产', 'gate': gates['mp']}
            out.append({**r, 'gates': gates, 'next': nxt})
        return jsonify({'success': True, 'items': out, 'mp_order_limit': MP_ORDER_LIMIT})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/create', methods=['POST'])
def project_create():
    d = request.get_json() or {}
    name = str(d.get('product_name') or '').strip()
    if not name:
        return jsonify({'success': False, 'error': '缺少 product_name'}), 400
    try:
        sb = _sb()
        if sb.table('product_project').select('id').eq('product_name', name).execute().data:
            return jsonify({'success': False, 'error': '该料号已立项'}), 400
        row = {
            'product_name': name,
            'part_no': str(d.get('part_no') or ''),
            'stage': '立项研发',
            'owner': str(d.get('owner') or ''),
            'stage_history': [{'from': None, 'to': '立项研发',
                               'by': str(d.get('owner') or ''),
                               'at': datetime.now(_CN).isoformat(), 'note': '立项'}],
        }
        res = sb.table('product_project').insert(row).execute()
        return jsonify({'success': True, 'project': (res.data or [{}])[0]})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/<proj_id>/advance', methods=['POST'])
def project_advance(proj_id):
    """转下一阶段。body: {by(邮箱), note}。门禁不齐 → 400并列出缺项。"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip()
    if not by:
        return jsonify({'success': False, 'error': '缺少操作人(请先登录)'}), 400
    try:
        sb = _sb()
        rows = sb.table('product_project').select('*').eq('id', proj_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '项目不存在'}), 404
        p = rows[0]
        cur = p['stage']
        if cur == '立项研发':
            nxt, gate_key = 'DVT', 'dvt'
        elif cur == 'DVT':
            nxt, gate_key = '量产', 'mp'
        else:
            return jsonify({'success': False, 'error': f'阶段[{cur}]没有下一步'}), 400
        gates = _gate_check(p['product_name'])
        g = gates[gate_key]
        if not g['ok']:
            miss = [f"{i['name']}({i['hint']})" for i in g['items'] if not i['ok']]
            return jsonify({'success': False,
                            'error': f'转{nxt}门禁未达成: ' + ' | '.join(miss),
                            'gate': g}), 400
        hist = list(p.get('stage_history') or [])
        hist.append({'from': cur, 'to': nxt, 'by': by,
                     'at': datetime.now(_CN).isoformat(),
                     'note': str(d.get('note') or '')})
        sb.table('product_project').update({'stage': nxt, 'stage_history': hist}) \
            .eq('id', proj_id).execute()
        return jsonify({'success': True, 'stage': nxt})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/<proj_id>/update', methods=['POST'])
def project_update(proj_id):
    """改项目基础字段(客户料号/负责人)。body: {by, customer_part_no?, owner?}"""
    d = request.get_json() or {}
    upd = {k: str(d.get(k) or '').strip() for k in ('customer_part_no', 'owner') if k in d}
    if not upd:
        return jsonify({'success': False, 'error': '没有可改字段'}), 400
    try:
        _sb().table('product_project').update(upd).eq('id', proj_id).execute()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/backfill-customer-parts', methods=['POST'])
def project_backfill_customer_parts():
    """从交付计划批次(智子料号↔客户料号)回填项目的客户料号。已填的不覆盖。"""
    try:
        from order_api import _get_token
        from delivery_plan_api import _list_records as _dp_list, _txt as _dp_txt, _DELIV
        token = _get_token()
        cnt = {}
        for r in _dp_list(_DELIV, token):
            f = r.get('fields', {})
            zp = _dp_txt(f.get('智子料号', '')).strip()
            cp = _dp_txt(f.get('客户料号', '')).strip()
            if zp and cp:
                cnt.setdefault(zp, {})
                cnt[zp][cp] = cnt[zp].get(cp, 0) + 1
        sb = _sb()
        rows = sb.table('product_project').select('id,part_no,customer_part_no').execute().data or []
        filled = []
        for p in rows:
            if p.get('customer_part_no'):
                continue
            c = cnt.get((p.get('part_no') or '').strip())
            if not c:
                continue
            best = max(c.items(), key=lambda x: x[1])[0]
            sb.table('product_project').update({'customer_part_no': best}).eq('id', p['id']).execute()
            filled.append({'part_no': p.get('part_no'), 'customer_part_no': best})
        return jsonify({'success': True, 'filled': filled, 'count': len(filled)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/import-materials', methods=['POST'])
def project_import_materials():
    """把料号管理(飞书产品表)里的全部料号批量建成项目。
    已存在的跳过;历史上有订单的料号直接标[量产](存量,不然订单闸门会拦老产品),
    没下过订单的标[立项研发]。body: {by(操作人邮箱)}"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip() or 'system'
    try:
        from order_api import (_get_token, _list_records, _extract_text,
                               _extract_linked_ids, _ORDER_TABLE, _PRODUCT_TABLE)
        token = _get_token()
        if not token:
            return jsonify({'success': False, 'error': '无法获取飞书 Token'}), 500

        prods = _list_records(_PRODUCT_TABLE, token)
        # 历史有订单的产品 record_id 集合
        ordered_rids = set()
        for r in _list_records(_ORDER_TABLE, token):
            for rid in _extract_linked_ids((r.get('fields') or {}).get('产品')):
                ordered_rids.add(rid)

        sb = _sb()
        existing = {r['product_name'] for r in
                    sb.table('product_project').select('product_name').execute().data or []}
        now = datetime.now(_CN).isoformat()
        created, skipped = [], []
        for p in prods:
            f = p.get('fields') or {}
            name = _extract_text(f.get('产品名称') or f.get('名称') or '').strip()
            part = _extract_text(f.get('产品料号') or f.get('料号') or f.get('手动料号') or '').strip()
            if not name:
                name = _extract_text(f.get('说明') or '').strip() or part
            if not name or name in existing:
                if name:
                    skipped.append(name)
                continue
            existing.add(name)
            has_order = p.get('record_id') in ordered_rids
            stage = '量产' if has_order else '立项研发'
            note = '料号管理批量导入:历史已有订单,视为存量量产' if has_order \
                else '料号管理批量导入:立项'
            sb.table('product_project').insert({
                'product_name': name,
                'part_no': part,
                'stage': stage,
                'owner': by,
                'stage_history': [{'from': None, 'to': stage, 'by': by,
                                   'at': now, 'note': note}],
            }).execute()
            created.append({'name': name, 'part_no': part, 'stage': stage})
        return jsonify({'success': True, 'created': created,
                        'created_count': len(created), 'skipped_count': len(skipped)})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _stage_of(product_name, part_no):
    """这个料号现在算哪个阶段。返回 stage;查不到返回 ''(存量量产,不拦)。

    三条路都要走,少一条就有静默放行:
      ① 产品名命中项目表 —— 正常路径
      ② 产品名没命中但料号命中项目表 —— 立项时写的是"拟用产品名",
         飞书里手工建档时差一个字就对不上,只按名字匹配等于闸门失效
      ③ 都没有,但料号有 待审/已批准 的立项申请 —— 刚批准、项目还没建起来的窗口期
    """
    sb = _sb()
    if product_name:
        rows = sb.table('product_project').select('stage') \
            .eq('product_name', product_name).execute().data or []
        if rows:
            return rows[0]['stage']
    if part_no:
        rows = sb.table('product_project').select('stage') \
            .eq('part_no', part_no).execute().data or []
        if rows:
            return rows[0]['stage']
        try:
            rows = sb.table('project_request').select('status').eq('part_no', part_no) \
                .in_('status', ['待审', '已批准']).execute().data or []
            if rows:
                return '立项研发'
        except Exception:
            pass
    return ''


def order_stage_gate(product_name, amount, part_no=None):
    """订单闸门:供 order_api 调用。返回 (allowed, error_msg)。
    没立项的料号视为存量量产品,不拦。"""
    try:
        pname, pno = str(product_name or '').strip(), str(part_no or '').strip()
        stage = _stage_of(pname, pno)
        if not stage:
            return True, ''
        if stage != '量产' and amount > MP_ORDER_LIMIT:
            return False, (f'料号「{pname or pno}」当前阶段为[{stage}],未到量产。'
                           f'单笔订单金额 {amount:,.0f} 元超过量产前上限 {MP_ORDER_LIMIT:,.0f} 元——'
                           f'请先在项目管理完成量产门禁,或拆分为小额订单')
        return True, ''
    except Exception:
        return True, ''   # 项目表不可用时不阻塞下单


@project_bp.route('/api/erp/project/<proj_id>/hub', methods=['GET'])
def project_hub(proj_id):
    """项目枢纽:一个料号,四块信息聚在一处——
    ①阶段与门禁 ②技术文档(含DFMEA/承认书/图纸) ③研发进度(含卡点)
    ④被引用的技术规范 + 相关品质议题。

    门禁本来就是查 tech_doc 实时算的(文档↔项目早已连着),
    这里补上另外两条线:研发进度按 project_id/part_no/名称归到项目,
    规范按 rd_progress.spec_refs 的引用反查登记表。
    """
    try:
        sb = _sb()
        rows = sb.table('product_project').select('*').eq('id', proj_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '项目不存在'}), 404
        proj = rows[0]
        pname, pno = proj.get('product_name') or '', proj.get('part_no') or ''

        gates = _gate_check(pname)

        # ---- 技术文档(产品级全部版本,含作废,给出历史) ----
        docs = sb.table('tech_doc').select(
            'doc_type,title,rev,status,link_url,file_url,note,created_at') \
            .eq('owner_type', 'product').eq('owner_key', pname) \
            .order('created_at', desc=True).execute().data or []

        # ---- 研发进度:project_id 精确归属,part_no/项目名兜底 ----
        seen, prog = set(), []
        def _take(q):
            for r in q.order('occurred_at', desc=True).limit(120).execute().data or []:
                if r['id'] not in seen:
                    seen.add(r['id'])
                    prog.append(r)
        base = ('id,occurred_at,reported_at,reporter,reporter_role,summary,detail,'
                'category,kind,status,blocked_by,next_step,dfmea_refs,spec_refs,source')
        _take(sb.table('rd_progress').select(base).eq('project_id', proj_id))
        if pno:
            _take(sb.table('rd_progress').select(base).eq('part_no', pno))
            _take(sb.table('rd_progress').select(base).eq('project', pno))
        if pname:
            _take(sb.table('rd_progress').select(base).eq('project', pname))
        prog.sort(key=lambda r: str(r.get('occurred_at') or ''), reverse=True)
        blockers = [r for r in prog if r.get('status') == '已阻塞']

        # ---- 技术规范:公司级登记表 + 本项目进度里实际引用过哪些条款 ----
        specs = sb.table('tech_doc').select('owner_key,title,rev,status,link_url') \
            .eq('owner_type', 'company').eq('status', '有效') \
            .order('owner_key').execute().data or []
        ref_count = {}
        for r in prog:
            for ref in (r.get('spec_refs') or []):
                key = str(ref).split('§')[0].split(' ')[0].strip()
                if key:
                    ref_count[key] = ref_count.get(key, 0) + 1
        for s in specs:
            s['referenced'] = ref_count.get(s['owner_key'], 0)

        # ---- 品质议题:按料号/产品名松匹配(quality_issue 没有项目外键) ----
        issues = []
        try:
            for r in sb.table('quality_issue').select(
                    'issue_no,severity,status,description,material,material_code,created_at') \
                    .order('issue_no', desc=True).limit(200).execute().data or []:
                hay = f"{r.get('material') or ''} {r.get('material_code') or ''} {r.get('description') or ''}"
                if (pno and pno in hay) or (pname and pname in hay):
                    issues.append(r)
        except Exception:
            pass

        # ---- 同事本地归档的资料清单:补录进度的 event_detail.files 里只有
        # 路径+大小(文件本体在同事电脑上,没有上传)。单独列出来,并明确标注
        # "元数据",否则"14项已归档"和"技术文档0份"摆在一起像系统坏了 ----
        local_files, lf_seen = [], set()
        for r in prog:
            pass
        try:
            full = sb.table('rd_progress').select('reporter,event_detail')                 .in_('id', [r['id'] for r in prog[:60]]).execute().data or []
            for row in full:
                for f in ((row.get('event_detail') or {}).get('files') or []):
                    path = str(f.get('path') or '')
                    name = path.rsplit('/', 1)[-1]
                    if not name or name in lf_seen:
                        continue
                    lf_seen.add(name)
                    local_files.append({'name': name, 'path': path,
                                        'size': f.get('size'),
                                        'holder': row.get('reporter')})
        except Exception:
            pass

        return jsonify({'success': True,
                        'project': proj, 'gates': gates,
                        'local_files': local_files[:80],
                        'documents': docs,
                        'progress': prog[:60],
                        'blockers': blockers[:20],
                        'specs': specs,
                        'quality_issues': issues[:30]})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== 立项申请:研发提需求 → 立项审批人决定开不开 ====================
# 料号规则:申请时选「前缀 + 类型」,系统补年份(2位)+ 当年流水(4位),版本固定 A。
#   实测形态:ZZ-H2500031 / ZL-T250015A / ZF-ZC250018A / ZY-L260027A
# 注意既有号结尾不一定是 A(ZZ-H2500031 结尾是版本 1),类型的字母数也不固定(ZC 两个字母),
# 所以解析必须用申请里选定的「前缀+类型」去锚定,不能对字符串盲切。

PART_PREFIXES = ['ZZ', 'ZL', 'ZF', 'ZY']
PART_TYPES = [{'code': 'T', 'label': '变压器'},
              {'code': 'L', 'label': '电感'},
              {'code': 'H', 'label': '电源半成品'},
              {'code': 'ZC', 'label': '磁芯'}]
_PART_TYPE_CODES = [t['code'] for t in PART_TYPES]
REQ_STATUS = ['待审', '已批准', '已驳回', '已撤销']

_REQ_FIELDS = ('id,req_no,product_name,part_no,part_prefix,part_type,customer_part_no,'
               'applicant,applicant_name,owner,reason,req_doc_mode,req_doc_url,req_files,'
               'status,reviewer,review_note,reviewed_at,project_id,feishu_product_name,created_at')


def _write_drop_missing(write_fn, row):
    """列还没建(迁移 SQL 没跑)时自动去掉该列重试——新字段缺列绝不挡主流程。"""
    for _ in range(4):
        try:
            return write_fn(dict(row))
        except Exception as e:
            m = re.search(r"Could not find the '(\w+)' column", str(e))
            if m and m.group(1) in row:
                row.pop(m.group(1))
                continue
            raise


def _table_missing(e):
    """project_request 表还没建时给句人话,别甩一个 500 让人猜。"""
    s = str(e)
    return 'project_request' in s and ('does not exist' in s or 'schema cache' in s)


def _is_project_reviewer(email):
    """立项审批权限:权限管理员,或「立项审批」角色成员。角色名单为空 = 只有管理员能批。"""
    em = str(email or '').strip().lower()
    if not em:
        return False
    try:
        from role_api import is_admin, get_role
        return bool(is_admin(em) or em in get_role('project'))
    except Exception:
        return False


def _next_req_no(sb):
    """PR-YYYYMMDD-NNN。当日最大 +1;并发撞唯一约束由调用方换号重试。"""
    day = datetime.now(_CN).strftime('%Y%m%d')
    pre = f'PR-{day}-'
    rows = sb.table('project_request').select('req_no').like('req_no', f'{pre}%').execute().data or []
    mx = 0
    for r in rows:
        try:
            mx = max(mx, int(str(r['req_no']).rsplit('-', 1)[-1]))
        except (ValueError, TypeError):
            pass
    return f'{pre}{mx + 1:03d}'


def _iter_feishu_part_nos():
    """飞书料号管理里的全部料号(只读)。走不通就返回空,发号只按 ERP 现有号算。"""
    try:
        # 延迟导入:order_api.py:454 反过来 import 本模块,模块级互导会成环
        from order_api import _get_token, _list_records, _extract_text, _PRODUCT_TABLE
        token = _get_token()
        if not token:
            return
        for r in _list_records(_PRODUCT_TABLE, token):
            f = r.get('fields') or {}
            v = _extract_text(f.get('产品料号', '')) or _extract_text(f.get('手动料号', ''))
            v = str(v or '').strip()
            if v:
                yield v
    except Exception as e:
        print(f'⚠️ 料号查重:读飞书产品表失败({e}),本次只按 ERP 现有号算')


def _next_part_no(prefix, ptype):
    """发号,形如 ZZ-H260007A。三处都得扫,少一处就重号:
       ① 飞书产品表(历史料号全在那儿) ② product_project ③ project_request
    """
    yy = datetime.now(_CN).strftime('%y')
    pat = re.compile(rf'^{re.escape(prefix)}-{re.escape(ptype)}(\d{{2}})(\d{{4}})')
    nums = []

    def _eat(v):
        m = pat.match(str(v or '').strip())
        if m and m.group(1) == yy:
            nums.append(int(m.group(2)))

    for v in _iter_feishu_part_nos():
        _eat(v)
    sb = _sb()
    for tbl in ('product_project', 'project_request'):
        try:
            for r in sb.table(tbl).select('part_no').execute().data or []:
                _eat(r.get('part_no'))
        except Exception:
            pass
    return f'{prefix}-{ptype}{yy}{max(nums + [0]) + 1:04d}A'


def _part_no_taken(part_no, exclude_req=''):
    """这个号被谁占了:返回占用方描述,没占用返回 ''。审批人手填号时必须查(含飞书)。"""
    pn = str(part_no or '').strip()
    if not pn:
        return ''
    sb = _sb()
    try:
        rows = sb.table('product_project').select('id,product_name').eq('part_no', pn).execute().data or []
        if rows:
            return f"项目 {rows[0].get('product_name') or ''}".strip()
    except Exception:
        pass
    try:
        rows = sb.table('project_request').select('id,req_no').eq('part_no', pn).execute().data or []
        others = [r for r in rows if str(r.get('id')) != str(exclude_req)]
        if others:
            return f"立项申请 {others[0].get('req_no') or ''}".strip()
    except Exception:
        pass
    for v in _iter_feishu_part_nos():
        if v == pn:
            return '飞书料号管理'
    return ''


def _notify(emails, text):
    """审批通知只按邮箱逐个私聊；不使用群目标，失败不阻塞审批。"""
    delivered = []
    try:
        from order_api import _get_token
        token = _get_token()
        if not token:
            print('⚠️ 立项通知:拿不到飞书 Token')
            return
        H = {'Authorization': f'Bearer {token}',
             'Content-Type': 'application/json; charset=utf-8'}
        for em in emails:
            em = str(em or '').strip()
            if '@' not in em:
                continue
            try:
                r = _rq.post(
                    'https://open.feishu.cn/open-apis/contact/v3/users/batch_get_id'
                    '?user_id_type=open_id',
                    headers={'Authorization': f'Bearer {token}'},
                    json={'emails': [em]}, timeout=15).json()
                ul = ((r.get('data') or {}).get('user_list')) or []
                oid = (ul[0].get('user_id') if ul else '') or ''
                if not oid:
                    print(f'⚠️ 立项通知:{em} 未查到 open_id({r.get("msg")})')
                    continue
                result = _rq.post('https://open.feishu.cn/open-apis/im/v1/messages', headers=H,
                         params={'receive_id_type': 'open_id'},
                         json={'receive_id': oid, 'msg_type': 'text',
                               'content': json.dumps({'text': text}, ensure_ascii=False)},
                         timeout=15).json()
                if result.get('code') == 0 and result.get('data', {}).get('message_id'):
                    delivered.append(result['data']['message_id'])
            except Exception as e:
                print(f'⚠️ 立项通知 {em} 发送异常: {e}')
    except Exception as e:
        print(f'⚠️ 立项通知异常: {e}')
    return bool(delivered)


def _req_doc_md(d, req_no):
    """自动建的需求文档模板:把申请里已有的填进去,剩下的留空给研发补。"""
    return '\n'.join([
        f"# 立项需求：{d.get('product_name') or ''}", '',
        f"- 申请单号：{req_no}",
        f"- 拟用料号：{d.get('part_prefix') or ''}-{d.get('part_type') or ''}（流水由系统批准时发）",
        f"- 客户料号：{d.get('customer_part_no') or '—'}",
        f"- 申请人：{d.get('applicant_name') or d.get('applicant') or ''}",
        f"- 拟定负责人：{d.get('owner') or '—'}", '',
        '## 需求说明', '', str(d.get('reason') or '（待补充）'), '',
        '## 研发要补的', '',
        '- [ ] 电气规格（输入/输出、功率、效率目标）',
        '- [ ] 结构与尺寸约束、安装方式',
        '- [ ] 客户规格书 / 竞品参考',
        '- [ ] 期望样品与量产节点', '',
        f"> 由项目管理系统按模板生成（{datetime.now(_CN).strftime('%Y-%m-%d')}）",
    ])


def _create_req_doc(d, req_no):
    """自动建一份飞书需求文档,全公司可编辑(研发要往里补)。返回 (url, doc_id)。"""
    from feishu_doc_writer import _token, _H, _write_via_convert, _write_via_blocks
    tk = _token()
    if not tk:
        raise RuntimeError('无法获取飞书 Token')
    r = _rq.post('https://open.feishu.cn/open-apis/docx/v1/documents', headers=_H(tk),
                 json={'title': f"【立项需求】{d.get('product_name') or ''}　{req_no}"},
                 timeout=60).json()
    if r.get('code') != 0:
        raise RuntimeError(f"建文档失败: {r.get('msg')}")
    doc_id = (((r.get('data') or {}).get('document')) or {}).get('document_id')
    md = _req_doc_md(d, req_no)
    try:
        _write_via_convert(doc_id, md, tk)
    except Exception:
        _write_via_blocks(doc_id, md, tk)
    try:    # 全公司可编辑:研发和审批人都要往里写
        _rq.patch(f'https://open.feishu.cn/open-apis/drive/v2/permissions/{doc_id}/public',
                  headers=_H(tk), params={'type': 'docx'},
                  json={'link_share_entity': 'tenant_editable'}, timeout=30)
    except Exception:
        pass
    return f'https://{site_config.get("FEISHU_DOC_HOST")}/docx/{doc_id}', doc_id


def _upload_req_files(req_id, files):
    """需求文件传 Supabase Storage。路径带独立前缀,别和子件申请的混在一起。"""
    from infrastructure.supabase_client import SupabaseManager
    sb = SupabaseManager()
    out = []
    for fs in files:
        name = (getattr(fs, 'filename', '') or 'file').rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
        data = fs.read()
        path = f'project-request/{req_id}/{int(datetime.now(_CN).timestamp())}-{name}'
        mime = getattr(fs, 'mimetype', '') or 'application/octet-stream'
        sb.client.storage.from_('tech-docs').upload(path, data, {'content-type': mime})
        out.append({'name': name, 'size': len(data),
                    'url': sb.client.storage.from_('tech-docs').get_public_url(path)})
    return out


@project_bp.route('/api/erp/project/requests', methods=['GET'])
def project_requests():
    """立项申请列表。me 为当前用户邮箱:审批人看全部,其他用户看自己;status 可筛选待审。"""
    try:
        sb = _sb()
        q = sb.table('project_request').select(_REQ_FIELDS)
        me = str(request.args.get('me') or '').strip().lower()
        st = str(request.args.get('status') or '').strip()
        can_review = _is_project_reviewer(me)
        if me and not can_review:
            q = q.eq('applicant', me)
        if st:
            q = q.eq('status', st)
        items = q.order('created_at', desc=True).limit(200).execute().data or []
        from role_api import get_role, get_names
        reviewers = get_role('project')
        names = get_names()
        return jsonify({'success': True, 'items': items, 'can_review': can_review,
                        'reviewers': reviewers,
                        'reviewer_names': {email: names.get(email) or email for email in reviewers},
                        'part_prefixes': PART_PREFIXES, 'part_types': PART_TYPES})
    except Exception as e:
        if _table_missing(e):
            return jsonify({'success': False, 'need_sql': True,
                            'error': '立项申请表还没建,请管理员在 Supabase 执行 '
                                     'backend/sql/project_request.sql'}), 500
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/request', methods=['POST'])
def project_request_create():
    """提交立项申请(multipart,因为要能直接传需求文件)。
    字段:product_name* applicant* applicant_name part_prefix* part_type*
          customer_part_no owner reason
          doc_mode=auto|link|file   doc_url(link 时)   files(可多个)
    先落申请单再建文档:建文档失败也不至于把这次申请丢了。
    """
    f = request.form
    name = str(f.get('product_name') or '').strip()
    applicant = str(f.get('applicant') or '').strip().lower()
    if not name:
        return jsonify({'success': False, 'error': '缺 拟用产品名'}), 400
    if not applicant:
        return jsonify({'success': False, 'error': '缺 申请人(请先登录)'}), 400
    prefix = str(f.get('part_prefix') or '').strip().upper()
    ptype = str(f.get('part_type') or '').strip().upper()
    if prefix not in PART_PREFIXES:
        return jsonify({'success': False, 'error': '前缀要选 ' + ' / '.join(PART_PREFIXES)}), 400
    if ptype not in _PART_TYPE_CODES:
        return jsonify({'success': False, 'error': '类型要选 ' + ' / '.join(_PART_TYPE_CODES)}), 400
    doc_mode = str(f.get('doc_mode') or 'auto').strip()
    if doc_mode not in ('auto', 'link', 'file'):
        return jsonify({'success': False, 'error': 'doc_mode 只能是 auto/link/file'}), 400
    doc_url = str(f.get('doc_url') or '').strip()
    if doc_mode == 'link' and not doc_url:
        return jsonify({'success': False, 'error': '选了「贴链接」就要给飞书文档链接'}), 400
    files = [x for x in request.files.getlist('files') if getattr(x, 'filename', '')]
    if doc_mode == 'file' and not files:
        return jsonify({'success': False, 'error': '选了「传文件」就要选一个文件'}), 400

    try:
        sb = _sb()
        # 同一个产品名不重复提(已立项的直接告诉他)
        if sb.table('product_project').select('id').eq('product_name', name).execute().data:
            return jsonify({'success': False, 'error': f'「{name}」已经立项了,不用再申请'}), 400
        dup = sb.table('project_request').select('req_no').eq('product_name', name) \
            .eq('status', '待审').execute().data or []
        if dup:
            return jsonify({'success': False,
                            'error': f"「{name}」已有一张待审的申请({dup[0].get('req_no')})"}), 400

        row = {
            'product_name': name,
            'part_prefix': prefix, 'part_type': ptype,
            'customer_part_no': str(f.get('customer_part_no') or '').strip(),
            'applicant': applicant,
            'applicant_name': str(f.get('applicant_name') or '').strip(),
            'owner': str(f.get('owner') or '').strip(),
            'reason': str(f.get('reason') or '').strip(),
            'req_doc_mode': doc_mode,
            'req_doc_url': doc_url,
            'status': '待审',
        }
        ins = None
        for _ in range(5):    # req_no 撞车就换号重试(并发提交)
            row['req_no'] = _next_req_no(sb)
            try:
                ins = _write_drop_missing(
                    lambda x: sb.table('project_request').insert(x).execute(), row)
                break
            except Exception as e:
                if 'req_no' in str(e) or 'duplicate' in str(e).lower():
                    continue
                raise
        if not ins or not (ins.data or []):
            return jsonify({'success': False, 'error': '申请单号生成失败,请再点一次'}), 500
        rec = ins.data[0]
        req_id, req_no = rec['id'], rec['req_no']

        # 需求文档:三种来源都往 req_doc_url 落一个能点开的地址
        upd = {}
        if doc_mode == 'auto':
            try:
                url, token = _create_req_doc(row, req_no)
                upd = {'req_doc_url': url, 'req_doc_token': token}
            except Exception as e:
                # 文档没建成也要留下申请单,页面上会提示重新补文档
                print(f'⚠️ 立项 {req_no} 自动建需求文档失败: {e}')
                upd = {'review_note': f'需求文档自动创建失败:{e}'}
        elif doc_mode == 'file':
            try:
                got = _upload_req_files(req_id, files)
                upd = {'req_files': got, 'req_doc_url': (got[0]['url'] if got else '')}
            except Exception as e:
                print(f'⚠️ 立项 {req_no} 上传需求文件失败: {e}')
                upd = {'review_note': f'需求文件上传失败:{e}'}
        if upd:
            _write_drop_missing(
                lambda x: sb.table('project_request').update(x).eq('id', req_id).execute(), upd)
            rec.update(upd)

        # 通知审批人
        try:
            from role_api import get_role
            to = get_role('project')
        except Exception:
            to = []
        _notify(to, '\n'.join([
            f"【立项申请】{name}",
            f"单号：{req_no}　拟用料号：{prefix}-{ptype}（流水待发）",
            f"申请人：{row.get('applicant_name') or applicant}",
            f"客户料号：{row.get('customer_part_no') or '—'}",
            f"需求说明：{(row.get('reason') or '—')[:120]}",
            f"需求文档：{rec.get('req_doc_url') or '（未提供）'}",
            f"审批入口：{site_config.get('PUBLIC_SITE_URL')}/erp/project",
        ]))
        return jsonify({'success': True, 'request': rec})
    except Exception as e:
        if _table_missing(e):
            return jsonify({'success': False, 'need_sql': True,
                            'error': '立项申请表还没建,请管理员在 Supabase 执行 '
                                     'backend/sql/project_request.sql'}), 500
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


def _archive_req_doc(sb, r, by):
    """把需求文档归档进技术文档中心(产品级)。
    同产品同类型只留一份「有效」——照 tech_docs_api.upload_doc 的规矩先作废旧版,
    否则文档中心和项目枢纽会同时列出两条有效,门禁取哪条不确定。"""
    try:
        sb.table('tech_doc').update({'status': '作废'}) \
            .eq('owner_type', 'product').eq('owner_key', r.get('product_name') or '') \
            .eq('doc_type', '需求文档').eq('status', '有效').execute()
    except Exception as e:
        print(f'⚠️ 归档需求文档:作废旧版失败 {e}')
    url = r.get('req_doc_url') or ''
    row = {
        'owner_type': 'product',
        'owner_key': r.get('product_name') or '',
        'doc_type': '需求文档',
        'title': f"立项需求文档（{r.get('req_no')}）",
        'rev': 'A',
        'status': '有效',
        'link_url': '' if r.get('req_doc_mode') == 'file' else url,
        'file_url': url if r.get('req_doc_mode') == 'file' else '',
        'note': f"立项申请 {r.get('req_no')} 批准时自动归档",
        'uploaded_by': by,
    }
    return _write_drop_missing(
        lambda x: sb.table('tech_doc').insert(x).execute(), row)


@project_bp.route('/api/erp/project/request/<req_id>/review', methods=['POST'])
def project_request_review(req_id):
    """批准 / 驳回。body: {by*, action: approve|reject, note?, part_no?(手填覆盖发号)}
    批准 = 发料号 + 建项目 + 需求文档归档进技术文档中心 + 通知申请人。

    每一步都做成幂等的(建项目前先按名字查、归档前先作废旧有效版),
    中途失败重试不会把这条申请卡死——只靠"状态条件更新"挡不住半途而废。
    """
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip().lower()
    action = str(d.get('action') or '').strip()
    note = str(d.get('note') or '').strip()
    if not by:
        return jsonify({'success': False, 'error': '缺 操作人(请先登录)'}), 400
    if not _is_project_reviewer(by):
        return jsonify({'success': False, 'error': '没有立项审批权限'}), 403
    if action not in ('approve', 'reject'):
        return jsonify({'success': False, 'error': 'action 只能是 approve / reject'}), 400

    try:
        sb = _sb()
        rows = sb.table('project_request').select('*').eq('id', req_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        r = rows[0]
        st = r.get('status')
        # 已批准的单子重复点:直接把结果还给他,不当错误(网络重试很常见)
        if st == '已批准':
            return jsonify({'success': True, 'status': st, 'part_no': r.get('part_no'),
                            'project_id': r.get('project_id'), 'already': True})
        if st != '待审':
            return jsonify({'success': False,
                            'error': f"该申请已是[{st}],不能再审批"}), 400
        now = datetime.now(_CN).isoformat()
        name = r.get('product_name') or ''

        if action == 'reject':
            if not note:
                return jsonify({'success': False, 'error': '驳回要写原因'}), 400
            upd = sb.table('project_request').update(
                {'status': '已驳回', 'reviewer': by, 'review_note': note,
                 'reviewed_at': now}).eq('id', req_id).eq('status', '待审').execute()
            if not (upd.data or []):
                return jsonify({'success': False, 'error': '申请状态已变,请刷新'}), 409
            _notify([r.get('applicant')], '\n'.join([
                f"【立项申请·驳回】{name}",
                f"单号：{r.get('req_no')}",
                f"审批人：{by}",
                f"驳回原因：{note}",
                f"可修改后重新提交：{site_config.get('PUBLIC_SITE_URL')}/erp/project",
            ]))
            return jsonify({'success': True, 'status': '已驳回'})

        # ---- 批准 ----
        manual = str(d.get('part_no') or '').strip()
        if manual:
            clash = _part_no_taken(manual, exclude_req=req_id)
            if clash:
                return jsonify({'success': False,
                                'error': f'料号 {manual} 已被「{clash}」占用,换一个'}), 400
            part_no = manual
        else:
            # 重试时复用已落库的号,避免"失败一次换一个号"
            part_no = str(r.get('part_no') or '').strip() \
                or _next_part_no(r.get('part_prefix') or 'ZZ', r.get('part_type') or 'T')
        clash = _part_no_taken(part_no, exclude_req=req_id)
        if clash:
            return jsonify({'success': False,
                            'error': f'料号 {part_no} 已被「{clash}」占用,请重试或手填一个'}), 409
        _write_drop_missing(
            lambda x: sb.table('project_request').update(x).eq('id', req_id).execute(),
            {'part_no': part_no})

        # ① 建项目(幂等:已有同名项目就直接用它)
        proj_id = str(r.get('project_id') or '').strip()
        if not proj_id:
            exist = sb.table('product_project').select('id').eq('product_name', name).execute().data or []
            if exist:
                proj_id = exist[0]['id']
            else:
                hist = [{'from': None, 'to': '立项研发', 'by': by, 'at': now,
                         'note': f"立项申请 {r.get('req_no')} 批准"}]
                try:
                    ins = _write_drop_missing(lambda x: sb.table('product_project').insert(x).execute(), {
                        'product_name': name, 'part_no': part_no, 'stage': '立项研发',
                        'owner': r.get('owner') or '', 'stage_history': hist,
                    })
                    proj_id = (ins.data or [{}])[0].get('id') or ''
                except Exception as e:
                    # 并发/名字撞车:回查一次,拿到就继续
                    exist = sb.table('product_project').select('id') \
                        .eq('product_name', name).execute().data or []
                    if not exist:
                        raise
                    proj_id = exist[0]['id']
                    print(f'⚠️ 立项 {r.get("req_no")} 建项目时撞车,改用已存在的项目: {e}')

        # ② 需求文档归档进技术文档中心
        arch_err = ''
        try:
            if r.get('req_doc_url'):
                _archive_req_doc(sb, {**r, 'part_no': part_no}, by)
        except Exception as e:
            arch_err = str(e)
            print(f'⚠️ 立项 {r.get("req_no")} 需求文档归档失败: {e}')

        # ③ 回填申请单(状态条件更新:并发下只有一次能落)
        upd_row = {'status': '已批准', 'part_no': part_no, 'project_id': proj_id,
                   'reviewer': by, 'reviewed_at': now,
                   'review_note': note or ''}
        if arch_err:
            upd_row['review_note'] = f"{note} ｜ 需求文档归档失败:{arch_err}".strip(' ｜')
        # project_id 列还没建时别把它当致命错误
        res = _write_drop_missing(
            lambda x: sb.table('project_request').update(x).eq('id', req_id)
            .eq('status', '待审').execute(), upd_row)
        if not (res.data or []):
            return jsonify({'success': False, 'error': '申请状态已变,请刷新'}), 409

        _notify([r.get('applicant')], '\n'.join([
            f"【立项申请·已批准】{name}",
            f"单号：{r.get('req_no')}　料号：{part_no}",
            f"审批人：{by}" + (f"　备注：{note}" if note else ''),
            '',
            '提醒：料号只进了 ERP。还要去飞书料号管理建一条产品记录，',
            '订单才下得出来（下单必须带飞书产品记录）。',
            f"项目枢纽：{site_config.get('PUBLIC_SITE_URL')}/erp/project",
        ] + ([f"⚠️ 需求文档归档失败（{arch_err}），请到技术文档中心手工补一份。"] if arch_err else [])))
        return jsonify({'success': True, 'status': '已批准', 'part_no': part_no,
                        'project_id': proj_id, 'archive_error': arch_err})
    except Exception as e:
        if _table_missing(e):
            return jsonify({'success': False, 'need_sql': True,
                            'error': '立项申请表还没建,请管理员在 Supabase 执行 '
                                     'backend/sql/project_request.sql'}), 500
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/request/<req_id>/withdraw', methods=['POST'])
def project_request_withdraw(req_id):
    """申请人撤回自己还没审的申请。body: {by*(邮箱)}"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip().lower()
    if not by:
        return jsonify({'success': False, 'error': '缺 操作人(请先登录)'}), 400
    try:
        sb = _sb()
        rows = sb.table('project_request').select('applicant,status,req_no') \
            .eq('id', req_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        r = rows[0]
        if str(r.get('applicant') or '').lower() != by and not _is_project_reviewer(by):
            return jsonify({'success': False, 'error': '只能撤回自己提的申请'}), 403
        if r.get('status') != '待审':
            return jsonify({'success': False, 'error': f"该申请已是[{r.get('status')}]"}), 400
        res = sb.table('project_request').update({'status': '已撤销'}) \
            .eq('id', req_id).eq('status', '待审').execute()
        if not (res.data or []):
            return jsonify({'success': False, 'error': '申请状态已变,请刷新'}), 409
        return jsonify({'success': True, 'status': '已撤销'})
    except Exception as e:
        if _table_missing(e):
            return jsonify({'success': False, 'need_sql': True,
                            'error': '立项申请表还没建'}), 500
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@project_bp.route('/api/erp/project/request/<req_id>/sync-feishu', methods=['POST'])
def project_request_sync_feishu(req_id):
    """对账动作:料号只进了 ERP,审批人在飞书料号管理建好产品记录后,点这个把两边对齐。
    body: {by*, feishu_product_name?}  —— 给名字就按它改项目名,不给就只做重名检查。
    名字对不上是订单闸门静默失效的根源(order_stage_gate 按产品名匹配),
    所以这里明确报出"飞书里叫什么",让人当场决定要不要对齐。"""
    d = request.get_json() or {}
    by = str(d.get('by') or '').strip().lower()
    if not _is_project_reviewer(by):
        return jsonify({'success': False, 'error': '没有立项审批权限'}), 403
    try:
        sb = _sb()
        rows = sb.table('project_request').select('*').eq('id', req_id).execute().data or []
        if not rows:
            return jsonify({'success': False, 'error': '申请不存在'}), 404
        r = rows[0]
        if r.get('status') != '已批准':
            return jsonify({'success': False, 'error': '只有已批准的申请需要对账'}), 400
        part_no = r.get('part_no') or ''
        # 飞书里这个料号叫什么
        feishu_name = ''
        for v in _iter_feishu_part_nos():
            if v == part_no:
                feishu_name = v
                break
        want = str(d.get('feishu_product_name') or '').strip()
        if not want:
            return jsonify({'success': True, 'in_feishu': bool(feishu_name),
                            'part_no': part_no,
                            'erp_product_name': r.get('product_name'),
                            'hint': '飞书已有该料号' if feishu_name
                                    else '飞书还没建这个料号,先去料号管理建一条产品记录'})
        # 改名:项目按新名字对齐,BOM/文档的 key 也跟着换
        old = r.get('product_name') or ''
        if want != old:
            sb.table('product_project').update({'product_name': want}) \
                .eq('id', r.get('project_id')).execute()
            try:
                sb.table('tech_doc').update({'owner_key': want}) \
                    .eq('owner_type', 'product').eq('owner_key', old).execute()
            except Exception as e:
                print(f'⚠️ 对账改名:技术文档 owner_key 没跟上 {e}')
        _write_drop_missing(
            lambda x: sb.table('project_request').update(x).eq('id', req_id).execute(),
            {'feishu_product_name': want})
        return jsonify({'success': True, 'in_feishu': True, 'part_no': part_no,
                        'product_name': want, 'renamed_from': old if want != old else ''})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
