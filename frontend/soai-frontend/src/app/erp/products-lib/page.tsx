'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { API_BASE_URL } from '@/lib/api-config'
import { specProblems, eqnRoles } from '@/lib/specCheck'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { ArrowLeft, Plus, Save, Trash2, Loader2, Eye, X } from 'lucide-react'

const TEST_TYPES = ['Turn', 'Lx', 'Q', 'Lk', 'Cx', 'Dcr']
const UNIT_OPTIONS: Record<string, string[]> = {
  Turn: [], Q: [], Lx: ['uH', 'mH', 'H', 'nH'], Lk: ['uH', 'mH', 'H', 'nH'],
  Cx: ['nF', 'pF', 'uF', 'F'], Dcr: ['mOhm', 'Ohm', 'kOhm'],
}
const TOL_MODES = [
  { v: 'pm', label: '±%对称' },
  { v: 'range', label: '区间' },
  { v: 'max', label: '≤上限' },
  { v: 'min', label: '≥下限' },
]

interface TestItem {
  test_type: string; pins: string; symbol?: string
  standard_value: number | null; lower_limit: number | null; upper_limit: number | null
  tolerance_pct: number | null; tolerance_mode: string; unit: string | null
}
interface ProductConfig {
  product_code: string; product_name: string
  instrument_driver?: string; instrument_config_id?: number; workflow_type?: string
  test_items: TestItem[]
  enable_eq_n?: boolean
  eq_n_vars?: { l_raw?: string; lk_raw?: string; l_aux?: string; n_standard?: number | null; n_tolerance_pct?: number | null; n_lower?: number | null; n_upper?: number | null }
  require_record_number?: boolean; require_core_number?: boolean
  [k: string]: any
}
interface LibRow { record_id: string; product_code: string; product_name: string; config: ProductConfig; updated_at: number | null }

function num(v: any): number | null { if (v === '' || v == null) return null; const n = Number(v); return Number.isNaN(n) ? null : n }
function fmtTime(ms: number | null) { if (!ms) return '—'; const d = new Date(ms); return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}` }

function emptyItem(): TestItem {
  return { test_type: 'Lx', pins: '', symbol: '', standard_value: null, lower_limit: null, upper_limit: null, tolerance_pct: 5, tolerance_mode: 'pm', unit: 'uH' }
}
function emptyProduct(): ProductConfig {
  return {
    product_code: '', product_name: '', instrument_driver: 'uce', instrument_config_id: 1, workflow_type: 'fixture_test',
    test_items: [emptyItem()],
    enable_eq_n: false, eq_n_vars: { l_raw: 'A', lk_raw: 'B', l_aux: 'C', n_standard: null, n_tolerance_pct: 1, n_lower: null, n_upper: null },
    require_record_number: true, require_core_number: false,
  }
}

export default function ProductsLibPage() {
  const [rows, setRows] = useState<LibRow[]>([])
  const [loading, setLoading] = useState(true)
  const [msg, setMsg] = useState('')
  const [form, setForm] = useState<ProductConfig | null>(null)
  const [isNew, setIsNew] = useState(false)
  const [saving, setSaving] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const d = await fetch(`${API_BASE_URL}/api/erp/products-lib`).then(r => r.json())
      if (d.ok) setRows(d.products)
    } finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  function openNew() { setForm(emptyProduct()); setIsNew(true); setMsg('') }
  function openEdit(row: LibRow) {
    const cfg = { ...emptyProduct(), ...row.config }
    cfg.test_items = (row.config.test_items || []).map(it => ({ ...emptyItem(), ...it }))
    if (!cfg.eq_n_vars) cfg.eq_n_vars = emptyProduct().eq_n_vars
    setForm(cfg); setIsNew(false); setMsg('')
  }

  function setItem(idx: number, field: keyof TestItem, value: any) {
    setForm(prev => {
      if (!prev) return prev
      const items = [...prev.test_items]
      const it: TestItem = { ...items[idx], [field]: value }
      if (field === 'test_type') {
        const units = UNIT_OPTIONS[value] || []
        it.unit = units[0] || null
      }
      if ((it.tolerance_mode === 'pm') && (field === 'standard_value' || field === 'tolerance_pct')) {
        const s = num(it.standard_value), t = num(it.tolerance_pct)
        if (s != null && t != null) { it.lower_limit = Number((s * (1 - t / 100)).toFixed(5)); it.upper_limit = Number((s * (1 + t / 100)).toFixed(5)) }
      }
      items[idx] = it
      return { ...prev, test_items: items }
    })
  }
  function addItem() { setForm(prev => prev ? { ...prev, test_items: [...prev.test_items, emptyItem()] } : prev) }
  function removeItem(idx: number) { setForm(prev => prev ? { ...prev, test_items: prev.test_items.filter((_, i) => i !== idx) } : prev) }
  function setEqN(field: string, value: any) {
    setForm(prev => {
      if (!prev) return prev
      const en = { ...(prev.eq_n_vars || {}), [field]: value }
      const s = num(en.n_standard), t = num(en.n_tolerance_pct)
      if ((field === 'n_standard' || field === 'n_tolerance_pct') && s != null && t != null) {
        en.n_lower = Number((s * (1 - t / 100)).toFixed(5)); en.n_upper = Number((s * (1 + t / 100)).toFixed(5))
      }
      return { ...prev, eq_n_vars: en }
    })
  }

  async function save() {
    if (!form) return
    if (!form.product_code.trim()) { setMsg('产品编号必填'); return }
    setSaving(true); setMsg('')
    try {
      const cfg: ProductConfig = { ...form }
      cfg.test_items = form.test_items.map(it => ({
        ...it, standard_value: num(it.standard_value), lower_limit: num(it.lower_limit), upper_limit: num(it.upper_limit), tolerance_pct: num(it.tolerance_pct),
      }))
      if (cfg.eq_n_vars) {
        cfg.eq_n_vars = { ...cfg.eq_n_vars, n_standard: num(cfg.eq_n_vars.n_standard), n_tolerance_pct: num(cfg.eq_n_vars.n_tolerance_pct), n_lower: num(cfg.eq_n_vars.n_lower), n_upper: num(cfg.eq_n_vars.n_upper) }
      }
      // 有问题照样能存(业主:有问题照存、标出来,不能挡),只是先确认一下,存完红字提示
      const problems = specProblems(cfg)
      if (problems.length && !window.confirm(`这份规格有问题：\n\n${problems.join('\n')}\n\n从产品库下发到工位后，工位 1.7.7 起会把等效 n 显示为缺项、整台判不合格。\n仍然保存吗？`)) return
      const d = await fetch(`${API_BASE_URL}/api/erp/products-lib`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_code: cfg.product_code.trim(), product_name: cfg.product_name, config: cfg }),
      }).then(r => r.json())
      const warns: string[] = d.warnings || []
      if (d.ok) { setMsg(warns.length ? `⚠ 已保存 ${cfg.product_code}，但规格有问题：${warns.join('；')}` : `已保存 ${cfg.product_code}${d.created ? '（新建）' : '（更新）'}`); setForm(null); await load() }
      else setMsg(`保存失败：${d.error}`)
    } finally { setSaving(false) }
  }
  async function del(code: string) {
    if (!confirm(`确认删除产品 ${code}？`)) return
    const d = await fetch(`${API_BASE_URL}/api/erp/products-lib/${encodeURIComponent(code)}`, { method: 'DELETE' }).then(r => r.json())
    if (d.ok) { setMsg(`已删除 ${code}`); await load() } else setMsg(`删除失败：${d.error}`)
  }

  return (
    <div className="container mx-auto p-6 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm"><ArrowLeft className="h-4 w-4 mr-1" />返回 ERP</Button></Link>
          <div>
            <h1 className="text-2xl font-bold">产品参数库</h1>
            <p className="text-sm text-slate-500">在这里创建产品完整定义（测试项/中心值/公差），存飞书；再到「工位参数下发」下发到产线</p>
          </div>
        </div>
        {!form && <Button onClick={openNew}><Plus className="h-4 w-4 mr-1" />新建产品</Button>}
      </div>

      {msg && <div className={`text-sm px-3 py-2 rounded border ${msg.startsWith('⚠') ? 'bg-rose-50 text-rose-700 border-rose-200 font-medium' : 'bg-blue-50 text-blue-700 border-blue-200'}`}>{msg}</div>}

      {/* 编辑器 */}
      {form && (
        <Card className="border-blue-300">
          <CardHeader className="pb-2 flex-row items-center justify-between">
            <CardTitle className="text-base">{isNew ? '新建产品' : `编辑 ${form.product_code}`}</CardTitle>
            <div className="flex gap-2">
              <Button size="sm" variant="ghost" onClick={() => setForm(null)}><X className="h-4 w-4 mr-1" />取消</Button>
              <Button size="sm" onClick={save} disabled={saving}>{saving ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Save className="h-4 w-4 mr-1" />}保存到飞书</Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              <div><Label className="text-xs">产品编号 *</Label><Input value={form.product_code} disabled={!isNew} onChange={e => setForm({ ...form, product_code: e.target.value })} placeholder="如 ZZ-H2500011-磁芯检" /></div>
              <div><Label className="text-xs">产品名称</Label><Input value={form.product_name} onChange={e => setForm({ ...form, product_name: e.target.value })} /></div>
              <div><Label className="text-xs">仪器驱动</Label><Input value={form.instrument_driver ?? 'uce'} onChange={e => setForm({ ...form, instrument_driver: e.target.value })} /></div>
              <div><Label className="text-xs">仪器配置号</Label><Input type="number" value={form.instrument_config_id ?? 1} onChange={e => setForm({ ...form, instrument_config_id: Number(e.target.value || 0) })} /></div>
            </div>

            {/* 测试项 */}
            <div>
              <div className="flex items-center justify-between mb-1">
                <Label className="text-sm font-medium">测试项（{form.test_items.length}）</Label>
                <Button size="sm" variant="outline" onClick={addItem}><Plus className="h-3 w-3 mr-1" />加一项</Button>
              </div>
              <div className="rounded border overflow-auto">
                <Table>
                  <TableHeader><TableRow>
                    <TableHead>类型</TableHead><TableHead>引脚</TableHead>
                    <TableHead title="等效 n = √((A−B)/C) 按这里的符号找测试项">符号</TableHead>
                    <TableHead>判定</TableHead>
                    <TableHead>中心值</TableHead><TableHead>公差%</TableHead><TableHead>下限</TableHead><TableHead>上限</TableHead><TableHead>单位</TableHead><TableHead></TableHead>
                  </TableRow></TableHeader>
                  <TableBody className="text-xs">
                    {form.test_items.map((it, idx) => {
                      const mode = it.tolerance_mode
                      return (
                        <TableRow key={idx}>
                          <TableCell>
                            <Select value={it.test_type} onValueChange={v => setItem(idx, 'test_type', v)}>
                              <SelectTrigger className="h-7 w-[4.5rem]"><SelectValue /></SelectTrigger>
                              <SelectContent className="z-[70]">{TEST_TYPES.map(t => <SelectItem key={t} value={t}>{t}</SelectItem>)}</SelectContent>
                            </Select>
                          </TableCell>
                          <TableCell><Input className="h-7 w-16" value={it.pins} onChange={e => setItem(idx, 'pins', e.target.value)} placeholder="2-3" /></TableCell>
                          <TableCell><Input className="h-7 w-12 text-center font-mono" value={it.symbol ?? ''} placeholder="—" onChange={e => setItem(idx, 'symbol', e.target.value.toUpperCase())} /></TableCell>
                          <TableCell>
                            <Select value={mode} onValueChange={v => setItem(idx, 'tolerance_mode', v)}>
                              <SelectTrigger className="h-7 w-[5.5rem]"><SelectValue /></SelectTrigger>
                              <SelectContent className="z-[70] min-w-[6rem]">{TOL_MODES.map(m => <SelectItem key={m.v} value={m.v}>{m.label}</SelectItem>)}</SelectContent>
                            </Select>
                          </TableCell>
                          <TableCell><Input className="h-7 w-20" value={it.standard_value ?? ''} disabled={mode === 'max' || mode === 'min'} onChange={e => setItem(idx, 'standard_value', e.target.value)} /></TableCell>
                          <TableCell><Input className="h-7 w-16" value={it.tolerance_pct ?? ''} disabled={mode !== 'pm'} onChange={e => setItem(idx, 'tolerance_pct', e.target.value)} /></TableCell>
                          <TableCell><Input className="h-7 w-20" value={it.lower_limit ?? ''} disabled={mode === 'pm' || mode === 'max'} onChange={e => setItem(idx, 'lower_limit', e.target.value)} /></TableCell>
                          <TableCell><Input className="h-7 w-20" value={it.upper_limit ?? ''} disabled={mode === 'pm' || mode === 'min'} onChange={e => setItem(idx, 'upper_limit', e.target.value)} /></TableCell>
                          <TableCell>
                            {(UNIT_OPTIONS[it.test_type] || []).length > 0 ? (
                              <Select value={it.unit ?? ''} onValueChange={v => setItem(idx, 'unit', v)}>
                                <SelectTrigger className="h-7 w-20"><SelectValue /></SelectTrigger>
                                <SelectContent className="z-[70]">{(UNIT_OPTIONS[it.test_type] || []).map(u => <SelectItem key={u} value={u}>{u}</SelectItem>)}</SelectContent>
                              </Select>
                            ) : <span className="text-slate-400">—</span>}
                          </TableCell>
                          <TableCell><Button size="sm" variant="ghost" className="text-rose-600 h-7 px-2" onClick={() => removeItem(idx)}><Trash2 className="h-3 w-3" /></Button></TableCell>
                        </TableRow>
                      )
                    })}
                  </TableBody>
                </Table>
              </div>
            </div>

            {/* 等效n + 必填项 */}
            <div className="grid md:grid-cols-2 gap-4">
              <div className="rounded border p-3 space-y-2">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <input type="checkbox" checked={!!form.enable_eq_n} onChange={e => setForm({ ...form, enable_eq_n: e.target.checked })} />
                  启用等效 n = √((A−B)/C)
                </label>
                {form.enable_eq_n && (
                  <div className="text-[11px] font-mono space-y-0.5">
                    {eqnRoles(form).map(r => (
                      <div key={r.letter} className={r.item ? 'text-slate-500' : 'text-rose-600 font-semibold'}>
                        {r.letter} = {r.item ?? `没有标 ${r.letter} 的测试项(${r.desc})`}
                      </div>
                    ))}
                  </div>
                )}
                {form.enable_eq_n && (
                  <div className="grid grid-cols-2 gap-2 text-xs">
                    <div><Label className="text-xs">N 标称值</Label><Input className="h-7" value={form.eq_n_vars?.n_standard ?? ''} onChange={e => setEqN('n_standard', e.target.value)} /></div>
                    <div><Label className="text-xs">误差%</Label><Input className="h-7" value={form.eq_n_vars?.n_tolerance_pct ?? ''} onChange={e => setEqN('n_tolerance_pct', e.target.value)} /></div>
                    <div><Label className="text-xs">下限</Label><Input className="h-7" value={form.eq_n_vars?.n_lower ?? ''} readOnly /></div>
                    <div><Label className="text-xs">上限</Label><Input className="h-7" value={form.eq_n_vars?.n_upper ?? ''} readOnly /></div>
                  </div>
                )}
              </div>
              <div className="rounded border p-3 space-y-2">
                <Label className="text-sm font-medium">非扫码模式必填项</Label>
                <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.require_record_number !== false} onChange={e => setForm({ ...form, require_record_number: e.target.checked })} />必填序号</label>
                <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!!form.require_core_number} onChange={e => setForm({ ...form, require_core_number: e.target.checked })} />必填磁芯编号</label>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* 产品列表 */}
      <Card>
        <CardHeader className="pb-2"><CardTitle className="text-base">产品库（{rows.length}）</CardTitle></CardHeader>
        <CardContent>
          {loading ? (
            <div className="flex justify-center py-10"><Loader2 className="h-5 w-5 animate-spin text-slate-400" /></div>
          ) : rows.length === 0 ? (
            <div className="text-center text-sm text-slate-400 py-8">还没有产品，点右上角「新建产品」创建</div>
          ) : (
            <div className="rounded border overflow-auto">
              <Table>
                <TableHeader><TableRow>
                  <TableHead>产品编号</TableHead><TableHead>名称</TableHead><TableHead className="text-center">测试项</TableHead>
                  <TableHead className="text-center">等效n</TableHead><TableHead>更新时间</TableHead><TableHead className="text-right">操作</TableHead>
                </TableRow></TableHeader>
                <TableBody>
                  {rows.map(r => (
                    <TableRow key={r.record_id}>
                      <TableCell className="font-mono text-xs">{r.product_code}</TableCell>
                      <TableCell className="text-sm">{r.product_name}</TableCell>
                      <TableCell className="text-center">{(r.config.test_items || []).length}</TableCell>
                      <TableCell className="text-center">{r.config.enable_eq_n ? '✓' : '—'}</TableCell>
                      <TableCell className="text-xs">{fmtTime(r.updated_at)}</TableCell>
                      <TableCell className="text-right space-x-1">
                        <Button size="sm" variant="outline" onClick={() => openEdit(r)}><Eye className="h-3 w-3 mr-1" />查看/编辑</Button>
                        <Button size="sm" variant="ghost" className="text-rose-600" onClick={() => del(r.product_code)}><Trash2 className="h-3 w-3" /></Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
