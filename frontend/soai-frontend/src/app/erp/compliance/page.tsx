'use client'

import { useEffect, useMemo, useState } from 'react'
import { API_BASE_URL } from '@/lib/api-config'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { Loader2, ShieldCheck } from 'lucide-react'

interface Station {
  record_id: string; deployment_id: string; company: string; line: string; station: string; active: string
}
interface CalRow {
  record_id: string; time: number | null; cal_id: string; deployment_id: string
  company: string; line: string; station: string; product_code: string
  result: string; tolerance_pct: number | null; detail: string
}

function fmtTime(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

export default function CompliancePage() {
  const [stations, setStations] = useState<Station[]>([])
  const [cals, setCals] = useState<CalRow[]>([])
  const [selectedDep, setSelectedDep] = useState<string>('all')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    fetch(`${API_BASE_URL}/api/erp/deploy/stations`).then(r => r.json())
      .then(d => { if (d.ok) setStations(d.stations) }).catch(() => {})
  }, [])

  useEffect(() => {
    setLoading(true)
    const qs = selectedDep !== 'all' ? `?deployment_id=${encodeURIComponent(selectedDep)}&limit=100` : '?limit=100'
    fetch(`${API_BASE_URL}/api/erp/deploy/calibrations${qs}`).then(r => r.json())
      .then(d => { if (d.ok) setCals(d.calibrations || []) })
      .catch(() => setCals([]))
      .finally(() => setLoading(false))
  }, [selectedDep])

  const stats = useMemo(() => {
    const today = new Date(); today.setHours(0, 0, 0, 0)
    const todayMs = today.getTime()
    const latest = cals[0]
    return {
      total: cals.length,
      todayCount: cals.filter(c => (c.time || 0) >= todayMs).length,
      failCount: cals.filter(c => c.result === '未通过').length,
      latest,
    }
  }, [cals])

  return (
    <div className="min-h-screen bg-slate-50">
      <div className="container mx-auto p-6 space-y-4">
        <div className="flex items-center gap-3 flex-wrap">
          <ShieldCheck className="h-6 w-6 text-blue-600" />
          <div>
            <h1 className="text-2xl font-bold">产线合规检查</h1>
            <p className="text-sm text-slate-500">扣偏校验(金样)记录追溯 · 后续将扩展更多产线合规项</p>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <Label className="text-xs text-slate-500">工位</Label>
            <Select value={selectedDep} onValueChange={setSelectedDep}>
              <SelectTrigger className="w-72 h-9 bg-white"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="all">全部工位</SelectItem>
                {stations.map(s => (
                  <SelectItem key={s.record_id} value={s.deployment_id}>
                    {s.company}/{s.line}/{s.station}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>

        <div className="grid gap-3 md:grid-cols-4">
          <Card><CardContent className="pt-4 pb-3">
            <div className="text-xs text-slate-500">记录数（最近100）</div>
            <div className="text-2xl font-bold">{stats.total}</div>
          </CardContent></Card>
          <Card><CardContent className="pt-4 pb-3">
            <div className="text-xs text-slate-500">最近一次校验</div>
            <div className="text-sm font-semibold mt-1">
              {stats.latest ? (
                <>
                  {fmtTime(stats.latest.time)}
                  <Badge className="ml-2" variant={stats.latest.result === '通过' ? 'default' : 'destructive'}>{stats.latest.result || '—'}</Badge>
                </>
              ) : '—'}
            </div>
          </CardContent></Card>
          <Card><CardContent className="pt-4 pb-3">
            <div className="text-xs text-slate-500">今日校验次数</div>
            <div className="text-2xl font-bold">{stats.todayCount}</div>
          </CardContent></Card>
          <Card><CardContent className="pt-4 pb-3">
            <div className="text-xs text-slate-500">未通过次数</div>
            <div className={`text-2xl font-bold ${stats.failCount > 0 ? 'text-rose-600' : ''}`}>{stats.failCount}</div>
          </CardContent></Card>
        </div>

        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">扣偏校验记录</CardTitle>
          </CardHeader>
          <CardContent>
            {loading ? (
              <div className="flex items-center justify-center py-8 text-slate-400"><Loader2 className="h-5 w-5 animate-spin mr-2" />加载中…</div>
            ) : cals.length === 0 ? (
              <div className="text-sm text-slate-400 py-6 text-center">
                还没有扣偏校验记录。产线软件 v1.7.0 起每次校验（无论成败）都会自动上传到这里。
              </div>
            ) : (
              <div className="rounded border overflow-auto">
                <Table>
                  <TableHeader><TableRow>
                    <TableHead>时间</TableHead><TableHead>工位</TableHead><TableHead>产品</TableHead>
                    <TableHead>结果</TableHead><TableHead className="text-right">容差%</TableHead>
                    <TableHead>校验ID</TableHead><TableHead>明细</TableHead>
                  </TableRow></TableHeader>
                  <TableBody>
                    {cals.map(c => (
                      <TableRow key={c.record_id}>
                        <TableCell className="text-xs whitespace-nowrap">{fmtTime(c.time)}</TableCell>
                        <TableCell className="text-xs">{c.company}/{c.line}/{c.station}</TableCell>
                        <TableCell className="font-mono text-xs">{c.product_code}</TableCell>
                        <TableCell><Badge variant={c.result === '通过' ? 'default' : 'destructive'}>{c.result || '—'}</Badge></TableCell>
                        <TableCell className="text-right text-xs">{c.tolerance_pct ?? '—'}</TableCell>
                        <TableCell className="font-mono text-xs">{c.cal_id || '—'}</TableCell>
                        <TableCell className="text-xs">
                          {c.detail ? (
                            <details>
                              <summary className="cursor-pointer text-blue-600">查看</summary>
                              <pre className="whitespace-pre-wrap text-[11px] text-slate-600 mt-1">{c.detail}</pre>
                            </details>
                          ) : '—'}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
            <p className="text-xs text-slate-400 mt-2">
              测试记录表里的「扣偏校验ID」列对应这里的校验ID——每条测试都能追溯到它之前的那次扣偏校验。
            </p>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
