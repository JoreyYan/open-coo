'use client'
import {useState} from 'react'
import {Button} from '@/components/ui/button'
import {Input} from '@/components/ui/input'
import {Dialog,DialogContent,DialogHeader,DialogTitle} from '@/components/ui/dialog'

const carriers:Record<string,string>={shunfeng:'顺丰速运',shunfengkuaiyun:'顺丰快运',zhongtong:'中通快递',yuantong:'圆通速递',shentong:'申通快递',yunda:'韵达快递',jd:'京东物流',ems:'EMS',youzhengguonei:'邮政快递包裹',debangwuliu:'德邦物流',debangkuaidi:'德邦快递',annengwuliu:'安能物流',kuayue:'跨越速运'}
type Info={shipment:{carrier:string;tracking_no:string;phone?:string;revision:number;transport_type?:'express'|'other';transport_note?:string};editable:boolean;result?:{state:string;events:{time:string;context:string}[]};checked_at?:string;next_query_at?:string;error_message?:string;cached?:boolean}
type Props={id:string;number:string;supplier?:boolean;ship?:boolean;request:(path:string,body?:Record<string,unknown>)=>Promise<any>;onSaved?:()=>void|Promise<void>}
const date=(s?:string)=>s?new Date(s).toLocaleString('zh-CN'):'尚未查询'
export default function AsnLogistics({id,number,supplier=false,ship=false,request,onSaved}:Props){
 const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[info,setInfo]=useState<Info|null>(null)
 const [carrier,setCarrier]=useState(''),[tracking,setTracking]=useState(''),[phone,setPhone]=useState(''),[revision,setRevision]=useState(0)
 const [transportType,setTransportType]=useState<'express'|'other'>('express'),[transportNote,setTransportNote]=useState('')
 const path=`/api/${supplier?'supplier':'erp'}/asn/${id}/logistics`
 async function call(url:string,body?:Record<string,unknown>){const d=await request(url,body);if(!d.success)throw new Error(d.error||'操作失败');return d}
 async function show(){
  setOpen(true);setBusy(true);setError('');setInfo(null)
  try{const d:Info=await call(path);setInfo(d);setCarrier(d.shipment.carrier||'');setTracking(d.shipment.tracking_no||'');setPhone(d.shipment.phone||'');setRevision(d.shipment.revision||0);setTransportType(d.shipment.transport_type||'express');setTransportNote(d.shipment.transport_note||'')}
  catch(e){setError(e instanceof Error?e.message:'读取失败')}finally{setBusy(false)}
 }
 async function save(){
  setBusy(true);setError('')
  try{await call(ship?`/api/supplier/asn/${id}/ship`:path,{transport_type:transportType,transport_note:transportNote,carrier,tracking_no:tracking,phone,revision});setOpen(false);await onSaved?.()}
  catch(e){setError(e instanceof Error?e.message:'保存失败')}finally{setBusy(false)}
 }
 async function refresh(){
  setBusy(true);setError('')
  try{setInfo(await call(path+'/refresh',{}))}catch(e){setError(e instanceof Error?e.message:'查询失败')}finally{setBusy(false)}
 }
 const needsPhone=transportType==='express'&&['shunfeng','shunfengkuaiyun','zhongtong'].includes(carrier)
 const canSave=transportType==='other'?!!transportNote.trim():!!carrier&&!!tracking&&(!needsPhone||!!phone)
 return <><Button size="sm" variant="outline" onClick={show}>{ship?'填写物流并确认发货':supplier?'物流信息':'刷新物流 / 轨迹'}</Button>
 <Dialog open={open} onOpenChange={v=>{if(!busy)setOpen(v)}}><DialogContent className="max-w-xl max-h-[85vh] overflow-auto"><DialogHeader><DialogTitle>{number} · {ship?'确认发货':'物流信息'}</DialogTitle></DialogHeader>
 {error&&<p role="alert" className="text-sm text-red-600">{error}</p>}
 {busy&&<p className="text-sm text-slate-500">处理中…</p>}
 {info&&<>{supplier?<div className="space-y-3">
 <label className="block text-sm">运输方式
 <select className="mt-1 w-full h-10 rounded-md border border-slate-300 bg-white px-3 text-sm" value={transportType} disabled={busy||!info.editable} onChange={e=>setTransportType(e.target.value as 'express'|'other')}>
 <option value="express">快递 / 物流（快递100查询）</option><option value="other">其他物流 / 其他运输方式</option>
 </select></label>
 {transportType==='other'?<label className="block text-sm">运输方式说明（必填）<Input placeholder="如：供应商自送、专车送货、其他物流公司名称" value={transportNote} maxLength={200} disabled={busy||!info.editable} onChange={e=>setTransportNote(e.target.value)}/><span className="text-xs text-slate-500">填写承运方或运输方式；此选项不查询快递100轨迹。</span></label>:<>
 <label className="block text-sm">快递公司（必填）<Input list={`carriers-${id}`} placeholder="选择公司或输入快递100公司编码" value={carrier} disabled={busy||!info.editable} onChange={e=>setCarrier(e.target.value.trim().toLowerCase())}/><datalist id={`carriers-${id}`}>{Object.entries(carriers).map(([v,n])=><option key={v} value={v}>{n}</option>)}</datalist><span className="text-xs text-slate-500">{carriers[carrier]||'其他公司请使用快递100英文编码'}</span></label>
 <label className="block text-sm">快递单号（必填）<Input value={tracking} maxLength={32} disabled={busy||!info.editable} onChange={e=>setTracking(e.target.value.trim())}/></label>
 <label className="block text-sm">收件人或寄件人电话{needsPhone?'（必填）':'（选填）'}<Input value={phone} maxLength={20} disabled={busy||!info.editable} onChange={e=>setPhone(e.target.value.trim())}/></label>
 </>}
 {transportType==='express'&&<p className="text-xs text-slate-500">电话仅用于承运商验证；电商虚拟号码按承运商要求填写验证尾号。</p>}{ship&&<p className="text-xs text-slate-500">确认货物已交给物流后再提交。</p>}
 {info.editable&&<Button disabled={busy||!canSave} onClick={save}>{ship?'保存并确认已发货':'保存物流信息'}</Button>}
 </div>:<>{info.shipment.transport_type==='other'?<p className="text-sm text-slate-600">其他运输方式：{info.shipment.transport_note||'未填写说明'}</p>:<p className="text-sm">{carriers[info.shipment.carrier]||info.shipment.carrier||'未填写快递公司'} · {info.shipment.tracking_no||'未填写单号'}</p>}
 <Button onClick={refresh} disabled={busy||info.shipment.transport_type==='other'||!info.shipment.carrier||!info.shipment.tracking_no}>刷新物流</Button>
 {info.shipment.transport_type==='other'&&<p className="text-amber-700 text-sm">该预告使用其他运输方式，快递100不提供轨迹查询。</p>}
 {!info.shipment.carrier&&<p className="text-amber-700 text-sm">请供应商在门户的“物流信息”中补录快递公司和单号。</p>}</>}
 <p className="text-xs text-slate-500">最近成功查询：{date(info.checked_at)}{info.next_query_at&&<>；下次可向快递100查询：{date(info.next_query_at)}</>}。同一单号半小时内重复刷新显示缓存。</p>
 {info.error_message&&<p className="text-sm text-amber-700">{info.error_message}（以下如有轨迹，为最近成功查询结果）</p>}
 {info.result?<div className="space-y-3"><p className="font-semibold">物流状态：{info.result.state}</p>{info.result.events.length?info.result.events.map((x,i)=><div key={i} className="border-l-2 pl-3 text-sm"><div className="text-xs text-slate-500">{x.time}</div><p>{x.context}</p></div>):<p>暂无运输轨迹</p>}</div>:<p className="text-sm text-slate-500">暂无查询结果</p>}
 <p className="text-xs text-slate-500">物流签收仅供跟踪，不会自动收货、送检或增加库存。</p>
 </>}
 </DialogContent></Dialog></>
}
