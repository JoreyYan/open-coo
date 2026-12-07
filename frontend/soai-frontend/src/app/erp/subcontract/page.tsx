'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { Textarea } from '@/components/ui/textarea'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, RefreshCw, Loader2, Factory, AlertTriangle, ClipboardList, Search } from 'lucide-react'

interface Prod {
  subcontract_item: string; product: string
  made_total: number; made_since_opening: number
  can_make: number | null; bottleneck: string | null; has_bom: boolean
}
interface Mat {
  subitem_code: string; subitem_name: string
  position?: string   // BOM位置(产品·位置);同位置多源料二级展示
  opening: number; sent: number; returned?: number; consumed: number; balance: number
  opening_wip: number | null; opening_stock: number | null; note: string | null
}
interface Sup {
  supplier: string; opening_date: string | null
  products: Prod[]; materials: Mat[]
  last_delivery: string | null; idle_days: number | null
}

const n0 = (v: number) => Number(v || 0).toLocaleString(undefined, { maximumFractionDigits: 0 })

export default function SubcontractPage() {
  const [sups, setSups] = useState<Sup[]>([])
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')

  // 盘点录入
  const [openDlg, setOpenDlg] = useState(false)
  const [dlgSup, setDlgSup] = useState('')
  const [dlgDate, setDlgDate] = useState('')
  const [dlgText, setDlgText] = useState('')
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')

  async function load() {
    setLoading(true)
    try {
      const r = await fetch('/api/erp/subcontract/balance').then(r => r.json())
      if (r.success) setSups(r.suppliers || [])
    } finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  const view = useMemo(() => {
    const k = q.trim().toLowerCase()
    if (!k) return sups
    return sups.filter(s =>
      s.supplier.toLowerCase().includes(k) ||
      s.products.some(p => (p.product || '').toLowerCase().includes(k)) ||
      s.materials.some(m => (m.subitem_name || '').toLowerCase().includes(k) || m.subitem_code.toLowerCase().includes(k)))
  }, [sups, q])

  async function saveOpening() {
    // 每行：ZB码 <tab或空格> 名称 <tab> 总数 [WIP] [仓库]
    const rows = dlgText.split('\n').map(l => l.trim()).filter(Boolean).map(l => {
      const c = l.split(/[\t,]+|\s{2,}/).map(x => x.trim()).filter(Boolean)
      return { subitem_code: c[0], subitem_name: c[1], qty: parseFloat(c[2]) || 0,
               wip_qty: c[3] !== undefined ? parseFloat(c[3]) : null,
               stock_qty: c[4] !== undefined ? parseFloat(c[4]) : null }
    }).filter(r => r.subitem_code)
    if (!dlgSup || !dlgDate || rows.length === 0) { setMsg('请填代工厂、盘点日期，并至少一行数据'); return }
    setSaving(true); setMsg('')
    try {
      const d = await fetch('/api/erp/subcontract/opening', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ supplier: dlgSup, as_of_date: dlgDate, rows }),
      }).then(r => r.json())
      if (d.success) { setMsg(`✅ 已保存 ${d.saved} 行`); setOpenDlg(false); await load() }
      else setMsg(`❌ ${d.error || '保存失败'}`)
    } catch (e: any) { setMsg(`❌ ${e?.message || '网络错误'}`) }
    finally { setSaving(false) }
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-[1400px] mx-auto space-y-5">
        <div className="flex items-center justify-between flex-wrap gap-3">
          <div className="flex items-center gap-3">
            <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回 ERP</Button></Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
                <Factory className="h-6 w-6 text-orange-600" /> 委外对账
              </h1>
              <p className="text-sm text-slate-500">发给代工厂多少料 · 按 BOM 回冲多少 · 手上还剩多少 · 还能做几套</p>
            </div>
          </div>
          <div className="flex gap-2">
            <Link href="/erp/product-overview">
              <Button variant="outline" size="sm" className="border-indigo-200 text-indigo-700">产品统筹</Button>
            </Link>
            <Button variant="outline" size="sm" onClick={load} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} /> 刷新
            </Button>
            <Button size="sm" className="bg-orange-600 hover:bg-orange-700"
              onClick={() => { setDlgSup(sups[0]?.supplier || ''); setDlgDate(''); setDlgText(''); setMsg(''); setOpenDlg(true) }}>
              <ClipboardList className="h-4 w-4 mr-1" /> 录入盘点
            </Button>
          </div>
        </div>

        <div className="relative max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
          <Input placeholder="搜索 代工厂 / 产品 / 物料" value={q} onChange={e => setQ(e.target.value)} className="pl-9" />
        </div>

        {msg && <div className="text-sm p-2 rounded bg-slate-800 text-white">{msg}</div>}

        {loading ? (
          <div className="py-20 text-center text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
        ) : view.length === 0 ? (
          <div className="py-20 text-center text-slate-400 text-sm">暂无委外数据</div>
        ) : view.map(s => (
          <Card key={s.supplier} className="border-none shadow-md">
            <CardContent className="p-0">
              {/* 头部 */}
              <div className="flex items-center justify-between flex-wrap gap-2 px-5 py-3 border-b bg-slate-50/70">
                <div className="flex items-center gap-3">
                  <span className="font-semibold text-slate-800">{s.supplier}</span>
                  {s.opening_date
                    ? <Badge className="bg-slate-200 text-slate-700 hover:bg-slate-200 text-[10px]">期初盘点 {s.opening_date}</Badge>
                    : <Badge className="bg-amber-100 text-amber-700 hover:bg-amber-100 text-[10px]">未录期初·结存可能为负</Badge>}
                </div>
                <div className="text-xs text-slate-500 flex items-center gap-3">
                  {s.last_delivery && <span>最后交货 <b className="text-slate-700">{s.last_delivery}</b></span>}
                  {s.idle_days != null && s.idle_days > 7 && (
                    <span className="text-red-600 font-medium inline-flex items-center gap-1">
                      <AlertTriangle className="h-3.5 w-3.5" />已停 {s.idle_days} 天
                    </span>
                  )}
                </div>
              </div>

              {/* 在制产品 */}
              <div className="px-5 py-3">
                <div className="text-xs font-semibold text-slate-500 mb-2">在制产品</div>
                <div className="overflow-x-auto">
                  <table className="w-full text-sm min-w-[720px]">
                    <thead className="text-slate-500">
                      <tr className="border-b">
                        <th className="text-left py-1.5 font-medium">产品</th>
                        <th className="text-left py-1.5 font-medium">委外加工件</th>
                        <th className="text-right py-1.5 font-medium w-24">已产出</th>
                        <th className="text-right py-1.5 font-medium w-28">还能做</th>
                        <th className="text-left py-1.5 font-medium w-28 pl-3">瓶颈</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.products.map(p => (
                        <tr key={p.subcontract_item} className="border-b last:border-0">
                          <td className="py-1.5 font-medium text-slate-800">{p.product || <span className="text-amber-600">未关联产品</span>}</td>
                          <td className="py-1.5 text-xs text-slate-500">{p.subcontract_item}</td>
                          <td className="py-1.5 text-right font-mono">{n0(p.made_total)}</td>
                          <td className="py-1.5 text-right font-mono font-bold">
                            {!p.has_bom ? <span className="text-amber-600 text-xs">未绑BOM</span>
                              : <span className={p.can_make && p.can_make > 0 ? 'text-emerald-700' : 'text-red-600'}>{n0(p.can_make || 0)} 套</span>}
                          </td>
                          <td className="py-1.5 pl-3 text-xs text-slate-500">{p.bottleneck || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              {/* 物料结存 */}
              <div className="px-5 pb-4">
                <div className="text-xs font-semibold text-slate-500 mb-2">物料结存（期初 + 发料 − 退回 − 回冲）</div>
                <div className="overflow-x-auto">
                  <table className="w-full text-sm min-w-[820px]">
                    <thead className="text-slate-500">
                      <tr className="border-b">
                        <th className="text-left py-1.5 font-medium w-28">编码</th>
                        <th className="text-left py-1.5 font-medium">物料</th>
                        <th className="text-right py-1.5 font-medium w-24">期初</th>
                        <th className="text-right py-1.5 font-medium w-24">发料</th>
                        <th className="text-right py-1.5 font-medium w-20">退回</th>
                        <th className="text-right py-1.5 font-medium w-24">回冲</th>
                        <th className="text-right py-1.5 font-medium w-28">结存</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(() => {
                        // 三级展示:产品 → BOM位(多源合计) → ZB。position 格式为"产品·位置"。
                        const byProduct = new Map<string, Map<string, Mat[]>>()
                        const NO_BOM = '未挂BOM位'
                        for (const m of s.materials) {
                          let prod = NO_BOM, pos = ''
                          if (m.position && m.position.includes('·')) {
                            const i = m.position.indexOf('·')
                            prod = m.position.slice(0, i); pos = m.position.slice(i + 1)
                          }
                          const pm = byProduct.get(prod) || new Map<string, Mat[]>()
                          pm.set(pos, [...(pm.get(pos) || []), m])
                          byProduct.set(prod, pm)
                        }
                        const rows: React.ReactNode[] = []
                        const matRow = (m: Mat) => (
                          <tr key={m.subitem_code} className="border-b last:border-0">
                            <td className="py-1.5 font-mono text-xs text-slate-500 pl-8">{m.subitem_code}</td>
                            <td className="py-1.5 max-w-[300px]" title={m.subitem_name}>
                              <span className="text-slate-300 mr-1">└</span>{m.subitem_name}
                            </td>
                            <td className="py-1.5 text-right font-mono text-slate-500"
                              title={m.opening_wip != null ? `WIP ${m.opening_wip} / 对方仓库 ${m.opening_stock ?? '-'}` : undefined}>
                              {m.opening ? n0(m.opening) : '—'}
                            </td>
                            <td className="py-1.5 text-right font-mono text-blue-700">{m.sent ? n0(m.sent) : '—'}</td>
                            <td className="py-1.5 text-right font-mono text-red-600" title="代工厂经门户退回的不良料,已进智子不良仓">{m.returned ? n0(m.returned) : '—'}</td>
                            <td className="py-1.5 text-right font-mono text-orange-600">{m.consumed ? n0(m.consumed) : '—'}</td>
                            <td className={`py-1.5 text-right font-mono font-bold ${m.balance < 0 ? 'text-red-600' : 'text-slate-800'}`}>
                              {n0(m.balance)}
                              {m.balance < 0 && <span className="ml-1 text-[10px] font-normal">缺记录</span>}
                            </td>
                          </tr>
                        )
                        // 有产品归属的排前,未挂BOM的殿后
                        const prods = [...byProduct.keys()].sort((a, b) =>
                          (a === NO_BOM ? 1 : 0) - (b === NO_BOM ? 1 : 0) || a.localeCompare(b))
                        for (const prod of prods) {
                          const pm = byProduct.get(prod)!
                          rows.push(
                            <tr key={`prod_${prod}`} className="border-b bg-slate-100/90">
                              <td colSpan={6} className={`py-1.5 font-semibold ${prod === NO_BOM ? 'text-slate-400' : 'text-slate-800'}`}>
                                <span className="inline-block w-1 h-3.5 bg-indigo-500 rounded-sm mr-2 align-middle" />{prod}
                              </td>
                            </tr>
                          )
                          for (const [pos, ms] of pm) {
                            if (prod === NO_BOM) { ms.forEach(m => rows.push(matRow(m))); continue }
                            const sum = (f: (m: Mat) => number) => ms.reduce((a, m) => a + f(m), 0)
                            rows.push(
                              <tr key={`pos_${prod}_${pos}`} className="border-b bg-indigo-50/40">
                                <td className="py-1.5 pl-4 text-[10px] text-indigo-500">BOM位</td>
                                <td className="py-1.5 font-medium text-indigo-800">{pos}
                                  {ms.length > 1 && <span className="text-[10px] text-indigo-400 ml-1">({ms.length}源合计)</span>}
                                </td>
                                <td className="py-1.5 text-right font-mono text-slate-600">{n0(sum(m => m.opening))}</td>
                                <td className="py-1.5 text-right font-mono text-blue-700">{n0(sum(m => m.sent))}</td>
                                <td className="py-1.5 text-right font-mono text-orange-600">{n0(sum(m => m.consumed))}</td>
                                <td className={`py-1.5 text-right font-mono font-bold ${sum(m => m.balance) < 0 ? 'text-red-600' : 'text-indigo-900'}`}>{n0(sum(m => m.balance))}</td>
                              </tr>
                            )
                            ms.forEach(m => rows.push(matRow(m)))
                          }
                        }
                        return rows
                      })()}
                    </tbody>
                  </table>
                </div>
                {s.materials.some(m => m.balance < 0) && !s.opening_date && (
                  <div className="mt-2 text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded p-2">
                    结存为负 = ERP 上线前的发料没记录。录入一次实盘作为期初即可修正。
                  </div>
                )}
              </div>
            </CardContent>
          </Card>
        ))}
      </div>

      {/* 盘点录入 */}
      <Dialog open={openDlg} onOpenChange={setOpenDlg}>
        <DialogContent className="max-w-2xl">
          <DialogHeader><DialogTitle>录入期初盘点</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="text-xs text-slate-500">代工厂</label>
                <Input value={dlgSup} onChange={e => setDlgSup(e.target.value)} placeholder="某某电子有限公司" />
              </div>
              <div>
                <label className="text-xs text-slate-500">盘点日期</label>
                <Input type="date" value={dlgDate} onChange={e => setDlgDate(e.target.value)} />
              </div>
            </div>
            <div>
              <label className="text-xs text-slate-500">
                盘点明细（每行：<code>ZB码 &nbsp;名称 &nbsp;总数 [产线WIP] [对方仓库]</code>，用 Tab 或逗号分隔，可直接从表格粘贴）
              </label>
              <Textarea rows={8} value={dlgText} onChange={e => setDlgText(e.target.value)}
                placeholder={'ZB-000010\t6分体开模磁芯（成品）\t144\t144\t0\nZB-000012\t22kw绕组PCB\t442\t219\t223\nZB-000013\t电容PCB\t443\t137\t306'}
                className="font-mono text-xs" />
            </div>
            <p className="text-xs text-slate-400">
              录入后：结存 = 本次盘点 + 盘点日之后的发料 − 之后的回冲。同一代工厂+同日期重复录入会覆盖。
            </p>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpenDlg(false)}>取消</Button>
            <Button onClick={saveOpening} disabled={saving} className="bg-orange-600 hover:bg-orange-700">
              {saving ? <><Loader2 className="h-4 w-4 mr-1 animate-spin" />保存中</> : '保存'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
