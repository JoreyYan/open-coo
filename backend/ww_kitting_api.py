"""Work order material plans and confirmation against actual, non-revoked issues."""
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from functools import wraps
from uuid import UUID, uuid4
import requests
from flask import Blueprint, request, jsonify
from batch_number import read_number

ww_kitting_bp = Blueprint('ww_kitting', __name__)
MIGRATION = '请先由仓库负责人执行 backend/sql/ww_kitting.sql'

def _sb():
    from infrastructure.supabase_client import SupabaseManager
    return SupabaseManager().client

def actor():
    from erp_write_context import delegated_actor
    delegated = delegated_actor()
    if delegated:
        return delegated['email']
    parts = request.headers.get('Authorization', '').split()
    if len(parts) != 2 or parts[0].lower() != 'bearer':
        raise PermissionError('登录已过期，请重新登录')
    try:
        # Identity comes from Supabase Auth; optional profile data is not required.
        user = _sb().auth.get_user(parts[1]).user
    except Exception as e:
        if getattr(e, 'status', None) in (400, 401, 403):
            raise PermissionError('登录已过期，请重新登录') from None
        raise RuntimeError('身份服务暂不可用') from None
    if not user or not user.email:
        raise PermissionError('登录已过期，请重新登录')
    return user.email

def endpoint(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except PermissionError as e:
            return jsonify(success=False, error=str(e)), 401
        except ValueError as e:
            return jsonify(success=False, error=str(e)), 400
        except Exception as e:
            if any(code in str(e) for code in ['PGRST205', '42P01']):
                return jsonify(success=False, need_sql=True, error=MIGRATION), 503
            if '23505' in str(e):
                return jsonify(success=False, error='计划已被其他人建立，请刷新后重试'), 409
            return jsonify(success=False, error='配料数据读取或保存失败，请刷新后重试'), 503
    return wrapped

def records(table, token):
    from outbound_api import _ERP_APP_TOKEN
    result, page = [], None
    while True:
        params = {'page_size':500}
        if page: params['page_token'] = page
        r = requests.get(f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{table}/records',
                         headers={'Authorization':'Bearer '+token}, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        if data.get('code') != 0: raise RuntimeError('Feishu read failed')
        result.extend(data['data'].get('items') or [])
        if not data['data'].get('has_more'): return result
        page = data['data'].get('page_token')
        if not page: raise RuntimeError('Incomplete pagination')

def material_options(token):
    from outbound_api import _MATERIAL_PROFILE, _extract_text as text
    return [{'material_record_id':r['record_id'], 'material_no':text(r['fields'].get('物料编号')),
             'name':text(r['fields'].get('产品名称')) or text(r['fields'].get('物料名称'))}
            for r in records(_MATERIAL_PROFILE, token)]

def get_order(sb, order_id):
    try: UUID(order_id)
    except (ValueError, TypeError): raise ValueError('无效的委外工单') from None
    rows = sb.table('ww_order').select('*').eq('id', order_id).execute().data or []
    if not rows: raise ValueError('委外工单不存在')
    return rows[0]

def get_plan(sb, order_id):
    rows = sb.table('ww_kitting').select('*').eq('ww_order_id', order_id).execute().data or []
    return rows[0] if rows else {'ww_order_id':order_id, 'plan':[], 'revision':0, 'confirmation':None}

def shipments(ww_no, token, sources=None):
    from outbound_api import _OUTBOUND_MASTER, _OUTBOUND_DETAIL, _extract_text as text, _extract_linked_ids
    masters = []
    for row in (sources[0] if sources else records(_OUTBOUND_MASTER, token)):
        f = row['fields']
        if text(f.get('关联订单')).strip() == ww_no and '[已撤销]' not in text(f.get('备注')):
            masters.append((row['record_id'], f))
    if not masters: return []
    details = sources[1] if sources else records(_OUTBOUND_DETAIL, token)
    result = []
    for rid, f in masters:
        number = text(f.get('出库单号'))
        if not number: raise RuntimeError('Outbound number unavailable')
        lines = []
        for detail in details:
            df = detail['fields']
            linked = text(df.get('关联出库单号')) or text(df.get('出库编号'))
            if linked != number or '[已撤销]' in text(df.get('备注')): continue
            ids = _extract_linked_ids(df.get('物料'))
            qty = float(df.get('出库数量') or 0)
            if not math.isfinite(qty) or qty <= 0: raise RuntimeError('Invalid issued quantity')
            lines.append({'id':detail['record_id'], 'material_record_id':ids[0] if ids else '',
                          'name':text(df.get('物料')), 'qty':qty, 'batch_number':read_number(text(df.get('备注')))})
        expected = re.search(r'\[WW配料明细:(\d+)\]', text(f.get('备注')))
        incomplete = (not expected or len(lines) != int(expected.group(1)) or '[WW发料待核对]' in text(f.get('备注')))
        result.append({'id':rid, 'order_no':number, 'lines':lines, 'incomplete':incomplete})
    return result

def summarize(plan, issues, confirmation=None):
    totals = {}
    for issue in issues:
        for row in issue['lines']:
            key = row['material_record_id']
            totals[key] = totals.get(key, 0) + row['qty']
    progress = [{**p, 'issued_qty':totals.get(p['material_record_id'],0),
                 'remaining_qty':max(p['qty']-totals.get(p['material_record_id'],0),0)} for p in plan]
    planned = {p['material_record_id'] for p in plan}
    ready = bool(plan) and not any(i['incomplete'] for i in issues) and set(totals).issubset(planned) and all(abs(p['qty']-p['issued_qty']) < 1e-6 for p in progress)
    snapshot = json.dumps({'plan':sorted(plan,key=lambda r:r['material_record_id']),
                          'issues':sorted([{**i,'lines':sorted(i['lines'],key=lambda r:r['id'])} for i in issues],key=lambda r:r['id'])},sort_keys=True,ensure_ascii=False)
    fingerprint = hashlib.sha256(snapshot.encode()).hexdigest()
    return {'progress':progress, 'shipments':issues, 'ready':ready, 'fingerprint':fingerprint,
            'confirmed':bool(plan and confirmation and (ready or confirmation.get('mode') == 'manual') and confirmation.get('fingerprint') == fingerprint),
            'confirmation':confirmation}

def view(sb, order_id, token):
    order = get_order(sb, order_id)
    state = get_plan(sb, order_id)
    result = {'order':order, 'revision':state['revision'], 'plan':state['plan'],
              **summarize(state['plan'], shipments(order['ww_no'], token), state.get('confirmation'))}
    result['issuing'] = bool(state.get('issue_lock'))
    if result['issuing']: result.update(ready=False, confirmed=False)
    return result

def token():
    from outbound_api import _get_token
    value = _get_token()
    if not value: raise RuntimeError('Feishu unavailable')
    return value

@ww_kitting_bp.route('/api/erp/ww/kitting/status')
@endpoint
def status():
    actor(); sb=_sb(); rows=[]; offset=0
    while True:
        batch=sb.table('ww_kitting').select('*').order('ww_order_id').range(offset,offset+499).execute().data or []
        if not batch: break
        rows.extend(batch);offset+=len(batch)
    if not rows: return jsonify(success=True, items={})
    from outbound_api import _OUTBOUND_MASTER, _OUTBOUND_DETAIL
    t=token();sources=(records(_OUTBOUND_MASTER,t),records(_OUTBOUND_DETAIL,t))
    result={}
    for row in rows:
        order=get_order(sb,row['ww_order_id'])
        data=summarize(row['plan'],shipments(order['ww_no'],t,sources),row.get('confirmation'))
        result[row['ww_order_id']]={'confirmed':data['confirmed'] and not row.get('issue_lock'),'ready':data['ready'] and not row.get('issue_lock'),'has_plan':bool(row['plan'])}
    return jsonify(success=True,items=result)

@ww_kitting_bp.route('/api/erp/ww/kitting/materials')
@endpoint
def options():
    actor()
    from master_data import disabled_ids, SUBITEM
    off = disabled_ids(SUBITEM)    # 停用的子件加不进新计划;已在计划里的照常保存(material_options 不过滤)
    return jsonify(success=True, items=[m for m in material_options(token()) if m['material_record_id'] not in off])

@ww_kitting_bp.route('/api/erp/ww/kitting/<order_id>', methods=['GET','POST'])
@endpoint
def plan_endpoint(order_id):
    by = actor(); sb = _sb(); t = token()
    order = get_order(sb, order_id)
    if request.method == 'GET': return jsonify(success=True, **view(sb,order_id,t))
    if order.get('status') == '作废': raise ValueError('作废工单不可配料')
    body = request.get_json() or {}; old = get_plan(sb, order_id)
    if old.get('issue_lock'): raise ValueError('该工单正在发料，请稍后刷新；持续提示时请联系管理员核对出库记录')
    if body.get('revision') != old['revision']: raise ValueError('计划已被其他人修改，请刷新后重试')
    rows = body.get('items')
    if not isinstance(rows,list) or not 1 <= len(rows) <= 200: raise ValueError('请填写1–200条计划物料')
    canonical = {r['material_record_id']:r for r in material_options(t)}
    plan=[];seen=set()
    for row in rows:
        mid=row.get('material_record_id');qty=float(row.get('qty') or 0)
        if mid not in canonical or mid in seen or not math.isfinite(qty) or qty <= 0:
            raise ValueError('物料须有效且不重复，应发数量须大于0')
        seen.add(mid);plan.append({**canonical[mid], 'qty':qty})
    issued = shipments(order['ww_no'],t)
    progress = summarize(plan,issued)
    existing = {line['material_record_id'] for s in issued for line in s['lines']}
    if not existing.issubset(seen) or any(p['issued_qty'] > p['qty']+1e-6 for p in progress['progress']):
        raise ValueError('不能删除已发物料或把应发数量改小于已发数量')
    fields={'plan':plan,'revision':old['revision']+1,'confirmation':None,'updated_by':by,'updated_at':datetime.now(timezone.utc).isoformat()}
    if old['revision']:
        result=sb.table('ww_kitting').update(fields).eq('ww_order_id',order_id).eq('revision',old['revision']).is_('issue_lock','null').execute().data
    else:
        result=sb.table('ww_kitting').insert({'ww_order_id':order_id,**fields}).execute().data
    if not result: raise ValueError('计划已变化，请刷新后重试')
    return jsonify(success=True)

@ww_kitting_bp.route('/api/erp/ww/kitting/<order_id>/confirm', methods=['POST'])
@endpoint
def confirm(order_id):
    by=actor();sb=_sb();state=view(sb,order_id,token());body=request.get_json() or {}
    if state['order'].get('status') == '作废': raise ValueError('作废工单不可确认')
    if body.get('revision') != state['revision'] or body.get('fingerprint') != state['fingerprint']:
        raise ValueError('发料记录已变化，请刷新核对后确认')
    if state.get('issuing'): raise ValueError('该工单正在发料，请稍后刷新后确认')
    if not state['plan']: raise ValueError('请先保存配料计划')
    manual = body.get('mode') == 'manual'
    if not state['ready'] and not manual: raise ValueError('尚未按计划发齐，请选择人工确认已发料')
    confirmation={'by':by,'at':datetime.now(timezone.utc).isoformat(),'fingerprint':state['fingerprint'],
                  'mode':'manual' if manual else 'warehouse'}
    result=sb.table('ww_kitting').update({'confirmation':confirmation,'revision':state['revision']+1}).eq('ww_order_id',order_id).eq('revision',state['revision']).is_('issue_lock','null').execute().data
    if not result: raise ValueError('记录已变化，请刷新后重试')
    return jsonify(success=True)

def validate_issue(data, batch_cache, t):
    """Run after inventory preflight and before any issue writes."""
    if not data.get('ww_order_id'): return
    actor();sb=_sb();state=view(sb,data['ww_order_id'],t)
    if state.get('issuing'): raise ValueError('该工单正在发料，请稍后刷新；持续提示时请联系管理员核对出库记录')
    if state['order'].get('status') == '作废': raise ValueError('作废工单不能发料')
    if data.get('ww_plan_revision') != state['revision']: raise ValueError('配料计划已更新，请重新从工单进入出库')
    if data.get('purpose') != '生产': raise ValueError('委外工单发料用途必须为生产')
    if not state['plan']: raise ValueError('请先保存工单配料计划')
    if any(s['incomplete'] for s in state['shipments']):
        raise ValueError('已有出库记录异常，请先核对处理，勿重复提交')
    from outbound_api import _get_record, _SUPPLIER_TABLE, _extract_text as text
    party=_get_record(_SUPPLIER_TABLE,data.get('supplier_record_id'),t)
    fields=(party or {}).get('fields') or {}
    names={text(fields.get('供应商厂家')).strip(),text(fields.get('供应商厂家名称')).strip()}
    if not state['order'].get('supplier_name') or state['order']['supplier_name'].strip() not in names:
        raise ValueError('出库供应商必须与委外工单的代工厂一致')
    totals={}; batches=set()
    for item in data.get('items') or []:
        bid=item.get('batch_record_id')
        if bid in batches: raise ValueError('同一库存批次请合并为一行出库')
        batches.add(bid)
        mid=(batch_cache.get(item.get('batch_record_id')) or {}).get('material_rid')
        if not mid: raise ValueError('库存物料无法与配料计划匹配')
        totals[mid]=totals.get(mid,0)+float(item.get('qty') or 0)
    remaining={p['material_record_id']:p['remaining_qty'] for p in state['progress']}
    if any(mid not in remaining or not math.isfinite(qty) or qty<=0 or qty>remaining[mid]+1e-6 for mid,qty in totals.items()):
        raise ValueError('所选物料不在配料计划中，或出库数量超过剩余应发数量')
    data['related_order']=state['order']['ww_no']
    data['remark']=f"[WW配料明细:{len(data['items'])}] " + str(data.get('remark') or '')
    # Claim with the exact revision read above. Concurrent issues and plan edits
    # cannot both win; a process crash keeps the lock for manual reconciliation.
    lease = str(uuid4())
    result = sb.table('ww_kitting').update({'issue_lock':lease,'revision':state['revision']+1,'confirmation':None}).eq('ww_order_id',data['ww_order_id']).eq('revision',state['revision']).is_('issue_lock','null').execute().data
    if not result: raise ValueError('计划或发料状态已变化，请刷新后重新选择库存')
    data['_ww_issue_lock'] = lease

def release_issue(data):
    lease = data.get('_ww_issue_lock')
    if lease:
        _sb().table('ww_kitting').update({'issue_lock':None}).eq('ww_order_id',data['ww_order_id']).eq('issue_lock',lease).execute()
