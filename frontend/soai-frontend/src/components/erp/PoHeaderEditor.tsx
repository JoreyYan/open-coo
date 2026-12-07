'use client'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useWwApi } from '@/lib/ww-kitting'

type Change={id:string;buyer:string;ship_addr:string;old_buyer:string;old_address:string;actor:string;reason:string;status:string;created_at:string}
export function PoHeaderEditor({orderKey,orderNo,onSaved}:{orderKey:string;orderNo:string;onSaved:()=>void}) {
 const {wwRequest}=useWwApi()
 const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[ready,setReady]=useState(false)
 const [buyer,setBuyer]=useState(''),[address,setAddress]=useState(''),[reason,setReason]=useState(''),[error,setError]=useState('')
 const [original,setOriginal]=useState(''),[fp,setFp]=useState(''),[requestId,setRequestId]=useState('')
 const [companies,setCompanies]=useState<string[]>([]),[history,setHistory]=useState<Change[]>([])
 async function load(){
  setOpen(true);setReady(false);setBusy(true);setError('');setReason('')
  try{const d=await wwRequest(`/api/erp/procurement/header?key=${encodeURIComponent(orderKey)}`)
   setBuyer(d.buyer);setAddress(d.address);setOriginal(`${d.buyer || '未填写'} / ${d.address || '未填写'}`)
   setFp(d.fingerprint);setHistory(d.history);setCompanies(d.companies);setRequestId(crypto.randomUUID());setReady(true)
  }catch(e){setError(e instanceof Error?e.message:'读取失败')}finally{setBusy(false)}
 }
 async function save(){
  setBusy(true);setError('')
  try{const d=await wwRequest('/api/erp/procurement/header',{key:orderKey,buyer,address,reason,fingerprint:fp,request_id:requestId})
   onSaved();await load();setError(d.warning || '已保存，订单记录及PDF已更新。')
  }catch(e){setError(e instanceof Error?e.message:'保存失败，请核对修改记录')}finally{setBusy(false)}
 }
 async function reconcile(id:string){
  setBusy(true);setError('')
  try{await wwRequest('/api/erp/procurement/header/reconcile',{id});await load();onSaved()}
  catch(e){setError(e instanceof Error?e.message:'核对失败')}finally{setBusy(false)}
 }
 return <><Button size="sm" variant="outline" onClick={load}>修改我司抬头</Button>
 <Dialog open={open} onOpenChange={v=>{if(!busy)setOpen(v)}}><DialogContent className="max-h-[90vh] overflow-y-auto"><DialogHeader><DialogTitle>修改我司抬头 · {orderNo}</DialogTitle></DialogHeader>
 <p className="text-sm text-slate-500">原值：{original}</p>
 <label>采购主体<select aria-label="采购主体" className="block w-full border rounded p-2" value={buyer} disabled={!ready||busy} onChange={e=>setBuyer(e.target.value)}><option value="">请选择</option>{companies.map(c=><option key={c}>{c}</option>)}</select></label>
 <label>收货地址<Input value={address} maxLength={500} disabled={!ready||busy} onChange={e=>setAddress(e.target.value)} /></label>
 <label>修改原因（必填）<Input value={reason} maxLength={500} disabled={!ready||busy} onChange={e=>setReason(e.target.value)} /></label>
 <p className="text-sm text-amber-700">保存后更新已下达采购单及PDF，印章随采购主体匹配。请将新版采购单交供应商确认；发票、付款记录不会自动更改。</p>
 {error&&<p role="status" className="text-sm text-red-600">{error}</p>}
 <Button disabled={!ready||busy||!buyer||!address.trim()||!reason.trim()||history.some(h=>h.status==='pending')} onClick={save}>{busy?'处理中…':'保存并更新PDF'}</Button>
 <h3 className="font-medium">修改记录</h3>{history.map(h=><div key={h.id} className="border rounded p-2 text-xs space-y-1"><p>{h.created_at} · {h.actor} · {h.status==='applied'?'已保存':h.status==='failed'?'失败':'待核对'}</p><p>{h.old_buyer} → {h.buyer}</p><p>{h.old_address} → {h.ship_addr}</p><p>原因：{h.reason}</p>{h.status==='pending'&&<Button size="sm" variant="outline" disabled={busy} onClick={()=>reconcile(h.id)}>核对结果</Button>}</div>)}</DialogContent></Dialog></>
}
