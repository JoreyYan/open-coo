'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, PackageCheck, Download, Camera, FileText, ExternalLink } from 'lucide-react'

interface Insp {
  inspection_kind?: 'iqc' | 'full'
  id: string; iqc_no?: string | null; asn_no: string; po_no: string
  supplier_name: string; material: string; material_code: string
  qty: number; accepted_qty: number | null; rejected_qty: number | null; inbounded_qty?: number | null
  result: string | null; note: string | null
  files: { title: string; file_url: string }[]
  photos?: { title: string; url: string }[]
  standard_version?: string | null
  inspector: string | null; status: string; issue_no: string | null
  created_at: string; completed_at?: string | null
}

const RESULT_CLS: Record<string, string> = {
  '完全合格': 'bg-emerald-100 text-emerald-700',
  '允收但产品有瑕疵': 'bg-amber-100 text-amber-700',
  '部分不合格': 'bg-orange-100 text-orange-700',
  '不合格': 'bg-red-100 text-red-600',
}
function fmtD(ts?: string | null) { return ts ? String(ts).slice(0, 16).replace('T', ' ') : '' }

export default function FromIqcPage() {
  const [rows, setRows] = useState<Insp[]>([])
  const [loading, setLoading] = useState(true)
  const [names, setNames] = useState<Record<string, string>>({})
  const [showDone, setShowDone] = useState(false)

  useEffect(() => {
    fetch('/api/erp/user-names').then(r => r.json())
      .then(d => { if (d.success) setNames(d.names || {}) }).catch(() => {})
    fetch('/api/erp/iqc/list').then(r => r.json())
      .then(d => { if (d.success) setRows(d.items || []) })
      .finally(() => setLoading(false))
  }, [])

  // 分批收货三个量:可入库(允收-已入库) / 未检(申报-允收-拒收) / 已入库
  const remainOf = (r: Insp) => (r.accepted_qty ?? r.qty ?? 0) - (r.inbounded_qty ?? 0)
  const uninspectedOf = (r: Insp) => (r.qty ?? 0) - (r.accepted_qty ?? 0) - (r.rejected_qty ?? 0)
  // 还能入库、或还有没检的 → 留在待办;全部拒收且没有未检的 → 只能完结
  const pending = rows.filter(r => r.status === '已完成' && (remainOf(r) > 0 || uninspectedOf(r) > 0))
  const rejected = rows.filter(r => r.status === '已完成' && remainOf(r) <= 0 && uninspectedOf(r) <= 0)
  const done = rows.filter(r => r.status === '已入库').slice(0, 20)
  const nameOf = (em?: string | null) => em ? (names[em.toLowerCase()] || em) : '-'

  // 拆一张只含未检数量的新待检单,重新填报(独立抽样/结论/报告)
  async function continueInspect(r: Insp) {
    const rest = uninspectedOf(r)
    if (!window.confirm(`把 ${r.asn_no} 未检的 ${rest} pcs 拆成一张新的待检单重新填报?
（首批已判定的 ${(r.accepted_qty ?? 0) + (r.rejected_qty ?? 0)} pcs 结论不受影响）`)) return
    const d = await fetch(`/api/erp/iqc/${r.id}/continue`, { method: 'POST' }).then(x => x.json())
    if (d.success) window.location.href = `/erp/iqc/inspect/${d.id}`
    else window.alert(`❌ ${d.error}`)
  }

  async function closeNoInbound(r: Insp) {
    const got = r.inbounded_qty ?? 0
    const un = uninspectedOf(r)
    const msg = (got > 0 || un > 0)
      ? `${r.asn_no}:申报${r.qty},已入库${got}${un > 0 ? `,还有${un}未检` : ''}。确认剩余不再收货并结案?ASN将闭环`
      : `${r.asn_no} 全部拒收(允收0),确认完结?不会产生任何入库,ASN将闭环`
    if (!window.confirm(msg)) return
    const d = await fetch(`/api/erp/iqc/${r.id}/mark-inbound`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ close: true, qty: 0 }),
    }).then(x => x.json())
    if (d.success) {
      setRows(rs => rs.map(x => x.id === r.id ? { ...x, status: '已入库' } : x))
    }
  }

  function card(r: Insp, actionable: boolean) {
    return (
      <div key={r.id} className={`bg-white rounded-lg shadow-sm p-3.5 ${actionable ? ((r.accepted_qty ?? r.qty ?? 0) > 0 ? 'border-l-4 border-emerald-500' : 'border-l-4 border-red-500') : 'opacity-75'}`}>
        <div className="flex items-center gap-2 flex-wrap">
          {r.iqc_no && <span className="font-mono text-xs font-bold text-slate-700 bg-slate-100 px-1.5 py-0.5 rounded">{r.iqc_no}</span>}
          <span className="font-mono text-xs text-indigo-700">{r.asn_no}</span>
          <span className="font-medium text-slate-800">{r.material}</span>
          {r.material_code && <span className="font-mono text-xs text-slate-400">{r.material_code}</span>}
          {r.result && <Badge className={`text-[10px] ${RESULT_CLS[r.result] || ''}`}>{r.result}</Badge>}
          {r.standard_version && <Badge variant="outline" className="text-[10px] text-rose-600 border-rose-200">标准v{r.standard_version}</Badge>}
          {r.issue_no && <Link href="/erp/quality-issues" className="font-mono text-[10px] text-red-600 hover:underline">{r.issue_no}</Link>}
          <span className="text-[11px] text-slate-400 ml-auto">{r.supplier_name} · {r.po_no} · 检验完成 {fmtD(r.completed_at || r.created_at)}</span>
        </div>
        <div className="flex items-center gap-3 mt-2 flex-wrap">
          <div className="text-sm">
            待入库 <b className="text-emerald-700 text-lg">{remainOf(r)}</b> pcs
            <span className="text-xs text-slate-400 ml-1">/ 申报 {r.qty}</span>
            {(r.inbounded_qty ?? 0) > 0 &&
              <span className="text-xs text-blue-600 ml-2">（已入库 {r.inbounded_qty}，分批收货中）</span>}
            {(r.rejected_qty || 0) > 0 && <span className="text-xs text-red-600 ml-2">（拒收 {r.rejected_qty} 不入库）</span>}
            {uninspectedOf(r) > 0 && <span className="text-xs text-amber-600 ml-2">（还有 {uninspectedOf(r)} 未检）</span>}
          </div>
          <span className="text-[11px] text-slate-400">检验人 {nameOf(r.inspector)}</span>
          <a href={`/api/erp/iqc/${r.id}/export`} target="_blank" rel="noopener noreferrer">
            <Button size="sm" variant="outline" className="h-7 text-xs gap-1"><Download className="h-3 w-3" />检验报告</Button>
          </a>
          <Link href={r.inspection_kind === 'full' ? `/erp/full-inspections/${r.id}` : `/erp/iqc/inspect/${r.id}`}>
            <Button size="sm" variant="outline" className="h-7 text-xs">检验详情</Button>
          </Link>
          {(r.photos || []).slice(0, 4).map((p, i) => (
            <a key={i} href={p.url} target="_blank" rel="noopener noreferrer" className="text-rose-600 hover:underline text-[11px] inline-flex items-center gap-0.5">
              <Camera className="h-3 w-3" />照片
            </a>
          ))}
          {(r.files || []).slice(0, 3).map((f, i) => (
            <a key={`f${i}`} href={f.file_url} target="_blank" rel="noopener noreferrer" className="text-indigo-600 hover:underline text-[11px] inline-flex items-center gap-0.5">
              <FileText className="h-3 w-3" />{f.title.length > 16 ? f.title.slice(0, 16) + '…' : f.title}<ExternalLink className="h-2.5 w-2.5" />
            </a>
          ))}
          {actionable && (remainOf(r) > 0 || uninspectedOf(r) > 0) && (
            <div className="ml-auto flex gap-2">
              {r.inspection_kind !== 'full' && ((r.inbounded_qty ?? 0) > 0 || uninspectedOf(r) > 0) && (
                <Button size="sm" variant="outline" className="border-slate-300 text-slate-600"
                  onClick={() => closeNoInbound(r)}>剩余不收·结案</Button>
              )}
              {uninspectedOf(r) > 0 && (
                <Button size="sm" variant="outline" className="border-amber-300 text-amber-700 hover:bg-amber-50"
                  onClick={() => continueInspect(r)}>
                  检验剩余 {uninspectedOf(r)} →
                </Button>
              )}
              {remainOf(r) > 0 && (
                /* 原生a整页跳转:apply页在挂载时读from_iqc参数 */
                <a href={`/erp/inbound/apply?from_iqc=${r.id}`}>
                  <Button size="sm" className="bg-emerald-600 hover:bg-emerald-700 gap-1">
                    <PackageCheck className="h-4 w-4" />去入库 {remainOf(r)} →
                  </Button>
                </a>
              )}
            </div>
          )}
          {actionable && remainOf(r) <= 0 && uninspectedOf(r) <= 0 && (
            r.inspection_kind === 'full' ? <Link className="ml-auto text-xs text-red-600 underline" href={`/erp/quality-issues?q=${encodeURIComponent(r.issue_no || '')}`}>全拒收 · 去品质处置</Link>
              : <Button size="sm" variant="outline" className="ml-auto border-red-300 text-red-600 hover:bg-red-50"
                onClick={() => closeNoInbound(r)}>完结(不入库)</Button>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><PackageCheck className="h-6 w-6 text-emerald-600" />检验后入库</h1>
            <p className="text-sm text-slate-500">IQC或产线全检完成的批次在这里等待入库。点「去入库」自动带入采购单/允收数量/全部检验资料，仓管填写入库批号和货架编码后提交。</p>
          </div>
          <Link href="/erp/inbound/apply"><Button variant="outline" size="sm">新建收货送检</Button></Link>
          <Link href="/erp/inbound"><Button variant="outline" size="sm">入库记录</Button></Link>
        </div>

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : pending.length === 0 && rejected.length === 0 ? (
            <div className="text-center py-16 text-slate-400 text-sm">没有待入库的批次——IQC或产线全检完成后会出现在这里（仓库系统菜单会有红色数字提醒）</div>
          ) : (
            <div className="space-y-2">
              {pending.length > 0 && <div className="text-sm font-medium text-slate-700">待入库 <b className="text-emerald-700">{pending.length}</b> 批</div>}
              {pending.map(r => card(r, true))}
              {rejected.length > 0 && (
                <div className="text-sm font-medium text-red-600 pt-2">全部拒收(允收0,不入库) <b>{rejected.length}</b> 批 — 全检批次进入品质处置；IQC批次处理完退货后点「完结」闭环</div>
              )}
              {rejected.map(r => card(r, true))}
            </div>
          )}

        {done.length > 0 && (
          <div className="space-y-2 pt-2">
            <button onClick={() => setShowDone(s => !s)} className="text-xs text-slate-500 hover:text-slate-700">
              {showDone ? '▾' : '▸'} 最近已入库 {done.length} 批
            </button>
            {showDone && done.map(r => card(r, false))}
          </div>
        )}
      </div>
    </div>
  )
}
