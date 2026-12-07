'use client'

import { useMemo } from 'react'
import { Chart as ChartJS, LinearScale, PointElement, LineElement, Tooltip, Legend, Decimation } from 'chart.js'
import { Line } from 'react-chartjs-2'
import { fmtCNFull } from '@/lib/time'
import { SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { Button } from '@/components/ui/button'
import { Download } from 'lucide-react'

ChartJS.register(LinearScale, PointElement, LineElement, Tooltip, Legend, Decimation)

type Sample = { time: string; elapsed_s: number | null; wall_elapsed_s?: number | null; voltage_v: number | null; current_a: number | null; pd_max_pc: number | null; pd_average_pc: number | null }
type Stage = { stage: number; voltage_v: number | null; frequency_hz: number | null; test_s: number | null; rise_s: number | null; fall_s: number | null; delay_s: number | null; pause_s: number | null; pd_max_pc: number | null; pd_average_pc: number | null; current_high_a: number | null; current_low_a: number | null; pd_range?: number; pd_count?: number; flashover_a?: number | null }
type Field = { name: string; value: string; valid: boolean }
type Event = { time: string; phase: string; message: string }
type Configuration = { cloud?: {recipe_id:string; revision:number; product_code:string}; source?: string; applied_at?: string; verified_at?: string; persist_instrument?: boolean; recipe_fingerprint?: string; preset?: { id: string; name: string; revision: number; digest: string }; requested_recipe?: unknown; readback_recipe?: unknown }
type RecordDoc = { id: string; serial: string; identity: string; module: string; error?: string; app_version?: string; configuration?: Configuration; report?: { fields: Field[]; raw: string }; recipe: { method: number; stages: Stage[]; open_correction_enabled?: boolean }; events?: Event[] }
export type PdTestRun = { run_id: string; serial: string; product_code: string | null; company: string | null; line: string | null; station: string | null; deployment_id: string | null; started_at: string; ended_at: string | null; status: string; judgment: string; method: number; pd_max_pc: number | null; sample_count: number; demo: boolean; digest: string; ingested_at: string; document?: { schema_version: number; record: RecordDoc; samples: Sample[] } }

const statuses: Record<string, string> = { complete: '已完成', stopped: '已中止', error: '测试异常', stop_unknown: '停止状态未确认', interrupted: '未完整结束' }
const number = (v: number | null | undefined, digits = 2) => v == null || !Number.isFinite(v) ? '—' : v.toFixed(digits)
const phaseNames: Record<string, string> = { starting: '启动测试', running: '仪器测试中', complete: '读取报告完成', stopped: '停止测试', error: '异常结束', stop_unknown: '停止未确认', interrupted: '重启恢复记录' }

function Badge({ value }: { value: string }) {
  const cls = value === 'PASS' ? 'bg-emerald-50 text-emerald-700' : value === 'FAIL' ? 'bg-red-50 text-red-700' : 'bg-slate-100 text-slate-600'
  return <span className={`rounded-full px-2.5 py-1 text-xs font-medium ${cls}`}>{value === 'UNKNOWN' ? '未形成合格判定' : value}</span>
}

function Curve({ title, unit, samples, keys }: { title: string; unit: string; samples: Sample[]; keys: { key: keyof Sample; name: string; color: string; factor?: number }[] }) {
  const data = useMemo(() => ({ datasets: keys.map(s => ({ label: s.name, borderColor: s.color, backgroundColor: s.color,
    borderWidth: 1.5, pointRadius: 0, spanGaps: false, data: samples.map(p => ({ x: p.wall_elapsed_s ?? p.elapsed_s ?? 0,
      y: typeof p[s.key] === 'number' ? (p[s.key] as number) * (s.factor ?? 1) : null })) })) }), [samples, keys])
  return <section className="rounded-xl border bg-white p-4"><h3 className="mb-3 text-sm font-semibold">{title}</h3><div className="h-56">
    {samples.length ? <Line data={data} options={{ responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
      interaction: { mode: 'index', intersect: false }, plugins: { decimation: { enabled: true, algorithm: 'min-max', threshold: 1500 },
        legend: { position: 'top', labels: { boxWidth: 13, font: { size: 11 } } } },
      scales: { x: { type: 'linear', title: { display: true, text: '秒' }, grid: { color: '#edf0ee' } },
        y: { title: { display: true, text: unit }, grid: { color: '#edf0ee' } } } }} /> : <div className="grid h-full place-items-center text-sm text-slate-400">本次任务没有采样点</div>}
  </div></section>
}

const pdKeys = [{ key: 'pd_max_pc' as const, name: 'PD Maximum', color: '#2a78d6' }, { key: 'pd_average_pc' as const, name: 'PD Average', color: '#eb6834' }]
const voltageKeys = [{ key: 'voltage_v' as const, name: '测试电压', color: '#2a78d6' }]
const currentKeys = [{ key: 'current_a' as const, name: '测试电流', color: '#eb6834', factor: 1e6 }]

function displayField(f: Field) {
  if (!f.valid) return '未启用 / 无效字段'
  const n = Number(f.value), name = f.name.trim().toLowerCase()
  if (f.value.trim() && Number.isFinite(n) && Math.abs(n) < 9e36) {
    if (['pd maximum', 'pd average'].includes(name)) return number(n * 1e12, 3) + ' pC'
    if (['current', 'flashover'].includes(name)) return number(n * 1e6, 3) + ' µA'
    if (name === 'voltage') return number(n, 1) + ' V'
    if (name === 'time') return number(n, 2) + ' s'
  }
  return f.value || '—'
}

function saveBlob(name: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }))
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url)
}

/** Complete PD report content shared by the ERP and product trace detail sheets. */
export function PdTestDetail({ run: selected }: { run: PdTestRun }) {
  const doc = selected.document, samples = doc?.samples || [], record = doc?.record
  const exportCSV = () => {
    if (!selected || !doc) return
    const columns: (keyof Sample)[] = ['time', 'elapsed_s', 'wall_elapsed_s', 'voltage_v', 'current_a', 'pd_max_pc', 'pd_average_pc']
    const csv = '\ufeff' + [columns.join(','), ...samples.map(s => columns.map(k => s[k] == null ? '' : String(s[k])).join(','))].join('\r\n')
    saveBlob(selected.serial + '-PD-samples.csv', csv, 'text/csv;charset=utf-8')
  }
  const th = 'px-3 py-2 text-left text-xs font-medium text-slate-500 whitespace-nowrap'
  const td = 'px-3 py-3 text-xs whitespace-nowrap'
  if (!record) return <>
    <SheetHeader>
      <SheetTitle>PD 局放测试 · {selected.serial}</SheetTitle>
      <SheetDescription>{fmtCNFull(selected.started_at)}</SheetDescription>
    </SheetHeader>
    <p role="status" className="mt-6 text-sm text-slate-500">本次记录没有原始报告和采样文档。</p>
  </>
  return <>
<SheetHeader><SheetTitle className="flex flex-wrap items-center gap-3 pr-8"><span className="font-mono">{selected.serial}</span><Badge value={selected.judgment} />{selected.demo && <span className="rounded bg-amber-100 px-2 py-1 text-xs text-amber-800">演示数据</span>}</SheetTitle><SheetDescription>{fmtCNFull(selected.started_at)} · Method {selected.method} · {statuses[selected.status]} · {selected.sample_count.toLocaleString()} 个采样点</SheetDescription></SheetHeader>
        <div className="mt-6 space-y-5">
          <div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" onClick={exportCSV}><Download size={13} className="mr-1" />完整采样 CSV</Button><Button size="sm" variant="outline" onClick={() => saveBlob(selected.serial + '-PD-report.json', JSON.stringify(doc, null, 2), 'application/json')}>完整报告 JSON</Button></div>
          {selected.demo && <div className="rounded bg-amber-50 p-3 text-sm text-amber-800">演示数据，不作为生产测试或产品合格依据。</div>}
          {record.error && <div className="rounded bg-red-50 p-3 text-sm text-red-700">{record.error}</div>}
          <div className="grid gap-3 rounded-lg bg-slate-50 p-4 text-xs text-slate-600 md:grid-cols-2"><p>仪器：{record.identity}</p><p>高压模块：{record.module}</p><p>料号：{selected.product_code || '未填写'}</p><p>工位：{[selected.company, selected.line, selected.station].filter(Boolean).join(' / ') || selected.deployment_id}</p><p>软件版本：{record.app_version || '—'}</p><p>入库时间：{fmtCNFull(selected.ingested_at)}</p></div>
          {record.serial !== selected.serial && <section role="status" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            <p>原始扫码 <span className="font-mono">{record.serial}</span>，已更正为 <span className="font-mono">{selected.serial}</span>。</p>
            <p className="mt-2 text-xs">更正仅作用于序号归属；原始报告、采样曲线及完整性校验值保持不变。导出的完整报告仍保留原始扫码。</p>
          </section>}
          <Curve title="局部放电曲线" unit="pC" samples={samples} keys={pdKeys} />
          <div className="grid gap-4 lg:grid-cols-2"><Curve title="测试电压" unit="V" samples={samples} keys={voltageKeys} /><Curve title="测试电流" unit="µA" samples={samples} keys={currentKeys} /></div>
          <section className="rounded-xl border p-4"><h3 className="mb-3 font-semibold">当次配方与下发核对</h3><div className="grid gap-3 text-xs text-slate-600 md:grid-cols-2"><p>配方来源：{record.configuration?.cloud ? "ERP线上配方" : "本地 / 仪器读回"}</p><p>配方：{record.configuration?.preset ? `${record.configuration.preset.name} · v${record.configuration.preset.revision}` : '仪器实际读回配置（未关联本地配方）'}</p><p>核对时间：{record.configuration?.applied_at || record.configuration?.verified_at ? fmtCNFull((record.configuration.applied_at || record.configuration.verified_at)!) : '—'}</p><p>开路电流归零：{record.recipe.open_correction_enabled == null ? '未记录' : record.recipe.open_correction_enabled ? '开启' : '关闭'}</p><p>仪器断电保存：{record.configuration?.persist_instrument == null ? '未记录' : record.configuration.persist_instrument ? '已提交并收到无错误响应' : '未提交'}</p></div><p className="mt-3 break-all text-[10px] text-slate-400">配置指纹：{record.configuration?.recipe_fingerprint || '—'}</p><details className="mt-3 text-xs text-slate-500"><summary className="cursor-pointer">配方版本、请求配置与仪器读回核对记录</summary><pre className="mt-2 max-h-96 overflow-auto rounded bg-slate-50 p-3">{JSON.stringify(record.configuration || {}, null, 2)}</pre></details></section>
          <section className="rounded-xl border p-4"><h3 className="mb-3 font-semibold">Method / Stage 参数快照</h3><div className="overflow-x-auto"><table className="w-full"><thead className="bg-slate-50"><tr>{['Stage', '电压 V', '频率 Hz', '测试 s', '升压 s', '降压 s', 'PD Max pC', 'PD Avg pC', '电流上限 µA', '电流下限 µA', 'PD量程', 'PD Count', '延时 s', '暂停 s', 'Flashover mA'].map(s => <th key={s} className={th}>{s}</th>)}</tr></thead><tbody className="divide-y">{record.recipe.stages.map(s => <tr key={s.stage}>{[s.stage, number(s.voltage_v, 0), number(s.frequency_hz, 0), number(s.test_s, 1), number(s.rise_s, 1), number(s.fall_s, 1), s.pd_max_pc === 0 ? '关闭' : number(s.pd_max_pc, 3), s.pd_average_pc === 0 ? '关闭' : number(s.pd_average_pc, 3), number(s.current_high_a == null ? null : s.current_high_a * 1e6, 2), number(s.current_low_a == null ? null : s.current_low_a * 1e6, 2), s.pd_range ?? '—', s.pd_count ?? '—', number(s.delay_s, 1), number(s.pause_s, 1), s.flashover_a === 0 ? '关闭' : number(s.flashover_a == null ? null : s.flashover_a * 1e3, 1)].map((v, i) => <td key={i} className={td}>{v}</td>)}</tr>)}</tbody></table></div><details className="mt-3 text-xs text-slate-500"><summary className="cursor-pointer">完整配方（含延时、暂停、电流下限及归零设置）</summary><pre className="mt-2 overflow-auto rounded bg-slate-50 p-3">{JSON.stringify(record.recipe, null, 2)}</pre></details></section>
          <section className="rounded-xl border p-4"><h3 className="mb-3 font-semibold">各阶段仪器结果</h3><div className="overflow-x-auto"><table className="w-full"><thead className="bg-slate-50"><tr>{['字段', '显示值', '原始值（SI单位）', '有效性'].map(s => <th key={s} className={th}>{s}</th>)}</tr></thead><tbody className="divide-y">{(record.report?.fields || []).map((f, i) => <tr key={i} className={f.valid ? '' : 'text-slate-400'}><td className={td}>{f.name}</td><td className={td}>{displayField(f)}</td><td className={`${td} font-mono`}>{f.value || '—'}</td><td className={td}>{f.valid ? '有效' : '未启用 / 无效'}</td></tr>)}{!record.report?.fields.length && <tr><td colSpan={4} className="p-5 text-xs text-slate-500">本次任务没有仪器最终报告，未生成 PASS 判定。</td></tr>}</tbody></table></div></section>
          <section className="rounded-xl border p-4"><h3 className="mb-3 font-semibold">运行事件</h3><div className="divide-y">{(record.events || []).map((e, i) => <div key={i} className="grid gap-2 py-3 text-xs md:grid-cols-[170px_110px_1fr]"><time className="text-slate-400">{fmtCNFull(e.time)}</time><span>{phaseNames[e.phase] || e.phase}</span><span className="text-slate-500">{e.message}</span></div>)}{!record.events?.length && <p className="text-xs text-slate-400">历史记录未保存运行事件。</p>}</div></section>
          <p className="break-all text-[10px] text-slate-400">完整性校验 SHA-256：{selected.digest} · 曲线 {samples.length.toLocaleString()} 点</p>
        </div></>
}
