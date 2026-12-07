'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, ShieldCheck, FileText, ExternalLink, Download, Camera } from 'lucide-react'
import { standardChangeLabel, type IqcStandardUpdate } from '@/lib/iqc-standard-version'

interface Check { item: string; category?: string }
interface Insp {
  id: string; iqc_no?: string | null; asn_no: string; po_no: string
  supplier_name: string; material: string; material_code: string
  qty: number; accepted_qty: number | null; rejected_qty: number | null; inbounded_qty?: number | null
  result: string | null; note: string | null; checks: Check[]
  files: { title: string; file_url: string }[]
  photos?: { title: string; url: string }[]
  standard_version?: string | null
  standard_update?: IqcStandardUpdate
  inspector: string | null; status: string; issue_no: string | null
  created_at: string
}

const RESULT_CLS: Record<string, string> = {
  '免报告放行': 'bg-blue-100 text-blue-700',
  '完全合格': 'bg-emerald-100 text-emerald-700',
  '允收但产品有瑕疵': 'bg-amber-100 text-amber-700',
  '部分不合格': 'bg-orange-100 text-orange-700',
  '不合格': 'bg-red-100 text-red-600',
}
function fmtD(ts?: string | null) { return ts ? String(ts).slice(0, 16).replace('T', ' ') : '' }
function isStructured(checks?: Check[]) { return !!checks?.length && checks.some(c => c.category) }

export default function IqcPage() {
  const [tab, setTab] = useState<'待检' | '已完成' | '已入库'>('待检')

  // 分批检验:把未检数量拆成新的待检单重新填报
  async function continueInspect(r: Insp) {
    const rest = (r.qty ?? 0) - (r.accepted_qty ?? 0) - (r.rejected_qty ?? 0)
    if (!window.confirm(`把 ${r.asn_no} 未检的 ${rest} pcs 拆成一张新的待检单重新填报?
（首批已判定的结论与报告不受影响）`)) return
    const d = await fetch(`/api/erp/iqc/${r.id}/continue`, { method: 'POST' }).then(x => x.json())
    if (d.success) window.location.href = `/erp/iqc/inspect/${d.id}`
    else window.alert(`❌ ${d.error}`)
  }
  const [rows, setRows] = useState<Insp[]>([])
  const [loading, setLoading] = useState(true)
  const [toast, setToast] = useState('')
  const [names, setNames] = useState<Record<string, string>>({})
  useEffect(() => {
    fetch('/api/erp/user-names').then(r => r.json())
      .then(d => { if (d.success) setNames(d.names || {}) }).catch(() => {})
  }, [])

  async function load() {
    setLoading(true)
    try {
      const d = await fetch('/api/erp/iqc/list?kind=iqc', { cache: 'no-store' }).then(r => r.json())
      if (d.success) setRows(d.items || [])
      else { setToast(`❌ ${d.error}(iqc表建了吗?)`); setTimeout(() => setToast(''), 8000) }
    } finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  const shown = rows.filter(r => r.status === tab)

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-5xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><ShieldCheck className="h-6 w-6 text-rose-600" />IQC 来料检验</h1>
            <p className="text-sm text-slate-500">到货→转IQC→按检验标准在线填检(MIL-STD-1916抽样)→允收/拒收→非完全合格自动开品质异常单→从IQC入库</p>
          </div>
          <Link href="/erp/iqc/standards"><Button variant="outline" size="sm">检验标准配置</Button></Link>
          <Link href="/erp/quality-issues"><Button variant="outline" size="sm">品质异常单</Button></Link>
        </div>

        <div className="flex gap-1 bg-slate-100 rounded-md p-0.5 w-fit">
          {(['待检', '已完成', '已入库'] as const).map(k => (
            <button key={k} onClick={() => setTab(k)}
              className={`text-sm px-4 py-1.5 rounded ${tab === k ? 'bg-white shadow text-rose-700 font-medium' : 'text-slate-500'}`}>
              {k} {rows.filter(r => r.status === k).length}
            </button>
          ))}
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : shown.length === 0 ? <div className="text-center py-16 text-slate-400 text-sm">没有{tab}的检验单{tab === '待检' && '——到货预告页点「转IQC」生成'}</div>
          : (
            <div className="space-y-2">
              {shown.map(r => (
                <div key={r.id} className="bg-white rounded-lg shadow-sm p-3">
                  <div className="flex items-center gap-2 flex-wrap">
                    {r.iqc_no && <span className="font-mono text-xs font-bold text-slate-700 bg-slate-100 px-1.5 py-0.5 rounded">{r.iqc_no}</span>}
                    <span className="font-mono text-xs text-indigo-700">{r.asn_no}</span>
                    <span className="font-medium text-slate-800">{r.material}</span>
                    {r.material_code && <span className="font-mono text-xs text-slate-400">{r.material_code}</span>}
                    <span className="text-xs text-slate-500">×{r.qty}</span>
                    {r.standard_version && <Badge variant="outline" className="text-[10px] text-rose-600 border-rose-200">标准v{r.standard_version}</Badge>}
                    {r.status === '待检' && r.standard_update?.changed && (
                      <span className="text-xs text-amber-700">
                        {standardChangeLabel(r.standard_update)} · {r.standard_update.can_reapply ? '进入检验单对齐，保留相同项目测量' : '重新载入核对标准'}
                      </span>
                    )}
                    {r.result && <Badge className={`text-[10px] ${RESULT_CLS[r.result] || ''}`}>{r.result}</Badge>}
                    {r.issue_no && <Link href="/erp/quality-issues" className="font-mono text-[10px] text-red-600 hover:underline">{r.issue_no}</Link>}
                    <span className="text-[11px] text-slate-400 ml-auto">{r.supplier_name} · {r.po_no} · {fmtD(r.created_at)}</span>
                    {r.status === '待检' ? (
                      <Link href={`/erp/iqc/inspect/${r.id}`}>
                        <Button size="sm" className="h-7 text-xs bg-rose-600 hover:bg-rose-700">开始检验</Button>
                      </Link>
                    ) : (
                      <Link href={`/erp/iqc/inspect/${r.id}`}>
                        <Button size="sm" variant="outline" className="h-7 text-xs">查看</Button>
                      </Link>
                    )}
                    {r.status !== '待检' && isStructured(r.checks) && (
                      <a href={`/api/erp/iqc/${r.id}/export`} target="_blank" rel="noopener noreferrer">
                        <Button size="sm" variant="outline" className="h-7 text-xs gap-1"><Download className="h-3 w-3" />检验报告</Button>
                      </a>
                    )}
                    {r.status === '已完成' && ((r.qty ?? 0) - (r.accepted_qty ?? 0) - (r.rejected_qty ?? 0)) > 0 && (
                      <Button size="sm" variant="outline"
                        className="h-7 text-xs border-amber-300 text-amber-700 hover:bg-amber-50"
                        onClick={() => continueInspect(r)}>
                        检验剩余 {(r.qty ?? 0) - (r.accepted_qty ?? 0) - (r.rejected_qty ?? 0)} →
                      </Button>
                    )}
                    {r.status === '已完成' && ((r.accepted_qty ?? 0) - (r.inbounded_qty ?? 0)) > 0 && (
                      <Link href={`/erp/inbound/apply?from_iqc=${r.id}`}>
                        <Button size="sm" className="h-7 text-xs bg-emerald-600 hover:bg-emerald-700">从IQC入库</Button>
                      </Link>
                    )}
                  </div>
                  {r.status !== '待检' && (
                    <div className="text-[11px] text-slate-500 mt-1">
                      允收 <b className="text-emerald-700">{r.accepted_qty ?? '-'}</b> · 拒收 <b className="text-red-600">{r.rejected_qty ?? '-'}</b>
                      {(r.inbounded_qty ?? 0) > 0 && <> · 已入库 <b className="text-blue-600">{r.inbounded_qty}</b></>}
                      {r.note && ` · ${r.note}`} · 检验人 {r.inspector ? (names[r.inspector.toLowerCase()] || r.inspector) : '-'}
                      {(r.files || []).map((f, i) => (
                        <a key={i} href={f.file_url} target="_blank" rel="noopener noreferrer" className="ml-1.5 text-indigo-600 hover:underline inline-flex items-center gap-0.5">
                          <FileText className="h-3 w-3" />{f.title}<ExternalLink className="h-2.5 w-2.5" />
                        </a>
                      ))}
                      {(r.photos || []).map((p, i) => (
                        <a key={`p${i}`} href={p.url} target="_blank" rel="noopener noreferrer" className="ml-1.5 text-rose-600 hover:underline inline-flex items-center gap-0.5">
                          <Camera className="h-3 w-3" />{p.title}
                        </a>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
      </div>
    </div>
  )
}
