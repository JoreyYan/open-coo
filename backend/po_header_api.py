"""Issued order buyer/address edits with persistent audit and PDF regeneration."""
import site_config  # 本公司的部署配置(飞书表 ID 等),见 site_config.py
import io,json
from pathlib import Path
from uuid import UUID
import requests
from flask import request,jsonify
from po_prices_api import snapshot,legacy_client,legacy_get,fingerprint,actor,_sb,tax,_text

COMPANIES=[site_config.get('COMPANY_LEGAL_NAME'),site_config.get('COMPANY_PO_ENTITY')]

def identity(key):
    if key.startswith('order:'):
        number=key[6:].strip()
        if not number:raise ValueError('采购单号为空')
        from supplier_portal_api import _list_records,_PURCHASE_TABLE,_feishu_token
        matches=[r for r in _list_records(_PURCHASE_TABLE,_feishu_token())
                 if _text(r.get('fields',{}).get('订单号')).strip()==number]
        if len(matches)!=1:raise ValueError('采购单号未找到或存在多条记录，请联系管理员核对')
        return 'legacy',matches[0]['record_id']

    if key.startswith('erp:'):
        from rd_purchase_api import get_erp_po
        po,_=get_erp_po(key)
        if not po: raise ValueError('采购单不存在')
        return 'erp',str(po['id'])
    if key.startswith('rec'):return 'legacy',key
    UUID(key);return 'erp',key

def values(snap):
    if 'header' in snap:
        h=snap['header'];return h.get('buyer') or '',h.get('ship_addr') or ''
    f=snap['fields'];return _text(f.get('采购主体')),_text(f.get('收货地址'))

def mark(op,status):
    _sb().table('po_header_change').update({'status':status}).eq('id',op['id']).eq('status','pending').execute()

def reconcile(op):
    f=legacy_get(op['po_key'])
    if '[主体修改:'+op['id']+']' in _text(f.get('备注')) and values({'fields':f})==(op['buyer'],op['ship_addr']):
        mark(op,'applied');return True
    return False

def change_legacy(op):
    before=op['snapshot']['fields'];token,url=legacy_client(op['po_key']);headers={'Authorization':'Bearer '+token}
    sending=False
    try:
        fields={**before,'采购主体':op['buyer'],'收货地址':op['ship_addr'],'税率':float(tax(before.get('税率')))}
        from generate_po_pdf_table import generate_po_pdf
        pdf=generate_po_pdf({'data':{'record':{'fields':fields}}},Path(__file__).resolve().parent,token)
        from supplier_portal_api import _ERP_APP_TOKEN
        response=requests.post('https://open.feishu.cn/open-apis/drive/v1/medias/upload_all',headers=headers,
          data={'file_name':_text(before.get('订单号'))+'.pdf','parent_type':'bitable_file','parent_node':_ERP_APP_TOKEN,'size':str(len(pdf)), 'extra':json.dumps({'drive_route_token':_ERP_APP_TOKEN})},
          files={'file':('purchase-order.pdf',io.BytesIO(pdf),'application/pdf')},timeout=60)
        response.raise_for_status();u=response.json()
        if u.get('code')!=0:raise ValueError('PDF上传失败')
        if fingerprint({'fields':legacy_get(op['po_key'])})!=fingerprint(op['snapshot']):raise ValueError('订单已变化，请重新打开')
        updates={'采购主体':op['buyer'],'收货地址':op['ship_addr'],'采购单':[{'file_token':u['data']['file_token']}],
          '备注':(_text(before.get('备注'))+'\n[主体修改:'+op['id']+'] '+op['actor']+' '+op['reason']).strip()}
        sending=True
        response=requests.put(url+'/records/'+op['po_key'],headers=headers,json={'fields':updates},timeout=30)
        response.raise_for_status()
        if response.json().get('code')!=0:
            sending=False;raise ValueError('原单更新失败，请核对字段权限')
        if not reconcile(op):raise RuntimeError('结果待核对')
    except Exception:
        if not sending:mark(op,'failed')
        raise

def register_routes(bp):
    @bp.route('/api/erp/procurement/header/reconcile',methods=['POST'])
    def reconcile_header():
        try:
            actor();op_id=str(UUID(str((request.get_json() or {}).get('id'))))
            rows=_sb().table('po_header_change').select('*').eq('id',op_id).execute().data or []
            if not rows:raise ValueError('修改记录不存在')
            op=rows[0]
            if op['status']=='pending':
                if op['source']!='legacy' or not reconcile(op):raise ValueError('结果尚不能确认，请稍后核对；持续未完成请联系管理员')
            if op['source']=='legacy' and op['status']!='failed':
                from po_sync import sync_one
                if not sync_one(op['po_key'])[0]:raise ValueError('原单已更新，镜像同步失败，请重试核对')
            return jsonify(success=True)
        except PermissionError as e:return jsonify(success=False,error=str(e)),401
        except ValueError as e:return jsonify(success=False,error=str(e)),400
        except Exception:return jsonify(success=False,error='核对失败，请稍后重试'),503

    @bp.route('/api/erp/procurement/header',methods=['GET','POST'])
    def header():
        try:
            by=actor();d=request.args if request.method=='GET' else (request.get_json() or {})
            source,key=identity(str(d.get('key') or ''));snap=snapshot(source,key)
            if request.method=='GET':
                history=_sb().table('po_header_change').select('id,buyer,ship_addr,actor,reason,status,created_at,snapshot').eq('source',source).eq('po_key',key).order('created_at',desc=True).limit(50).execute().data or []
                for op in history:
                    op['old_buyer'],op['old_address']=values(op.pop('snapshot'))
                buyer,address=values(snap)
                return jsonify(success=True,buyer=buyer,address=address,fingerprint=fingerprint(snap),history=history,companies=COMPANIES)
            buyer=str(d.get('buyer') or '').strip();address=str(d.get('address') or '').strip();reason=str(d.get('reason') or '').strip()
            if buyer not in COMPANIES or not address or len(address)>500 or not reason or len(reason)>500:raise ValueError('请选择采购主体，填写地址与修改原因（最多500字）')
            from generate_po_pdf_table import pick_company_seal
            seal=pick_company_seal(buyer,Path(__file__).resolve().parent)
            if not seal.exists() or (buyer.startswith('苏州') and not seal.name.startswith('苏州')) or (buyer.startswith('陕西') and seal.name!='业务专用章.png'):
                raise ValueError('该采购主体的印章文件未配置，请联系管理员')
            op_id=str(UUID(str(d.get('request_id'))))
            old=_sb().table('po_header_change').select('*').eq('id',op_id).execute().data or []
            if old:
                op=old[0]
                if (op['source'],op['po_key'],op['buyer'],op['ship_addr'],op['actor'],op['reason'])!=(source,key,buyer,address,by,reason):raise ValueError('重复请求内容不一致')
                if op['status']=='pending' and source=='legacy':reconcile(op)
                raise ValueError('操作已有记录，请重新打开查看修改记录；不要重复提交')
            if fingerprint(snap)!=d.get('fingerprint'):raise ValueError('订单已变化，请关闭后重新打开')
            if values(snap)==(buyer,address):raise ValueError('主体与地址均未改变')
            f=snap.get('fields',{})
            if snap.get('header',{}).get('cancelled') or '[已取消' in _text(f.get('备注')) or _text(f.get('草单状态'))=='已驳回':raise ValueError('已取消订单不能修改')
            op=_sb().rpc('apply_po_header_change',{'p_id':op_id,'p_source':source,'p_po':key,'p_snapshot':snap,'p_buyer':buyer,'p_addr':address,'p_actor':by,'p_reason':reason}).execute().data
            warning=None
            if source=='legacy':
                change_legacy(op)
                try:
                    from po_sync import sync_one
                    if not sync_one(key)[0]:warning='原单及PDF已更新，镜像同步待重试'
                except Exception:warning='原单及PDF已更新，镜像同步待重试'
            else:
                from rd_purchase_api import build_po_pdf
                try:
                    _,err=build_po_pdf(key,force=True)
                    if err:warning='主体已保存，PDF生成失败，请在单价列表点击新版PDF重试'
                except Exception:warning='主体已保存，PDF生成失败，请在单价列表点击新版PDF重试'
            return jsonify(success=True,warning=warning)
        except PermissionError as e:return jsonify(success=False,error=str(e)),401
        except ValueError as e:return jsonify(success=False,error=str(e)),400
        except Exception as e:
            if getattr(e,'code','') in ('42P01','PGRST202','PGRST205'):msg='请先执行 po_header_change.sql 启用功能'
            elif getattr(e,'code','')=='P0001':msg=getattr(e,'message','订单已变化')
            else:msg='操作未完成，请重新打开查看修改记录；待核对时不要重复保存'
            return jsonify(success=False,error=msg),409
