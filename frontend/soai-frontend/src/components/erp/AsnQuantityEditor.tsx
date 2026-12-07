'use client'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'

type Amendment = { total_pcs: number; boxes: number; packs_per_box: number; pcs_per_pack: number; quantity_revision: number; reason: string }
type Row = { id: string; asn_no: string; status: string; kind?: string; quantity_revision?: number;
  total_pcs: number; boxes: number; packs_per_box: number; pcs_per_pack: number }

export default function AsnQuantityEditor({ row, save, changed }: {
  row: Row; save: (body: Amendment) => Promise<void>; changed: () => Promise<void>
}) {
  const [open,setOpen] = useState(false)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [done,setDone] = useState(false)
  const [revision,setRevision] = useState(0)
  const [original,setOriginal] = useState(0)
  const [quantity,setQuantity] = useState('')
  const [boxes,setBoxes] = useState('')
  const [packs,setPacks] = useState('')
  const [pieces,setPieces] = useState('')
  const [reason,setReason] = useState('')
  const total = Number(quantity), count = Number(boxes), ppb = Number(packs), ppp = Number(pieces)
  const tail = total-(count-1)*ppb*ppp
  const valid = [total,count,ppb,ppp].every(n=>Number.isFinite(n)&&n>0&&n<=1e9)
    && Number.isInteger(count) && Number.isInteger(ppb) && tail>0 && tail<=ppb*ppp
  const eligible = ['已申报','已发货'].includes(row.status) && row.kind !== '返修回货'
  if (!eligible && !open) return null
  function start() {
    setQuantity(String(row.total_pcs));setBoxes(String(row.boxes));setPacks(String(row.packs_per_box));setPieces(String(row.pcs_per_pack))
    setOriginal(row.total_pcs);setRevision(row.quantity_revision || 0);setReason('');setError('');setDone(false);setOpen(true)
  }
  async function submit() {
    if (!valid || !reason.trim() || busy || done) return
    setBusy(true);setError('')
    try {
      await save({total_pcs:total,boxes:count,packs_per_box:ppb,pcs_per_pack:ppp,quantity_revision:revision,reason:reason.trim()})
      setDone(true)
      try { await changed() } catch { setError('已保存，但列表刷新失败，请关闭窗口后刷新页面。') }
    } catch(e) { setError(e instanceof Error?e.message:'保存失败，请刷新核对后重试') }
    finally { setBusy(false) }
  }
  return <>
    <Button size="sm" variant="outline" className="h-7 text-xs mr-1" onClick={start}>编辑数量</Button>
    <Dialog open={open} onOpenChange={v=>{if(!busy)setOpen(v)}}>
      <DialogContent className="max-w-lg whitespace-normal">
        <DialogHeader><DialogTitle>编辑申报数量 · {row.asn_no}</DialogTitle></DialogHeader>
        {done ? <>
          <p className="text-emerald-700">已保存数量 {total}，采购单占用已同步调整。</p>
          <p className="text-sm">请重新打印外箱标签，并核对检验报告中的数量。</p>
          {error && <p role="alert" className="text-red-600 text-sm">{error}</p>}
          <Button onClick={()=>setOpen(false)}>完成</Button>
        </> : <>
          <p className="text-sm text-slate-500">原申报 {original} pcs。仅未收货、未转 IQC 的采购申报可修改；保存后需要重新打印标签。</p>
          <div className="grid grid-cols-2 gap-3">
            <label className="text-sm">申报数量<Input type="number" min="0.001" step="0.001" value={quantity} disabled={busy} onChange={e=>{
              setQuantity(e.target.value)
              if (ppb>0 && ppp>0 && Number(e.target.value)>0) setBoxes(String(Math.ceil(Number(e.target.value)/(ppb*ppp))))
            }} /></label>
            <label className="text-sm">箱数<Input type="number" min="1" step="1" value={boxes} disabled={busy} onChange={e=>setBoxes(e.target.value)} /></label>
            <label className="text-sm">每箱包数<Input type="number" min="1" step="1" value={packs} disabled={busy} onChange={e=>setPacks(e.target.value)} /></label>
            <label className="text-sm">每包数量<Input type="number" min="0.001" step="0.001" value={pieces} disabled={busy} onChange={e=>setPieces(e.target.value)} /></label>
          </div>
          <p className={`text-sm ${valid?'text-slate-500':'text-red-600'}`}>{valid?`尾箱数量：${Number(tail.toFixed(3))} pcs`:'数量或装箱不匹配，请调整箱数和包装数量。'}</p>
          <label className="text-sm">修改原因（必填）<Input value={reason} maxLength={500} disabled={busy} onChange={e=>setReason(e.target.value)} /></label>
          {error && <p role="alert" className="text-red-600 text-sm">{error}</p>}
          <div className="flex justify-end gap-2"><Button variant="outline" disabled={busy} onClick={()=>setOpen(false)}>取消</Button>
            <Button disabled={busy||!valid||!reason.trim()} onClick={submit}>{busy?'正在保存…':'保存修改'}</Button></div>
        </>}
      </DialogContent>
    </Dialog>
  </>
}
