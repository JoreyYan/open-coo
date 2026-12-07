'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ArrowLeft, Loader2, Plus, ExternalLink, Target, Activity } from 'lucide-react'

interface Stage { phase: string; effective_date?: string; target: string }
interface Spec { lower?: number | null; upper?: number | null; standard?: number | null; tolerance_pct?: number | null }
interface Goal {
  id: string; goal_no: string; title: string
  product_code?: string | null; test_item?: string | null
  baseline?: string | null; stages?: Stage[]
  owner?: string | null; owner_name?: string | null
  status: string; doc_url?: string | null
  opened_by?: string | null; opened_by_name?: string | null
  remark?: string | null; created_at: string; closed_at?: string | null
  current_spec?: Spec | null
}

// 实测:调产线已有的质量分析接口,只取本目标那一项
interface Measured { label: string; cpk?: number | null; worst_dev_pct?: number | null; n?: number | null }

const ST_CLS: Record<string, string> = {
  '进行中': 'bg-blue-100 text-blue-700',
  '已达成': 'bg-emerald-100 text-emerald-700',
  '已关闭': 'bg-slate-100 text-slate-500',
}

const who = (email?: string | null, name?: string | null) => {
  const s = (name || email || '').trim()
  return s.includes('@') ? s.split('@')[0] : s
}
function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}
function specText(s?: Spec | null): string {
  if (!s) return ''
  if (s.lower != null && s.upper != null) return `[${s.lower}, ${s.upper}]`
  if (s.tolerance_pct != null) return `±${s.tolerance_pct}%`
  return ''
}
// Cpk 口径与产线导出一致:≥1.33 稳定 / 1~1.33 偏紧 / <1 能力不足
function cpkCls(v?: number | null): string {
  if (v == null) return 'text-slate-400'
  if (v >= 1.33) return 'text-emerald-600'
  if (v >= 1) return 'text-amber-600'
  return 'text-red-600'
}

export default function QualityGoalsPage() {
  const [rows, setRows] = useState<Goal[]>([])
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState('进行中')
  const [toast, setToast] = useState('')
  const [measured, setMeasured] = useState<Record<string, Measured | 'loading' | 'none'>>({})

  const [creating, setCreating] = useState(false)
  const [cBusy, setCBusy] = useState(false)
  const [cTitle, setCTitle] = useState('')
  const [cProd, setCProd] = useState('')
  const [cItem, setCItem] = useState('')
  const [cBase, setCBase] = useState('')
  const [cNearDate, setCNearDate] = useState('')
  const [cNearTarget, setCNearTarget] = useState('')
  const [cLongTarget, setCLongTarget] = useState('')
  const [cOwner, setCOwner] = useState('')

  async function load() {
    setLoading(true)
    try {
      const q = filter ? `?status=${encodeURIComponent(filter)}` : ''
      const d = await fetch(`/api/erp/quality/goals${q}`).then(r => r.json())
      setRows(d.items || [])
    } catch { setToast('加载失败') }
    setLoading(false)
  }
  useEffect(() => { load() }, [filter])   // eslint-disable-line react-hooks/exhaustive-deps

  // 实测:按需拉(一个目标一次),避免列表一上来就打一堆产线查询
  async function loadMeasured(g: Goal) {
    if (!g.product_code || !g.test_item) { setMeasured(m => ({ ...m, [g.id]: 'none' })); return }
    setMeasured(m => ({ ...m, [g.id]: 'loading' }))
    try {
      const d = await fetch(`/api/erp/production/quality-stats?product=${encodeURIComponent(g.product_code)}`)
        .then(r => r.json())
      const list: Record<string, unknown>[] = d.stats || d.items || []
      const hit = list.find(s => String(s.label || s.item || '') === g.test_item)
      if (!hit) { setMeasured(m => ({ ...m, [g.id]: 'none' })); return }
      setMeasured(m => ({
        ...m,
        [g.id]: {
          label: String(hit.label || hit.item || ''),
          cpk: (hit.cpk as number) ?? null,
          worst_dev_pct: (hit.worst_dev_pct as number) ?? (hit.max_dev_pct as number) ?? null,
          n: (hit.n as number) ?? (hit.count as number) ?? null,
        },
      }))
    } catch { setMeasured(m => ({ ...m, [g.id]: 'none' })) }
  }

  async function create() {
    if (!cTitle.trim()) { setToast('请填标题'); return }
    const stages: Stage[] = []
    if (cNearTarget.trim()) stages.push({ phase: '近期', effective_date: cNearDate || undefined, target: cNearTarget.trim() })
    if (cLongTarget.trim()) stages.push({ phase: '长期', target: cLongTarget.trim() })
    setCBusy(true)
    try {
      const d = await fetch('/api/erp/quality/goals', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title: cTitle.trim(), product_code: cProd.trim(), test_item: cItem.trim(),
          baseline: cBase.trim(), stages, owner_name: cOwner.trim(), by: myEmail(),
        }),
      }).then(r => r.json())
      if (!d.success) { setToast(d.error || '立项失败'); setCBusy(false); return }
      setToast(`已立项 ${d.goal_no}${d.doc?.url ? '，跟踪文档已建' : ''}`)
      setCreating(false)
      setCTitle(''); setCProd(''); setCItem(''); setCBase('')
      setCNearDate(''); setCNearTarget(''); setCLongTarget(''); setCOwner('')
      load()
    } catch { setToast('立项失败') }
    setCBusy(false)
  }

  async function setStatus(g: Goal, status: string) {
    try {
      await fetch(`/api/erp/quality/goals/${g.id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status }),
      })
      load()
    } catch { setToast('更新失败') }
  }

  return (
    <div className="p-6 max-w-[1500px] mx-auto">
      <div className="flex items-center gap-3 mb-1">
        <Link href="/erp"><Button variant="ghost" size="sm"><ArrowLeft className="w-4 h-4 mr-1" />返回</Button></Link>
        <h1 className="text-xl font-semibold text-slate-800 flex items-center gap-2">
          <Target className="w-5 h-5 text-blue-600" />品质目标
        </h1>
        <Button size="sm" className="ml-auto" onClick={() => setCreating(true)}>
          <Plus className="w-4 h-4 mr-1" />立项
        </Button>
      </div>
      <p className="text-xs text-slate-500 mb-4">
        一个目标 = 一个改进项目,立项即自动建飞书跟踪文档并发品质群。
        「现行规格」取自工位下发配置,「实测」取自产线数据,三者并排才看得出离目标还差多少。
      </p>

      <div className="flex gap-2 mb-3">
        {['进行中', '已达成', '已关闭', ''].map(s => (
          <button key={s || 'all'} onClick={() => setFilter(s)}
            className={`px-3 py-1 rounded text-xs border ${filter === s ? 'bg-slate-800 text-white border-slate-800' : 'bg-white text-slate-600 border-slate-200'}`}>
            {s || '全部'}
          </button>
        ))}
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-slate-500 text-sm py-10 justify-center">
          <Loader2 className="w-4 h-4 animate-spin" />加载中
        </div>
      ) : rows.length === 0 ? (
        <div className="text-center text-slate-400 text-sm py-14 border border-dashed rounded">
          还没有品质目标。点右上角「立项」新建一个,比如「磁芯感值范围下压」。
        </div>
      ) : (
        <div className="overflow-x-auto border rounded">
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-left">
              <tr className="text-slate-600">
                <th className="px-3 py-2.5 font-medium whitespace-nowrap">目标号</th>
                <th className="px-3 py-2.5 font-medium">标题</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap">产品 / 测试项</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap" title="立项时留底">立项时规格</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap bg-blue-50/50">现行规格</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap bg-blue-50/50">目标</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap bg-blue-50/50">实测</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap">负责人</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap">状态</th>
                <th className="px-3 py-2.5 font-medium whitespace-nowrap">文档</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(g => {
                const m = measured[g.id]
                return (
                  <tr key={g.id} className="border-t hover:bg-slate-50/60 align-top">
                    <td className="px-3 py-2.5 whitespace-nowrap font-mono text-xs text-slate-600">{g.goal_no}</td>
                    <td className="px-3 py-2.5 text-slate-800">{g.title}</td>
                    <td className="px-3 py-2.5 text-xs text-slate-600 whitespace-nowrap">
                      {g.product_code || <span className="text-slate-400">公司级</span>}
                      {g.test_item ? <span className="block text-slate-400">{g.test_item}</span> : null}
                    </td>
                    <td className="px-3 py-2.5 text-xs text-slate-500 whitespace-nowrap">{g.baseline || '—'}</td>
                    <td className="px-3 py-2.5 text-xs text-slate-700 whitespace-nowrap bg-blue-50/30">
                      {specText(g.current_spec) || <span className="text-slate-400">—</span>}
                    </td>
                    <td className="px-3 py-2.5 text-xs whitespace-nowrap bg-blue-50/30">
                      {(g.stages || []).length === 0 ? <span className="text-slate-400">—</span> :
                        (g.stages || []).map((s, i) => (
                          <div key={i} className="text-slate-700">
                            <span className="text-slate-400">{s.phase}</span>{' '}
                            {s.target}
                            {s.effective_date ? <span className="text-slate-400"> ({s.effective_date})</span> : null}
                          </div>
                        ))}
                    </td>
                    <td className="px-3 py-2.5 text-xs whitespace-nowrap bg-blue-50/30">
                      {m === 'loading' ? <Loader2 className="w-3.5 h-3.5 animate-spin text-slate-400" />
                        : m === 'none' ? <span className="text-slate-400">无数据</span>
                          : m ? (
                            <div>
                              <span className={cpkCls(m.cpk)}>Cpk {m.cpk != null ? m.cpk.toFixed(2) : '—'}</span>
                              {m.worst_dev_pct != null
                                ? <span className="block text-slate-500">最差偏差 {m.worst_dev_pct.toFixed(2)}%</span> : null}
                            </div>
                          ) : (
                            <button onClick={() => loadMeasured(g)}
                              className="text-blue-600 hover:underline inline-flex items-center gap-1">
                              <Activity className="w-3.5 h-3.5" />查实测
                            </button>
                          )}
                    </td>
                    <td className="px-3 py-2.5 text-xs text-slate-600 whitespace-nowrap">
                      {who(g.owner, g.owner_name) || '—'}
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      <span className={`px-2 py-0.5 rounded text-xs ${ST_CLS[g.status] || 'bg-slate-100 text-slate-500'}`}>
                        {g.status}
                      </span>
                      {g.status === '进行中' && (
                        <div className="mt-1 flex gap-1">
                          <button onClick={() => setStatus(g, '已达成')}
                            className="text-[11px] text-emerald-600 hover:underline">标达成</button>
                          <button onClick={() => setStatus(g, '已关闭')}
                            className="text-[11px] text-slate-400 hover:underline">关闭</button>
                        </div>
                      )}
                    </td>
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      {g.doc_url ? (
                        <a href={g.doc_url} target="_blank" rel="noreferrer"
                          className="text-blue-600 hover:underline inline-flex items-center gap-1 text-xs">
                          打开<ExternalLink className="w-3 h-3" />
                        </a>
                      ) : (
                        <button className="text-xs text-slate-400 hover:underline"
                          onClick={async () => {
                            await fetch(`/api/erp/quality/goals/${g.id}/doc`, { method: 'POST' })
                            load()
                          }}>补建</button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}

      <Dialog open={creating} onOpenChange={setCreating}>
        <DialogContent className="max-w-lg">
          <DialogHeader><DialogTitle>品质目标立项</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <div>
              <Label className="text-xs">标题 *</Label>
              <Input value={cTitle} onChange={e => setCTitle(e.target.value)} placeholder="如:磁芯感值范围下压" />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <Label className="text-xs">关联产品(留空=公司级)</Label>
                <Input value={cProd} onChange={e => setCProd(e.target.value)} placeholder="ZZ-H2500011" />
              </div>
              <div>
                <Label className="text-xs">测试项</Label>
                <Input value={cItem} onChange={e => setCItem(e.target.value)} placeholder="Lx_2-3(uH) / 等效n" />
              </div>
            </div>
            <div>
              <Label className="text-xs">立项时现行规格(留空自动从工位配置带)</Label>
              <Input value={cBase} onChange={e => setCBase(e.target.value)} placeholder="±5%" />
            </div>
            <div className="border-t pt-3">
              <div className="text-xs text-slate-500 mb-2">分阶段目标</div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <Label className="text-xs">近期目标</Label>
                  <Input value={cNearTarget} onChange={e => setCNearTarget(e.target.value)} placeholder="+2%/-3%" />
                </div>
                <div>
                  <Label className="text-xs">近期目标生效日</Label>
                  <Input type="date" value={cNearDate} onChange={e => setCNearDate(e.target.value)} />
                </div>
              </div>
              <div className="mt-3">
                <Label className="text-xs">长期目标</Label>
                <Input value={cLongTarget} onChange={e => setCLongTarget(e.target.value)} placeholder="±1.5%" />
              </div>
            </div>
            <div>
              <Label className="text-xs">负责人</Label>
              <Input value={cOwner} onChange={e => setCOwner(e.target.value)} placeholder="负责人" />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCreating(false)}>取消</Button>
            <Button onClick={create} disabled={cBusy}>
              {cBusy ? <Loader2 className="w-4 h-4 mr-1 animate-spin" /> : null}立项并建文档
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {toast && (
        <div className="fixed bottom-6 right-6 bg-slate-800 text-white text-sm px-4 py-2 rounded shadow"
          onAnimationEnd={() => setToast('')}>
          {toast}
          <button className="ml-3 text-slate-300" onClick={() => setToast('')}>×</button>
        </div>
      )}
    </div>
  )
}
