'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Loader2, Plus, Trash2, Send, Download } from 'lucide-react'
import { getApiUrl } from '@/lib/api-config'

// 一张组合加工单(我们发给代工厂的采购单)的一行
interface PoOpt {
  po_source: 'feishu' | 'erp'
  po_ref: string
  po_no: string
  po_line_no: number
  supplier_name: string
  item_name: string
  zb_code: string
  qty: number
  service_project: string
  purpose: string
  arrival_status: string
  issued: number
}

interface WwRow {
  id: string
  ww_no: string
  gen: string
  qty: number
  status: string
  first_code: string
  last_code: string
  note: string | null
  created_by: string | null
  created_at: string
}

const INPUT = 'w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent'
const LABEL = 'block text-sm font-medium text-slate-700 mb-1'
const MAX_PER_BATCH = 9999

// 幂等键:一次提交一个。网络出错重点提交时沿用同一个,服务端就不会重复发代次
function newKey(): string {
  const c = typeof crypto !== 'undefined' ? crypto : undefined
  if (c && 'randomUUID' in c) return (c as Crypto & { randomUUID: () => string }).randomUUID()
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

const optKey = (o: PoOpt) => `${o.po_source}:${o.po_ref}:${o.po_line_no}`

export default function WwNewPage() {
  const [opts, setOpts] = useState<PoOpt[]>([])
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [po, setPo] = useState<PoOpt | null>(null)
  const [existing, setExisting] = useState<WwRow[]>([])
  const [lines, setLines] = useState<{ qty: string; note: string }[]>([{ qty: '', note: '' }])
  const [requestKey, setRequestKey] = useState(newKey)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [created, setCreated] = useState<WwRow[]>([])
  const [replayed, setReplayed] = useState(false)

  const loadOpts = () =>
    fetch(getApiUrl('/api/erp/ww/po-options')).then(r => r.json())
      .then(d => {
        if (d.success) setOpts(d.items || [])
        else setMsg('❌ ' + (d.error || '读取组合加工单失败'))
      })
      .catch(() => setMsg('❌ 读取组合加工单失败(网络)'))

  useEffect(() => { loadOpts() }, [])   // eslint-disable-line react-hooks/exhaustive-deps

  const loadExisting = (o: PoOpt) =>
    fetch(getApiUrl(`/api/erp/ww/list?po_no=${encodeURIComponent(o.po_no)}&po_line_no=${o.po_line_no}`))
      .then(r => r.json())
      .then(d => {
        if (d.success) setExisting(d.items || [])
        else { setExisting([]); if (d.need_sql) setMsg('❌ ' + d.error) }
      })
      .catch(() => setExisting([]))

  const hits = q.trim()
    ? opts.filter(o => {
        const k = q.trim().toLowerCase()
        return [o.po_no, o.supplier_name, o.item_name, o.zb_code, o.service_project]
          .some(v => (v || '').toLowerCase().includes(k))
      }).slice(0, 30)
    : opts.slice(0, 30)

  function pick(o: PoOpt) {
    setPo(o); setQ(''); setOpen(false)
    setCreated([]); setReplayed(false); setMsg('')
    loadExisting(o)
  }

  const issued = existing.filter(r => r.status !== '作废').reduce((s, r) => s + (r.qty || 0), 0)
  const planned = lines.reduce((s, l) => s + (parseInt(l.qty, 10) || 0), 0)
  const over = po ? issued + planned - po.qty : 0

  async function submit() {
    if (!po) { setMsg('❌ 先选组合加工单'); return }
    const bad = lines.findIndex(l => {
      const n = Number(l.qty)
      return !Number.isInteger(n) || n < 1 || n > MAX_PER_BATCH
    })
    if (bad >= 0) { setMsg(`❌ 第 ${bad + 1} 张委外单的数量要在 1 到 ${MAX_PER_BATCH} 之间`); return }
    let by = ''
    try { by = JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch {}
    if (!by) { setMsg('❌ 未登录'); return }
    setBusy(true); setMsg('')
    try {
      const d = await fetch(getApiUrl('/api/erp/ww/create'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          po_source: po.po_source, po_ref: po.po_ref, po_no: po.po_no, po_line_no: po.po_line_no,
          supplier_name: po.supplier_name, item_name: po.item_name, zb_code: po.zb_code,
          service_project: po.service_project, by, request_key: requestKey,
          lines: lines.map(l => ({ qty: Number(l.qty), note: l.note.trim() })),
        }),
      }).then(r => r.json())
      if (d.success) {
        setCreated(d.items || [])
        setReplayed(!!d.replayed)
        setLines([{ qty: '', note: '' }])
        setRequestKey(newKey())          // 这次提交已落定,下一次换新的幂等键
        loadExisting(po)
        loadOpts()
      } else {
        setMsg('❌ ' + (d.error || '开单失败'))
      }
    } catch {
      setMsg('❌ 网络错误。可以直接再点一次提交——同一次提交不会重复发号')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-3xl mx-auto space-y-4">
        <Card className="border-0 shadow-lg">
          <CardHeader className="pb-4">
            <CardTitle className="text-lg">开委外生成单</CardTitle>
            <p className="text-xs text-slate-400 mt-1">
              选一张发给代工厂的组合加工单,按生产批次拆成几张委外单。每张委外单是一批成品条码,
              系统自动分配一个代次(号码第 3、4 位),只增不减、永不重发。开完到「批次条码下载」按委外单下载镭射文件。
            </p>
          </CardHeader>
          <CardContent className="space-y-5">

            {/* 组合加工单 */}
            <div>
              <label className={LABEL}>组合加工单 <span className="text-red-500">*</span></label>
              <div className="relative">
                <input type="text"
                  className="w-full rounded-md border border-cyan-300 bg-cyan-50/40 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-cyan-500"
                  placeholder="🔍 搜:单号 / 代工厂 / 组合加工标的 / ZB / 项目"
                  value={q}
                  onChange={e => { setQ(e.target.value); setOpen(true) }}
                  onFocus={() => setOpen(true)}
                  onBlur={() => setTimeout(() => setOpen(false), 150)} />
                {open && hits.length > 0 && (
                  <div className="absolute z-30 mt-1 w-full max-h-80 overflow-y-auto bg-white border border-slate-200 rounded-md shadow-lg">
                    {hits.map(o => (
                      <button key={optKey(o)} type="button" onMouseDown={e => e.preventDefault()} onClick={() => pick(o)}
                        className="w-full text-left px-3 py-2 hover:bg-cyan-50 border-b border-slate-50 last:border-0">
                        <div className="flex items-center gap-2 text-sm">
                          <span className="font-mono text-xs text-slate-700">{o.po_no}</span>
                          <span className="font-medium text-slate-800 truncate">{o.item_name}</span>
                          <span className="ml-auto shrink-0 text-[11px] text-slate-400">{o.po_source === 'erp' ? 'ERP自建' : '飞书'}</span>
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5">
                          {[o.supplier_name, o.service_project && `项目 ${o.service_project}`, `数量 ${o.qty}`,
                            o.issued ? `已拆 ${o.issued}` : '', o.arrival_status].filter(Boolean).join(' · ')}
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </div>
              {po && (
                <div className="mt-2 rounded-md bg-slate-50 border border-slate-200 px-3 py-2 text-xs text-slate-600 space-y-0.5">
                  <div><span className="text-slate-400">单号</span> <span className="font-mono">{po.po_no}</span>
                    {po.po_line_no > 1 && <span className="text-slate-400"> 第 {po.po_line_no} 行</span>} · {po.supplier_name}</div>
                  <div><span className="text-slate-400">标的</span> {po.item_name}
                    {po.zb_code && <span className="font-mono"> ({po.zb_code})</span>}
                    {po.service_project && <span> · 项目 {po.service_project}</span>}</div>
                  <div>
                    <span className="text-slate-400">组合加工数量</span> {po.qty}
                    <span className="mx-2 text-slate-300">|</span>
                    <span className="text-slate-400">已拆委外</span> {issued}
                    <span className="mx-2 text-slate-300">|</span>
                    <span className="text-slate-400">本次</span> {planned}
                    {over > 0 && (
                      <span className="ml-2 text-amber-600">超出组合加工数量 {over},确认是否是备品</span>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* 这张组合加工单已拆的委外单 */}
            {po && existing.length > 0 && (
              <div>
                <div className="text-xs font-semibold text-slate-600 mb-1">这张组合加工单已拆的委外单</div>
                <div className="border rounded-md overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="bg-slate-50 text-slate-500">
                        <th className="text-left font-medium px-3 py-1.5">委外单号</th>
                        <th className="text-left font-medium px-3 py-1.5">数量</th>
                        <th className="text-left font-medium px-3 py-1.5">首号</th>
                        <th className="text-left font-medium px-3 py-1.5">末号</th>
                        <th className="text-left font-medium px-3 py-1.5">状态</th>
                      </tr>
                    </thead>
                    <tbody>
                      {existing.map(r => (
                        <tr key={r.id} className="border-t">
                          <td className="px-3 py-1.5 font-mono font-semibold">{r.ww_no}</td>
                          <td className="px-3 py-1.5">{r.qty}</td>
                          <td className="px-3 py-1.5 font-mono">{r.first_code}</td>
                          <td className="px-3 py-1.5 font-mono">{r.last_code}</td>
                          <td className="px-3 py-1.5">{r.status}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {/* 拆分 */}
            <div>
              <label className={LABEL}>拆成几张委外单 <span className="text-red-500">*</span>
                <span className="text-slate-400 font-normal ml-1">(每张一批,数量 1-{MAX_PER_BATCH})</span>
              </label>
              <div className="space-y-2">
                {lines.map((l, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <span className="w-14 shrink-0 text-xs text-slate-500">第 {i + 1} 张</span>
                    <input type="number" min={1} max={MAX_PER_BATCH} placeholder="数量"
                      className={INPUT + ' w-32'} value={l.qty}
                      onChange={e => setLines(p => p.map((x, j) => j === i ? { ...x, qty: e.target.value } : x))} />
                    <input placeholder="备注(可不填,如 第一批/加急)" className={INPUT} value={l.note}
                      onChange={e => setLines(p => p.map((x, j) => j === i ? { ...x, note: e.target.value } : x))} />
                    <button type="button" disabled={lines.length === 1}
                      onClick={() => setLines(p => p.filter((_, j) => j !== i))}
                      className="shrink-0 p-2 text-slate-400 hover:text-red-500 disabled:opacity-30" aria-label="删除这一张">
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                ))}
              </div>
              <Button type="button" variant="outline" size="sm" className="mt-2"
                onClick={() => setLines(p => [...p, { qty: '', note: '' }])}>
                <Plus className="h-4 w-4 mr-1" />再加一张
              </Button>
            </div>

            {msg && <div className="text-sm text-slate-600 bg-slate-50 rounded-md px-3 py-2">{msg}</div>}

            <div className="flex justify-end">
              <Button onClick={submit} disabled={busy || !po} className="bg-blue-600 hover:bg-blue-700">
                {busy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Send className="h-4 w-4 mr-1" />}
                开委外单并分配代次
              </Button>
            </div>
          </CardContent>
        </Card>

        {created.length > 0 && (
          <Card className="border-0 shadow-lg">
            <CardContent className="py-5 space-y-3">
              <div className="text-sm font-semibold text-emerald-700">
                {replayed ? '这次提交之前已经成功过,以下是当时开出的委外单(没有重复发号)' : `已开 ${created.length} 张委外单`}
              </div>
              <div className="border rounded-md overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="bg-slate-50 text-slate-500 text-xs">
                      <th className="text-left font-medium px-3 py-2">委外单号</th>
                      <th className="text-left font-medium px-3 py-2">数量</th>
                      <th className="text-left font-medium px-3 py-2">首号</th>
                      <th className="text-left font-medium px-3 py-2">末号</th>
                    </tr>
                  </thead>
                  <tbody>
                    {created.map(r => (
                      <tr key={r.id} className="border-t">
                        <td className="px-3 py-2 font-mono font-semibold">{r.ww_no}</td>
                        <td className="px-3 py-2">{r.qty}</td>
                        <td className="px-3 py-2 font-mono">{r.first_code}</td>
                        <td className="px-3 py-2 font-mono">{r.last_code}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Button asChild variant="outline">
                <Link href="/tools/batch-codes"><Download className="h-4 w-4 mr-1" />去批次条码下载</Link>
              </Button>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  )
}
