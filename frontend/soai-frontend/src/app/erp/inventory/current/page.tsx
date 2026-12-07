'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, RefreshCw, Search, Loader2, ChevronRight, ChevronDown, Package, Boxes, Warehouse, Download } from 'lucide-react'

interface Outbound {
  out_no: string
  out_date_ms: number | null
  qty: number
  purpose: string
  party: string
}
interface Batch {
  batch_record_id: string
  batch_code: string
  order_no: string
  supplier: string
  receive_date_ms: number | null
  qty_in: number
  qty_out: number
  qty_stock: number
  outbounds: Outbound[]
}
interface StockLoc { location: string; qty: number }
interface MaterialGroup {
  material: string
  material_record_id: string
  total_in: number
  total_out: number
  total_stock: number
  stock_prod?: number
  stock_rnd?: number
  scrap_out?: number
  batch_count: number
  batches: Batch[]
  locations?: StockLoc[]
}
interface Summary {
  material_count: number
  in_stock_material_count: number
  batch_count: number
  total_stock: number
  stock_prod?: number
  stock_rnd?: number
  scrap_out?: number
}

function fmtDate(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}
function fmtNum(n: number | null | undefined) {
  const v = Number(n || 0)
  if (Number.isInteger(v)) return v.toLocaleString()
  return v.toLocaleString(undefined, { maximumFractionDigits: 3 })
}

export default function CurrentInventoryPage() {
  const [materials, setMaterials] = useState<MaterialGroup[]>([])
  const [summary, setSummary] = useState<Summary | null>(null)
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [onlyInStock, setOnlyInStock] = useState(true)
  const [openMat, setOpenMat] = useState<Set<string>>(new Set())
  const [openBatch, setOpenBatch] = useState<Set<string>>(new Set())
  // 库位分配编辑
  const [locTarget, setLocTarget] = useState<MaterialGroup | null>(null)
  const [locRows, setLocRows] = useState<{ location: string; qty: string }[]>([])
  const [locSaving, setLocSaving] = useState(false)
  const [locErr, setLocErr] = useState('')

  function openLocEdit(m: MaterialGroup) {
    setLocTarget(m)
    setLocErr('')
    const cur = (m.locations || []).map(l => ({ location: l.location, qty: String(l.qty) }))
    setLocRows(cur.length ? cur : [{ location: '', qty: String(m.total_stock || '') }])
  }

  async function saveLoc() {
    if (!locTarget) return
    for (const r of locRows) {
      const loc = r.location.trim().toUpperCase()
      if (!loc && !(parseFloat(r.qty) > 0)) continue
      if (!/^[A-Z]-\d+-\d+$/.test(loc)) { setLocErr(`库位「${r.location}」格式不对,应为 区-层-位,如 A-1-1`); return }
    }
    setLocSaving(true); setLocErr('')
    try {
      const d = await fetch('/api/erp/inventory/location/set', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          material_key: matKey(locTarget),
          allocations: locRows.map(r => ({ location: r.location.trim().toUpperCase(), qty: parseFloat(r.qty) || 0 })),
        }),
      }).then(r => r.json())
      if (!d.success) { setLocErr(d.error || '保存失败'); return }
      setMaterials(ms => ms.map(m => matKey(m) === matKey(locTarget) ? { ...m, locations: d.locations } : m))
      setLocTarget(null)
    } catch (e: any) { setLocErr(e?.message || '网络错误') } finally { setLocSaving(false) }
  }

  async function fetchData() {
    setLoading(true)
    try {
      const r = await fetch('/api/erp/inventory/current').then(r => r.json())
      if (r.success) {
        setMaterials(r.materials || [])
        setSummary(r.summary || null)
      }
    } finally {
      setLoading(false)
    }
  }
  useEffect(() => { fetchData() }, [])

  const matKey = (m: MaterialGroup) => m.material_record_id || m.material

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return materials.filter(m => {
      if (onlyInStock && m.total_stock <= 0) return false
      if (!q) return true
      return m.material.toLowerCase().includes(q) ||
        m.batches.some(b =>
          b.batch_code.toLowerCase().includes(q) ||
          (b.order_no || '').toLowerCase().includes(q) ||
          (b.supplier || '').toLowerCase().includes(q)
        )
    })
  }, [materials, query, onlyInStock])

  function exportCsv() {
    const header = ['物料', '物料现有库存', '库位', '库存编码', '入库日期', '入库数量', '出库数量', '在库数量', '供应商', '采购单', '出库去向']
    const rows: (string | number)[][] = [header]
    for (const m of filtered) {
      const locStr = (m.locations || []).map(l => `${l.location}x${l.qty}`).join(' / ')
      for (const b of m.batches) {
        const out = (b.outbounds || []).map(o => `${o.out_no || '?'}:${o.qty}`).join(' / ')
        rows.push([m.material, m.total_stock, locStr, b.batch_code || '', fmtDate(b.receive_date_ms),
          b.qty_in, b.qty_out, b.qty_stock, b.supplier || '', b.order_no || '', out])
      }
    }
    const csv = rows.map(r => r.map(c => {
      const s = String(c ?? '')
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
    }).join(',')).join('\r\n')
    const BOM = String.fromCharCode(0xFEFF)
    const blob = new Blob([BOM + csv], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    const t = new Date()
    const ymd = `${t.getFullYear()}${String(t.getMonth() + 1).padStart(2, '0')}${String(t.getDate()).padStart(2, '0')}`
    a.href = url; a.download = `实时库存_${ymd}.csv`; a.click()
    URL.revokeObjectURL(url)
  }

  function toggleMat(k: string) {
    setOpenMat(prev => { const n = new Set(prev); n.has(k) ? n.delete(k) : n.add(k); return n })
  }
  function toggleBatch(k: string) {
    setOpenBatch(prev => { const n = new Set(prev); n.has(k) ? n.delete(k) : n.add(k); return n })
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-6xl mx-auto space-y-6">
        {/* header */}
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900">实时库存</h1>
              <p className="text-sm text-slate-500">按物料汇总在库数量 · 下钻入库批次 · 连出库明细（数据实时同步飞书仓库表）</p>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={fetchData} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </Button>
            <Link href="/erp/inventory/analysis"><Button variant="outline" size="sm">历史回溯</Button></Link>
          </div>
        </div>

        {/* summary tiles */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <Card><CardContent className="p-4 flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-emerald-50 flex items-center justify-center"><Warehouse className="h-5 w-5 text-emerald-600" /></div>
            <div>
              <div className="text-xs text-slate-500">在库总量</div>
              <div className="text-xl font-bold text-emerald-700">{fmtNum(summary?.total_stock)}</div>
              {(summary?.stock_rnd ?? 0) > 0 && (
                <div className="text-[10px] text-violet-600">含研发 {fmtNum(summary?.stock_rnd)}</div>
              )}
              {(summary?.scrap_out ?? 0) > 0 && (
                <div className="text-[10px] text-red-500">累计报废 {fmtNum(summary?.scrap_out)}</div>
              )}
            </div>
          </CardContent></Card>
          <Card><CardContent className="p-4 flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-blue-50 flex items-center justify-center"><Package className="h-5 w-5 text-blue-600" /></div>
            <div><div className="text-xs text-slate-500">有货物料</div><div className="text-xl font-bold text-slate-800">{summary?.in_stock_material_count ?? 0}</div></div>
          </CardContent></Card>
          <Card><CardContent className="p-4 flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-slate-100 flex items-center justify-center"><Boxes className="h-5 w-5 text-slate-600" /></div>
            <div><div className="text-xs text-slate-500">物料种类</div><div className="text-xl font-bold text-slate-800">{summary?.material_count ?? 0}</div></div>
          </CardContent></Card>
          <Card><CardContent className="p-4 flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-slate-100 flex items-center justify-center"><Boxes className="h-5 w-5 text-slate-600" /></div>
            <div><div className="text-xs text-slate-500">在库批次</div><div className="text-xl font-bold text-slate-800">{summary?.batch_count ?? 0}</div></div>
          </CardContent></Card>
        </div>

        {/* search + controls */}
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[220px] max-w-md">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input placeholder="搜索 物料 / 库存编码 / 采购单 / 供应商" value={query}
              onChange={e => setQuery(e.target.value)} className="pl-9" />
          </div>
          <Button
            variant={onlyInStock ? 'default' : 'outline'} size="sm"
            className={onlyInStock ? 'bg-emerald-600 hover:bg-emerald-700' : ''}
            onClick={() => setOnlyInStock(v => !v)}>
            {onlyInStock ? '只看有货 ✓' : '只看有货'}
          </Button>
          <Button variant="outline" size="sm" onClick={exportCsv} disabled={filtered.length === 0}>
            <Download className="h-4 w-4 mr-1" /> 导出
          </Button>
          <span className="text-xs text-slate-400 ml-auto">显示 {filtered.length} / {materials.length} 种物料</span>
        </div>

        {/* table */}
        <Card>
          <CardContent className="p-0">
            {loading ? (
              <div className="py-16 text-center text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto mb-2" />加载中…</div>
            ) : filtered.length === 0 ? (
              <div className="py-16 text-center text-slate-400">{materials.length === 0 ? '暂无库存数据' : '无匹配结果'}</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-slate-100 text-slate-600">
                    <tr>
                      <th className="text-left px-4 py-3 font-medium">物料</th>
                      <th className="text-center px-3 py-3 font-medium w-20">批次</th>
                      <th className="text-right px-3 py-3 font-medium w-28">累计入库</th>
                      <th className="text-right px-3 py-3 font-medium w-28">累计出库</th>
                      <th className="text-right px-4 py-3 font-medium w-32">现有库存</th>
                      <th className="text-left px-3 py-3 font-medium w-44">库位</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map(m => {
                      const k = matKey(m)
                      const isOpen = openMat.has(k)
                      return (
                        <FragmentMaterial
                          key={k}
                          m={m} k={k} isOpen={isOpen}
                          openBatch={openBatch}
                          onToggleMat={() => toggleMat(k)}
                          onToggleBatch={toggleBatch}
                          onEditLoc={() => openLocEdit(m)}
                        />
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* 库位分配编辑 */}
      <Dialog open={!!locTarget} onOpenChange={o => !o && setLocTarget(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>库位分配 · {locTarget?.material}</DialogTitle></DialogHeader>
          <div className="space-y-2 text-sm">
            <p className="text-xs text-slate-500">
              库位编码 <b className="font-mono">区-层-位</b>(如 A-1-1 = A区 1层 1位)。现有库存 <b className="font-mono">{fmtNum(locTarget?.total_stock)}</b>,可拆到多个库位。
            </p>
            {locRows.map((r, i) => (
              <div key={i} className="flex items-center gap-2">
                <Input value={r.location} placeholder="A-1-1"
                  onChange={e => setLocRows(rs => rs.map((x, j) => j === i ? { ...x, location: e.target.value } : x))}
                  className="h-9 font-mono flex-1" />
                <Input type="number" value={r.qty} placeholder="数量" min="0"
                  onChange={e => setLocRows(rs => rs.map((x, j) => j === i ? { ...x, qty: e.target.value } : x))}
                  className="h-9 w-28 text-right font-mono" />
                <button onClick={() => setLocRows(rs => rs.filter((_, j) => j !== i))}
                  className="text-slate-300 hover:text-red-500 text-lg leading-none">×</button>
              </div>
            ))}
            <button onClick={() => setLocRows(rs => [...rs, { location: '', qty: '' }])}
              className="text-xs text-indigo-600 hover:underline">+ 加一个库位</button>
            <div className="text-xs text-slate-500">
              已分配合计 <b className="font-mono">{fmtNum(locRows.reduce((s, r) => s + (parseFloat(r.qty) || 0), 0))}</b>
              {locTarget && Math.abs(locRows.reduce((s, r) => s + (parseFloat(r.qty) || 0), 0) - locTarget.total_stock) > 1e-6 &&
                <span className="text-amber-600 ml-2">⚠ 与现有库存 {fmtNum(locTarget.total_stock)} 不一致(允许保存,仅提示)</span>}
            </div>
            {locErr && <div className="text-xs text-red-600">{locErr}</div>}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setLocTarget(null)}>取消</Button>
            <Button onClick={saveLoc} disabled={locSaving} className="bg-indigo-600 hover:bg-indigo-700">
              {locSaving ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : null}保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

function FragmentMaterial({ m, k, isOpen, openBatch, onToggleMat, onToggleBatch, onEditLoc }: {
  m: MaterialGroup; k: string; isOpen: boolean; openBatch: Set<string>
  onToggleMat: () => void; onToggleBatch: (k: string) => void; onEditLoc: () => void
}) {
  const stockColor = m.total_stock > 0 ? 'text-emerald-700' : 'text-slate-400'
  const locTotal = (m.locations || []).reduce((s, l) => s + l.qty, 0)
  const locMismatch = (m.locations || []).length > 0 && Math.abs(locTotal - m.total_stock) > 1e-6
  return (
    <>
      <tr className="border-t border-slate-100 hover:bg-slate-50 cursor-pointer" onClick={onToggleMat}>
        <td className="px-4 py-3">
          <div className="flex items-center gap-2">
            {isOpen ? <ChevronDown className="h-4 w-4 text-slate-400 shrink-0" /> : <ChevronRight className="h-4 w-4 text-slate-400 shrink-0" />}
            <span className="font-medium text-slate-800">{m.material}</span>
            {(m.stock_rnd ?? 0) > 0 && (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-violet-50 text-violet-700"
                title="研发样品采购入库的料,不计入物料规划量产可用量">研发 {fmtNum(m.stock_rnd)}</span>
            )}
            {(m.scrap_out ?? 0) > 0 && (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-red-50 text-red-600"
                title="用途=报废的出库累计,损耗率底数">报废 {fmtNum(m.scrap_out)}</span>
            )}
          </div>
        </td>
        <td className="text-center px-3 py-3 text-slate-500">{m.batch_count}</td>
        <td className="text-right px-3 py-3 font-mono text-slate-600">{fmtNum(m.total_in)}</td>
        <td className="text-right px-3 py-3 font-mono text-slate-600">{fmtNum(m.total_out)}</td>
        <td className={`text-right px-4 py-3 font-mono font-bold ${stockColor}`}>{fmtNum(m.total_stock)}</td>
        <td className="px-3 py-3" onClick={e => { e.stopPropagation(); onEditLoc() }}>
          <div className="flex flex-wrap gap-1 items-center cursor-pointer group" title="点击编辑库位分配">
            {(m.locations || []).length === 0
              ? <span className="text-[11px] text-slate-300 group-hover:text-indigo-500">+ 设置库位</span>
              : (m.locations || []).map(l => (
                <span key={l.location} className="text-[10px] px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 font-mono">
                  {l.location}×{fmtNum(l.qty)}
                </span>
              ))}
            {locMismatch && (
              <span className="text-[10px] text-amber-600" title={`库位分配合计 ${fmtNum(locTotal)} ≠ 现有库存 ${fmtNum(m.total_stock)}`}>⚠</span>
            )}
          </div>
        </td>
      </tr>
      {isOpen && (
        <tr className="bg-slate-50/60">
          <td colSpan={6} className="px-4 py-2">
            <div className="rounded-md border border-slate-200 overflow-hidden bg-white">
              <table className="w-full text-xs">
                <thead className="bg-slate-50 text-slate-500">
                  <tr>
                    <th className="text-left px-3 py-2 font-medium">库存编码</th>
                    <th className="text-left px-3 py-2 font-medium">入库日期</th>
                    <th className="text-right px-3 py-2 font-medium">入库</th>
                    <th className="text-right px-3 py-2 font-medium">出库</th>
                    <th className="text-right px-3 py-2 font-medium">在库</th>
                    <th className="text-left px-3 py-2 font-medium">供应商</th>
                    <th className="text-left px-3 py-2 font-medium">采购单</th>
                  </tr>
                </thead>
                <tbody>
                  {m.batches.map(b => {
                    const bOpen = openBatch.has(b.batch_record_id)
                    const hasOut = (b.outbounds || []).length > 0
                    return (
                      <FragmentBatch
                        key={b.batch_record_id}
                        b={b} bOpen={bOpen} hasOut={hasOut}
                        onToggle={() => onToggleBatch(b.batch_record_id)}
                      />
                    )
                  })}
                </tbody>
              </table>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

function FragmentBatch({ b, bOpen, hasOut, onToggle }: {
  b: Batch; bOpen: boolean; hasOut: boolean; onToggle: () => void
}) {
  return (
    <>
      <tr className={`border-t border-slate-100 ${hasOut ? 'cursor-pointer hover:bg-slate-50' : ''}`} onClick={hasOut ? onToggle : undefined}>
        <td className="px-3 py-2">
          <div className="flex items-center gap-1.5">
            {hasOut
              ? (bOpen ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />)
              : <span className="w-3.5" />}
            <span className="font-mono text-emerald-700">{b.batch_code || '—'}</span>
          </div>
        </td>
        <td className="px-3 py-2 text-slate-500">{fmtDate(b.receive_date_ms)}</td>
        <td className="text-right px-3 py-2 font-mono text-slate-600">{fmtNum(b.qty_in)}</td>
        <td className="text-right px-3 py-2 font-mono text-orange-600">{b.qty_out ? fmtNum(b.qty_out) : '—'}</td>
        <td className="text-right px-3 py-2 font-mono font-semibold text-slate-800">{fmtNum(b.qty_stock)}</td>
        <td className="px-3 py-2 text-slate-500">{b.supplier || '—'}</td>
        <td className="px-3 py-2 font-mono text-slate-500">{b.order_no || '—'}</td>
      </tr>
      {bOpen && hasOut && (
        <tr className="bg-orange-50/40">
          <td colSpan={7} className="px-3 py-2">
            <div className="pl-5">
              <div className="text-[11px] text-slate-400 mb-1">出库明细（{b.outbounds.length}）</div>
              <table className="w-full text-[11px]">
                <thead className="text-slate-400">
                  <tr>
                    <th className="text-left py-1 font-medium">出库单号</th>
                    <th className="text-left py-1 font-medium">出库日期</th>
                    <th className="text-right py-1 font-medium w-24">出库数量</th>
                    <th className="text-left py-1 font-medium pl-3">用途</th>
                    <th className="text-left py-1 font-medium">客户/供应商</th>
                  </tr>
                </thead>
                <tbody>
                  {b.outbounds.map((o, i) => (
                    <tr key={i} className="border-t border-orange-100/60">
                      <td className="py-1 font-mono text-slate-600">{o.out_no || '—'}</td>
                      <td className="py-1 text-slate-500">{fmtDate(o.out_date_ms)}</td>
                      <td className="py-1 text-right font-mono text-orange-700">{fmtNum(o.qty)}</td>
                      <td className="py-1 pl-3">{o.purpose ? <Badge variant="secondary" className="text-[10px]">{o.purpose}</Badge> : '—'}</td>
                      <td className="py-1 text-slate-500">{o.party || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}
