'use client'
import { useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { KittingData, PlanLine, useWwApi } from '@/lib/ww-kitting'

export default function WwKitting({ orderId, revoked, summary, statusKnown, changed }: {
  orderId: string; revoked: boolean; statusKnown: boolean; summary?: { confirmed: boolean; ready: boolean; has_plan: boolean }; changed: () => void
}) {
  const [open,setOpen]=useState(false)
  const { wwRequest } = useWwApi()
  const [data,setData]=useState<KittingData|null>(null)
  const [lines,setLines]=useState<PlanLine[]>([])
  const [options,setOptions]=useState<PlanLine[]>([])
  const [query,setQuery]=useState('')
  const [picked,setPicked]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [dirty,setDirty]=useState(false)
  const path=`/api/erp/ww/kitting/${orderId}`
  async function load() {
    setBusy(true);setError('')
    try {
      const [state,materials]=await Promise.all([wwRequest(path),wwRequest('/api/erp/ww/kitting/materials')])
      setData(state);setLines(state.plan);setOptions(materials.items);setDirty(false)
    } catch(e) {setData(null);setError(e instanceof Error?e.message:'读取失败')}
    finally {setBusy(false)}
  }
  async function save() {
    if (!data) return
    setBusy(true);setError('')
    try {
      await wwRequest(path,{revision:data.revision,items:lines})
      await load();changed()
    } catch(e) {setError(e instanceof Error?e.message:'保存失败')}
    finally {setBusy(false)}
  }
  async function confirm() {
    if (!data) return
    setBusy(true);setError('')
    try {
      await wwRequest(path+'/confirm',{revision:data.revision,fingerprint:data.fingerprint,mode:'manual'})
      await load();changed()
    } catch(e) {setError(e instanceof Error?e.message:'确认失败')}
    finally {setBusy(false)}
  }
  const matches=options.filter(o=>!lines.some(l=>l.material_record_id===o.material_record_id) &&
    `${o.material_no} ${o.name}`.toLowerCase().includes(query.trim().toLowerCase()))
  return <>
    <div className="space-y-2 min-w-32">
      <div className={`text-xs ${summary?.confirmed?'text-emerald-700':'text-slate-500'}`}>
        {!statusKnown?'状态待核对':summary?.confirmed?'已发料确认':summary?.ready?'已发齐，待确认':summary?.has_plan?'配料中':'未建配料计划'}
      </div>
      <Button size="sm" variant="outline" disabled={revoked} onClick={()=>{setOpen(true);setData(null);load()}}>配套物料 / 确认</Button>
    </div>
    <Dialog open={open} onOpenChange={value=>{if(!busy)setOpen(value)}}><DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
      <DialogHeader><DialogTitle>委外工单配套物料 {data?.order.ww_no}</DialogTitle></DialogHeader>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
      {busy && <p role="status" className="text-sm text-slate-500">正在读取或保存…</p>}
      {!data && !busy && <Button variant="outline" onClick={load}>重新读取</Button>}
      {data && <>
        {data.issuing && <p className="text-sm text-amber-700">该工单正在发料，请稍后刷新。持续显示时请联系管理员核对出库记录。</p>}
        <p className="text-sm text-slate-500">代工厂：{data.order.supplier_name}。保存配料计划后，可选择库存出库，也可直接人工确认已发料。</p>
        <div className="flex flex-wrap gap-2">
          <Input className="max-w-48" aria-label="搜索计划物料" placeholder="搜索物料名称或料号" value={query} onChange={e=>{setQuery(e.target.value);setPicked('')}} />
          <select aria-label="选择计划物料" className="max-w-80 border rounded p-2 text-sm" value={picked} onChange={e=>setPicked(e.target.value)}>
            <option value="">选择物料（含暂无库存的物料）</option>
            {matches.map(o=><option key={o.material_record_id} value={o.material_record_id}>{o.material_no} {o.name}</option>)}
          </select>
          <Button variant="outline" disabled={!picked||busy} onClick={()=>{const o=options.find(x=>x.material_record_id===picked);if(o){setLines([...lines,{...o,qty:1}]);setDirty(true);setPicked('')}}}>添加物料</Button>
        </div>
        <div className="overflow-x-auto"><table className="w-full text-sm"><thead><tr>
          {['物料 / 料号','应发数量','仓库已出库','未关联出库数量','操作'].map(h=><th key={h} className="text-left p-2">{h}</th>)}
        </tr></thead><tbody>{lines.map(line=>{
          const issued=data.progress.find(p=>p.material_record_id===line.material_record_id)?.issued_qty||0
          return <tr key={line.material_record_id} className="border-t">
            <td className="p-2">{line.name}<div className="text-xs text-slate-500">{line.material_no}</div></td>
            <td className="p-2"><Input aria-label={`应发数量 ${line.name}`} type="number" min="0.000001" step="any" value={line.qty||''} disabled={busy}
              onChange={e=>{setLines(lines.map(l=>l.material_record_id===line.material_record_id?{...l,qty:Number(e.target.value)}:l));setDirty(true)}} /></td>
            <td className="p-2">{issued}</td><td className="p-2">{Math.max(line.qty-issued,0)}</td>
            <td><Button variant="ghost" size="sm" disabled={busy||issued>0} onClick={()=>{setLines(lines.filter(l=>l.material_record_id!==line.material_record_id));setDirty(true)}}>移除</Button></td>
          </tr>})}</tbody></table></div>
        <div className="flex flex-wrap gap-2">
          <Button disabled={busy||data.issuing||!dirty||!lines.length||lines.some(l=>!Number.isFinite(l.qty)||l.qty<=0)} onClick={save}>保存配料计划</Button>
          {!busy && !dirty && !data.issuing && !data.shipments.some(s=>s.incomplete) && data.plan.length>0 && data.progress.some(p=>(p.remaining_qty||0)>0) && <Button asChild variant="outline"><Link href={`/erp/outbound/apply?ww_order_id=${encodeURIComponent(orderId)}`}>选择库存出库</Link></Button>}
          <Button variant="outline" disabled={busy||dirty} onClick={load}>刷新发料记录</Button>
          <Button disabled={busy||dirty||data.issuing||!data.plan.length||data.order.status==='作废'||data.confirmed} onClick={confirm}>{data.confirmed?'已发料确认':'确认已发料'}</Button>
        </div>
        {dirty && <p className="text-xs text-amber-700">请先保存计划再出库或确认。</p>}
        <p className="text-xs text-slate-500">可根据实际交付情况直接确认，无需先从仓库出库。人工确认仅记录发料状态，不生成出库单或增减我方、代工厂库存；表格数量仍按实际出库记录显示。</p>
        {data.confirmed && data.confirmation && <p className="text-sm text-emerald-700">{data.confirmation.mode==='manual'?'人工确认已发料':'已发料确认'} · 确认人：{data.confirmation.by} · {new Date(data.confirmation.at).toLocaleString('zh-CN')}</p>}
        <div className="space-y-2"><h3 className="font-medium">关联出库记录</h3>
          {!data.shipments.length && <p className="text-sm text-slate-500">暂无有效出库记录。</p>}
          {data.shipments.map(s=><div key={s.id} className="border rounded p-3 text-sm">
            <b>{s.order_no}</b>{s.incomplete&&<span className="ml-2 text-red-600">出库异常或明细不完整，请核对</span>}
            {s.lines.map(l=><div key={l.id}>{l.name||'物料'} · 批号 {l.batch_number||'未记录'} · 已发 {l.qty}</div>)}
          </div>)}
        </div>
      </>}
    </DialogContent></Dialog>
  </>
}
