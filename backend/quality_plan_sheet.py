# -*- coding: utf-8 -*-
"""品质部工作计划表(飞书电子表格)· ERP 联动。

品质的周工作计划表原来是手工 Excel。现在放到飞书电子表格里,ERP 每天 08:20 把
未关闭的品质议题和派给品质的任务追加进「ERP联动」页(同一套 13 列 + ERP键),
已有的行只刷新完成情况/结案;主计划页保持手工维护,不被程序覆盖。

电子表格 token 与页 id 用环境变量覆盖:QUALITY_PLAN_SHEET / QUALITY_PLAN_ERP_SID。
"""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import os
import re
from datetime import datetime, timedelta, timezone

import requests
from flask import Blueprint, request, jsonify

from infrastructure.supabase_client import SupabaseManager
from production_sync import _feishu_token

plan_bp = Blueprint('quality_plan_sheet', __name__)
_CN = timezone(timedelta(hours=8))
_FS = 'https://open.feishu.cn/open-apis'
SHEET_TOKEN = site_config.get('QUALITY_PLAN_SHEET')
ERP_SHEET_TITLE = 'ERP联动'
HEADER = ['序号', '期限', '日期', '优先级', '任务名称\n（问题描述）', '任务目标\n（实现效果）', '完成情况\n（计划什么时间要完成）',
          '责任\n部门', '负责人', '预计\n完成时间', '实际\n完成时间', '是否结案', '存在困难', 'ERP键']
QUALITY_OWNER = site_config.get('QUALITY_OWNER')


def _H(tk):
    return {'Authorization': f'Bearer {tk}', 'Content-Type': 'application/json; charset=utf-8'}


def _api(method, path, tk, **kw):
    r = requests.request(method, _FS + path, headers=_H(tk), timeout=60, **kw).json()
    if r.get('code') != 0:
        raise RuntimeError(f'{method} {path}: {r.get("msg")} ({r.get("code")})')
    return r.get('data') or {}


def _sheet_id(tk, title):
    """找(或建)指定标题的页"""
    d = _api('GET', f'/sheets/v3/spreadsheets/{SHEET_TOKEN}/sheets/query', tk)
    for s in d.get('sheets') or []:
        if s.get('title') == title:
            return s['sheet_id'], False
    d = _api('POST', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/sheets_batch_update', tk,
             json={'requests': [{'addSheet': {'properties': {'title': title, 'index': 1}}}]})
    sid = ((d.get('replies') or [{}])[0].get('addSheet') or {}).get('properties', {}).get('sheetId')
    return sid, True


def _init_erp_sheet(tk, sid):
    _api('PUT', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/values', tk,
         json={'valueRange': {'range': f'{sid}!A1:N2',
                              'values': [['ERP 联动 · 品质部工作项（每天 08:20 自动同步：未关闭品质议题 + 派给品质的任务；已有行只刷新完成情况/结案）'] + [''] * 13,
                                         HEADER]}})
    _api('POST', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/merge_cells', tk, json={'range': f'{sid}!A1:N1', 'mergeType': 'MERGE_ALL'})
    _api('POST', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/sheets_batch_update', tk,
         json={'requests': [{'updateSheet': {'properties': {'sheetId': sid, 'frozenRowCount': 2}}}]})
    widths = [40, 40, 48, 48, 300, 260, 240, 60, 56, 70, 70, 56, 200, 130]
    for i, w in enumerate(widths, 1):
        _api('PUT', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/dimension_range', tk,
             json={'dimension': {'sheetId': sid, 'majorDimension': 'COLUMNS', 'startIndex': i, 'endIndex': i},
                   'dimensionProperties': {'fixedSize': w}})
    _api('PUT', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/styles_batch_update', tk, json={'data': [
        {'ranges': [f'{sid}!A2:N2'], 'style': {'font': {'bold': True, 'fontSize': '10pt/1.5'}, 'hAlign': 1, 'vAlign': 1,
                                                'backColor': '#F2F2F2', 'borderType': 'FULL_BORDER', 'borderColor': '#000000'}},
        {'ranges': [f'{sid}!A1:N1'], 'style': {'font': {'bold': True, 'fontSize': '11pt/1.5'}, 'foreColor': '#1F4E79'}},
    ]})


def _read_col(tk, sid, col='N', max_row=2000):
    d = _api('GET', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/values/{sid}!{col}1:{col}{max_row}', tk)
    vals = (d.get('valueRange') or {}).get('values') or []
    out = {}
    for i, row in enumerate(vals, 1):
        v = row[0] if row else None
        if isinstance(v, list):
            v = ''.join(x.get('text', '') if isinstance(x, dict) else str(x) for x in v)
        if v not in (None, ''):
            out[str(v)] = i
    # 飞书会把整个请求范围(含空行)都返回,最后一行要按最后一个非空键算,不能按返回行数算
    return out, max(out.values(), default=0)


def _md(d):
    try:
        dt = datetime.fromisoformat(str(d).replace('Z', '+00:00'))
        dt = dt.astimezone(_CN) if dt.tzinfo else dt
        return f'{dt.month}/{dt.day}'
    except Exception:
        s = str(d or '')
        m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s)
        return f'{int(m.group(2))}/{int(m.group(3))}' if m else s


def collect_rows():
    """ERP 里要进计划表的行:未关闭品质议题 + 派给品质的任务。返回 [(key, row13)]"""
    sb = SupabaseManager().client
    rows = []
    try:
        issues = (sb.table('quality_issue').select('*').neq('status', '关闭')
                  .order('created_at').execute().data or [])
    except Exception:
        issues = []
    for i in issues:
        key = f"QI:{i.get('issue_no')}"
        pri = '高' if (i.get('severity') in ('不合格', '部分不合格') or i.get('status') == '开启') else '中'
        title = f"[ERP] {i.get('issue_no')} {(i.get('description') or '').strip()}"
        goal = (i.get('resolution') or '').strip()
        done = f"{i.get('status')}" + (f"；处理人 {i.get('handler')}" if i.get('handler') else '')
        rows.append((key, [None, '本周', _md(i.get('created_at')), pri, title[:800], goal[:800], done, '品质部',
                           i.get('handler') or QUALITY_OWNER, '', '', '否', (i.get('doc_url') or ''), key]))
    try:
        tasks = (sb.table('harness_task').select('*').eq('dept', 'quality')
                 .in_('status', ['open', 'proposed']).order('created_at').execute().data or [])
    except Exception:
        tasks = []
    for t in tasks:
        key = f"T:{t.get('task_no') or t.get('id')}"
        pri = {1: '高', 2: '中', 3: '低'}.get(t.get('priority'), '中')
        rows.append((key, [None, '本周', _md(t.get('created_at')), pri, f"[ERP] {t.get('title') or ''}",
                           (t.get('detail') or '')[:800], '待采纳' if t.get('status') == 'proposed' else '进行中', '品质部',
                           t.get('owner') or QUALITY_OWNER, _md(t.get('due_date')) if t.get('due_date') else '', '', '否',
                           (t.get('ref_url') or ''), key]))
    return rows


def sync_plan_sheet():
    tk = _feishu_token()
    sid, created = _sheet_id(tk, ERP_SHEET_TITLE)
    if created:
        _init_erp_sheet(tk, sid)
    keys, last_row = _read_col(tk, sid, 'N')
    n_rows = max(last_row, 2)
    rows = collect_rows()
    added, updated = 0, 0
    new_rows = []
    for key, row in rows:
        if key in keys:
            r = keys[key]
            # 刷新完成情况(G)与结案(L)
            _api('PUT', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/values', tk,
                 json={'valueRange': {'range': f'{sid}!G{r}:G{r}', 'values': [[row[6]]]}})
            updated += 1
        else:
            new_rows.append(row)
    if new_rows:
        start = n_rows + 1
        for i, row in enumerate(new_rows):
            row[0] = start + i - 2
        _api('PUT', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/values', tk,
             json={'valueRange': {'range': f'{sid}!A{start}:N{start + len(new_rows) - 1}', 'values': new_rows}})
        _api('PUT', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/styles_batch_update', tk, json={'data': [
            {'ranges': [f'{sid}!A{start}:N{start + len(new_rows) - 1}'],
             'style': {'borderType': 'FULL_BORDER', 'borderColor': '#000000', 'vAlign': 1, 'font': {'fontSize': '10pt/1.5'}}}]})
        added = len(new_rows)
    # 已关闭的议题:结案列写「是」
    closed = 0
    try:
        sb = SupabaseManager().client
        for i in (sb.table('quality_issue').select('issue_no').eq('status', '关闭').execute().data or []):
            k = f"QI:{i.get('issue_no')}"
            if k in keys:
                _api('PUT', f'/sheets/v2/spreadsheets/{SHEET_TOKEN}/values', tk,
                     json={'valueRange': {'range': f'{sid}!L{keys[k]}:L{keys[k]}', 'values': [['是']]}})
                closed += 1
    except Exception:
        pass
    return {'added': added, 'updated': updated, 'closed_marked': closed, 'sheet_id': sid,
            'url': f'https://{site_config.get("FEISHU_DOC_HOST")}/sheets/{SHEET_TOKEN}'}


@plan_bp.route('/api/erp/quality-plan/sync', methods=['POST'])
def plan_sync():
    try:
        return jsonify({'success': True, **sync_plan_sheet()})
    except Exception as e:
        import traceback; traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


@plan_bp.route('/api/erp/quality-plan/url', methods=['GET'])
def plan_url():
    return jsonify({'success': True, 'url': f'https://{site_config.get("FEISHU_DOC_HOST")}/sheets/{SHEET_TOKEN}'})
