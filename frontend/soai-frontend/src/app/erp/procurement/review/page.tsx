'use client'

import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ChevronLeft, RefreshCw, Loader2, CheckCircle, XCircle, FileText } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { getApiUrl } from '@/lib/api-config'
import { TaxPriceInputs } from '@/components/erp/TaxPriceInputs'

// 草稿住Supabase(po_draft),审批通过那一刻才写进飞书采购表(自动化随即发订单号/生成PDF)
interface Draft {
  id: string
  status: string
  item_desc: string
  supplier_rid: string | null
  supplier_name: string
  qty: number | null
  unit: string
  price: number | null
  requester: string
  service_project: string
  purpose: string
  buyer: string
  tax_rate: string
  amount_incl_tax: string
  currency: string
  ship_addr: string
  receiver: string
  remark: string
  required_date?: string | null
  approval_comment: string
  order_no: string
  created_by: string
  created_at: string
}

function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}

export default function ReviewPage() {
  const router = useRouter()
  const [pendingList, setPendingList] = useState<Draft[]>([])
  const [selected, setSelected] = useState<Draft | null>(null)
  const [loading, setLoading] = useState(true)
  const [acting, setActing] = useState(false)
  const [rejectReason, setRejectReason] = useState('')
  const [showRejectInput, setShowRejectInput] = useState(false)
  const [toast, setToast] = useState('')

  // 可编辑字段
  const [editQty, setEditQty] = useState('')
  const [editUnit, setEditUnit] = useState('')
  const [editPrice, setEditPrice] = useState('')
  const [editTaxRate, setEditTaxRate] = useState('0')
  const [editSupplier, setEditSupplier] = useState('')
  const [editRemark, setEditRemark] = useState('')

  // 审批记录(已批准/已驳回)
  const [history, setHistory] = useState<Draft[]>([])
  const [pdfBusy, setPdfBusy] = useState('')

  const fetchPending = async () => {
    setLoading(true)
    try {
      const res = await fetch(getApiUrl('/api/erp/podraft/list'))
      const data = await res.json()
      if (data.success) {
        const all: Draft[] = data.items || []
        const pending = all.filter(x => x.status === '待审批')
        setPendingList(pending)
        setHistory(all.filter(x => ['已批准', '已驳回', '已撤销'].includes(x.status)).slice(0, 30))
        if (selected && !pending.find((p: Draft) => p.id === selected.id)) {
          setSelected(null)
        }
      }
    } catch (e) {
      console.error('Fetch pending failed', e)
    } finally {
      setLoading(false)
    }
  }

  // 下载/生成PDF:已有附件直接拿file_token,没有就现场生成(审批时已自动触发,这里兜底)
  const openPdf = async (rec: Draft) => {
    setPdfBusy(rec.id)
    // 必须在点击的同步瞬间开窗:异步fetch之后再window.open会被浏览器弹窗拦截(表现=点了没反应)
    const w = window.open('about:blank', '_blank')
    try {
      // 后台正在生成(等单号定稿)时后端返回 pending,这里轮询等它出图,
      // 不再让请求干等30秒(表现就是"卡住")
      let d = await fetch(getApiUrl('/api/erp/podraft/gen-pdf'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: rec.id }),
      }).then(r => r.json())
      for (let i = 0; d.success && d.pending && i < 20; i++) {
        if (w) w.document.write(`<p style="font:14px/1.6 sans-serif;padding:24px">采购单PDF生成中（等订单号定稿）…第 ${i + 1} 次检查</p>`)
        await new Promise(r => setTimeout(r, 3000))
        d = await fetch(getApiUrl('/api/erp/podraft/gen-pdf'), {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: rec.id }),
        }).then(r => r.json())
      }
      if (d.success && d.pdf_url) {
        // ERP 自建单(研发 / 切换后的量产):PDF 批准时就存进了 storage,直链打开
        if (w) w.location.href = d.pdf_url
        else window.location.href = d.pdf_url
      } else if (d.success && d.file_token) {
        const url = getApiUrl(`/api/erp/podraft/download-pdf?file_token=${d.file_token}`)
        if (w) w.location.href = url
        else window.location.href = url
      } else {
        if (w) w.close()
        alert(d.pending ? 'PDF仍在生成,请过一会再点一次' : `PDF获取失败: ${d.error || ''}`)
      }
    } catch {
      if (w) w.close()
      alert('网络错误,请重试')
    } finally { setPdfBusy('') }
  }

  useEffect(() => { fetchPending() }, [])

  const selectRecord = (rec: Draft) => {
    setSelected(rec)
    setEditQty(rec.qty != null ? String(rec.qty) : '')
    setEditUnit(rec.unit || '')
    setEditPrice(rec.price != null ? String(rec.price) : '')
    setEditTaxRate(String(Number(rec.tax_rate) || 0))
    setEditSupplier(rec.supplier_name || '')
    setEditRemark(rec.remark || '')
    setShowRejectInput(false)
    setRejectReason('')
  }

  const saveEdits = async () => {
    if (!selected) return
    const patch: Record<string, any> = { id: selected.id }
    if (editQty !== String(selected.qty ?? '')) patch.qty = editQty
    if (editUnit !== (selected.unit || '')) patch.unit = editUnit
    if (editPrice !== String(selected.price ?? '')) patch.price = editPrice
    if (editTaxRate !== String(Number(selected.tax_rate) || 0)) patch.tax_rate = editTaxRate
    if (editSupplier !== (selected.supplier_name || '')) { patch.supplier_name = editSupplier; patch.supplier_rid = null }
    if (editRemark !== (selected.remark || '')) patch.remark = editRemark
    // 数量或单价改了,金额(含税)跟着重算(以前只存单价,金额还停在请购时的数)
    if ('qty' in patch || 'price' in patch || 'tax_rate' in patch) {
      const q = parseFloat(editQty), p = parseFloat(editPrice), t = Number(editTaxRate)
      if (!isNaN(q) && !isNaN(p)) patch.amount_incl_tax = (q * p * (1 + t)).toFixed(2)
    }
    if (Object.keys(patch).length === 1) return
    const res = await fetch(getApiUrl('/api/erp/podraft/save'), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    })
    const data = await res.json()
    if (!res.ok || !data.success) throw new Error(data.error || '保存失败，未执行审批')
  }

  const handleAction = async (action: 'approve' | 'reject') => {
    if (!selected) return
    if (action === 'reject' && !showRejectInput) { setShowRejectInput(true); return }
    if (action === 'reject' && !rejectReason.trim()) { alert('请填写驳回原因'); return }
    setActing(true)
    try {
      await saveEdits()
      const res = await fetch(getApiUrl('/api/erp/podraft/approve'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          id: selected.id, action,
          comment: action === 'reject' ? rejectReason : '',
          by: myEmail(),
        }),
      })
      const data = await res.json()
      if (data.success) {
        setToast(action === 'approve'
          ? data.erp_po_id
            ? `✅ 已批准,生成采购单 ${data.order_no}(ERP 自建,不写飞书)${data.pdf_ready ? ',采购单 PDF 已生成,点下方审批记录里的 PDF 查看' : ',PDF 这次没生成出来,点下方审批记录里的 PDF 会重新生成'}`
            : `✅ 已批准并写入采购表${data.order_no ? `,订单号 ${data.order_no}` : '(订单号由飞书自动化分配)'}${data.pdf_ready ? ',采购单PDF已生成' : ',PDF生成中'}`
          : '已驳回,请购人可修改后重新提交')
        setTimeout(() => setToast(''), 8000)
        setSelected(null)
        setShowRejectInput(false)
        setRejectReason('')
        await fetchPending()
      } else {
        alert(`操作失败: ${data.error}`)
      }
    } catch (error) {
      alert(error instanceof Error ? error.message : '网络错误，请重试')
    } finally {
      setActing(false)
    }
  }

  // 只读信息行
  const infoRow = (label: string, value?: string | null, mono = false) => (
    <div className="flex justify-between gap-4">
      <span className="text-sm text-slate-500 shrink-0">{label}</span>
      <span className={`text-sm text-slate-900 text-right ${mono ? 'font-mono' : ''}`}>{value || '-'}</span>
    </div>
  )

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      <div className="bg-white border-b sticky top-0 z-10 px-4 h-14 flex items-center shadow-sm">
        <Button variant="ghost" size="sm" onClick={() => router.push('/erp')} className="text-slate-600">
          <ChevronLeft className="h-4 w-4 mr-1" />
          返回 ERP
        </Button>
        <div className="h-4 w-px bg-slate-200 mx-2" />
        <span className="font-semibold text-slate-800">审批中心</span>
        <span className="text-xs text-slate-400 ml-2">批准即生成 ERP 自建采购单(不再写飞书) · 驳回留在草稿区可改可重提</span>
        <div className="flex-1" />
        <Button variant="ghost" size="icon" onClick={fetchPending} disabled={loading}>
          <RefreshCw className={`h-4 w-4 text-slate-500 ${loading ? 'animate-spin' : ''}`} />
        </Button>
      </div>

      {toast && <div className="mx-4 mt-3 p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

      <div className="flex-1 flex flex-col lg:flex-row h-[calc(100vh-3.5rem)]">
        {/* 左:待审批列表 */}
        <div className="w-full lg:w-80 bg-white border-r border-slate-200 flex flex-col">
          <div className="p-4 border-b border-slate-100 bg-slate-50">
            <h3 className="font-semibold text-slate-800 flex items-center gap-2">
              <FileText className="h-4 w-4 text-yellow-600" />
              待审批请购
              <span className="text-xs text-slate-400 ml-1">{pendingList.length} 条</span>
            </h3>
          </div>
          <div className="flex-1 overflow-y-auto p-3 space-y-2">
            {loading && <div className="flex items-center justify-center py-8"><Loader2 className="h-6 w-6 animate-spin text-slate-400" /></div>}
            {!loading && pendingList.length === 0 && (
              <div className="text-center py-8 text-slate-400 text-sm">暂无待审批请购</div>
            )}
            {pendingList.map((rec) => (
              <Card key={rec.id}
                className={`border cursor-pointer transition-all ${
                  selected?.id === rec.id
                    ? 'border-blue-400 bg-blue-50/50 shadow-md'
                    : 'border-slate-100 hover:border-slate-300 shadow-sm'
                }`}
                onClick={() => selectRecord(rec)}>
                <CardContent className="p-3">
                  <div className="font-medium text-sm text-slate-900 truncate">{rec.item_desc || '未命名'}</div>
                  <div className="text-xs text-slate-500 mt-1 truncate">
                    {rec.supplier_name || '-'} · ×{rec.qty ?? '-'} · {rec.requester || ''}{rec.required_date ? ` · 需 ${rec.required_date}` : ''}
                  </div>
                </CardContent>
              </Card>
            ))}

            {/* 审批记录:已批准可下载/生成PDF,已驳回显示原因 */}
            {history.length > 0 && (
              <div className="pt-3 border-t border-slate-100 space-y-2">
                <div className="text-xs font-semibold text-slate-500 px-1">审批记录 {history.length} 条</div>
                {history.map(rec => (
                  <div key={rec.id} className="rounded-md border border-slate-100 p-2.5 bg-slate-50/60">
                    <div className="flex items-center gap-1.5">
                      <span className={`text-[10px] px-1.5 py-0.5 rounded-full whitespace-nowrap ${
                        rec.status === '已批准' ? 'bg-emerald-100 text-emerald-700'
                          : rec.status === '已撤销' ? 'bg-slate-200 text-slate-500'
                          : 'bg-red-100 text-red-600'}`}>
                        {rec.status}
                      </span>
                      <span className={`text-xs font-medium truncate flex-1 ${rec.status === '已撤销' ? 'text-slate-400 line-through' : 'text-slate-800'}`}>{rec.item_desc || '未命名'}</span>
                      {(rec.status === '已批准' || rec.status === '已撤销') && (
                        <button onClick={() => openPdf(rec)} disabled={pdfBusy === rec.id}
                          className="text-[11px] px-2 py-0.5 rounded border border-blue-200 text-blue-600 hover:bg-blue-50 disabled:opacity-50 whitespace-nowrap">
                          {pdfBusy === rec.id ? '…' : 'PDF'}
                        </button>
                      )}
                    </div>
                    <div className="text-[11px] text-slate-400 mt-1 truncate">
                      {rec.order_no && <span className="font-mono text-blue-600 mr-1.5">{rec.order_no}</span>}
                      {rec.supplier_name || '-'} · ×{rec.qty ?? '-'}
                      {rec.status === '已驳回' && rec.approval_comment && <span className="text-red-500"> · {rec.approval_comment}</span>}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* 右:详情(全字段) */}
        <div className="flex-1 p-4 lg:p-6 overflow-y-auto">
          {!selected ? (
            <div className="flex items-center justify-center h-full text-slate-400">
              <div className="text-center">
                <FileText className="h-12 w-12 mx-auto mb-3 text-slate-300" />
                <p>请从左侧选择一条待审批请购</p>
              </div>
            </div>
          ) : (
            <Card className="max-w-2xl mx-auto shadow-lg border-0">
              <CardHeader className="pb-4">
                <CardTitle className="text-lg">审批详情</CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                {/* 只读全字段 */}
                <div className="bg-slate-50 rounded-lg p-4 space-y-2">
                  {infoRow('采购标的', selected.item_desc)}
                  {infoRow('请购人', selected.requester)}
                  {infoRow('服务项目', selected.service_project)}
                  {infoRow('采购目的', selected.purpose)}
                  {infoRow('采购主体', selected.buyer)}
                  {infoRow('交易币种', selected.currency)}
                  {infoRow('收货地址', selected.ship_addr)}
                  {infoRow('收货人', selected.receiver)}
                  <div className="flex justify-between gap-4">
                    <span className="text-sm text-slate-500 shrink-0">需求到料时间</span>
                    <span className={`text-sm text-right font-medium ${selected.required_date && new Date(selected.required_date).getTime() - Date.now() < 7 * 864e5 ? 'text-red-600' : 'text-slate-900'}`}>
                      {selected.required_date || '未填'}
                    </span>
                  </div>
                  {infoRow('提交时间', String(selected.created_at || '').slice(0, 16).replace('T', ' '), true)}
                </div>

                {/* 可编辑 */}
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">数量</label>
                    <input type="text"
                      className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                      value={editQty} onChange={(e) => setEditQty(e.target.value)} />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">单位</label>
                    <input type="text"
                      className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                      value={editUnit} onChange={(e) => setEditUnit(e.target.value)} />
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-4">
                  <TaxPriceInputs key={`${selected.id}:${editTaxRate}`} price={editPrice} onPriceChange={setEditPrice} taxRate={editTaxRate}
                    labelClassName="block text-sm font-medium text-slate-700 mb-1"
                    inputClassName="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500" />
                </div>
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label htmlFor="review-tax-rate" className="block text-sm font-medium text-slate-700 mb-1">税率</label>
                    <select id="review-tax-rate" value={editTaxRate} disabled={acting}
                      onChange={e => setEditTaxRate(e.target.value)}
                      className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm">
                      {['0.13', '0.09', '0.06', '0.03', '0'].map(rate => <option key={rate} value={rate}>{Number(rate) * 100}%</option>)}
                      {!['0.13', '0.09', '0.06', '0.03', '0'].includes(editTaxRate) && <option value={editTaxRate}>{Number(editTaxRate) * 100}%（原税率）</option>}
                    </select>
                  </div>
                  <div>
                    <label htmlFor="review-tax-amount" className="block text-sm font-medium text-slate-700 mb-1">金额(含税)·自动</label>
                    <input id="review-tax-amount" readOnly
                      value={editQty.trim() && editPrice.trim() && Number.isFinite(Number(editQty)) && Number.isFinite(Number(editPrice)) ? (Number(editQty) * Number(editPrice) * (1 + Number(editTaxRate))).toFixed(2) : ''}
                      className="w-full rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm" />
                  </div>
                </div>
                <p className="text-[11px] text-slate-400 -mt-2">
                  按税率 {Number(editTaxRate) * 100}% 换算 · 修改税率保持未税单价不变，含税金额自动重算；审批时保存
                </p>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">供应商</label>
                  <input type="text"
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                    value={editSupplier} onChange={(e) => setEditSupplier(e.target.value)} />
                  {selected.supplier_rid && editSupplier === (selected.supplier_name || '') && (
                    <p className="text-xs text-emerald-600 mt-1">✓ 已关联供应商档案</p>
                  )}
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">备注</label>
                  <textarea rows={2}
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 resize-none"
                    value={editRemark} onChange={(e) => setEditRemark(e.target.value)} />
                </div>

                {showRejectInput && (
                  <div>
                    <label className="block text-sm font-medium text-red-600 mb-1">驳回原因 *</label>
                    <textarea rows={2} autoFocus
                      className="w-full rounded-md border border-red-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-red-500 resize-none"
                      placeholder="请填写驳回原因..."
                      value={rejectReason} onChange={(e) => setRejectReason(e.target.value)} />
                  </div>
                )}

                <div className="flex gap-3 pt-2">
                  <Button className="flex-1 bg-green-600 hover:bg-green-700"
                    onClick={() => handleAction('approve')} disabled={acting}>
                    {acting ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <CheckCircle className="h-4 w-4 mr-2" />}
                    {acting ? '生成采购单并出PDF…约10秒' : '审批通过（生成采购单）'}
                  </Button>
                  <Button variant={showRejectInput ? 'default' : 'outline'}
                    className={`flex-1 ${showRejectInput ? 'bg-red-600 hover:bg-red-700' : 'border-red-300 text-red-600 hover:bg-red-50'}`}
                    onClick={() => handleAction('reject')} disabled={acting}>
                    {acting ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <XCircle className="h-4 w-4 mr-2" />}
                    {showRejectInput ? '确认驳回' : '驳回'}
                  </Button>
                </div>
                {showRejectInput && (
                  <Button variant="ghost" size="sm" className="w-full text-slate-500"
                    onClick={() => { setShowRejectInput(false); setRejectReason('') }}>
                    取消驳回
                  </Button>
                )}
              </CardContent>
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}
