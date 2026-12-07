'use client'

import { useEffect, useState, useCallback, Fragment } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import {
  ArrowLeft, Loader2, RefreshCw, AlertTriangle, Plus, Minus,
  ChevronDown, ChevronRight, MapPin, X,
} from 'lucide-react'

/* ---------- 类型 ---------- */
interface MatOpt { material_key: string; material_name: string; zb_code: string; kind: string }
interface Loc { code: string; name: string | null; active: boolean; note: string | null }
interface StockItem {
  material_key: string; material_name: string; zb_code: string | null
  qty: number; qty_in: number; qty_out: number; amount: number
  last_date: string | null
  locations: { location: string; qty: number }[]
  sources: { source: string; qty: number }[]
}
interface Txn {
  txn_no: string; direction: 'in' | 'out'; txn_date: string
  material_name: string; material_key: string; zb_code: string | null
  qty: number; location: string; balance: number
  source?: string | null; disposal?: string | null
  ref_type?: string | null; ref_no?: string | null
  supplier?: string | null; customer?: string | null
  defect_desc?: string | null; operator?: string | null; note?: string | null
  unit_price?: number | null
}
interface Pending {
  iqc_no: string; asn_no: string | null; supplier: string | null
  material: string | null; material_code: string | null
  declared_qty: number; accepted_qty: number; rejected_qty: number; result: string | null
}
interface Options {
  materials: MatOpt[]; locations: Loc[]; suppliers: string[]
  in_sources: string[]; out_disposals: string[]
}

const qf = (n?: number | null) =>
  n === null || n === undefined ? '' : n.toLocaleString('zh-CN', { maximumFractionDigits: 3 })
const TH = 'px-2.5 py-2 font-medium text-slate-600 whitespace-nowrap'
const TD = 'px-2.5 py-1.5 border-b border-slate-100 whitespace-nowrap'
const NUM = 'text-right tabular-nums font-mono'
const INP = 'w-full border border-slate-300 rounded px-2 py-1.5 text-sm focus:outline-none focus:ring-1 focus:ring-teal-500'

interface RetNotice {
  id: string; return_no: string; supplier_name: string; supplier_text: string | null; out_no: string | null
  material: string; material_key: string; zb_code: string | null; declared_qty: number; boxes: number | null
  return_date: string; reason: string; return_to: string; status: string; tracking_no: string | null
}

type FormState = Record<string, string>

export default function NgStockPage() {
  const [tab, setTab] = useState<'stock' | 'txns' | 'pending'>('stock')
  const [stock, setStock] = useState<StockItem[]>([])
  const [summary, setSummary] = useState<{ material_count: number; total_qty: number; total_amount: number; txn_count: number } | null>(null)
  const [txns, setTxns] = useState<Txn[]>([])
  const [pending, setPending] = useState<Pending[]>([])
  const [pendingRets, setPendingRets] = useState<RetNotice[]>([])
  const [opts, setOpts] = useState<Options | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [open, setOpen] = useState<Set<string>>(new Set())
  const [form, setForm] = useState<{ dir: 'in' | 'out'; data: FormState } | null>(null)
  const [locOpen, setLocOpen] = useState(false)
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true); setErr('')
    try {
      const [s, t, p, o] = await Promise.all([
        fetch('/api/erp/ng/stock').then(r => r.json()),
        fetch('/api/erp/ng/txns').then(r => r.json()),
        fetch('/api/erp/ng/pending').then(r => r.json()),
        fetch('/api/erp/ng/options').then(r => r.json()),
      ])
      if (!s.success) throw new Error(s.error || '加载失败')
      setStock(s.items || []); setSummary(s.summary || null)
      setTxns(t.items || []); setPending(p.items || []); setPendingRets(p.returns || [])
      if (o.success) setOpts(o)
    } catch (e) { setErr(String(e instanceof Error ? e.message : e)) }
    finally { setLoading(false) }
  }, [])
  useEffect(() => { load() }, [load])

  const today = new Date().toISOString().slice(0, 10)

  function openForm(dir: 'in' | 'out', preset: FormState = {}) {
    setForm({ dir, data: { txn_date: today, location: opts?.locations?.[0]?.code || 'NG-A-1', ...preset } })
  }

  /* IQC 判退一键带入 */
  function fromIqc(p: Pending) {
    const m = opts?.materials?.find(x => x.material_name === p.material)
    openForm('in', {
      material_key: m?.material_key || `iqc:${p.iqc_no}`,
      material_name: p.material || '',
      zb_code: m?.zb_code || p.material_code || '',
      qty: String(p.rejected_qty),
      source: 'IQC判退', ref_type: 'iqc', ref_no: p.iqc_no,
      supplier: p.supplier || '',
      defect_desc: `IQC判退（${p.result || ''}）申报${qf(p.declared_qty)}/允收${qf(p.accepted_qty)}`,
    })
  }

  /* 代工厂退回预告一键带入:提交时后端按退回单号统一接收(直退原厂的会同时写退供应商出库) */
  function fromReturn(r: RetNotice) {
    openForm('in', {
      material_key: r.material_key || r.zb_code || r.material,
      material_name: r.material || '', zb_code: r.zb_code || '',
      qty: String(r.declared_qty), txn_date: r.return_date || today,
      source: '委外返回', ref_type: '委外退回', ref_no: r.return_no,
      supplier: r.supplier_text || r.supplier_name || '',
      defect_desc: r.reason || '',
      note: `退回预告 ${r.return_no}${r.boxes ? ` · ${r.boxes}箱` : ''} · 去向 ${r.return_to}`,
    })
  }

  async function submit() {
    if (!form) return
    setSaving(true); setErr('')
    try {
      const d = await fetch(`/api/erp/ng/${form.dir}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...form.data, qty: Number(form.data.qty || 0) }),
      }).then(r => r.json())
      if (!d.success) throw new Error(d.error || '提交失败')
      setForm(null); await load()
      if (d.warning) setErr(String(d.warning))
    } catch (e) { setErr(String(e instanceof Error ? e.message : e)) }
    finally { setSaving(false) }
  }

  const set = (k: string, v: string) => setForm(f => f ? { ...f, data: { ...f.data, [k]: v } } : f)

  /* 出库时:该物料现有的仓位与结存 */
  const outStock = form?.dir === 'out'
    ? stock.find(s => s.material_key === form.data.material_key) : undefined

  return (
    <div className="min-h-screen bg-slate-100 py-6 px-4">
      <div className="max-w-[1500px] mx-auto space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1 min-w-[280px]">
            <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
              <AlertTriangle className="h-5 w-5 text-amber-600" />不良品库存
            </h1>
            <p className="text-xs text-slate-500">独立记账、独立仓位 · <b className="text-amber-700">不进良品仓，不参与 MRP / 物料规划任何运算</b></p>
          </div>
          <Button size="sm" className="gap-1 bg-amber-600 hover:bg-amber-700" onClick={() => openForm('in')}>
            <Plus className="h-4 w-4" />不良入库
          </Button>
          <Button size="sm" variant="outline" className="gap-1" onClick={() => openForm('out')}>
            <Minus className="h-4 w-4" />不良出库
          </Button>
          <Button size="sm" variant="outline" className="gap-1" onClick={() => setLocOpen(true)}>
            <MapPin className="h-4 w-4" />仓位
          </Button>
          <Button onClick={load} size="sm" variant="outline" disabled={loading} className="gap-1">
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />刷新
          </Button>
        </div>

        {err && <div className="bg-red-50 border border-red-200 text-red-700 text-sm rounded px-3 py-2 flex items-start gap-2">
          <span className="flex-1">{err}</span>
          <button onClick={() => setErr('')}><X className="h-4 w-4" /></button>
        </div>}

        {summary && (
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            {[['在库不良物料', `${summary.material_count} 种`],
              ['不良总数量', qf(summary.total_qty)],
              ['不良金额', summary.total_amount ? `¥${summary.total_amount.toLocaleString('zh-CN', { minimumFractionDigits: 2 })}` : '—'],
              ['流水笔数', `${summary.txn_count} 笔`]].map(([k, v]) => (
              <div key={k} className="bg-white border border-slate-200 rounded-md px-3 py-2">
                <div className="text-xs text-slate-500">{k}</div>
                <div className="text-lg font-semibold font-mono text-slate-900">{v}</div>
              </div>
            ))}
          </div>
        )}

        <div className="flex gap-1 border-b border-slate-300">
          {([['stock', '不良库存'], ['txns', '出入库流水'],
             ['pending', `待入不良仓${(pending.length + pendingRets.length) ? ` (${pending.length + pendingRets.length})` : ''}`]] as const).map(([k, label]) => (
            <button key={k} onClick={() => setTab(k)}
              className={`px-4 py-2 text-sm font-medium -mb-px border-b-2 ${tab === k
                ? 'border-amber-600 text-amber-700 bg-white rounded-t' : 'border-transparent text-slate-500 hover:text-slate-700'}`}>
              {label}
            </button>
          ))}
        </div>

        {loading ? <div className="py-20 text-center text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : (
            <div className="bg-white border border-slate-200 rounded-md overflow-x-auto">
              {tab === 'stock' && (
                <table className="w-full text-[13px]">
                  <thead className="bg-slate-100 border-b border-slate-300">
                    <tr>
                      <th className={`${TH} text-left`}>物料</th>
                      <th className={`${TH} text-left`}>编码</th>
                      <th className={`${TH} text-right`}>累计入</th>
                      <th className={`${TH} text-right`}>累计出</th>
                      <th className={`${TH} text-right border-l border-slate-200`}>不良结存</th>
                      <th className={`${TH} text-left`}>所在仓位</th>
                      <th className={`${TH} text-left`}>来源构成</th>
                      <th className={`${TH} text-left`}>最近</th>
                    </tr>
                  </thead>
                  <tbody>
                    {stock.map(s => {
                      const isOpen = open.has(s.material_key)
                      return (
                        <Fragment key={s.material_key}>
                          <tr className="hover:bg-amber-50/40 cursor-pointer"
                            onClick={() => setOpen(p => { const n = new Set(p); n.has(s.material_key) ? n.delete(s.material_key) : n.add(s.material_key); return n })}>
                            <td className={`${TD} font-medium text-slate-900`}>
                              <span className="inline-flex items-center gap-1">
                                {isOpen ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
                                {s.material_name}
                              </span>
                            </td>
                            <td className={`${TD} font-mono text-xs text-slate-400`}>{s.zb_code || ''}</td>
                            <td className={`${TD} ${NUM} text-slate-500`}>{qf(s.qty_in)}</td>
                            <td className={`${TD} ${NUM} text-slate-500`}>{qf(s.qty_out)}</td>
                            <td className={`${TD} ${NUM} border-l border-slate-100 font-semibold text-amber-700`}>{qf(s.qty)}</td>
                            <td className={`${TD} text-xs`}>
                              {s.locations.map(l => (
                                <span key={l.location} className="inline-block mr-1.5 px-1.5 py-0.5 rounded bg-slate-100 font-mono text-slate-600">
                                  {l.location} {qf(l.qty)}
                                </span>
                              ))}
                            </td>
                            <td className={`${TD} text-xs text-slate-500`}>
                              {s.sources.map(x => `${x.source} ${qf(x.qty)}`).join(' · ')}
                            </td>
                            <td className={`${TD} font-mono text-xs text-slate-500`}>{s.last_date || '—'}</td>
                          </tr>
                          {isOpen && (
                            <tr className="bg-slate-50/70">
                              <td colSpan={8} className="px-3 py-2 border-b border-slate-200">
                                <div className="flex gap-2 flex-wrap">
                                  <Button size="sm" variant="outline" className="h-7 text-xs gap-1"
                                    onClick={() => openForm('out', {
                                      material_key: s.material_key, material_name: s.material_name,
                                      zb_code: s.zb_code || '', location: s.locations[0]?.location || '',
                                    })}>
                                    <Minus className="h-3 w-3" />处置这批不良（出库）
                                  </Button>
                                  <Button size="sm" variant="ghost" className="h-7 text-xs"
                                    onClick={() => { setTab('txns') }}>查看流水</Button>
                                </div>
                              </td>
                            </tr>
                          )}
                        </Fragment>
                      )
                    })}
                    {stock.length === 0 && <tr><td colSpan={8} className="py-12 text-center text-slate-400 text-sm">暂无不良库存</td></tr>}
                  </tbody>
                </table>
              )}

              {tab === 'txns' && (
                <table className="w-full text-[13px]">
                  <thead className="bg-slate-100 border-b border-slate-300">
                    <tr>
                      <th className={`${TH} text-left`}>日期</th>
                      <th className={`${TH} text-left`}>单号</th>
                      <th className={`${TH} text-left`}>方向</th>
                      <th className={`${TH} text-left`}>物料</th>
                      <th className={`${TH} text-right`}>数量</th>
                      <th className={`${TH} text-left`}>仓位</th>
                      <th className={`${TH} text-left`}>来源 / 去向</th>
                      <th className={`${TH} text-left`}>对方</th>
                      <th className={`${TH} text-left`}>关联单据</th>
                      <th className={`${TH} text-left`}>不良描述</th>
                      <th className={`${TH} text-right`}>结存</th>
                    </tr>
                  </thead>
                  <tbody>
                    {txns.map(t => (
                      <tr key={t.txn_no} className="hover:bg-amber-50/40">
                        <td className={`${TD} font-mono text-slate-600`}>{t.txn_date}</td>
                        <td className={`${TD} font-mono text-xs`}>{t.txn_no}</td>
                        <td className={TD}>
                          <span className={`px-1.5 py-0.5 rounded text-xs ${t.direction === 'in'
                            ? 'bg-amber-100 text-amber-700' : 'bg-slate-100 text-slate-600'}`}>
                            {t.direction === 'in' ? '入' : '出'}
                          </span>
                        </td>
                        <td className={`${TD} max-w-[240px] truncate`} title={t.material_name}>{t.material_name}</td>
                        <td className={`${TD} ${NUM} ${t.direction === 'in' ? 'text-amber-700' : 'text-slate-600'}`}>
                          {t.direction === 'in' ? '+' : '−'}{qf(t.qty)}
                        </td>
                        <td className={`${TD} font-mono text-xs`}>{t.location}</td>
                        <td className={`${TD} text-xs text-slate-600`}>{t.source || t.disposal || '—'}</td>
                        <td className={`${TD} text-xs text-slate-500 max-w-[160px] truncate`}>{t.supplier || t.customer || '—'}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{t.ref_no || '—'}</td>
                        <td className={`${TD} text-xs text-slate-500 max-w-[240px] truncate`} title={t.defect_desc || ''}>{t.defect_desc || '—'}</td>
                        <td className={`${TD} ${NUM} font-semibold text-slate-800`}>{qf(t.balance)}</td>
                      </tr>
                    ))}
                    {txns.length === 0 && <tr><td colSpan={11} className="py-12 text-center text-slate-400 text-sm">还没有出入库流水</td></tr>}
                  </tbody>
                </table>
              )}

              {tab === 'pending' && (<>
                {pendingRets.length > 0 && (
                  <div className="mb-4">
                    <div className="px-2.5 py-1.5 text-xs font-semibold text-red-700 bg-red-50 border-b border-red-100">
                      代工厂退回预告（门户申报,待接收）· {pendingRets.length} 笔 —— 接收后委外结存同步扣减;去向为原厂的会同时写「退供应商」出库
                    </div>
                    <table className="w-full text-[13px]">
                      <thead className="bg-slate-100 border-b border-slate-300"><tr>
                        <th className={`${TH} text-left`}>退回单</th>
                        <th className={`${TH} text-left`}>供应商</th>
                        <th className={`${TH} text-left`}>退回日期</th>
                        <th className={`${TH} text-left`}>出库单</th>
                        <th className={`${TH} text-left`}>物料</th>
                        <th className={`${TH} text-right`}>申报</th>
                        <th className={`${TH} text-right`}>箱数</th>
                        <th className={`${TH} text-left`}>去向</th>
                        <th className={`${TH} text-left`}>不良现象</th>
                        <th className={`${TH} text-left`}>操作</th>
                      </tr></thead>
                      <tbody>{pendingRets.map(r => (
                        <tr key={r.id} className="hover:bg-red-50/40">
                          <td className={`${TD} font-mono text-xs`}>{r.return_no}</td>
                          <td className={`${TD} text-xs`}>{r.supplier_text || r.supplier_name}</td>
                          <td className={`${TD} text-xs`}>{r.return_date}</td>
                          <td className={`${TD} font-mono text-xs text-slate-500`}>{r.out_no || '—'}</td>
                          <td className={`${TD} max-w-[240px] truncate`} title={r.material}>{r.material}
                            {r.zb_code && <span className="ml-1 text-[10px] text-slate-400 font-mono">{r.zb_code}</span>}</td>
                          <td className={`${TD} ${NUM} font-semibold text-red-600`}>{qf(r.declared_qty)}</td>
                          <td className={`${TD} ${NUM} text-slate-500`}>{r.boxes ?? '—'}</td>
                          <td className={`${TD} text-xs`}>{r.return_to}</td>
                          <td className={`${TD} text-xs text-slate-600 max-w-[200px] truncate`} title={r.reason}>{r.reason}</td>
                          <td className={TD}>
                            <Button size="sm" className="h-7 text-xs bg-red-600 hover:bg-red-700" onClick={() => fromReturn(r)}>接收·入不良仓</Button>
                          </td>
                        </tr>
                      ))}</tbody>
                    </table>
                  </div>
                )}
                <table className="w-full text-[13px]">
                  <thead className="bg-slate-100 border-b border-slate-300">
                    <tr>
                      <th className={`${TH} text-left`}>IQC 单号</th>
                      <th className={`${TH} text-left`}>ASN</th>
                      <th className={`${TH} text-left`}>供应商</th>
                      <th className={`${TH} text-left`}>物料</th>
                      <th className={`${TH} text-right`}>申报</th>
                      <th className={`${TH} text-right`}>允收</th>
                      <th className={`${TH} text-right`}>判退</th>
                      <th className={`${TH} text-left`}>结论</th>
                      <th className={`${TH} text-left`}>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pending.map(p => (
                      <tr key={p.iqc_no} className="hover:bg-amber-50/40">
                        <td className={`${TD} font-mono text-xs`}>{p.iqc_no}</td>
                        <td className={`${TD} font-mono text-xs text-slate-500`}>{p.asn_no || '—'}</td>
                        <td className={`${TD} text-xs`}>{p.supplier || '—'}</td>
                        <td className={`${TD} max-w-[260px] truncate`} title={p.material || ''}>{p.material || '—'}</td>
                        <td className={`${TD} ${NUM} text-slate-500`}>{qf(p.declared_qty)}</td>
                        <td className={`${TD} ${NUM} text-slate-500`}>{qf(p.accepted_qty)}</td>
                        <td className={`${TD} ${NUM} font-semibold text-red-600`}>{qf(p.rejected_qty)}</td>
                        <td className={`${TD} text-xs`}>{p.result || '—'}</td>
                        <td className={TD}>
                          <Button size="sm" className="h-7 text-xs bg-amber-600 hover:bg-amber-700"
                            onClick={() => fromIqc(p)}>入不良仓</Button>
                        </td>
                      </tr>
                    ))}
                    {pending.length === 0 && <tr><td colSpan={9} className="py-12 text-center text-slate-400 text-sm">没有待入不良仓的 IQC 判退</td></tr>}
                  </tbody>
                </table>
              </>)}
            </div>
          )}
      </div>

      {/* ---------- 开单弹窗 ---------- */}
      {form && opts && (
        <div className="fixed inset-0 bg-black/40 flex items-start justify-center z-50 overflow-y-auto py-10 px-4"
          onClick={e => { if (e.target === e.currentTarget) setForm(null) }}>
          <div className="bg-white rounded-lg shadow-xl w-full max-w-2xl">
            <div className="px-4 py-3 border-b border-slate-200 flex items-center">
              <h2 className="font-semibold text-slate-900">{form.dir === 'in' ? '不良入库' : '不良出库'}</h2>
              <span className="ml-2 text-xs text-slate-500">
                {form.dir === 'in' ? '代工厂退回 / 客户退货 / 盘点发现 / IQC判退 都走这张单' : '退供应商 / 报废 / 返工转良品'}
              </span>
              <button className="ml-auto text-slate-400 hover:text-slate-700" onClick={() => setForm(null)}><X className="h-4 w-4" /></button>
            </div>
            <div className="p-4 grid grid-cols-2 gap-3">
              <label className="text-xs text-slate-600">日期
                <input type="date" className={INP} value={form.data.txn_date || ''} onChange={e => set('txn_date', e.target.value)} />
              </label>
              <label className="text-xs text-slate-600">{form.dir === 'in' ? '来源' : '去向'}
                <select className={INP} value={form.data[form.dir === 'in' ? 'source' : 'disposal'] || ''}
                  onChange={e => set(form.dir === 'in' ? 'source' : 'disposal', e.target.value)}>
                  <option value="">请选择</option>
                  {(form.dir === 'in' ? opts.in_sources : opts.out_disposals).map(x => <option key={x} value={x}>{x}</option>)}
                </select>
              </label>

              <label className="text-xs text-slate-600 col-span-2">物料
                {form.dir === 'out' ? (
                  <select className={INP} value={form.data.material_key || ''}
                    onChange={e => {
                      const s = stock.find(x => x.material_key === e.target.value)
                      set('material_key', e.target.value)
                      set('material_name', s?.material_name || '')
                      set('zb_code', s?.zb_code || '')
                      set('location', s?.locations[0]?.location || '')
                    }}>
                    <option value="">请选择（只列有不良结存的）</option>
                    {stock.map(s => <option key={s.material_key} value={s.material_key}>
                      {s.material_name}{s.zb_code ? ` [${s.zb_code}]` : ''} — 结存 {qf(s.qty)}
                    </option>)}
                  </select>
                ) : (
                  <>
                    <input className={INP} list="ng-mats" value={form.data.material_name || ''}
                      placeholder="输入物料名搜索，也可直接手填"
                      onChange={e => {
                        const v = e.target.value
                        set('material_name', v)
                        const m = opts.materials.find(x => x.material_name === v)
                        set('material_key', m?.material_key || `manual:${v}`)
                        set('zb_code', m?.zb_code || '')
                      }} />
                    <datalist id="ng-mats">
                      {opts.materials.map(m => <option key={m.material_key} value={m.material_name}>
                        {m.kind}{m.zb_code ? ` ${m.zb_code}` : ''}
                      </option>)}
                    </datalist>
                  </>
                )}
              </label>

              <label className="text-xs text-slate-600">数量
                <input type="number" min="0" step="any" className={INP} value={form.data.qty || ''}
                  onChange={e => set('qty', e.target.value)} />
                {form.dir === 'out' && outStock &&
                  <span className="text-[11px] text-slate-500">当前结存 {qf(outStock.qty)}
                    {form.data.location && ` · ${form.data.location} 有 ${qf(outStock.locations.find(l => l.location === form.data.location)?.qty || 0)}`}</span>}
              </label>
              <label className="text-xs text-slate-600">不良仓位
                <select className={INP} value={form.data.location || ''} onChange={e => set('location', e.target.value)}>
                  <option value="">请选择</option>
                  {(form.dir === 'out' && outStock ? outStock.locations.map(l => l.location)
                    : opts.locations.map(l => l.code)).map(c => <option key={c} value={c}>{c}</option>)}
                </select>
              </label>

              <label className="text-xs text-slate-600">供应商（委外返回 / 退供应商）
                <input className={INP} list="ng-sups" value={form.data.supplier || ''}
                  onChange={e => set('supplier', e.target.value)} placeholder="如 某某电子有限公司" />
                <datalist id="ng-sups">{opts.suppliers.map(s => <option key={s} value={s} />)}</datalist>
              </label>
              <label className="text-xs text-slate-600">客户（客户退货）
                <input className={INP} value={form.data.customer || ''} onChange={e => set('customer', e.target.value)} />
              </label>

              <label className="text-xs text-slate-600">关联单据号（选填）
                <input className={INP} value={form.data.ref_no || ''} onChange={e => set('ref_no', e.target.value)}
                  placeholder="IQC单号 / 退货单号 / 送货单号" />
              </label>
              <label className="text-xs text-slate-600">单价（选填，用于算不良金额）
                <input type="number" min="0" step="any" className={INP} value={form.data.unit_price || ''}
                  onChange={e => set('unit_price', e.target.value)} />
              </label>

              <label className="text-xs text-slate-600 col-span-2">不良描述
                <input className={INP} value={form.data.defect_desc || ''} onChange={e => set('defect_desc', e.target.value)}
                  placeholder="如：Lk 超上限 / 外观磕碰 / 组合后 DCR 异常" />
              </label>
              <label className="text-xs text-slate-600">经办人
                <input className={INP} value={form.data.operator || ''} onChange={e => set('operator', e.target.value)} />
              </label>
              <label className="text-xs text-slate-600">备注
                <input className={INP} value={form.data.note || ''} onChange={e => set('note', e.target.value)} />
              </label>
            </div>
            <div className="px-4 py-3 border-t border-slate-200 flex justify-end gap-2">
              <Button variant="outline" size="sm" onClick={() => setForm(null)}>取消</Button>
              <Button size="sm" disabled={saving} className="bg-amber-600 hover:bg-amber-700 gap-1" onClick={submit}>
                {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                {form.dir === 'in' ? '确认入库' : '确认出库'}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* ---------- 仓位管理 ---------- */}
      {locOpen && opts && <LocationDialog locations={opts.locations} onClose={() => setLocOpen(false)} onSaved={load} />}
    </div>
  )
}

function LocationDialog({ locations, onClose, onSaved }:
  { locations: Loc[]; onClose: () => void; onSaved: () => void }) {
  const [code, setCode] = useState('NG-')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [e2, setE2] = useState('')
  async function add() {
    setBusy(true); setE2('')
    try {
      const d = await fetch('/api/erp/ng/locations', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code, name }),
      }).then(r => r.json())
      if (!d.success) throw new Error(d.error)
      setCode('NG-'); setName(''); await onSaved()
    } catch (err) { setE2(String(err instanceof Error ? err.message : err)) }
    finally { setBusy(false) }
  }
  return (
    <div className="fixed inset-0 bg-black/40 flex items-start justify-center z-50 py-16 px-4"
      onClick={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className="bg-white rounded-lg shadow-xl w-full max-w-md">
        <div className="px-4 py-3 border-b border-slate-200 flex items-center">
          <h2 className="font-semibold text-slate-900">不良仓位</h2>
          <span className="ml-2 text-xs text-slate-500">必须 NG- 开头，和良品库位区分</span>
          <button className="ml-auto text-slate-400" onClick={onClose}><X className="h-4 w-4" /></button>
        </div>
        <div className="p-4 space-y-3">
          <table className="w-full text-[13px]">
            <tbody>
              {locations.map(l => (
                <tr key={l.code} className="border-b border-slate-100">
                  <td className="py-1.5 font-mono">{l.code}</td>
                  <td className="py-1.5 text-slate-500 text-xs">{l.name || ''}</td>
                </tr>
              ))}
              {locations.length === 0 && <tr><td className="py-4 text-center text-slate-400 text-sm">还没有仓位</td></tr>}
            </tbody>
          </table>
          {e2 && <div className="text-xs text-red-600">{e2}</div>}
          <div className="flex gap-2">
            <input className={INP} value={code} onChange={e => setCode(e.target.value.toUpperCase())} placeholder="NG-A-1" />
            <input className={INP} value={name} onChange={e => setName(e.target.value)} placeholder="不良品暂存区" />
            <Button size="sm" disabled={busy || !code.startsWith('NG-')} onClick={add}>新增</Button>
          </div>
        </div>
      </div>
    </div>
  )
}
