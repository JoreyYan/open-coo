'use client'

import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { API_BASE_URL } from '@/lib/api-config'
import { useWwApi } from '@/lib/ww-kitting'
import { specProblems, eqnRoles } from '@/lib/specCheck'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { ArrowLeft, RefreshCw, Loader2, Save, Plus, Settings2, Trash2 } from 'lucide-react'

interface Station {
  record_id: string
  deployment_id: string
  company: string
  line: string
  station: string
  note: string
  active: string
  registered_at: number | null
}
interface ParamRow {
  record_id: string
  deployment_id: string
  product_code: string
  product_name: string
  version: number
  updated_at: number | null
  updated_by: string
}
interface TestItem {
  test_type: string
  pins: string
  symbol?: string | null
  standard_value: number | null
  lower_limit: number | null
  upper_limit: number | null
  tolerance_pct: number | null
  tolerance_mode?: string
  unit: string | null
}
interface ProductConfig {
  product_code?: string
  product_name?: string
  test_items?: TestItem[]
  eq_n_vars?: any
  enable_eq_n?: boolean
  require_record_number?: boolean
  require_core_number?: boolean
  [k: string]: any
}
interface Template { product_code: string; product_name: string; config: ProductConfig }

function fmtTime(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}
function num(v: any): number | null {
  if (v === '' || v === null || v === undefined) return null
  const n = Number(v)
  return Number.isNaN(n) ? null : n
}

export default function DeployPage() {
  // 下发和撤回带登录身份提交:后端按登录人记「更新人」,不登录改不了规格
  const { authenticatedFetch } = useWwApi()
  const [stations, setStations] = useState<Station[]>([])
  const [params, setParams] = useState<ParamRow[]>([])
  const [templates, setTemplates] = useState<Template[]>([])
  const [selectedDep, setSelectedDep] = useState<string>('')
  const [loading, setLoading] = useState(true)
  const [msg, setMsg] = useState('')

  // 参数编辑器
  const [editing, setEditing] = useState<ProductConfig | null>(null)
  const [editingCode, setEditingCode] = useState('')
  const [saving, setSaving] = useState(false)

  async function loadStations() {
    const d = await fetch(`${API_BASE_URL}/api/erp/deploy/stations`).then(r => r.json())
    if (d.ok) setStations(d.stations)
  }
  async function loadTemplates() {
    const d = await fetch(`${API_BASE_URL}/api/erp/deploy/templates`).then(r => r.json())
    if (d.ok) setTemplates(d.templates)
  }
  async function loadParams(dep: string) {
    if (!dep) { setParams([]); return }
    const d = await fetch(`${API_BASE_URL}/api/erp/deploy/params?deployment_id=${encodeURIComponent(dep)}`).then(r => r.json())
    if (d.ok) setParams(d.params)
  }

  useEffect(() => {
    (async () => {
      setLoading(true)
      await Promise.all([loadStations(), loadTemplates()])
      setLoading(false)
    })()
  }, [])
  useEffect(() => { loadParams(selectedDep) }, [selectedDep])

  const selectedStation = useMemo(() => stations.find(s => s.deployment_id === selectedDep), [stations, selectedDep])
  const deployedCodes = useMemo(() => new Set(params.map(p => p.product_code)), [params])
  const addableTemplates = useMemo(() => templates.filter(t => !deployedCodes.has(t.product_code)), [templates, deployedCodes])

  async function toggleActive(s: Station) {
    const next = s.active === '启用' ? '停用' : '启用'
    await fetch(`${API_BASE_URL}/api/erp/deploy/station/${s.record_id}`, {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ active: next }),
    })
    await loadStations()
  }

  // 下发新产品（用模板初始化）
  async function addProduct(tpl: Template) {
    if (!selectedDep) return
    setSaving(true); setMsg('')
    try {
      const cfg = { ...tpl.config, product_code: tpl.product_code, product_name: tpl.product_name }
      const d = await authenticatedFetch('/api/erp/deploy/param', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ deployment_id: selectedDep, product_code: tpl.product_code, product_name: tpl.product_name, config: cfg }),
      }).then(r => r.json())
      if (d.ok) { setMsg(`已下发 ${tpl.product_code} (v${d.version})`); await loadParams(selectedDep) }
      else setMsg(`下发失败：${d.error}`)
    } finally { setSaving(false) }
  }

  // 撤回下发（删除该工位该产品）
  async function removeProduct(code: string) {
    if (!confirm(`确定撤回 ${code} 吗？\n\n产线软件下次同步后，这个产品会从设备上移除（本地文件归档，不删数据）。之后可重新下发恢复。`)) return
    setSaving(true); setMsg('')
    try {
      const d = await authenticatedFetch(`/api/erp/deploy/param?deployment_id=${encodeURIComponent(selectedDep)}&product_code=${encodeURIComponent(code)}`, {
        method: 'DELETE',
      }).then(r => r.json())
      if (d.ok) {
        setMsg(`已撤回 ${code}（软件下次同步生效）`)
        if (editingCode === code) { setEditing(null); setEditingCode('') }
        await loadParams(selectedDep)
      } else setMsg(`撤回失败：${d.error}`)
    } finally { setSaving(false) }
  }

  // 打开参数编辑
  async function openEdit(code: string) {
    const d = await fetch(`${API_BASE_URL}/api/erp/deploy/param?deployment_id=${encodeURIComponent(selectedDep)}&product_code=${encodeURIComponent(code)}`).then(r => r.json())
    if (d.ok) { setEditing(d.config); setEditingCode(code) }
    else setMsg(`读取失败：${d.error}`)
  }

  // 新增测试项(类型/引脚/单位/判定/中心值/公差或上下限)
  const TYPES = ['Lx', 'Lk', 'Cx', 'Dcr', 'Q', 'Turn', 'Acr', 'Zx']
  const UNITS = ['', 'uH', 'mH', 'nF', 'pF', 'mOhm', 'Ohm', 'kOhm', 'MOhm']
  const [newItem, setNewItem] = useState({ test_type: 'Dcr', pins: '', unit: 'mOhm', tolerance_mode: 'pm', standard_value: '', tolerance_pct: '', lower_limit: '', upper_limit: '', symbol: '', description: '' })
  function addItem() {
    if (!editing) return
    const t = newItem.test_type.trim(), pins = newItem.pins.trim()
    if (!t || !/^\d+-\d+$/.test(pins)) { setMsg('新增测试项：引脚要写成 7-8 这种格式'); return }
    if ((editing.test_items || []).some(it => it.test_type === t && it.pins === pins)) { setMsg(`新增测试项：${t}_${pins} 已存在`); return }
    const std = num(newItem.standard_value), tol = num(newItem.tolerance_pct)
    let lo = num(newItem.lower_limit), hi = num(newItem.upper_limit)
    const mode = newItem.tolerance_mode
    if (mode === 'pm') {
      if (std == null || tol == null) { setMsg('新增测试项：±% 模式要填中心值和公差%'); return }
      lo = Number((std * (1 - tol / 100)).toFixed(5)); hi = Number((std * (1 + tol / 100)).toFixed(5))
    } else if (mode === 'max') { if (hi == null) { setMsg('新增测试项：≤上限 模式要填上限'); return }; lo = null }
    else if (mode === 'min') { if (lo == null) { setMsg('新增测试项：≥下限 模式要填下限'); return }; hi = null }
    else { if (lo == null || hi == null) { setMsg('新增测试项：区间模式要填下限和上限'); return } }
    const item: TestItem = {
      test_type: t, pins, unit: newItem.unit || null, tolerance_mode: mode,
      standard_value: std ?? (mode === 'max' ? hi : mode === 'min' ? lo : (lo != null && hi != null ? Number(((lo + hi) / 2).toFixed(5)) : null)),
      tolerance_pct: mode === 'pm' ? tol : null, lower_limit: lo, upper_limit: hi,
      symbol: newItem.symbol.trim().toUpperCase(),
    }
    ;(item as any).description = newItem.description.trim()
    setEditing(prev => prev ? { ...prev, test_items: [...(prev.test_items || []), item] } : prev)
    setNewItem({ test_type: 'Dcr', pins: '', unit: 'mOhm', tolerance_mode: 'pm', standard_value: '', tolerance_pct: '', lower_limit: '', upper_limit: '', symbol: '', description: '' })
    setMsg(`已加入 ${t}_${pins}，点右上「保存并下发」才生效`)
  }
  function removeItem(idx: number) {
    setEditing(prev => {
      if (!prev) return prev
      const items = [...(prev.test_items || [])]
      const it = items[idx]
      if (!window.confirm(`删除测试项 ${it.test_type}_${it.pins}？保存并下发后工位就不再测这一项。`)) return prev
      items.splice(idx, 1)
      return { ...prev, test_items: items }
    })
  }
  function setMode(idx: number, mode: string) {
    setEditing(prev => {
      if (!prev) return prev
      const items = [...(prev.test_items || [])]
      const it = { ...items[idx], tolerance_mode: mode }
      const std = num(it.standard_value), tol = num(it.tolerance_pct)
      if (mode === 'pm' && std != null && tol != null) {
        it.lower_limit = Number((std * (1 - tol / 100)).toFixed(5)); it.upper_limit = Number((std * (1 + tol / 100)).toFixed(5))
      }
      if (mode === 'max') it.lower_limit = null
      if (mode === 'min') it.upper_limit = null
      items[idx] = it
      return { ...prev, test_items: items }
    })
  }
  const pctOf = (v: number | null | undefined, std: number | null | undefined) =>
    v != null && std ? `${((v / std - 1) * 100) >= 0 ? '+' : ''}${((v / std - 1) * 100).toFixed(1)}%` : ''

  function updateItem(idx: number, field: keyof TestItem, value: any) {
    setEditing(prev => {
      if (!prev) return prev
      const items = [...(prev.test_items || [])]
      const it = { ...items[idx], [field]: value }
      // pm 模式：改中心值或公差% → 重算上下限
      if ((it.tolerance_mode === 'pm' || !it.tolerance_mode) && (field === 'standard_value' || field === 'tolerance_pct')) {
        const std = num(it.standard_value), tol = num(it.tolerance_pct)
        if (std != null && tol != null) {
          it.lower_limit = Number((std * (1 - tol / 100)).toFixed(5))
          it.upper_limit = Number((std * (1 + tol / 100)).toFixed(5))
        }
      }
      items[idx] = it
      return { ...prev, test_items: items }
    })
  }
  function updateEqN(field: string, value: any) {
    setEditing(prev => {
      if (!prev) return prev
      const en = { ...(prev.eq_n_vars || {}), [field]: value }
      const std = num(en.n_standard), tol = num(en.n_tolerance_pct)
      if ((field === 'n_standard' || field === 'n_tolerance_pct') && std != null && tol != null) {
        en.n_lower = Number((std * (1 - tol / 100)).toFixed(5))
        en.n_upper = Number((std * (1 + tol / 100)).toFixed(5))
      }
      return { ...prev, eq_n_vars: en }
    })
  }

  async function saveEdit() {
    if (!editing || !editingCode) return
    setSaving(true); setMsg('')
    try {
      // 数值字段转 number
      const cfg: ProductConfig = { ...editing }
      const icid = num((editing as any).instrument_config_id)
      if (icid != null) cfg.instrument_config_id = icid
      cfg.test_items = (editing.test_items || []).map(it => ({
        ...it,
        standard_value: num(it.standard_value),
        lower_limit: num(it.lower_limit),
        upper_limit: num(it.upper_limit),
        tolerance_pct: num(it.tolerance_pct),
      }))
      // 有问题照样能存(业主:有问题照存、标出来,不能挡),只是先确认一下,存完红字提示
      const problems = specProblems(cfg)
      if (problems.length && !window.confirm(`这份规格有问题：\n\n${problems.join('\n')}\n\n工位 1.7.7 起遇到这种规格，会把等效 n 显示为缺项、整台判不合格。\n仍然保存并下发吗？`)) return
      const d = await authenticatedFetch('/api/erp/deploy/param', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ deployment_id: selectedDep, product_code: editingCode, product_name: cfg.product_name, config: cfg }),
      }).then(r => r.json())
      const warns: string[] = d.warnings || []
      if (d.ok) { setMsg(warns.length ? `⚠ 已保存 ${editingCode} → v${d.version}，但规格有问题：${warns.join('；')}` : `已保存 ${editingCode} → v${d.version}（软件下次同步生效）`); setEditing(null); setEditingCode(''); await loadParams(selectedDep) }
      else setMsg(`保存失败：${d.error}`)
    } finally { setSaving(false) }
  }

  return (
    <div className="container mx-auto p-6 space-y-4">
      <div className="flex items-center gap-3">
        <Link href="/erp"><Button variant="ghost" size="sm"><ArrowLeft className="h-4 w-4 mr-1" />返回 ERP</Button></Link>
        <div>
          <h1 className="text-2xl font-bold">工位参数下发</h1>
          <p className="text-sm text-slate-500">按工位远程管控产品参数（中心值/公差）；产线软件只读，自动同步</p>
        </div>
      </div>

      {msg && <div className={`text-sm px-3 py-2 rounded border ${msg.startsWith('⚠') ? 'bg-rose-50 text-rose-700 border-rose-200 font-medium' : 'bg-blue-50 text-blue-700 border-blue-200'}`}>{msg}</div>}

      {loading ? (
        <div className="flex justify-center py-16"><Loader2 className="h-6 w-6 animate-spin text-slate-400" /></div>
      ) : (
        <>
          {/* 工位列表 */}
          <Card>
            <CardHeader className="pb-2"><CardTitle className="text-base">工位列表（{stations.length}）</CardTitle></CardHeader>
            <CardContent>
              {stations.length === 0 ? (
                <div className="text-sm text-slate-400 py-6 text-center">暂无工位。产线软件首次启动注册后会出现在这里。</div>
              ) : (
                <div className="rounded border overflow-auto">
                  <Table>
                    <TableHeader><TableRow>
                      <TableHead>工位ID</TableHead><TableHead>公司</TableHead><TableHead>产线</TableHead>
                      <TableHead>工段</TableHead><TableHead>状态</TableHead><TableHead>操作</TableHead>
                    </TableRow></TableHeader>
                    <TableBody>
                      {stations.map(s => (
                        <TableRow key={s.record_id} className={selectedDep === s.deployment_id ? 'bg-blue-50/50' : ''}>
                          <TableCell className="font-mono text-xs">{s.deployment_id}</TableCell>
                          <TableCell>{s.company}</TableCell><TableCell>{s.line}</TableCell><TableCell>{s.station}</TableCell>
                          <TableCell><Badge variant={s.active === '启用' ? 'default' : 'secondary'}>{s.active}</Badge></TableCell>
                          <TableCell className="space-x-2">
                            <Button size="sm" variant="outline" onClick={() => setSelectedDep(s.deployment_id)}><Settings2 className="h-3 w-3 mr-1" />配参数</Button>
                            <Button size="sm" variant="ghost" onClick={() => toggleActive(s)}>{s.active === '启用' ? '停用' : '启用'}</Button>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </CardContent>
          </Card>

          {/* 参数下发 */}
          {selectedStation && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-base">
                  参数下发 · {selectedStation.company}/{selectedStation.line}/{selectedStation.station}
                  <span className="ml-2 font-mono text-xs text-slate-400">{selectedDep}</span>
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* 已下发产品 */}
                <div>
                  <Label className="text-xs text-slate-500">已下发产品（{params.length}）</Label>
                  <div className="rounded border overflow-auto mt-1">
                    <Table>
                      <TableHeader><TableRow>
                        <TableHead>产品</TableHead><TableHead>版本</TableHead><TableHead>更新时间</TableHead><TableHead>更新人</TableHead><TableHead>操作</TableHead>
                      </TableRow></TableHeader>
                      <TableBody>
                        {params.length === 0 ? (
                          <TableRow><TableCell colSpan={5} className="text-center text-slate-400 text-sm py-4">还没给这个工位下发产品，从下方添加</TableCell></TableRow>
                        ) : params.map(p => (
                          <TableRow key={p.record_id}>
                            <TableCell><span className="font-mono text-xs">{p.product_code}</span> <span className="text-xs text-slate-500">{p.product_name}</span></TableCell>
                            <TableCell><Badge variant="secondary">v{p.version}</Badge></TableCell>
                            <TableCell className="text-xs">{fmtTime(p.updated_at)}</TableCell>
                            <TableCell className="text-xs">{p.updated_by && p.updated_by !== 'ERP' ? p.updated_by : <span className="text-slate-400">未记录</span>}</TableCell>
                            <TableCell className="space-x-2">
                              <Button size="sm" variant="outline" onClick={() => openEdit(p.product_code)}>编辑参数</Button>
                              <Button size="sm" variant="ghost" className="text-rose-600 hover:text-rose-700 hover:bg-rose-50" disabled={saving} onClick={() => removeProduct(p.product_code)}>
                                <Trash2 className="h-3 w-3 mr-1" />撤回
                              </Button>
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                </div>

                {/* 添加产品 */}
                {addableTemplates.length > 0 && (
                  <div className="flex items-center gap-2">
                    <Label className="text-xs text-slate-500">下发新产品：</Label>
                    <Select onValueChange={(code) => { const t = templates.find(x => x.product_code === code); if (t) addProduct(t) }}>
                      <SelectTrigger className="w-72 h-9"><SelectValue placeholder="选一个产品模板下发..." /></SelectTrigger>
                      <SelectContent>
                        {addableTemplates.map(t => <SelectItem key={t.product_code} value={t.product_code}>{t.product_code} - {t.product_name}</SelectItem>)}
                      </SelectContent>
                    </Select>
                    {saving && <Loader2 className="h-4 w-4 animate-spin text-slate-400" />}
                  </div>
                )}
              </CardContent>
            </Card>
          )}

          {/* 参数编辑器 */}
          {editing && (
            <Card className="border-blue-300">
              <CardHeader className="pb-2 flex-row items-center justify-between">
                <CardTitle className="text-base">编辑参数 · {editingCode}</CardTitle>
                <div className="flex gap-2">
                  <Button size="sm" variant="ghost" onClick={() => { setEditing(null); setEditingCode('') }}>取消</Button>
                  <Button size="sm" onClick={saveEdit} disabled={saving}>{saving ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Save className="h-4 w-4 mr-1" />}保存并下发（版本+1）</Button>
                </div>
              </CardHeader>
              <CardContent>
                <div className="flex items-center gap-3 mb-3 p-3 rounded border bg-slate-50">
                  <Label className="text-xs text-slate-600 shrink-0">配置号（仪器配置ID）</Label>
                  <Input className="h-8 w-24 bg-white" value={(editing as any).instrument_config_id ?? ''}
                    onChange={e => setEditing(prev => prev ? { ...prev, instrument_config_id: e.target.value } : prev)} />
                  <span className="text-xs text-slate-400">对应仪器面板上的配置编号，软件初始化时按它调仪器配置</span>
                </div>
                <div className="flex items-center gap-4 mb-3 p-3 rounded border bg-blue-50/60 flex-wrap">
                  <Label className="text-xs text-slate-600 shrink-0">磁芯编号必填（扫码/非扫码分开）</Label>
                  <label className="text-xs flex items-center gap-1.5">
                    <input type="checkbox"
                      checked={(editing as any).require_core_number_scan ?? Boolean((editing as any).require_core_number)}
                      onChange={e => setEditing(prev => prev ? { ...prev, require_core_number_scan: e.target.checked } : prev)} />
                    扫码枪模式必填
                  </label>
                  <label className="text-xs flex items-center gap-1.5">
                    <input type="checkbox"
                      checked={(editing as any).require_core_number_manual ?? Boolean((editing as any).require_core_number)}
                      onChange={e => setEditing(prev => prev ? { ...prev, require_core_number_manual: e.target.checked } : prev)} />
                    非扫码(手动)模式必填
                  </label>
                  <span className="text-[11px] text-slate-400">
                    不勾时按模板默认（{Boolean((editing as any).require_core_number) ? '必填' : '选填'}）；勾/不勾都只影响本工位，点右上「保存并下发」后工位软件自动同步
                  </span>
                </div>
                <div className="flex items-center gap-4 mb-3 p-3 rounded border bg-emerald-50/60 flex-wrap">
                  <Label className="text-xs text-slate-600 shrink-0">测试记录上传</Label>
                  <label className="text-xs flex items-center gap-1.5">
                    <input type="checkbox"
                      checked={String((editing as any).upload_channel || '').toLowerCase() === 'erp'}
                      onChange={e => setEditing(prev => {
                        if (!prev) return prev
                        const next: any = { ...prev }
                        if (e.target.checked) next.upload_channel = 'erp'
                        else delete next.upload_channel
                        return next
                      })} />
                    直传 ERP（不经飞书）
                  </label>
                  <span className="text-[11px] text-slate-400">
                    勾上后本工位所有测试记录都直接传到 ERP，不再写飞书；取消勾选就回到飞书。新码（铝壳 9 位码）不管勾不勾都直传。需要工位软件 1.7.7 及以上
                  </span>
                </div>
                <div className="rounded border overflow-auto">
                  <Table>
                    <TableHeader><TableRow>
                      <TableHead>测试项</TableHead>
                      <TableHead className="text-center" title="等效 n = √((A−B)/C) 按这里的符号找测试项">符号</TableHead>
                      <TableHead>判定</TableHead>
                      <TableHead className="text-right">中心值</TableHead><TableHead className="text-right">公差%</TableHead>
                      <TableHead className="text-right">下限</TableHead><TableHead className="text-right">上限</TableHead>
                      <TableHead className="w-10" />
                    </TableRow></TableHeader>
                    <TableBody className="text-xs">
                      {(editing.test_items || []).map((it, idx) => {
                        const isPm = !it.tolerance_mode || it.tolerance_mode === 'pm'
                        const isMax = it.tolerance_mode === 'max'
                        const isMin = it.tolerance_mode === 'min'
                        return (
                          <TableRow key={idx}>
                            <TableCell className="font-mono">{it.test_type}_{it.pins}{it.unit ? ` (${it.unit})` : ''}</TableCell>
                            <TableCell className="text-center">
                              <Input className="h-7 w-12 text-center font-mono" value={it.symbol ?? ''} placeholder="—"
                                onChange={e => updateItem(idx, 'symbol', e.target.value.toUpperCase())} />
                            </TableCell>
                            <TableCell className="text-slate-500">
                              <select className="h-7 border rounded px-1 text-xs bg-white" value={it.tolerance_mode || 'pm'} onChange={e => setMode(idx, e.target.value)}>
                                <option value="pm">±%</option><option value="range">区间</option><option value="max">≤上限</option><option value="min">≥下限</option>
                              </select>
                              {!isPm && !isMax && !isMin && num(it.standard_value) ? (
                                <div className="text-[10px] text-slate-400 mt-0.5 font-mono">{pctOf(num(it.lower_limit), num(it.standard_value))} / {pctOf(num(it.upper_limit), num(it.standard_value))}</div>
                              ) : null}
                            </TableCell>
                            <TableCell className="text-right">
                              <Input className="h-7 w-24 text-right" value={it.standard_value ?? ''} disabled={!isPm}
                                onChange={e => updateItem(idx, 'standard_value', e.target.value)} />
                            </TableCell>
                            <TableCell className="text-right">
                              <Input className="h-7 w-20 text-right" value={it.tolerance_pct ?? ''} disabled={!isPm}
                                onChange={e => updateItem(idx, 'tolerance_pct', e.target.value)} />
                            </TableCell>
                            <TableCell className="text-right">
                              <Input className="h-7 w-24 text-right" value={it.lower_limit ?? ''} disabled={isPm || isMax}
                                onChange={e => updateItem(idx, 'lower_limit', e.target.value)} />
                            </TableCell>
                            <TableCell className="text-right">
                              <Input className="h-7 w-24 text-right" value={it.upper_limit ?? ''} disabled={isPm || isMin}
                                onChange={e => updateItem(idx, 'upper_limit', e.target.value)} />
                            </TableCell>
                            <TableCell className="text-center">
                              <button className="text-slate-400 hover:text-red-600" title="删除此测试项" onClick={() => removeItem(idx)}><Trash2 className="h-3.5 w-3.5" /></button>
                            </TableCell>
                          </TableRow>
                        )
                      })}
                      {/* 新增测试项 */}
                      <TableRow className="bg-emerald-50/40">
                        <TableCell>
                          <div className="flex items-center gap-1">
                            <select className="h-7 border rounded px-1 text-xs bg-white" value={newItem.test_type} onChange={e => setNewItem({ ...newItem, test_type: e.target.value })}>
                              {TYPES.map(t => <option key={t} value={t}>{t}</option>)}
                            </select>
                            <span className="text-slate-400">_</span>
                            <Input className="h-7 w-16 font-mono" placeholder="7-8" value={newItem.pins} onChange={e => setNewItem({ ...newItem, pins: e.target.value })} />
                            <select className="h-7 border rounded px-1 text-xs bg-white" value={newItem.unit} onChange={e => setNewItem({ ...newItem, unit: e.target.value })}>
                              {UNITS.map(u => <option key={u} value={u}>{u || '无单位'}</option>)}
                            </select>
                          </div>
                          <Input className="h-7 mt-1 text-xs" placeholder="说明(选填)，如 NTC 100kΩ ±10%" value={newItem.description} onChange={e => setNewItem({ ...newItem, description: e.target.value })} />
                        </TableCell>
                        <TableCell className="text-center">
                          <Input className="h-7 w-12 text-center font-mono" placeholder="—" value={newItem.symbol} onChange={e => setNewItem({ ...newItem, symbol: e.target.value.toUpperCase() })} />
                        </TableCell>
                        <TableCell>
                          <select className="h-7 border rounded px-1 text-xs bg-white" value={newItem.tolerance_mode} onChange={e => setNewItem({ ...newItem, tolerance_mode: e.target.value })}>
                            <option value="pm">±%</option><option value="range">区间</option><option value="max">≤上限</option><option value="min">≥下限</option>
                          </select>
                        </TableCell>
                        <TableCell className="text-right"><Input className="h-7 w-24 text-right" placeholder="中心值" value={newItem.standard_value} disabled={newItem.tolerance_mode !== 'pm'} onChange={e => setNewItem({ ...newItem, standard_value: e.target.value })} /></TableCell>
                        <TableCell className="text-right"><Input className="h-7 w-20 text-right" placeholder="±%" value={newItem.tolerance_pct} disabled={newItem.tolerance_mode !== 'pm'} onChange={e => setNewItem({ ...newItem, tolerance_pct: e.target.value })} /></TableCell>
                        <TableCell className="text-right"><Input className="h-7 w-24 text-right" placeholder="下限" value={newItem.lower_limit} disabled={newItem.tolerance_mode === 'pm' || newItem.tolerance_mode === 'max'} onChange={e => setNewItem({ ...newItem, lower_limit: e.target.value })} /></TableCell>
                        <TableCell className="text-right"><Input className="h-7 w-24 text-right" placeholder="上限" value={newItem.upper_limit} disabled={newItem.tolerance_mode === 'pm' || newItem.tolerance_mode === 'min'} onChange={e => setNewItem({ ...newItem, upper_limit: e.target.value })} /></TableCell>
                        <TableCell className="text-center">
                          <Button size="sm" className="h-7 text-xs bg-emerald-600 hover:bg-emerald-700" onClick={addItem}><Plus className="h-3.5 w-3.5 mr-1" />添加</Button>
                        </TableCell>
                      </TableRow>
                      {editing.enable_eq_n && editing.eq_n_vars && (
                        <TableRow className="bg-amber-50/40">
                          <TableCell>
                            <div className="font-mono font-semibold">等效n = √((A−B)/C)</div>
                            <div className="mt-0.5 space-x-2 text-[11px] font-mono">
                              {eqnRoles(editing).map(r => (
                                <span key={r.letter} className={r.item ? 'text-slate-500' : 'text-rose-600 font-semibold'}>
                                  {r.letter}={r.item ?? '没有标这个符号的测试项'}
                                </span>
                              ))}
                            </div>
                          </TableCell>
                          <TableCell />
                          <TableCell className="text-slate-500">±%</TableCell>
                          <TableCell className="text-right">
                            <Input className="h-7 w-24 text-right" value={editing.eq_n_vars.n_standard ?? ''}
                              onChange={e => updateEqN('n_standard', e.target.value)} />
                          </TableCell>
                          <TableCell className="text-right">
                            <Input className="h-7 w-20 text-right" value={editing.eq_n_vars.n_tolerance_pct ?? ''}
                              onChange={e => updateEqN('n_tolerance_pct', e.target.value)} />
                          </TableCell>
                          <TableCell className="text-right text-slate-500">{editing.eq_n_vars.n_lower ?? '—'}</TableCell>
                          <TableCell className="text-right text-slate-500">{editing.eq_n_vars.n_upper ?? '—'}</TableCell>
                        </TableRow>
                      )}
                    </TableBody>
                  </Table>
                </div>
                {/* 金样校验(扣偏校验):标准磁芯标称值在这里配,随配置下发;软件v1.6.0起支持 */}
                <div className="mt-4 p-3 rounded border bg-emerald-50/40 space-y-2">
                  <div className="flex items-center gap-3 flex-wrap">
                    <label className="text-sm font-medium text-slate-700 flex items-center gap-2">
                      <input type="checkbox"
                        checked={Boolean((editing as any).golden_sample?.enabled)}
                        onChange={e => setEditing((p: any) => p ? { ...p, golden_sample: { tolerance_pct: 0.5, items: [], ...(p.golden_sample || {}), enabled: e.target.checked } } : p)} />
                      启用扣偏校验（金样）
                    </label>
                    <span className="text-xs text-slate-500">启用后设备每次初始化/换产品必须先测标准磁芯,误差达标才解锁正式测试</span>
                    {Boolean((editing as any).golden_sample?.enabled) && (
                      <span className="flex items-center gap-1 text-xs text-slate-600">
                        误差阈值 ±
                        <Input className="h-7 w-16 text-right" value={(editing as any).golden_sample?.tolerance_pct ?? 0.5}
                          onChange={e => setEditing((p: any) => p ? { ...p, golden_sample: { ...(p.golden_sample || {}), tolerance_pct: e.target.value === '' ? '' : Number(e.target.value) || 0 } } : p)} />
                        %
                      </span>
                    )}
                  </div>
                  {Boolean((editing as any).golden_sample?.enabled) && (
                    <>
                      <div className="flex items-center gap-2">
                        <span className="text-xs text-slate-500">标准磁芯标称值（只校验列出的项）:</span>
                        <Button size="sm" variant="outline" className="h-7 text-xs"
                          onClick={() => setEditing((p: any) => {
                            if (!p) return p
                            const cand = (p.test_items || [])
                              .filter((t: any) => ['Lx', 'Lk'].includes(String(t.test_type)))
                              .map((t: any) => ({ test_type: t.test_type, pins: t.pins, standard_value: t.standard_value ?? '' }))
                            return { ...p, golden_sample: { ...(p.golden_sample || {}), items: cand } }
                          })}>
                          从测试项生成(Lx/Lk)
                        </Button>
                        <Button size="sm" variant="ghost" className="h-7 text-xs"
                          onClick={() => setEditing((p: any) => p ? { ...p, golden_sample: { ...(p.golden_sample || {}), items: [...((p.golden_sample || {}).items || []), { test_type: 'Lx', pins: '', standard_value: '' }] } } : p)}>
                          + 加一行
                        </Button>
                      </div>
                      {(((editing as any).golden_sample?.items) || []).length > 0 && (
                        <table className="text-xs">
                          <thead><tr className="text-slate-400"><th className="text-left pr-3 py-0.5">测试项</th><th className="text-left pr-3">引脚</th><th className="text-left pr-3">标准值(显示单位)</th><th /></tr></thead>
                          <tbody>
                            {(((editing as any).golden_sample?.items) || []).map((it: any, gi: number) => (
                              <tr key={gi}>
                                <td className="pr-3 py-0.5">
                                  <select className="h-7 border rounded px-1 bg-white" value={it.test_type || 'Lx'}
                                    onChange={e => setEditing((p: any) => { const items = [...p.golden_sample.items]; items[gi] = { ...items[gi], test_type: e.target.value }; return { ...p, golden_sample: { ...p.golden_sample, items } } })}>
                                    {['Turn', 'Lx', 'Lk', 'Cx', 'Dcr'].map(t => <option key={t}>{t}</option>)}
                                  </select>
                                </td>
                                <td className="pr-3"><Input className="h-7 w-20" placeholder="如 2-3" value={it.pins ?? ''}
                                  onChange={e => setEditing((p: any) => { const items = [...p.golden_sample.items]; items[gi] = { ...items[gi], pins: e.target.value }; return { ...p, golden_sample: { ...p.golden_sample, items } } })} /></td>
                                <td className="pr-3"><Input className="h-7 w-28 text-right" value={it.standard_value ?? ''}
                                  onChange={e => setEditing((p: any) => { const items = [...p.golden_sample.items]; items[gi] = { ...items[gi], standard_value: e.target.value === '' ? '' : Number(e.target.value) }; return { ...p, golden_sample: { ...p.golden_sample, items } } })} /></td>
                                <td><button className="text-red-400 hover:text-red-600 text-xs"
                                  onClick={() => setEditing((p: any) => { const items = p.golden_sample.items.filter((_: any, j: number) => j !== gi); return { ...p, golden_sample: { ...p.golden_sample, items } } })}>删</button></td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                      <p className="text-[11px] text-slate-400">标准值填标准磁芯的实测标定值,单位与测试项显示单位一致(Lx=uH等)。设备端软件需 v1.6.0+。</p>
                    </>
                  )}
                </div>
                <p className="text-xs text-slate-400 mt-2">保存后版本+1，产线软件下次同步会自动拉取覆盖。中心值/公差% 改动会自动重算上下限。</p>
              </CardContent>
            </Card>
          )}
        </>
      )}
    </div>
  )
}
