"""Issued purchase prices, including authoritative legacy Feishu orders."""
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from flask import Blueprint, request, jsonify, Response
import requests
from po_prices import price, number, tax, pricing, amount, fingerprint, legacy_lines, legacy_patch
from po_qty import _text
from asn_reservation import read_rows
from ww_kitting_api import actor, _sb

po_prices_bp=Blueprint('po_prices',__name__)


def legacy_client(key=None):
    from supplier_portal_api import _feishu_token, _ERP_APP_TOKEN, _PURCHASE_TABLE
    token=_feishu_token()
    url=f'https://open.feishu.cn/open-apis/bitable/v1/apps/{_ERP_APP_TOKEN}/tables/{_PURCHASE_TABLE}'
    if key and not re.fullmatch(r'rec[A-Za-z0-9]+',key): raise ValueError('采购单标识无效')
    return token,url


def legacy_get(key):
    token,url=legacy_client(key)
    r=requests.get(url+'/records/'+key,headers={'Authorization':'Bearer '+token},timeout=30)
    r.raise_for_status();d=r.json()
    if d.get('code')!=0: raise RuntimeError('历史采购单读取失败')
    return d['data']['record']['fields']


def snapshot(source,key):
    if source=='legacy': return {'fields':legacy_get(key)}
    if source!='erp': raise ValueError('采购单来源无效')
    UUID(key)
    sb=_sb();heads=sb.table('erp_po').select('*').eq('id',key).execute().data or []
    if not heads: raise ValueError('采购单不存在')
    lines=sb.table('erp_po_item').select('*').eq('po_id',key).order('line_no').order('id').execute().data or []
    return {'header':heads[0],'lines':lines}


def rows_for(source,key,snap,materials=None):
    materials=materials or {};result=[]
    if source=='erp':
        h=snap['header'];lines=snap['lines'];cancelled=bool(h.get('cancelled'))
        common=dict(source=source,po_key=key,order_no=h.get('order_no'),supplier=h.get('supplier_name'),
            date=h.get('created_at'),currency=h.get('currency') or 'CNY',tax_rate=h.get('tax_rate') or '0',
            status=h.get('arrival_status') or '未到货',cancelled=cancelled)
        for l in lines:
            result.append({**common,'line_no':l['line_no'],'material':l.get('item_name'),
                'code':l.get('zb_code') or l.get('rd_code') or '', 'spec':l.get('model_spec') or '',
                'qty':l.get('qty'),'unit':l.get('unit'),'unit_price':l.get('unit_price'),'amount':l.get('amount')})
    else:
        f=snap['fields'];cancelled='[已取消' in _text(f.get('备注')) or _text(f.get('草单状态'))=='已驳回'
        common=dict(source=source,po_key=key,order_no=_text(f.get('订单号')),supplier=_text(f.get('供应商')),
            date=f.get('采购时间'),currency=_text(f.get('交易币种')) or 'CNY',tax_rate=_text(f.get('税率')) or '0',
            status=_text(f.get('是否到货')) or '未到货',cancelled=cancelled)
        try: lines=legacy_lines(f)
        except ValueError as e:
            return [{**common,'line_no':0,'material':_text(f.get('采购标的')),'code':'','spec':_text(f.get('型号规格')),
                     'qty':_text(f.get('数量')),'unit_price':_text(f.get('单价')),'unit':_text(f.get('单位')),
                     'editable':False,'error':str(e),'fingerprint':fingerprint(snap)}]
        for l in lines:
            mf=materials.get(l['material_record_id'],{})
            result.append({**common,'line_no':l['line_no'],'material':_text(mf.get('产品名称')) or l['name'],
                'code':_text(mf.get('物料编号')),'spec':l['spec'],'qty':l['qty'],
                'unit':_text(f.get('单位')),'unit_price':l['unit_price']})
    for r in result:
        r['fingerprint']=fingerprint(snap);r['editable']=not r['cancelled'];r.setdefault('amount',None)
        try:
            rate=tax(r['tax_rate'])
            if r['unit_price'] is not None and r['amount'] is None: r['amount']=amount(r['qty'],r['unit_price'],rate)
        except ValueError as e:r['editable']=False;r['error']=str(e)
    return result


def error_response(e):
    if isinstance(e,PermissionError): return jsonify(success=False,error=str(e)),401
    if isinstance(e,ValueError): return jsonify(success=False,error=str(e)),400
    code=getattr(e,'code','')
    if code in ('42P01','PGRST202','PGRST205'):
        return jsonify(success=False,error='改价功能尚未启用，请由负责人执行采购改价迁移及 po_price_tax.sql'),503
    if code=='P0001': return jsonify(success=False,error=getattr(e,'message','订单已变化，请刷新')),409
    return jsonify(success=False,error='采购单价操作失败，请刷新核对；如有待核对记录，请先核对结果'),503


@po_prices_bp.route('/api/erp/procurement/prices',methods=['GET'])
def list_prices():
    try:
        actor();sb=_sb()
        from supplier_portal_api import _list_records,_PURCHASE_TABLE,_MATERIAL_T
        token,_=legacy_client()
        materials={x['record_id']:x.get('fields',{}) for x in _list_records(_MATERIAL_T,token)}
        result=[]
        for p in _list_records(_PURCHASE_TABLE,token):
            if not _text(p.get('fields',{}).get('订单号')): continue
            result.extend(rows_for('legacy',p['record_id'],{'fields':p['fields']},materials))
        heads=read_rows(sb.table('erp_po').select('*'));lines=read_rows(sb.table('erp_po_item').select('*'))
        for h in heads:
            selected=sorted((l for l in lines if l['po_id']==h['id']),key=lambda l:(l['line_no'],l['id']))
            result.extend(rows_for('erp',h['id'],{'header':h,'lines':selected}))
        result.sort(key=lambda r:(r.get('order_no') or '',r['line_no']),reverse=True)
        return jsonify(success=True,items=result)
    except Exception as e:return error_response(e)


def finish(op,status,error=None):
    _sb().table('po_price_change').update({'status':status,'error':error,
        'finished_at':datetime.now(timezone.utc).isoformat()}).eq('id',op['id']).eq('status','pending').execute()


def marker(op):return '[单价修改:'+op['id']+']'


def reconcile(op):
    """Read only the authoritative record before resolving an uncertain remote write."""
    f=legacy_get(op['po_key'])
    patch=legacy_patch(op['snapshot']['fields'],op['line_no'],op['new_price'],op['snapshot'].get('pricing'))
    expected=legacy_lines({**op['snapshot']['fields'],**patch})
    actual=legacy_lines(f)
    same_prices=[number(r['unit_price']) for r in expected]==[number(r['unit_price']) for r in actual]
    same_tax=tax(f.get('税率'))==tax(patch.get('税率',op['snapshot']['fields'].get('税率')))
    if marker(op) in _text(f.get('备注')) and same_prices and same_tax:
        finish(op,'applied');return 'applied'
    if fingerprint({'fields':f})==fingerprint({'fields':op['snapshot']['fields']}):
        return 'unchanged'
    return 'pending'


def change_legacy(op):
    """Upload revised PDF first, then atomically change price and attachment in Feishu."""
    before=op['snapshot']['fields'];patch=legacy_patch(before,op['line_no'],op['new_price'],op['snapshot'].get('pricing'))
    token,url=legacy_client(op['po_key']);headers={'Authorization':'Bearer '+token}
    sending=False
    try:
        if fingerprint({'fields':legacy_get(op['po_key'])})!=fingerprint({'fields':before}):
            raise ValueError('订单已变化，请刷新后重新改价')
        meta=requests.get(url+'/fields',headers=headers,params={'page_size':500},timeout=30).json()
        if meta.get('code')!=0: raise RuntimeError('字段信息读取失败')
        types={x['field_name']:x['type'] for x in meta['data']['items']}
        if types.get('单价') not in (1,2): raise ValueError('原单单价字段不可直接编辑')
        write_price=patch['单价']
        if types['单价']==2:
            if ',' in write_price: raise ValueError('原单单价字段不能保存多行价格')
            write_price=float(write_price)
        fields={**before,**patch,'税率':float(tax(patch.get('税率',before.get('税率'))))}
        from generate_po_pdf_table import generate_po_pdf
        pdf=generate_po_pdf({'data':{'record':{'fields':fields}}},Path(__file__).resolve().parent,token)
        from supplier_portal_api import _ERP_APP_TOKEN
        upload=requests.post('https://open.feishu.cn/open-apis/drive/v1/medias/upload_all',headers=headers,
            data={'file_name':_text(before.get('订单号'))+'.pdf','parent_type':'bitable_file',
                  'parent_node':_ERP_APP_TOKEN,'size':str(len(pdf)),
                  'extra':json.dumps({'drive_route_token':_ERP_APP_TOKEN})},
            files={'file':('purchase-order.pdf',io.BytesIO(pdf),'application/pdf')},timeout=60)
        upload.raise_for_status();u=upload.json()
        if u.get('code')!=0: raise RuntimeError('新版采购单PDF上传失败')
        # Check again after PDF generation, which may take several seconds.
        if fingerprint({'fields':legacy_get(op['po_key'])})!=fingerprint({'fields':before}):
            raise ValueError('订单已变化，请刷新后重新改价')
        updates={'单价':write_price,'采购单':[{'file_token':u['data']['file_token']}],
                 '备注':(_text(before.get('备注'))+'\n'+marker(op)+' '+op['reason']).strip()}
        if '税率' in patch:
            if types.get('税率')==2:updates['税率']=patch['税率']
            elif types.get('税率')==1:updates['税率']=str(patch['税率'])
            elif tax(before.get('税率'))!=tax(patch['税率']):raise ValueError('历史单税率字段不可编辑，请先核对原单')
        if types.get('金额(含税)') in (1,2):
            if types['金额(含税)']==2 and ',' in patch['金额(含税)']:
                raise ValueError('原单金额字段不能保存多行金额，请先核对')
            updates['金额(含税)']=float(patch['金额(含税)']) if types['金额(含税)']==2 else patch['金额(含税)']
        sending=True
        response=requests.put(url+'/records/'+op['po_key'],headers=headers,json={'fields':updates},timeout=30)
        response.raise_for_status();data=response.json()
        if data.get('code')!=0:
            # A definitive business error means the atomic record update was rejected.
            sending=False;raise ValueError('原单更新失败，请核对字段权限')
        state=reconcile(op)
        if state!='applied':raise RuntimeError('保存结果待核对')
    except Exception as e:
        if not sending:finish(op,'failed',str(e)[:500])
        # Network uncertainty leaves a persistent pending record; never retry blindly.
        raise
    warning=None
    try:
        from po_sync import sync_one
        ok,_=sync_one(op['po_key'])
        if not ok:warning='原订单及PDF已更新，采购镜像同步待重试。'
    except Exception:warning='原订单及PDF已更新，采购镜像同步待重试。'
    return warning


@po_prices_bp.route('/api/erp/procurement/prices/change',methods=['POST'])
def change_price():
    try:
        by=actor();d=request.get_json() or {};op_id=str(UUID(str(d.get('request_id'))))
        source=d.get('source');key=str(d.get('po_key') or '');line=d.get('line_no')
        if type(line) is not int or line<1:raise ValueError('物料行号无效')
        entered=number(d.get('unit_price'));reason=str(d.get('reason') or '').strip()
        if not reason or len(reason)>500:raise ValueError('请填写修改原因（最多500字）')
        sb=_sb();previous=sb.table('po_price_change').select('*').eq('id',op_id).execute().data or []
        if previous:
            op=previous[0]
            info=pricing(entered,d.get('price_basis','net'),d.get('tax_rate',op['snapshot'].get('pricing',{}).get('tax_rate','0')))
            if (op['actor'],op['source'],op['po_key'],op['line_no'],number(op['new_price']),op['reason'])!=(by,source,key,line,number(info['net_price']),reason) or op['snapshot'].get('pricing')!=info:
                raise ValueError('重复请求内容不一致')
            if op['status']=='applied':return jsonify(success=True,warning='该修改已经保存，请刷新列表并点击新版PDF确认最新版本。')
            raise ValueError('该操作已有记录，请在修改记录中核对结果后重新编辑')
        if sb.table('po_header_change').select('id').eq('source',source).eq('po_key',key).eq('status','pending').execute().data:raise ValueError('采购主体修改待核对，请先核对')
        snap=snapshot(source,key)
        if d.get('fingerprint')!=fingerprint(snap):raise ValueError('订单已变化，请刷新列表后重新编辑')
        rows=rows_for(source,key,snap);selected=next((r for r in rows if r['line_no']==line),None)
        if not selected or not selected['editable']:raise ValueError('采购单已取消或数据不完整，不能修改')
        info=pricing(entered,d.get('price_basis','net'),d.get('tax_rate',selected['tax_rate']))
        new=number(info['net_price'])
        if selected['unit_price'] is not None and number(selected['unit_price'])==new and tax(selected['tax_rate'])==tax(info['tax_rate']):raise ValueError('单价和税率均未改变')
        if source=='legacy':legacy_patch(snap['fields'],line,new,info)
        snap={**snap,'pricing':info}
        op=sb.rpc('apply_po_price_change_v2',{'p_id':op_id,'p_source':source,'p_po':key,'p_line':line,
            'p_price':str(new),'p_snapshot':snap,'p_actor':by,'p_reason':reason}).execute().data
        warning=None
        if source=='legacy':warning=change_legacy(op)
        else:
            try:
                from rd_purchase_api import build_po_pdf
                _,err=build_po_pdf(key,force=True)
                if err:warning='单价已保存，PDF生成失败，请点击新版PDF重试。'
            except Exception:warning='单价已保存，PDF生成失败，请点击新版PDF重试。'
        return jsonify(success=True,warning=warning)
    except Exception as e:return error_response(e)


@po_prices_bp.route('/api/erp/procurement/prices/history',methods=['GET'])
def price_history():
    try:
        actor();source=request.args.get('source');key=request.args.get('po_key','')
        rows=_sb().table('po_price_change').select('*').eq('source',source).eq('po_key',key).order('created_at',desc=True).limit(100).execute().data or []
        for r in rows:
            snap=r.pop('snapshot');lines=rows_for(r['source'],r['po_key'],snap)
            r['old_price']=next((l['unit_price'] for l in lines if l['line_no']==r['line_no']),None)
            r['pricing']=snap.get('pricing')
            r['old_tax_rate']=next((l['tax_rate'] for l in lines if l['line_no']==r['line_no']),None)
        return jsonify(success=True,items=rows)
    except Exception as e:return error_response(e)


@po_prices_bp.route('/api/erp/procurement/prices/reconcile/<op_id>',methods=['POST'])
def reconcile_price(op_id):
    try:
        actor();UUID(op_id)
        rows=_sb().table('po_price_change').select('*').eq('id',op_id).execute().data or []
        if not rows:raise ValueError('修改记录不存在')
        op=rows[0]
        if op['source']!='legacy' or op['status']!='pending':return jsonify(success=True,message='该记录无需核对')
        state=reconcile(op)
        if state=='unchanged':
            raise ValueError('原单当前仍为旧价格。为避免重复写入，请稍后核对；持续未完成时请联系管理员核对后台结果')
        if state=='pending':raise ValueError('订单内容已变化，无法自动判定，请联系管理员核对修改记录')
        from po_sync import sync_one
        sync_one(op['po_key'])
        return jsonify(success=True,message='已确认原订单及PDF修改成功')
    except Exception as e:return error_response(e)


@po_prices_bp.route('/api/erp/procurement/prices/pdf',methods=['POST'])
def price_pdf():
    try:
        actor();d=request.get_json() or {};snap=snapshot(d.get('source'),d.get('po_key',''))
        if d.get('source')=='erp':
            from rd_purchase_api import build_po_pdf
            url,err=build_po_pdf(d['po_key'],force=True)
            if err:raise ValueError(err)
            return jsonify(success=True,url=url)
        from generate_po_pdf_table import generate_po_pdf
        token,_=legacy_client()
        fields={**snap['fields'],'税率':float(tax(snap['fields'].get('税率')))}
        pdf=generate_po_pdf({'data':{'record':{'fields':fields}}},Path(__file__).resolve().parent,token)
        return Response(pdf,mimetype='application/pdf')
    except Exception as e:return error_response(e)

from po_header_api import register_routes as register_header_routes
register_header_routes(po_prices_bp)
