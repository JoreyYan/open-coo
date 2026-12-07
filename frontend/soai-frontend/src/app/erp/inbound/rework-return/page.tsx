'use client'

import { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Badge } from '@/components/ui/badge'
import {
  ArrowLeft, Loader2, AlertCircle, CheckCircle2, RotateCcw, Search,
} from 'lucide-react'

interface Candidate {
  detail_record_id: string
  order_no: string
  master_record_id: string
  purpose: string
  date_ms: number | null
  party_name: string
  batch_record_id: string
  batch_code: string
  material_record_id: string
  material_name: string
  qty_out: number
  qty_returned: number
  qty_remaining: number
}

function todayMs() { const d = new Date(); d.setHours(0, 0, 0, 0); return d.getTime() }
function fmtDate(ms: number | null) {
  if (!ms) return ''
  const d = new Date(ms)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export default function ReworkReturnPage() {
  const router = useRouter()

  const [candidates, setCandidates] = useState<Candidate[]>([])
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [filterReworkOnly, setFilterReworkOnly] = useState(false)

  const [picked, setPicked] = useState<Candidate | null>(null)
  const [qty, setQty] = useState<string>('')
  const [receiveDateMs, setReceiveDateMs] = useState<number>(todayMs())
  const [receiver, setReceiver] = useState('')
  const [defectRemark, setDefectRemark] = useState('')
  const [remark, setRemark] = useState('')
  const [iqcFiles, setIqcFiles] = useState<File[]>([])

  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [submitted, setSubmitted] = useState<{
    batch_code: string
    order_no: string
    qty_returned_total: number
    qty_remaining_after: number
    pdf_warning?: string
  } | null>(null)

  useEffect(() => {
    let cancelled = false
    fetch('/api/erp/inbound/rework-return-candidates')
      .then(r => r.json())
      .then(data => {
        if (cancelled) return
        if (data.success) setCandidates(data.candidates || [])
      })
      .catch(() => {})
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [])

  const filtered = useMemo(() => {
    let list = candidates
    if (filterReworkOnly) list = list.filter(c => c.purpose === '返工')
    const q = query.trim().toLowerCase()
    if (!q) return list
    return list.filter(c =>
      c.order_no.toLowerCase().includes(q) ||
      c.batch_code.toLowerCase().includes(q) ||
      c.material_name.toLowerCase().includes(q) ||
      c.party_name.toLowerCase().includes(q)
    )
  }, [candidates, filterReworkOnly, query])

  function pick(c: Candidate) {
    setPicked(c)
    setQty(String(c.qty_remaining))
    setSubmitError('')
  }

  function validate(): string | null {
    if (!picked) return '请选择一笔出库单'
    const n = parseFloat(qty)
    if (isNaN(n) || n <= 0) return '返回数量必须大于 0'
    if (n > picked.qty_remaining + 1e-6) return `返回数量超过剩余可返 ${picked.qty_remaining}`
    if (!receiveDateMs) return '请选择入库日期'
    return null
  }

  async function handleSubmit() {
    const err = validate()
    if (err) { setSubmitError(err); return }
    if (!picked) return
    if (iqcFiles.length === 0) { setSubmitError('所有入库必须上传IQC资料(返工件复检报告/照片)'); return }
    setSubmitError('')
    setSubmitting(true)
    try {
      const iqcUrls: string[] = []
      for (const f of iqcFiles) {
        const fd = new FormData()
        fd.append('file', f)
        const d = await fetch('/api/erp/inbound/upload-iqc', { method: 'POST', body: fd }).then(r => r.json())
        if (!d.success) throw new Error(`IQC文件「${f.name}」上传失败: ${d.error}`)
        iqcUrls.push(d.url)
      }
      const payload = {
        outbound_detail_id: picked.detail_record_id,
        qty: parseFloat(qty),
        receive_date_ms: receiveDateMs,
        receiver_name: receiver,
        defect_remark: defectRemark,
        remark,
        iqc_files: iqcUrls,
      }
      const res = await fetch('/api/erp/inbound/rework-return', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
      const data = await res.json()
      if (!res.ok || !data.success) {
        setSubmitError(data.error || '提交失败')
      } else {
        setSubmitted({
          batch_code: data.batch_code,
          order_no: data.order_no,
          qty_returned_total: data.qty_returned_total,
          qty_remaining_after: data.qty_remaining_after,
          pdf_warning: data.pdf_warning,
        })
      }
    } catch (e: any) {
      setSubmitError('网络请求失败：' + (e?.message || String(e)))
    } finally {
      setSubmitting(false)
    }
  }

  if (submitted) {
    return (
      <div className="min-h-screen bg-slate-50 py-12 px-4">
        <div className="max-w-xl mx-auto">
          <Card className="border-none shadow-lg">
            <CardHeader>
              <div className="flex items-center gap-2 text-amber-600">
                <CheckCircle2 className="h-6 w-6" />
                <CardTitle>返工返回入库已提交</CardTitle>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="bg-amber-50 rounded-lg p-4 space-y-1">
                <div className="text-sm text-slate-600">新入库批次编码</div>
                <div className="text-2xl font-bold font-mono text-amber-700">{submitted.batch_code}</div>
                <div className="text-xs text-slate-500 mt-2">关联原出库单：{submitted.order_no}</div>
              </div>
              <div className="grid grid-cols-2 gap-2 text-sm">
                <div className="bg-slate-50 rounded p-3">
                  <div className="text-xs text-slate-500">累计已返</div>
                  <div className="font-mono font-bold text-slate-800">{submitted.qty_returned_total}</div>
                </div>
                <div className="bg-slate-50 rounded p-3">
                  <div className="text-xs text-slate-500">剩余可返</div>
                  <div className="font-mono font-bold text-slate-800">{submitted.qty_remaining_after}</div>
                </div>
              </div>
              {submitted.pdf_warning && (
                <div className="bg-yellow-50 border border-yellow-200 rounded p-3 text-xs text-yellow-800">
                  ⚠️ {submitted.pdf_warning}
                </div>
              )}
              <div className="text-xs text-slate-500 bg-slate-100 rounded p-3 leading-relaxed">
                💡 下一步：去 <b>出库申请</b> 选择新批次 <b>{submitted.batch_code}</b>，
                用途 <b>返工</b>，收货人=负责返工的供应商，提交即可。
              </div>
              <div className="flex gap-2 pt-2">
                <Button
                  variant="outline"
                  className="flex-1"
                  onClick={() => {
                    setSubmitted(null)
                    setPicked(null)
                    setQty('')
                    setReceiver('')
                    setDefectRemark('')
                    setRemark('')
                    // 重新拉一次候选
                    setLoading(true)
                    fetch('/api/erp/inbound/rework-return-candidates')
                      .then(r => r.json())
                      .then(d => { if (d.success) setCandidates(d.candidates || []) })
                      .finally(() => setLoading(false))
                  }}
                >
                  再来一单
                </Button>
                <Button
                  className="flex-1 bg-amber-600 hover:bg-amber-700"
                  onClick={() => router.push('/erp/outbound/apply')}
                >
                  去出库给供应商返工
                </Button>
                <Button variant="outline" className="flex-1" onClick={() => router.push('/erp')}>
                  返回 ERP
                </Button>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-5xl mx-auto space-y-6">
        <div className="flex items-center gap-3">
          <Link href="/erp">
            <Button variant="ghost" size="sm" className="gap-1">
              <ArrowLeft className="h-4 w-4" /> 返回 ERP
            </Button>
          </Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <RotateCcw className="h-6 w-6 text-amber-600" />
              返工返回入库
            </h1>
            <p className="text-sm text-slate-500">
              代工厂检出不合格、寄回我方账面 → 创建一条新批次（无采购单）→ 后续走正常出库给返工供应商
            </p>
            <p className="text-xs text-slate-400 mt-1">
              💡 第一步选的是<b className="text-slate-600">原出库单</b>（货当初是怎么出去的，
              通常是用途=生产/打样发给代工厂的那张），不是返工出库单
            </p>
          </div>
        </div>

        {/* 候选出库列表 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <div>
                <CardTitle className="text-base">选择原出库单</CardTitle>
                <CardDescription className="text-xs">仅显示未撤销、且仍有可返回额度的明细</CardDescription>
              </div>
              <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
                <input
                  type="checkbox"
                  checked={filterReworkOnly}
                  onChange={e => setFilterReworkOnly(e.target.checked)}
                />
                仅看用途=返工的出库（很少用，默认关）
              </label>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
              <Input
                placeholder="搜索 出库单号 / 批次 / 物料 / 对方"
                value={query}
                onChange={e => setQuery(e.target.value)}
                className="pl-9"
              />
            </div>

            {loading ? (
              <div className="text-center py-8 text-slate-400 text-sm">
                <Loader2 className="h-5 w-5 animate-spin mx-auto mb-2" /> 加载中...
              </div>
            ) : filtered.length === 0 ? (
              <div className="text-center py-8 text-slate-400 text-sm">
                {candidates.length === 0
                  ? '暂无可返回的出库记录'
                  : filterReworkOnly && candidates.some(c => c.purpose !== '返工')
                    ? '当前筛选条件无结果——取消右上角"仅看用途=返工"试试'
                    : '无匹配结果'}
              </div>
            ) : (
              <div className="border rounded-md divide-y max-h-[400px] overflow-y-auto">
                {filtered.map(c => {
                  const sel = picked?.detail_record_id === c.detail_record_id
                  return (
                    <button
                      key={c.detail_record_id}
                      type="button"
                      onClick={() => pick(c)}
                      className={`w-full text-left p-3 hover:bg-amber-50 transition-colors ${sel ? 'bg-amber-50/80 border-l-4 border-amber-500' : ''}`}
                    >
                      <div className="flex items-start justify-between gap-3 flex-wrap">
                        <div className="flex-1 min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="font-medium text-slate-800">{c.material_name || '—'}</span>
                            <Badge variant="secondary" className="text-[10px] font-mono">{c.batch_code}</Badge>
                            <Badge variant={c.purpose === '返工' ? 'default' : 'outline'} className="text-[10px]">
                              {c.purpose || '—'}
                            </Badge>
                          </div>
                          <div className="text-xs text-slate-500 mt-1 space-x-3">
                            <span>原出库单 <b className="font-mono text-slate-700">{c.order_no}</b></span>
                            {c.party_name && <span>· 对方 {c.party_name}</span>}
                            {c.date_ms && <span>· {fmtDate(c.date_ms)}</span>}
                          </div>
                        </div>
                        <div className="text-right text-xs text-slate-500 shrink-0">
                          <div>原出库 <span className="font-mono text-slate-700">{c.qty_out}</span></div>
                          <div>已返 <span className="font-mono text-slate-700">{c.qty_returned}</span></div>
                          <div className="text-amber-700 font-medium">剩余可返 <span className="font-mono">{c.qty_remaining}</span></div>
                        </div>
                      </div>
                    </button>
                  )
                })}
              </div>
            )}
          </CardContent>
        </Card>

        {/* 返回信息 */}
        {picked && (
          <Card className="border-none shadow-md border-amber-200">
            <CardHeader className="pb-3">
              <CardTitle className="text-base">填写返回信息</CardTitle>
              <CardDescription className="text-xs">
                选中：<b>{picked.material_name}</b> · 批次 {picked.batch_code} · 原单 {picked.order_no} · 剩余可返 {picked.qty_remaining}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <Label className="text-xs text-slate-500">本次返回数量 <span className="text-red-500">*</span></Label>
                  <Input
                    type="number"
                    step="1"
                    min="0"
                    max={picked.qty_remaining}
                    value={qty}
                    onChange={e => setQty(e.target.value)}
                  />
                  <p className="text-[10px] text-slate-400">默认填剩余可返；可以小于该值（部分返回）</p>
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-slate-500">入库日期</Label>
                  <Input
                    type="date"
                    value={fmtDate(receiveDateMs)}
                    onChange={e => {
                      const v = e.target.value
                      if (v) setReceiveDateMs(new Date(v + 'T00:00:00').getTime())
                    }}
                  />
                </div>
              </div>

              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">收货人 / 对接人</Label>
                <Input
                  placeholder="选填"
                  value={receiver}
                  onChange={e => setReceiver(e.target.value)}
                />
              </div>

              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">不良说明</Label>
                <Textarea
                  rows={2}
                  placeholder="例如：外观划痕 5 个、镀层不良 6 个"
                  value={defectRemark}
                  onChange={e => setDefectRemark(e.target.value)}
                />
              </div>

              <div className="space-y-1.5">
                <Label className="text-xs text-slate-500">备注</Label>
                <Textarea
                  rows={2}
                  placeholder="选填"
                  value={remark}
                  onChange={e => setRemark(e.target.value)}
                />
              </div>

              {/* IQC资料:所有入库强制上传 */}
              <div className="space-y-1.5 border border-amber-200 bg-amber-50/50 rounded-md p-3">
                <Label className="text-xs font-semibold text-amber-800">IQC资料 *（必传：返工件复检报告/照片，可多选）</Label>
                <input type="file" multiple accept="image/*,.pdf,.xlsx,.xls,.doc,.docx"
                  onChange={e => setIqcFiles(Array.from(e.target.files || []))}
                  className="w-full text-xs border rounded-md p-1.5 bg-white" />
                {iqcFiles.length > 0
                  ? <div className="text-[11px] text-emerald-700">已选 {iqcFiles.length} 个文件: {iqcFiles.map(f => f.name).join('、')}</div>
                  : <div className="text-[11px] text-red-500">未上传IQC资料将无法提交入库</div>}
              </div>
            </CardContent>
          </Card>
        )}

        {submitError && (
          <div className="flex items-center gap-2 p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {submitError}
          </div>
        )}

        <div className="flex justify-end gap-2 pb-12">
          <Button variant="outline" onClick={() => router.push('/erp')}>取消</Button>
          <Button
            onClick={handleSubmit}
            disabled={submitting || !picked}
            className="min-w-32 bg-amber-600 hover:bg-amber-700"
          >
            {submitting ? (
              <><Loader2 className="h-4 w-4 mr-2 animate-spin" /> 提交中...</>
            ) : (
              <><RotateCcw className="h-4 w-4 mr-2" /> 创建返工返回入库</>
            )}
          </Button>
        </div>
      </div>
    </div>
  )
}
