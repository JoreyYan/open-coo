# -*- coding: utf-8 -*-
"""长期品质目标 = 一个个改进项目,开单即自动建飞书文档(同品质议题的路子)。

为什么放 ERP 而不是飞书表格:目标的价值在于能和实测对比。现行规格在 product_specs、
σ/Cpk 产线已经在算,放这里才能自动回答"离目标还差多少";放表格就是一行死字。

模板章节顺序即闭环顺序:背景 → 分阶段目标 → 措施 → 验证数据 → 达成判定 → 沉淀。
开单时后半段是空的,由负责人往里填;填不满就说明结不了案。
建文档失败不能让开单失败——开单是主流程,发文档是附带动作,出错只记日志。

需要 Supabase: quality_goal 表(见 sql/quality_goal.sql)。
"""
from __future__ import annotations

import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import traceback
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

qgoal_bp = Blueprint('quality_goal', __name__)
_CN = timezone(timedelta(hours=8))
_FS_DOC = f"https://{site_config.get('FEISHU_DOC_HOST')}/docx/"


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _now():
    return datetime.now(_CN)


def _fmt(v, dash='—'):
    s = str(v or '').strip()
    return s if s else dash


def _chat_id():
    from harness_api import MAIN_CHAT_ID
    return os.getenv('QUALITY_CHAT_ID', '').strip() or MAIN_CHAT_ID


def _next_no(sb):
    """QG-YYYYMMDD-NNN,当天顺延。"""
    day = _now().strftime('%Y%m%d')
    pre = f'QG-{day}-'
    rows = sb.table('quality_goal').select('goal_no').like('goal_no', pre + '%').execute().data or []
    mx = 0
    for r in rows:
        try:
            mx = max(mx, int(str(r.get('goal_no') or '').rsplit('-', 1)[-1]))
        except ValueError:
            pass
    return f'{pre}{mx + 1:03d}'


def _stages_md(stages):
    if not stages:
        return '| — | — | — |'
    out = []
    for s in stages:
        out.append(f"| {_fmt(s.get('phase'))} | {_fmt(s.get('effective_date'))} | {_fmt(s.get('target'))} |")
    return '\n'.join(out)


def build_md(g: dict) -> str:
    """固定模板。开单时三、四、五、六、七留空,由负责人补;章节顺序即闭环顺序。"""
    created = str(g.get('created_at') or '')[:19].replace('T', ' ')
    return f"""> 品质目标 **{_fmt(g.get('goal_no'))}**　|　状态:{_fmt(g.get('status'), '进行中')}　|　本文件由 ERP 在立项时自动生成

# 一、目标信息

| 项目 | 内容 |
| --- | --- |
| 目标号 | {_fmt(g.get('goal_no'))} |
| 标题 | {_fmt(g.get('title'))} |
| 关联产品 | {_fmt(g.get('product_code'), '公司级(不限产品)')} |
| 测试项 | {_fmt(g.get('test_item'))} |
| 立项时现行规格 | {_fmt(g.get('baseline'))} |
| 负责人 | {_fmt(g.get('owner_name') or g.get('owner'))} |
| 开单人 | {_fmt(g.get('opened_by_name') or g.get('opened_by'))} |
| 立项时间 | {_fmt(created)} |

# 二、分阶段目标

| 阶段 | 生效日 | 目标 |
| --- | --- | --- |
{_stages_md(g.get('stages') or [])}

# 三、背景与现状

> 为什么要收这个范围;立项时的实测分布、Cpk、不良表现。
> ERP 里可直接查:产线数据 → 质量分析 / Cpk 走势(按产品+测试项)。

# 四、措施

> 来料 / 工艺 / 设备 / 检验 各做什么,谁负责,什么时候做完。

# 五、验证数据

> 每个阶段生效后回填:实测分布、Cpk、不良率,和目标逐项对照。

# 六、达成判定

> 达标依据;未达标的写清原因和下一步。

# 七、沉淀

> 规格是否已正式下压(product_specs / 工位下发)、SOP 与检验标准是否同步更新。

---
*{_fmt(g.get('remark'), '')}*
"""


def _post_private(g: dict, url: str) -> str:
    from harness_api import send_dm, resolve_open_ids
    stages = g.get('stages') or []
    st = '；'.join(f"{_fmt(s.get('phase'))}{('(' + s['effective_date'] + ')') if s.get('effective_date') else ''} {_fmt(s.get('target'))}"
                  for s in stages) or '—'
    lines = [
        f"【品质目标立项】{_fmt(g.get('goal_no'))}　{_fmt(g.get('title'))}",
        f"产品：{_fmt(g.get('product_code'), '公司级')}　测试项：{_fmt(g.get('test_item'))}",
        f"现行规格：{_fmt(g.get('baseline'))}",
        f"分阶段目标：{st}",
        f"负责人：{_fmt(g.get('owner_name') or g.get('owner'))}",
        f"跟踪文档：{url}",
        '（验证数据要按阶段回填,达成判定有依据才准结案）',
    ]
    name = str(g.get('owner_name') or g.get('opened_by_name') or '').strip()
    oid = resolve_open_ids([name], _chat_id()).get(name) if name else None
    if not oid:
        raise ValueError('品质目标通知无法核实私聊收件人，不发群')
    return send_dm(oid, '\n'.join(lines))


def ensure_doc(goal, notify: bool = True) -> dict:
    """幂等:已有 doc_url 不再建;已私聊通知(doc_posted_at 非空)不再发。"""
    sb = _sb()
    if isinstance(goal, str):
        rows = sb.table('quality_goal').select('*').eq('id', goal).execute().data or []
        if not rows:
            return {'ok': False, 'error': '目标不存在'}
        g = rows[0]
    else:
        g = dict(goal or {})
    out = {'ok': True, 'created': False, 'posted': False, 'url': str(g.get('doc_url') or '')}

    if not out['url']:
        from feishu_doc_writer import _token, _H, _write_via_convert, _write_via_blocks
        import requests as rq
        tk = _token()
        if not tk:
            return {'ok': False, 'error': '无法获取飞书 Token'}
        title = f"{_fmt(g.get('goal_no'))}　{_fmt(g.get('title'))}　品质目标"
        r = rq.post('https://open.feishu.cn/open-apis/docx/v1/documents',
                    headers=_H(tk), json={'title': title}, timeout=60).json()
        if r.get('code') != 0:
            return {'ok': False, 'error': f"建文档失败: {r.get('msg')}"}
        doc_id = (((r.get('data') or {}).get('document')) or {}).get('document_id')
        try:
            _write_via_convert(doc_id, build_md(g), tk)
        except Exception:
            _write_via_blocks(doc_id, build_md(g), tk)
        try:    # 全公司可编辑:负责人要往里填
            rq.patch(f'https://open.feishu.cn/open-apis/drive/v2/permissions/{doc_id}/public',
                     headers=_H(tk), params={'type': 'docx'},
                     json={'link_share_entity': 'tenant_editable'}, timeout=30)
        except Exception:
            pass
        out['url'] = _FS_DOC + doc_id
        out['created'] = True
        sb.table('quality_goal').update({'doc_url': out['url']}).eq('id', g['id']).execute()
        g['doc_url'] = out['url']

    if notify and not g.get('doc_posted_at'):
        try:
            _post_private(g, out['url'])
            out['posted'] = True
            sb.table('quality_goal').update({'doc_posted_at': _now().isoformat()}).eq('id', g['id']).execute()
        except Exception as e:
            out['notify_error'] = str(e)
    return out


def _cur_spec(sb, product_code, test_item):
    """现行规格:product_specs 里该测试项的上下限/容差。取不到返回 None。"""
    if not (product_code and test_item):
        return None
    try:
        rows = (sb.table('product_specs').select('test_items,eq_n_vars,enable_eq_n')
                .eq('product_code', product_code).execute().data or [])
        if not rows:
            return None
        r = rows[0]
        if test_item == '等效n' and r.get('enable_eq_n'):
            en = r.get('eq_n_vars') or {}
            return {'lower': en.get('n_lower'), 'upper': en.get('n_upper'),
                    'standard': en.get('n_standard'), 'tolerance_pct': en.get('n_tolerance_pct')}
        for ti in (r.get('test_items') or []):
            lab = f"{ti.get('test_type')}_{ti.get('pins')}"
            if ti.get('unit'):
                lab += f"({ti['unit']})"
            if lab == test_item or ti.get('test_type') == test_item:
                return {'lower': ti.get('lower_limit'), 'upper': ti.get('upper_limit'),
                        'standard': ti.get('standard_value'), 'tolerance_pct': ti.get('tolerance_pct')}
    except Exception:
        traceback.print_exc()
    return None


@qgoal_bp.route('/api/erp/quality/goals', methods=['GET'])
def list_goals():
    """列表。query: product(可选)、status(可选)。每条附现行规格,实测由前端调
    /api/erp/production/quality-stats 与 /cpk-trend 合并展示(不在这里重复实现)。"""
    try:
        sb = _sb()
        q = sb.table('quality_goal').select('*')
        if request.args.get('product'):
            q = q.eq('product_code', request.args['product'])
        if request.args.get('status'):
            q = q.eq('status', request.args['status'])
        rows = q.order('created_at', desc=True).execute().data or []
        for r in rows:
            r['current_spec'] = _cur_spec(sb, r.get('product_code'), r.get('test_item'))
        return jsonify({'success': True, 'items': rows, 'count': len(rows)})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@qgoal_bp.route('/api/erp/quality/goals', methods=['POST'])
def create_goal():
    """立项。body: {title*, product_code?, test_item?, baseline?, stages[], owner?, owner_name?,
    by(开单人邮箱), by_name?, remark?}。立项即建飞书文档并发品质群。"""
    d = request.get_json() or {}
    title = str(d.get('title') or '').strip()
    if not title:
        return jsonify({'success': False, 'error': '缺少标题'}), 400
    try:
        sb = _sb()
        row = {
            'goal_no': _next_no(sb),
            'title': title,
            'product_code': str(d.get('product_code') or '').strip() or None,
            'test_item': str(d.get('test_item') or '').strip() or None,
            'baseline': str(d.get('baseline') or '').strip() or None,
            'stages': d.get('stages') or [],
            'owner': str(d.get('owner') or '').strip() or None,
            'owner_name': str(d.get('owner_name') or '').strip() or None,
            'opened_by': str(d.get('by') or '').strip().lower() or None,
            'opened_by_name': str(d.get('by_name') or '').strip() or None,
            'remark': str(d.get('remark') or '').strip() or None,
            'status': '进行中',
        }
        # 立项时如果没填现行规格,从 product_specs 带一份进来留底
        if not row['baseline']:
            cs = _cur_spec(sb, row['product_code'], row['test_item'])
            if cs:
                row['baseline'] = f"[{cs.get('lower')}, {cs.get('upper')}]"
        g = (sb.table('quality_goal').insert(row).execute().data or [{}])[0]
        doc = {}
        try:
            doc = ensure_doc(g)      # 建文档失败不挡立项
        except Exception:
            traceback.print_exc()
        return jsonify({'success': True, 'item': g, 'goal_no': g.get('goal_no'),
                        'doc': doc})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@qgoal_bp.route('/api/erp/quality/goals/<gid>', methods=['PUT'])
def update_goal(gid):
    """改目标。可改 title/product_code/test_item/baseline/stages/owner/owner_name/status/remark。
    status 置为 已达成/已关闭 时自动写 closed_at。"""
    d = request.get_json() or {}
    allow = ('title', 'product_code', 'test_item', 'baseline', 'stages',
             'owner', 'owner_name', 'status', 'remark')
    upd = {k: d[k] for k in allow if k in d}
    if not upd:
        return jsonify({'success': False, 'error': '没有要更新的字段'}), 400
    if upd.get('status') in ('已达成', '已关闭'):
        upd['closed_at'] = _now().isoformat()
    try:
        sb = _sb()
        sb.table('quality_goal').update(upd).eq('id', gid).execute()
        return jsonify({'success': True, 'updated': list(upd.keys())})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@qgoal_bp.route('/api/erp/quality/goals/<gid>/doc', methods=['POST'])
def regen_doc(gid):
    """补建/重发文档(幂等)。立项时飞书抽风没建成的,这里点一下补。"""
    try:
        return jsonify({'success': True, **ensure_doc(gid)})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
