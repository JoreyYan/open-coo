'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, RefreshCw, ShieldCheck, CheckCircle2, AlertTriangle, Info } from 'lucide-react'
import { SITE } from '@/lib/site'

interface PatrolRow {
  id: string; patrol_date: string; scope: string; status: string
  alert_count: number; warn_count: number
  signed_by: string | null; signed_at: string | null; sign_note: string | null
  generated_by: string | null; created_at: string; updated_at: string
}
interface Finding { level: 'alert' | 'warn' | 'info'; text: string; ref?: string }
interface StationRow {
  product_code: string; company: string; line: string; station: string
  records: number; pass: number; fail: number; units: number
  qualified: number; warning: number; unqualified: number; no_id: number
  retest_max: number; retest_gt3: string[]; unqualified_ids: string[]; warning_ids: string[]
}
interface Detail { key: string; dm: number; recv: number; delta_pct: number; excess_pct: number; lo: number | null; hi: number | null }
interface Trace {
  product_code: string; recv_station: string; cores: number; with_dm: number
  qualified: number; warning: number; unqualified: number; limits_found: boolean
  bias: Record<string, { median: number; sigma: number; n: number }>
  marginal: { core: string; recv_tests: number; dm_tests: number; detail: Detail[] }[]
  shipped_fail: { core: string; dm_tests: number; dm_last: string; dm_fails: string[] }[]
  real_drift: { core: string; recv_tests: number; dm_tests: number; detail: Detail[] }[]
  no_dm: { core: string }[]
  edge_from_dm: { core: string; key: string; dm: number; margin_pct: number; recv: string }[]
  dm_retest_gt3: string[]
}
interface Patrol extends PatrolRow {
  metrics: { records: number; stations: StationRow[]; traces: Trace[] }
  findings: Finding[]
}

const LV: Record<string, { cls: string; icon: React.ReactNode; label: string }> = {
  alert: { cls: 'bg-red-50 border-red-200 text-red-700', icon: <AlertTriangle className="h-4 w-4 shrink-0 text-red-500" />, label: '警报' },
  warn: { cls: 'bg-amber-50 border-amber-200 text-amber-800', icon: <AlertTriangle className="h-4 w-4 shrink-0 text-amber-500" />, label: '提醒' },
  info: { cls: 'bg-slate-50 border-slate-200 text-slate-600', icon: <Info className="h-4 w-4 shrink-0 text-slate-400" />, label: '信息' },
}
function myName(): string {
  try {
    const u = JSON.parse(localStorage.getItem('auth_user') || '{}')
    return u.name || u.username || u.email || ''
  } catch { return '' }
}
const fmtT = (s?: string | null) => s ? String(s).slice(0, 16).replace('T', ' ') : '—'
const k0 = (k: string) => k.split('(')[0]

export default function QualityPatrolPage() {
  const [rows, setRows] = useState<PatrolRow[]>([])
  const [cur, setCur] = useState<Patrol | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [toast, setToast] = useState('')
  const [signer, setSigner] = useState('')
  const [note, setNote] = useState('')
  const [runDate, setRunDate] = useState('')

  const say = (m: string) => { setToast(m); setTimeout(() => setToast(''), 6000) }

  const load = useCallback(async (keepId?: string) => {
    setLoading(true)
    try {
      const d = await fetch('/api/erp/quality-patrol/list').then(r => r.json())
      const list: PatrolRow[] = d.success ? (d.items || []) : []
      setRows(list)
      const id = keepId || cur?.id || list[0]?.id
      if (id) {
        const x = await fetch(`/api/erp/quality-patrol/${id}`).then(r => r.json())
        if (x.success) setCur(x.item)
      } else setCur(null)
    } finally { setLoading(false) }
  }, [cur?.id])

  useEffect(() => { load(); setSigner(myName()) }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  async function open(id: string) {
    const x = await fetch(`/api/erp/quality-patrol/${id}`).then(r => r.json())
    if (x.success) { setCur(x.item); setNote('') }
  }
  async function run(force = false) {
    setBusy('run')
    try {
      const d = await fetch('/api/erp/quality-patrol/run', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ date: runDate || undefined, by: signer || 'ERP', force }),
      }).then(r => r.json())
      if (!d.success) { say(`❌ ${d.error}`); return }
      if (d.item?.skipped) { say(`该日报告已签核，不覆盖`); return }
      say(`✅ 已生成 ${d.item?.patrol_date} 巡航报告：警报 ${d.item?.alert_count}，提醒 ${d.item?.warn_count}`)
      await load(d.item?.id)
    } finally { setBusy('') }
  }
  async function sign() {
    if (!cur) return
    if (!signer.trim()) { say('❌ 请填签核人'); return }
    if (cur.alert_count > 0 && !note.trim()) { say('❌ 有警报项，签核时请写明核对结论/处理安排'); return }
    setBusy('sign')
    try {
      const d = await fetch(`/api/erp/quality-patrol/${cur.id}/sign`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ signed_by: signer.trim(), note }),
      }).then(r => r.json())
      if (!d.success) { say(`❌ ${d.error}`); return }
      say(`✅ ${cur.patrol_date} 已签核`)
      await load(cur.id)
    } finally { setBusy('') }
  }

  const pending = rows.filter(r => r.status === '待签核').length

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-7xl mx-auto space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div className="flex items-center gap-3">
            <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><ShieldCheck className="h-6 w-6 text-rose-600" />数据巡航</h1>
              <p className="text-sm text-slate-500">每天 08:10 自动把前一天的产线测试数据过一遍：各站良率、收货端与出厂端偏置、不合格件归因、{SITE.CORE_VENDOR}末次 FAIL 放行、重测。品质每天签核核对。</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <Input type="date" className="h-8 w-40 text-xs" value={runDate} onChange={e => setRunDate(e.target.value)} title="留空=昨天" />
            <Button size="sm" variant="outline" disabled={busy === 'run'} onClick={() => run(false)}>
              {busy === 'run' ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <RefreshCw className="h-4 w-4 mr-1" />}生成/重算
            </Button>
          </div>
        </div>
        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        <div className="grid md:grid-cols-[260px_1fr] gap-4">
          {/* 左:日期列表 */}
          <div className="bg-white rounded-lg shadow-sm overflow-hidden self-start">
            <div className="px-3 py-2 border-b text-sm font-medium text-slate-700 flex items-center justify-between">
              <span>巡航报告</span>
              {pending > 0 && <span className="text-[11px] px-1.5 py-0.5 rounded-full bg-red-100 text-red-600">{pending} 待签核</span>}
            </div>
            {loading && rows.length === 0 ? <div className="py-10 text-center text-slate-400"><Loader2 className="h-5 w-5 mx-auto animate-spin" /></div>
              : rows.length === 0 ? <div className="py-10 text-center text-xs text-slate-400 px-3">还没有报告。点右上「生成/重算」出昨天的，之后每天 08:10 自动生成。</div>
              : <ul className="max-h-[70vh] overflow-auto">
                {rows.map(r => (
                  <li key={r.id} onClick={() => open(r.id)}
                    className={`px-3 py-2 border-b cursor-pointer text-sm ${cur?.id === r.id ? 'bg-rose-50' : 'hover:bg-slate-50'}`}>
                    <div className="flex items-center justify-between">
                      <span className="font-mono font-medium">{r.patrol_date}</span>
                      <Badge className={`text-[10px] ${r.status === '已签核' ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>{r.status}</Badge>
                    </div>
                    <div className="text-[11px] text-slate-500 mt-0.5">
                      {r.alert_count > 0 && <span className="text-red-600 font-medium mr-2">警报 {r.alert_count}</span>}
                      {r.warn_count > 0 && <span className="text-amber-700 mr-2">提醒 {r.warn_count}</span>}
                      {r.alert_count === 0 && r.warn_count === 0 && <span className="text-emerald-700">无异常</span>}
                      {r.signed_by && <span className="ml-1">· {r.signed_by}</span>}
                    </div>
                  </li>
                ))}
              </ul>}
          </div>

          {/* 右:报告 */}
          {!cur ? <div className="bg-white rounded-lg shadow-sm py-16 text-center text-slate-400 text-sm">选择左侧一份报告</div> : (
            <div className="space-y-4">
              <div className="bg-white rounded-lg shadow-sm p-4">
                <div className="flex items-center justify-between flex-wrap gap-2">
                  <div>
                    <div className="text-lg font-bold text-slate-900 font-mono">{cur.patrol_date} <span className="text-sm font-normal text-slate-400 font-sans">记录 {cur.metrics?.records ?? 0} 条 · 生成 {fmtT(cur.updated_at)} · {cur.generated_by}</span></div>
                    <div className="text-xs text-slate-500 mt-0.5">
                      {cur.status === '已签核' ? <span className="text-emerald-700 inline-flex items-center gap-1"><CheckCircle2 className="h-3.5 w-3.5" />{cur.signed_by} 已于 {fmtT(cur.signed_at)} 签核{cur.sign_note ? `：${cur.sign_note}` : ''}</span> : <span className="text-amber-700">待签核</span>}
                    </div>
                  </div>
                  <div className="flex gap-1 text-xs">
                    <Badge className="bg-red-100 text-red-700">警报 {cur.alert_count}</Badge>
                    <Badge className="bg-amber-100 text-amber-700">提醒 {cur.warn_count}</Badge>
                  </div>
                </div>
                <div className="mt-3 space-y-1.5">
                  {(cur.findings || []).length === 0 && <div className="text-sm text-emerald-700">当日无异常发现。</div>}
                  {(cur.findings || []).map((f, i) => (
                    <div key={i} className={`flex items-start gap-2 text-sm border rounded px-2.5 py-1.5 ${LV[f.level]?.cls || LV.info.cls}`}>
                      {LV[f.level]?.icon}<span><b className="mr-1">{LV[f.level]?.label}</b>{f.text}</span>
                    </div>
                  ))}
                </div>
              </div>

              {/* 各工位 */}
              <div className="bg-white rounded-lg shadow-sm overflow-hidden">
                <div className="px-3 py-2 border-b text-sm font-medium text-slate-700">各产品 / 工位（按物件判定：合格=最后一次 PASS，警告=曾 PASS 后 FAIL，不合格=从没 PASS）</div>
                <div className="overflow-x-auto"><table className="w-full text-xs">
                  <thead className="bg-slate-50 text-slate-500"><tr>
                    <th className="text-left px-2 py-1.5">产品</th><th className="text-left px-2 py-1.5">工位</th>
                    <th className="text-right px-2 py-1.5">记录</th><th className="text-right px-2 py-1.5">PASS</th><th className="text-right px-2 py-1.5">FAIL</th>
                    <th className="text-right px-2 py-1.5">物件</th><th className="text-right px-2 py-1.5 text-emerald-700">合格</th><th className="text-right px-2 py-1.5 text-amber-700">警告</th><th className="text-right px-2 py-1.5 text-red-600">不合格</th>
                    <th className="text-right px-2 py-1.5">无效</th><th className="text-right px-2 py-1.5">最多重测</th><th className="text-left px-2 py-1.5">不合格识别号</th>
                  </tr></thead>
                  <tbody>{(cur.metrics?.stations || []).map((s, i) => (
                    <tr key={i} className="border-t">
                      <td className="px-2 py-1">{s.product_code}</td>
                      <td className="px-2 py-1 text-slate-600">{[s.company, s.line, s.station].filter(Boolean).join(' / ') || '（未标工位）'}</td>
                      <td className="px-2 py-1 text-right font-mono">{s.records}</td><td className="px-2 py-1 text-right font-mono">{s.pass}</td><td className="px-2 py-1 text-right font-mono">{s.fail}</td>
                      <td className="px-2 py-1 text-right font-mono">{s.units}</td><td className="px-2 py-1 text-right font-mono text-emerald-700">{s.qualified}</td><td className="px-2 py-1 text-right font-mono text-amber-700">{s.warning}</td><td className="px-2 py-1 text-right font-mono text-red-600 font-bold">{s.unqualified}</td>
                      <td className={`px-2 py-1 text-right font-mono ${s.no_id ? 'text-red-600' : 'text-slate-400'}`}>{s.no_id}</td>
                      <td className={`px-2 py-1 text-right font-mono ${s.retest_max >= 3 ? 'text-amber-700' : ''}`}>{s.retest_max}</td>
                      <td className="px-2 py-1 font-mono text-[11px] text-slate-500 max-w-[280px] truncate" title={(s.unqualified_ids || []).join(' ')}>{(s.unqualified_ids || []).join(' ')}</td>
                    </tr>
                  ))}
                  {(cur.metrics?.stations || []).length === 0 && <tr><td colSpan={12} className="py-6 text-center text-slate-400">当日无测试记录</td></tr>}
                  </tbody>
                </table></div>
              </div>

              {/* 磁芯追溯 */}
              {(cur.metrics?.traces || []).map((t, i) => (
                <div key={i} className="bg-white rounded-lg shadow-sm overflow-hidden">
                  <div className="px-3 py-2 border-b text-sm font-medium text-slate-700 flex items-center justify-between flex-wrap gap-2">
                    <span>磁芯追溯 · {t.recv_station} ← {SITE.CORE_VENDOR} · {t.product_code}</span>
                    <span className="text-xs text-slate-500">{t.cores} 颗（{SITE.CORE_VENDOR}有记录 {t.with_dm}）· 合格 {t.qualified} · 警告 {t.warning} · 不合格 {t.unqualified}{!t.limits_found && ' · 未读到收货端限值'}</span>
                  </div>
                  <div className="p-3 grid lg:grid-cols-2 gap-4 text-xs">
                    <div>
                      <div className="font-medium text-slate-700 mb-1">两站偏置（收货端读数相对{SITE.CORE_VENDOR}，当日合格件中位数）</div>
                      <table className="w-full"><tbody>
                        {Object.entries(t.bias || {}).filter(([k]) => ['Lx_2-3(uH)', 'Lx_6-5(uH)', 'Lk_2-3(uH)', 'Lk_6-5(uH)', '等效n', 'Turn_6-5'].includes(k)).map(([k, b]) => (
                          <tr key={k} className="border-t"><td className="py-0.5 pr-2 font-mono">{k}</td>
                            <td className={`py-0.5 text-right font-mono ${Math.abs(b.median) >= 0.3 ? 'text-amber-700 font-medium' : ''}`}>{b.median > 0 ? '+' : ''}{b.median.toFixed(2)}%</td>
                            <td className="py-0.5 text-right text-slate-400">σ {b.sigma.toFixed(2)} · n={b.n}</td></tr>
                        ))}
                        {Object.keys(t.bias || {}).length === 0 && <tr><td className="text-slate-400 py-1">当日合格件不足，未算偏置</td></tr>}
                      </tbody></table>
                    </div>
                    <div className="space-y-2">
                      <div>
                        <div className="font-medium text-red-700 mb-1">{SITE.CORE_VENDOR}末次 FAIL 仍放行 {t.shipped_fail.length}</div>
                        {t.shipped_fail.length === 0 ? <div className="text-slate-400">无</div> : t.shipped_fail.map(x => (
                          <div key={x.core} className="font-mono">{x.core} <span className="text-slate-500 font-sans">{SITE.CORE_VENDOR}测 {x.dm_tests} 次，末次 {fmtT(x.dm_last)} FAIL{x.dm_fails?.length ? `（${x.dm_fails.map(k0).join('、')}）` : ''}</span></div>
                        ))}
                      </div>
                      <div>
                        <div className="font-medium text-red-700 mb-1">真实漂移（扣偏置后 &gt;1%） {t.real_drift.length}</div>
                        {t.real_drift.length === 0 ? <div className="text-slate-400">无</div> : t.real_drift.map(x => (
                          <div key={x.core} className="font-mono">{x.core} <span className="text-slate-600 font-sans">{x.detail.map(d => `${k0(d.key)} ${d.dm}→${d.recv}（${d.excess_pct > 0 ? '+' : ''}${d.excess_pct}%）`).join('；')}</span></div>
                        ))}
                      </div>
                      <div>
                        <div className="font-medium text-amber-700 mb-1">边缘件被偏置推出 {t.marginal.length}</div>
                        {t.marginal.length === 0 ? <div className="text-slate-400">无</div> : (
                          <div className="font-mono text-slate-600">{t.marginal.map(x => `${x.core}(${x.detail.map(d => k0(d.key)).join('/')})`).join('、')}</div>
                        )}
                      </div>
                      {t.no_dm.length > 0 && <div><span className="font-medium text-slate-700">{SITE.CORE_VENDOR}无记录：</span><span className="font-mono">{t.no_dm.map(x => x.core).join('、')}</span></div>}
                      {t.edge_from_dm.length > 0 && (
                        <div>
                          <div className="font-medium text-slate-700 mb-1">出厂端贴限值（{SITE.CORE_VENDOR}值离收货端限值 &lt;0.5%）{t.edge_from_dm.length} 项</div>
                          <div className="font-mono text-slate-500 max-h-24 overflow-auto">{t.edge_from_dm.map((e, j) => <span key={j} className="inline-block mr-2">{e.core} {k0(e.key)} {e.margin_pct}%{e.recv === 'unqualified' ? '✗' : ''}</span>)}</div>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              ))}

              {/* 签核 */}
              <div className="bg-white rounded-lg shadow-sm p-4 space-y-2">
                <div className="text-sm font-medium text-slate-700">品质签核</div>
                {cur.status === '已签核' ? (
                  <div className="text-sm text-emerald-700 inline-flex items-center gap-1"><CheckCircle2 className="h-4 w-4" />{cur.signed_by} 已于 {fmtT(cur.signed_at)} 签核{cur.sign_note ? ` · ${cur.sign_note}` : ''}</div>
                ) : (
                  <div className="grid md:grid-cols-[160px_1fr_auto] gap-2 items-end">
                    <div><div className="text-xs text-slate-500 mb-1">签核人</div><Input className="h-9" value={signer} onChange={e => setSigner(e.target.value)} placeholder="姓名" /></div>
                    <div><div className="text-xs text-slate-500 mb-1">核对结论 / 处理安排{cur.alert_count > 0 && <span className="text-red-500">（有警报，必填）</span>}</div>
                      <Input className="h-9" value={note} onChange={e => setNote(e.target.value)} placeholder="如：2400/1623 已通知代工厂目检退原厂；边缘件已反馈原厂加保护带" /></div>
                    <Button onClick={sign} disabled={busy === 'sign'} className="bg-rose-600 hover:bg-rose-700 h-9">{busy === 'sign' ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <CheckCircle2 className="h-4 w-4 mr-1" />}签核</Button>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
