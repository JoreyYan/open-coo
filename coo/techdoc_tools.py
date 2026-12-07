"""Archive exact Feishu files under verified ERP product/BOM owners, with content read-back."""
from datetime import date
import hashlib
import os
from urllib.parse import urlsplit
import requests
import erp
import feishu


def inspect(args):
    """Resolve the product name and exact BOM subitem before exposing allowed types and revisions."""
    dossier=erp.dossier(args['product_code'])
    if dossier.get('success') is not True or dossier.get('code')!=args['product_code']:
        raise ValueError('ERP 未确认该产品料号')
    product=dossier.get('product') or {}
    if product.get('产品料号')!=args['product_code'] or not product.get('产品名称'):
        raise ValueError('ERP 产品身份不完整或不一致')
    name=product['产品名称']
    zb=args.get('zb_code')
    if zb and (dossier.get('bom',{}).get('match')!='exact' or dossier['bom'].get('matched_name')!=name):
        raise ValueError('产品与 BOM 未精确匹配，不能猜测子件归属')
    overview=erp.get('/api/erp/techdocs/overview',{'product':name},timeout=60)
    meta=erp.get('/api/erp/techdocs/meta',timeout=30)
    if overview.get('success') is not True or meta.get('success') is not True or overview.get('product')!=name:
        raise ValueError('ERP 未确认技术文档资料查询结果')
    if zb:
        matches=[s for s in overview.get('subitems',[]) if s.get('zb_code')==zb]
        if len(matches)!=1:
            raise ValueError('BOM 未唯一找到该 ZB 子件，请核对产品料号和子件编码')
        owner=matches[0]
        docs=owner.get('docs')
    else:
        owner={};docs=overview.get('product_docs')
    allowed=meta.get('doc_types_sub' if zb else 'doc_types_prod')
    if not isinstance(docs,list) or not isinstance(allowed,list):
        raise ValueError('ERP 未返回有效资料列表或文档类型')
    return {'product_code':args['product_code'],'product_name':name,'zb_code':zb,
            'owner_type':'subitem' if zb else 'product','owner_key':zb or name,
            'name':owner.get('name') or name,'category':owner.get('category'),
            'requirements':owner.get('requirements',overview.get('product_requirements',[])),
            'allowed_doc_types':allowed,'documents':docs}


def source(args,rows):
    """Select the full filename and source message, and retain the original bytes."""
    matches=[(row,file) for row in rows for file in row.get('files',[])
             if row.get('message_id')==args['source_message_id'] and file.get('file_name')==args['file_name']
             and file.get('file_key') and file.get('kind','file')=='file']
    if len(matches)!=1:
        raise ValueError('来源消息未唯一匹配完整文件名，请用 list_group_files 核对，不能换用其他文件')
    row,file=matches[0]
    limit=int(os.getenv('COO_ATTACHMENT_MAX_BYTES',str(50*1024*1024)))
    if limit<=0:raise ValueError('COO_ATTACHMENT_MAX_BYTES 必须是正整数')
    data,error=feishu.download(row['message_id'],file['file_key'],kind='file',max_bytes=limit)
    if not data:raise ValueError('飞书原文件下载失败：'+str(error))
    return data,hashlib.sha256(data).hexdigest()


def digest_of(url):
    """Hash only the configured ERP storage's public technical-document files, with a bounded read."""
    base=os.getenv('SUPABASE_URL','').rstrip('/')
    prefix=base+'/storage/v1/object/public/tech-docs/'
    if not base or not isinstance(url,str) or not url.startswith(prefix) or '..' in urlsplit(url).path.split('/'):
        return None
    limit=int(os.getenv('COO_ATTACHMENT_MAX_BYTES',str(50*1024*1024)))
    digest=hashlib.sha256();size=0
    with requests.get(url,timeout=90,stream=True,allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code!=200:raise ValueError('ERP 文件地址未直接返回文件')
        for chunk in response.iter_content(65536):
            size+=len(chunk)
            if size>limit:raise ValueError('ERP 文件超过核对大小上限')
            digest.update(chunk)
    return digest.hexdigest()


def confirmed(current,args,digest):
    """A confirmed receipt requires the exact owner/type/revision/title and original file content."""
    matches=[d for d in current['documents'] if d.get('owner_type')==current['owner_type']
             and d.get('owner_key')==current['owner_key'] and d.get('doc_type')==args['doc_type']
             and d.get('title')==args['file_name'] and (d.get('rev') or '')==(args.get('rev') or '').strip()
             and d.get('status')=='有效' and d.get('id') and d.get('file_url')]
    verified=[d for d in matches if digest_of(d['file_url'])==digest]
    if len(verified)!=1:return None
    return {'state':'confirmed','verified':True,'product_code':args['product_code'],'zb_code':args.get('zb_code'),
            'file_name':args['file_name'],'source_message_id':args['source_message_id'],'doc_type':args['doc_type'],
            'rev':(args.get('rev') or '').strip(),'sha256':digest,'document':verified[0],'synced_approval':False}


def read(args,rows=None):
    """Optionally compare a specific source file to the effective ERP document, without changing either."""
    current=inspect(args)
    if args.get('doc_type'):
        current['documents']=[doc for doc in current['documents'] if doc.get('doc_type')==args['doc_type']]
    if args.get('file_name') or args.get('source_message_id'):
        if not all(args.get(key) for key in ('file_name','source_message_id','doc_type')):
            raise ValueError('核对原文件须同时提供 file_name、source_message_id 和 doc_type')
        _data,digest=source(args,rows or [])
        current['verification']=confirmed(current,args,digest)
    return current


def attach(args,rows,by):
    """Upload through ERP only; revisions require explicit change details and approval sync stays disabled."""
    storage=urlsplit(os.getenv('SUPABASE_URL',''))
    if not storage.hostname or storage.username or storage.password or (storage.scheme!='https' and not (
            storage.scheme=='http' and storage.hostname=='127.0.0.1')):
        raise ValueError('缺少有效的 ERP 文件核对地址 SUPABASE_URL，归档尚未提交')
    current=inspect(args)
    if args['doc_type'] not in current['allowed_doc_types']:
        raise ValueError('该归属不支持此文档类型，请使用 get_technical_documents 返回的类型')
    rev=(args.get('rev') or '').strip();note=(args.get('note') or '').strip()
    report_date=(args.get('report_date') or '').strip()
    if args['doc_type']=='綠料报告' and not report_date:
        raise ValueError('綠料报告必须提供真实报告日期')
    if report_date:date.fromisoformat(report_date)
    previous=[d for d in current['documents'] if d.get('status')=='有效' and d.get('doc_type')==args['doc_type']]
    same_title=any(d.get('title')==args['file_name'] and (d.get('rev') or '')==rev for d in previous)
    if previous and not same_title and (not rev or not note or any((d.get('rev') or '')==rev for d in previous)):
        raise ValueError('已有有效文档；替换必须提供不同的新 REV 和真实变更说明，不能猜测或覆盖')
    data,digest=source(args,rows)
    already=confirmed(current,args,digest)
    if already:return {**already,'already':True}
    if previous and (not rev or not note or any((d.get('rev') or '')==rev for d in previous)):
        raise ValueError('同名文件内容不同；替换必须提供不同的新 REV 和真实变更说明')
    fields={'owner_type':current['owner_type'],'owner_key':current['owner_key'],'doc_type':args['doc_type'],
            'title':args['file_name'],'rev':rev,'note':note,'uploaded_by':by,'sync_approval':'0'}
    if report_date:fields['report_date']=report_date
    try:
        result=erp.techdoc_upload(fields,args['file_name'],data)
        if result.get('success') is not True:
            raise RuntimeError('ERP 未确认归档：'+str(result.get('error') or 'missing receipt'))
    except Exception:
        verified=confirmed(inspect(args),args,digest)
        if verified:return verified
        raise
    verified=confirmed(inspect(args),args,digest)
    if not verified:raise RuntimeError('上传已提交但文件内容尚未核实，只能只读核对，不能自动重传')
    if (result.get('doc') or {}).get('id')!=verified['document']['id']:
        raise RuntimeError('ERP 写入回执与读回资料 ID 不一致，结果待核实')
    return verified
