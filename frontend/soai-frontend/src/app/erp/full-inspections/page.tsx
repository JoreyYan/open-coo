'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { useAuth } from '@/contexts/AuthContext'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'
import { type FullInspectionSummary } from '@/lib/full-inspection'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { RefreshCw } from 'lucide-react'

export default function FullInspectionList() {
  const { refreshToken } = useAuth()
  const [rows, setRows] = useState<FullInspectionSummary[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const load = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const response = await wwAuthFetch('/api/erp/full-inspections', {}, refreshToken)
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '全检作业单读取失败')
      setRows(data.items)
    } catch (e) { setError(e instanceof Error ? e.message : '读取失败') }
    finally { setLoading(false) }
  }, [refreshToken])
  useEffect(() => { void load() }, [load])
  const shown = rows.filter(r => [r.iqc_no, r.asn_no, r.po_no, r.material, r.material_code, r.supplier_name, r.claim_info?.actor]
    .some(value => value?.toLowerCase().includes(query.toLowerCase())))
  return <main className="min-h-screen bg-slate-50 px-6 py-8"><div className="mx-auto max-w-7xl space-y-5">
    <div className="flex items-start justify-between gap-4"><div><h1 className="text-2xl font-bold">生产 · 全检</h1>
      <p className="mt-2 text-sm text-slate-500">到货转全检 → 产线领取 → 分项测试并导入 → 逐颗核验 → 全检报告与入库交接</p></div>
      <div className="flex gap-2"><Link href="/erp/asn"><Button variant="outline">到货转全检</Button></Link><Button variant="outline" onClick={load}><RefreshCw className="mr-2 h-4 w-4" />刷新</Button></div></div>
    <Input aria-label="搜索全检作业" placeholder="搜索作业单、到货单、采购单、物料或领取人" value={query} onChange={e => setQuery(e.target.value)} />
    {error && <p role="alert" className="rounded border border-red-200 bg-red-50 p-4 text-red-700">{error}</p>}
    <div className="overflow-x-auto rounded-lg border bg-white"><table className="w-full text-sm"><thead className="bg-slate-100 text-left text-slate-600"><tr>
      {['全检作业 / 到货单', '物料 / 供应商', '数量', '领取人', '已登记 / 合格 / 不合格', '待完成', '状态', '操作'].map(t => <th key={t} className="whitespace-nowrap p-3">{t}</th>)}
    </tr></thead><tbody>{shown.map(r => <tr key={r.id} className="border-t"><td className="p-3 font-mono"><Link className="text-indigo-600" href={`/erp/full-inspections/${r.id}`}>{r.iqc_no}</Link><p className="mt-1 text-xs text-slate-400">{r.asn_no} · {r.po_no}</p></td>
      <td className="p-3">{r.material}<p className="text-xs text-slate-400">{r.material_code} · {r.supplier_name}</p></td>
      <td className="p-3">{r.qty}</td><td className="p-3">{r.claim_info?.actor || '待领取'}</td>
      <td className="p-3">{r.progress.registered} / <span className="text-emerald-700">{r.progress.accepted}</span> / <span className="text-red-600">{r.progress.rejected}</span></td>
      <td className="p-3">{r.progress.pending + r.progress.unregistered}</td><td className="p-3">{r.status}</td><td className="p-3"><Link href={`/erp/full-inspections/${r.id}`}><Button size="sm" variant="outline">{r.status === '全检待领取' ? '领取 / 开始作业' : '查看作业'}</Button></Link></td></tr>)}</tbody></table>
      {!shown.length && <p className="p-12 text-center text-sm text-slate-400">{loading ? '正在读取…' : error ? '请处理上方错误后重试' : '暂无全检作业，请在到货预告中选择“到货·转全检”'}</p>}
    </div><p className="text-xs text-slate-500">最近200张作业单。统计以已保存、已导入的数据为准，不代表本地测试软件的实时进度。</p>
  </div></main>
}
