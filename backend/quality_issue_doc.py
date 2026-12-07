# -*- coding: utf-8 -*-
"""品质议题开单 → 固定格式飞书文档 → 发品质群。

议题是改进的唯一载体,所以三件事必须在开单当下就发生,不能靠人记得:
  1. 记下开单人(opened_by)
  2. 按**固定模板**建飞书文档——所有议题长一个样,才能横向比、才能查历史
  3. 把文档链接发到品质群

模板的章节顺序就是闭环的顺序:描述 → 证据 → 原因(产生/流出两条) → 措施 →
验证 → 沉淀 → 关闭。开单时后半段是空的,由处理人往里填;填不满就说明关不掉。

建文档失败不能让开单失败:开单是主流程,发文档是附带动作,出错只记日志。
QUALITY_CHAT_ID 仅用于核实通讯录；通知只私聊已确认的开单人，不发群。
需要 Supabase: quality_issue 表(见 sql/quality_issue_doc.sql)。
"""
from __future__ import annotations

import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import traceback
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

qidoc_bp = Blueprint('quality_issue_doc', __name__)
_CN = timezone(timedelta(hours=8))
_FS_DOC = f"https://{site_config.get('FEISHU_DOC_HOST')}/docx/"


def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client


def _chat_id():
    from harness_api import MAIN_CHAT_ID
    return os.getenv('QUALITY_CHAT_ID', '').strip() or MAIN_CHAT_ID


def _cn_now():
    return datetime.now(_CN)


def _fmt(v, dash='—'):
    s = str(v or '').strip()
    return s if s else dash


def build_md(iss: dict) -> str:
    """固定模板。开单时后半段留空,由处理人补;章节顺序即闭环顺序。"""
    created = str(iss.get('created_at') or '')[:19].replace('T', ' ')
    opener = _fmt(iss.get('opened_by_name') or iss.get('opened_by'))
    qty = iss.get('qty_involved')
    qty_s = f'{float(qty):g} pcs' if qty not in (None, '') else '—'
    return f"""> 品质议题 **{_fmt(iss.get('issue_no'))}**　|　状态:{_fmt(iss.get('status'), '开启')}　|　本文件由 ERP 在开单时自动生成

# 一、议题信息

| 项目 | 内容 |
| --- | --- |
| 议题号 | {_fmt(iss.get('issue_no'))} |
| 开单人 | {opener} |
| 开单时间 | {_fmt(created)} |
| 来源 | {_fmt(iss.get('source'))} |
| 判定 / 严重度 | {_fmt(iss.get('severity'))} |
| 当前处理人 | {_fmt(iss.get('handler'))} |

# 二、对象

| 项目 | 内容 |
| --- | --- |
| 物料 | {_fmt(iss.get('material'))} |
| 料号 | {_fmt(iss.get('material_code'))} |
| 涉及数量 | {qty_s} |
| 供应商 | {_fmt(iss.get('supplier_name'))} |
| 关联到货单 | {_fmt(iss.get('asn_no'))} |
| 关联采购单 | {_fmt(iss.get('po_no'))} |

# 三、问题描述

{_fmt(iss.get('description'), '（开单时未填,请补充）')}

# 四、现象与证据

- 现象：
- 测量数据：
- 照片 / 视频 / 报告：

# 五、原因分析

两条都要写,只写一条不算分析完。

- **为何产生**：
- **为何未拦住**（我方或供应商为什么没在流出前发现）：

# 六、围堵与纠正措施

- 围堵（在库 / 在途 / 客户端怎么处理）：
- 纠正（消除根因的措施、责任人、完成日期）：

# 七、验证

关闭前必须拿出数据,选适用的做：

- MSA（量具问题 → %GRR 达标）：
- Cpk / Ppk（工艺问题 → 过程能力回升）：
- 良率（批次有效良率改善）：
- 复发观察（约定期间内不再出现）：

# 八、沉淀

- 沉淀到哪份规范（SOAI-QS-___）或说明「无需沉淀 + 理由」：
- 控制计划 / 检验标准 / SOP 是否需要改：
- 横展到哪些料号或产品：

# 九、结论与关闭

- 结论：
- 关闭人 / 关闭日期：
"""


def notice_text(iss: dict, url: str) -> str:
    """Render the report's readable summary without exposing source quotations or internal identifiers."""
    qty = iss.get('qty_involved')
    qty_s = f"{float(qty):g} pcs" if qty not in (None, '') else '—'
    summary = str(iss.get('description') or '').split('\n\n',1)[0].strip()
    if len(summary)>240:
        summary = summary.split('。',1)[0] + '。'
    lines = [
        f"【品质议题】{_fmt(iss.get('issue_no'))}　{_fmt(iss.get('severity'))}",
        f"物料：{_fmt(iss.get('material'))}（{_fmt(iss.get('material_code'))}）　{qty_s}",
        f"来源：{_fmt(iss.get('source'))}　供应商：{_fmt(iss.get('supplier_name'))}",
        f"开单人：{_fmt(iss.get('opened_by_name') or iss.get('opened_by'))}",
        f"描述：{_fmt(summary)}",
        f"处理文档：{url}",
        '（原因分两条写:为何产生 / 为何未拦住;验证过才准关单）',
    ]
    return '\n'.join(lines)


def _post_private(iss: dict, url: str) -> str:
    """Notify the verified opener privately; an unresolved recipient never falls back to a group."""
    from harness_api import send_dm, resolve_open_ids
    name = str(iss.get('opened_by_name') or '').strip()
    if not name:
        raise ValueError('品质通知缺少可核实收件人，已保留文档，不发群')
    oid = resolve_open_ids([name], _chat_id()).get(name)
    if not oid:
        raise ValueError('品质通知未能核实收件人，已保留文档，不发群')
    return send_dm(oid, notice_text(iss, url))


def ensure_doc(issue, notify: bool = True) -> dict:
    """幂等:已有 doc_url 就不再建;已发送通知(doc_posted_at 非空)就不再发。
    issue 可以是 id 字符串或整行 dict。返回 {ok, url, created, posted, error?}"""
    sb = _sb()
    if isinstance(issue, str):
        rows = sb.table('quality_issue').select('*').eq('id', issue).execute().data or []
        if not rows:
            return {'ok': False, 'error': '议题不存在'}
        iss = rows[0]
    else:
        iss = dict(issue or {})
        if not iss.get('id') and iss.get('issue_no'):
            rows = sb.table('quality_issue').select('*').eq('issue_no', iss['issue_no']).execute().data or []
            if rows:
                iss = rows[0]
    out = {'ok': True, 'created': False, 'posted': False, 'url': str(iss.get('doc_url') or '')}

    if not out['url']:
        from feishu_doc_writer import _token, _H, _write_via_convert, _write_via_blocks
        import requests as rq
        tk = _token()
        if not tk:
            return {'ok': False, 'error': '无法获取飞书 Token'}
        title = f"{_fmt(iss.get('issue_no'))}　{_fmt(iss.get('material'))}　品质议题"
        r = rq.post('https://open.feishu.cn/open-apis/docx/v1/documents',
                    headers=_H(tk), json={'title': title}, timeout=60).json()
        if r.get('code') != 0:
            return {'ok': False, 'error': f"建文档失败: {r.get('msg')}"}
        doc_id = (((r.get('data') or {}).get('document')) or {}).get('document_id')
        md = build_md(iss)
        try:
            _write_via_convert(doc_id, md, tk)
        except Exception:
            _write_via_blocks(doc_id, md, tk)
        try:    # 全公司可编辑,处理人要往里填
            rq.patch(f'https://open.feishu.cn/open-apis/drive/v2/permissions/{doc_id}/public',
                     headers=_H(tk), params={'type': 'docx'},
                     json={'link_share_entity': 'tenant_editable'}, timeout=30)
        except Exception:
            pass
        out['url'] = _FS_DOC + doc_id
        out['created'] = True
        sb.table('quality_issue').update({'doc_url': out['url']}).eq('id', iss['id']).execute()
        iss['doc_url'] = out['url']

    if notify and not iss.get('doc_posted_at'):
        try:
            _post_private(iss, out['url'])
            out['posted'] = True
            out['notification_channel'] = 'private'
            sb.table('quality_issue').update({'doc_posted_at': _cn_now().isoformat()}) \
                .eq('id', iss['id']).execute()
        except Exception as e:
            out['notify_error'] = str(e)
    return out


def ensure_doc_safe(issue_no: str, opened_by: str = '', opened_by_name: str = ''):
    """开单路径里调这个:先补开单人,再建文档并私聊通知。任何失败都不往上抛。"""
    try:
        sb = _sb()
        rows = sb.table('quality_issue').select('*').eq('issue_no', issue_no).execute().data or []
        if not rows:
            return
        iss = rows[0]
        upd = {}
        if opened_by and not iss.get('opened_by'):
            upd['opened_by'] = opened_by
        if opened_by_name and not iss.get('opened_by_name'):
            upd['opened_by_name'] = opened_by_name
        if upd:
            # 列还没加时不要让开单失败
            try:
                sb.table('quality_issue').update(upd).eq('id', iss['id']).execute()
                iss.update(upd)
            except Exception:
                traceback.print_exc()
        ensure_doc(iss)
    except Exception:
        traceback.print_exc()


@qidoc_bp.route('/api/erp/quality-issues/<issue_id>/doc', methods=['POST'])
def issue_doc(issue_id):
    """补建/重发议题文档。body: {notify?:true, force_post?:false}
    已有文档不重复建;force_post=1 时即使发过也再发一次。"""
    d = request.get_json() or {}
    try:
        if d.get('force_post'):
            _sb().table('quality_issue').update({'doc_posted_at': None}).eq('id', issue_id).execute()
        r = ensure_doc(issue_id, notify=bool(d.get('notify', True)))
        code = 200 if r.get('ok') else 500
        return jsonify({'success': bool(r.get('ok')), **r}), code
    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
