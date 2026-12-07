"""Authenticated ASN logistics; explicit user refresh, no inventory mutations."""
import hashlib
import json
import os
import re
from datetime import datetime,timezone,timedelta
from uuid import UUID,uuid4
import requests
from flask import request,jsonify

ENDPOINT='https://poll.kuaidi100.com/poll/query.do'
STATES={'0':'在途','1':'揽收','2':'疑难','3':'签收','4':'退签','5':'派件','6':'退回','7':'转投','8':'清关','10':'待清关','11':'清关中','12':'已清关','14':'拒签'}

def credentials():
    customer=os.getenv('KUAIDI100_CUSTOMER','').strip();key=os.getenv('KUAIDI100_KEY','').strip()
    if not customer or not key:raise ValueError('快递100尚未配置，请联系管理员配置查询授权')
    return customer,key

def validate(d):
    transport_type=str(d.get('transport_type') or 'express').strip().lower()
    if transport_type not in ('express','other'):raise ValueError('请选择运输方式')
    carrier=str(d.get('carrier') or '').strip().lower()
    num=str(d.get('tracking_no') or '').strip()
    phone=str(d.get('phone') or '').strip()
    note=str(d.get('transport_note') or '').strip()
    if transport_type=='express':
        if not re.fullmatch(r'[a-z0-9_]{2,40}',carrier):raise ValueError('请选择快递公司；其他公司请填写快递100公司编码')
        if not re.fullmatch(r'[A-Za-z0-9-]{4,32}',num):raise ValueError('请填写4至32位快递单号，仅支持字母、数字和连字符')
        if len(note)>200:raise ValueError('运输说明不能超过200个字符')
    else:
        if not note:raise ValueError('请填写其他物流或运输方式')
        if len(note)>200:raise ValueError('运输说明不能超过200个字符')
        carrier='other';num='';phone=''
    if phone and not re.fullmatch(r'[0-9+-]{4,20}',phone):raise ValueError('电话验证信息格式不正确')
    if transport_type=='express' and carrier in ('shunfeng','shunfengkuaiyun','zhongtong') and not phone:raise ValueError('该快递公司需要收件人或寄件人电话验证')
    revision=d.get('revision',0)
    if type(revision) is not int or revision<0:raise ValueError('物流版本不正确，请重新打开')
    return transport_type,carrier,num,phone,note,revision

def query_provider(shipment):
    customer,key=credentials()
    param=json.dumps({'com':shipment['carrier'],'num':shipment['tracking_no'],'phone':shipment.get('phone',''),
                      'show':'0','order':'desc'},ensure_ascii=False,separators=(',',':'))
    sign=hashlib.md5((param+key+customer).encode('utf-8')).hexdigest().upper()
    try:
        r=requests.post(ENDPOINT,data={'customer':customer,'sign':sign,'param':param},timeout=(5,20),allow_redirects=False)
        r.raise_for_status();d=r.json()
    except (requests.RequestException,ValueError):raise ValueError('物流查询超时或服务异常，请在下次可查询时间重试') from None
    if not isinstance(d,dict):raise ValueError('物流服务返回格式异常')
    if d.get('result') is False or not isinstance(d.get('data'),list):
        code=str(d.get('returnCode') or d.get('status') or '')
        errors={'400':'查询参数或账号额度异常，请管理员核对','401':'暂不支持该快递公司，请核对公司编码',
                '408':'电话验证失败，请供应商核对收寄件电话','500':'暂无物流轨迹，请核对单号并稍后查询',
                '503':'快递100授权校验失败，请管理员核对配置'}
        raise ValueError(errors.get(code,'快递100暂未返回轨迹，请稍后重试'))
    if str(d.get('com','')).lower()!=shipment['carrier'] or str(d.get('nu','')).upper()!=shipment['tracking_no'].upper():
        raise ValueError('物流服务返回的公司或单号不匹配')
    return {'state':STATES.get(str(d.get('state')),'未知状态'),'events':[
        {'time':str(x.get('ftime') or x.get('time') or '')[:80],'context':str(x.get('context') or '')[:2000]}
        for x in d['data'][:300] if isinstance(x,dict)]}

def access(asn_id,supplier=False):
    from supplier_portal_api import _sb,_auth_supplier,require_role
    UUID(asn_id)
    sid=None
    if supplier:
        ident=_auth_supplier()
        if not ident:raise PermissionError('请先登录')
        if require_role(ident,'orders'):raise PermissionError('无订单操作权限')
        sid=ident['sid']
    else:
        from ww_kitting_api import actor
        actor()
    sb=_sb();q=sb.table('supplier_asn').select('id,supplier_record_id,status,tracking_no,transport_type,transport_note').eq('id',asn_id)
    if sid:q=q.eq('supplier_record_id',sid)
    rows=q.execute().data or []
    if not rows:raise ValueError('到货预告不存在或无权访问')
    return sb,rows[0],sid

def result(shipment,cache=None,cached=True):
    c=cache or {};s={k:v for k,v in shipment.items() if k not in ('phone','audit')}
    due=None
    if c.get('attempted_at'):due=(datetime.fromisoformat(c['attempted_at'].replace('Z','+00:00'))+timedelta(minutes=30)).isoformat()
    return {'success':True,'shipment':s,'result':c.get('result'),'error_message':c.get('error'),
            'checked_at':c.get('checked_at'),'next_query_at':due,'cached':cached}

def fail(e):
    if isinstance(e,PermissionError):return jsonify(success=False,error=str(e)),401
    if isinstance(e,ValueError):return jsonify(success=False,error=str(e)),400
    if getattr(e,'code','')=='P0001':return jsonify(success=False,error=getattr(e,'message','信息已变化，请重新打开')),409
    if getattr(e,'code','') in ('42P01','PGRST202','PGRST205'):
        return jsonify(success=False,error='物流功能尚未启用，请由负责人执行 asn_logistics.sql'),503
    return jsonify(success=False,error='物流操作失败，请稍后重试'),503

def save_supplier(asn_id,ship=False):
    try:
        sb,a,sid=access(asn_id,True)
        transport_type,carrier,num,phone,note,revision=validate(request.get_json() or {})
        row=sb.rpc('save_asn_logistics_v2',{'p_asn':asn_id,'p_sid':sid,'p_carrier':carrier,'p_number':num,
              'p_phone':phone,'p_revision':revision,'p_ship':ship,'p_transport_type':transport_type,
              'p_transport_note':note}).execute().data
        return jsonify(success=True,shipment={k:v for k,v in row.items() if k not in ('phone','audit')})
    except Exception as e:return fail(e)

def read_tracking(asn_id,supplier=False):
    try:
        sb,a,sid=access(asn_id,supplier)
        rows=sb.table('asn_logistics').select('*').eq('asn_id',asn_id).execute().data or []
        s=rows[0] if rows else {'tracking_no':a.get('tracking_no') or '', 'carrier':'','revision':0,
                                'transport_type':a.get('transport_type') or 'express','transport_note':a.get('transport_note') or ''}
        cache=[]
        if rows and s.get('transport_type','express')=='express' and s.get('tracking_no'):
            cache=sb.table('asn_logistics_cache').select('*').eq('key',s['carrier']+':'+s['tracking_no'].upper()).execute().data or []
        out=result(s,cache[0] if cache else None)
        if supplier:out['shipment']['phone']=s.get('phone','')
        out['editable']=a['status'] in ('已申报','已发货')
        return jsonify(out)
    except Exception as e:return fail(e)

def refresh_tracking(asn_id):
    try:
        sb,a,_=access(asn_id)
        if a.get('transport_type')=='other':raise ValueError('该记录使用其他运输方式，不支持快递100轨迹查询')
        credentials() # Do not consume the cooldown when configuration is absent.
        claim=str(uuid4());d=sb.rpc('claim_asn_logistics',{'p_asn':asn_id,'p_claim':claim}).execute().data
        if not d['claimed']:return jsonify(result(d['shipment'],d['cache']))
        cache=d['cache']
        try:patch={'result':query_provider(d['shipment']),'checked_at':datetime.now(timezone.utc).isoformat(),'error':None}
        except ValueError as e:patch={'error':str(e)} # Retain last successful trace on failure.
        saved=sb.table('asn_logistics_cache').update(patch).eq('key',cache['key']).eq('claim',claim).execute().data or []
        if not saved:raise ValueError('查询结果已更新，请重新打开查看')
        return jsonify(result(d['shipment'],saved[0],False))
    except Exception as e:return fail(e)

def register_routes(bp):
    bp.add_url_rule('/api/supplier/asn/<asn_id>/logistics','supplier_logistics_get',lambda asn_id:read_tracking(asn_id,True),methods=['GET'])
    bp.add_url_rule('/api/supplier/asn/<asn_id>/logistics','supplier_logistics_save',save_supplier,methods=['POST'])
    bp.add_url_rule('/api/erp/asn/<asn_id>/logistics','erp_logistics_get',read_tracking,methods=['GET'])
    bp.add_url_rule('/api/erp/asn/<asn_id>/logistics/refresh','erp_logistics_refresh',refresh_tracking,methods=['POST'])
