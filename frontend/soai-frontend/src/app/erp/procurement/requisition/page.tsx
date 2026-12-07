'use client'

import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ChevronLeft, RefreshCw, FileText, Loader2, Send, Save } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { getApiUrl, API_ENDPOINTS } from '@/lib/api-config'
import { TaxPriceInputs } from '@/components/erp/TaxPriceInputs'
import { SITE, DEFAULT_BUYER } from '@/lib/site'

interface DraftRecord {
  record_id: string
  item_desc: string
  order_no: string
  draft_status: string
  qty: string
  unit: string
  price: string
  supplier: string
  requester: string
  service_project: string
  comment: string
}

const STATUS_COLORS: Record<string, string> = {
  '草稿': 'bg-gray-100 text-gray-700',
  '待审批': 'bg-yellow-100 text-yellow-700',
  '已审批': 'bg-green-100 text-green-700',
  '已驳回': 'bg-red-100 text-red-700',
}

export default function RequisitionPage() {
  const router = useRouter()

  // Form state
  const [itemDesc, setItemDesc] = useState('')
  const [supplier, setSupplier] = useState('')
  const [supplierRid, setSupplierRid] = useState('')   // 选中供应商record_id(采购表link字段)
  const [qty, setQty] = useState('')
  const [unit, setUnit] = useState('pcs')
  const [price, setPrice] = useState('')
  const [requester, setRequester] = useState('')
  const [serviceProject, setServiceProject] = useState('')
  const [purpose, setPurpose] = useState('批量')
  const [requiredDate, setRequiredDate] = useState('')
  const [remark, setRemark] = useState('')
  const [buyer, setBuyer] = useState(DEFAULT_BUYER)   // 采购主体
  const [taxRate, setTaxRate] = useState('0.13')
  const [currency, setCurrency] = useState('CNY')
  const [shipAddr, setShipAddr] = useState('')
  const [loadingDraft, setLoadingDraft] = useState(false)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [draftError, setDraftError] = useState('')
  const [editingStatus, setEditingStatus] = useState<string | null>(null)
  const [boundMaterialCode, setBoundMaterialCode] = useState('')
  const [currentRecordId, setCurrentRecordId] = useState<string | null>(null)
  // 金额(含税)自动计算 = 数量×单价×(1+税率)
  const amountInclTax = (() => {
    const q = parseFloat(qty), p = parseFloat(price), t = parseFloat(taxRate) || 0
    if (isNaN(q) || isNaN(p)) return ''
    return (q * p * (1 + t)).toFixed(2)
  })()
  // 请购人自动取登录账号:姓名+邮箱(姓名来自 user_profile 映射,邮箱是关联键)
  useEffect(() => {
    try {
      const email = (JSON.parse(localStorage.getItem('auth_user') || '{}').email || '').toLowerCase()
      if (!email) return
      fetch('/api/erp/user-names').then(r => r.json()).then(d => {
        const nm = (d.success && d.names && d.names[email]) || ''
        setRequester(prev => prev || (nm ? `${nm} ${email}` : email))
      }).catch(() => setRequester(prev => prev || email))
    } catch {}
  }, [])

  // UI state
  const [saving, setSaving] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [records, setRecords] = useState<DraftRecord[]>([])
  const [loadingRecords, setLoadingRecords] = useState(false)

  // 子件/产品选择器(展示 ZB码+名称+厂牌+業界通稱+审批状态,选中写标准名,门禁按标准名精确命中)
  interface SubOpt { code: string; name: string; type: string; product: string; maker: string; industry_name: string; maker_part_no: string; grade: string; approved: boolean }
  const [subOpts, setSubOpts] = useState<SubOpt[]>([])
  const [subQ, setSubQ] = useState('')
  const [subOpen, setSubOpen] = useState(false)
  const [prodOpts, setProdOpts] = useState<{ name: string; part_no: string }[]>([])
  const [prodQ, setProdQ] = useState('')
  const [prodOpen, setProdOpen] = useState(false)
  const [supOpts, setSupOpts] = useState<{ record_id: string; name: string; category: string }[]>([])
  const [supQ, setSupQ] = useState('')
  const [supOpen, setSupOpen] = useState(false)
  // 收货地址/收货人:实时取飞书采购表选项(不再写死);收货人可现场新增选项
  const [addrOpts, setAddrOpts] = useState<string[]>([])
  const [recvOpts, setRecvOpts] = useState<string[]>([])
  const [receiver, setReceiver] = useState('')
  const [recvField, setRecvField] = useState('收货联系人')
  const [poTableId, setPoTableId] = useState(SITE.PURCHASE_TABLE_ID)
  const [addingRecv, setAddingRecv] = useState(false)
  const loadSelectOpts = () =>
    fetch(getApiUrl('/api/erp/procurement/select-options?fields=' + encodeURIComponent('收货地址,收货联系人')))
      .then(r => r.json()).then(d => {
        if (d.success) {
          setAddrOpts(d.options?.['收货地址'] || [])
          setRecvOpts(d.options?.['收货联系人'] || [])
          setRecvField(d.resolved?.['收货联系人'] || '收货联系人')
          if (d.table_id) setPoTableId(d.table_id)
        }
      }).catch(() => {})
  useEffect(() => {
    fetch(getApiUrl('/api/erp/subitems')).then(r => r.json())
      .then(d => { if (d.success) setSubOpts(d.items || []) }).catch(() => {})
    fetch(getApiUrl('/api/erp/products')).then(r => r.json())
      .then(d => { if (d.success) setProdOpts((d.products || []).map((p: any) => ({ name: p.name, part_no: p.part_no || '' }))) }).catch(() => {})
    fetch(getApiUrl('/api/erp/procurement/suppliers')).then(r => r.json())
      .then(d => { if (d.success) setSupOpts(d.items || []) }).catch(() => {})
    loadSelectOpts()
  }, [])
  // 收货人默认 SITE.DEFAULT_RECEIVER:等飞书选项回来后按前缀取到带电话的完整选项值,填过了就不覆盖
  useEffect(() => {
    if (receiver || recvOpts.length === 0) return
    const hit = recvOpts.find(x => !!SITE.DEFAULT_RECEIVER && x.startsWith(SITE.DEFAULT_RECEIVER))
    if (hit) setReceiver(hit)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recvOpts])
  const addReceiver = async () => {
    const v = window.prompt('新增收货人（格式: 姓名 电话，将写入飞书采购表选项）:')
    if (!v || !v.trim()) return
    setAddingRecv(true)
    try {
      const d = await fetch(getApiUrl('/api/erp/admin/add-select-option'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ table_id: poTableId, field: recvField, option: v.trim() }),
      }).then(r => r.json())
      if (d.success) {
        setRecvOpts(prev => prev.includes(v.trim()) ? prev : [...prev, v.trim()])
        setReceiver(v.trim())
      } else alert(`新增失败: ${d.error || d.feishu_msg || ''}`)
    } finally { setAddingRecv(false) }
  }
  const supHits = supQ.trim()
    ? supOpts.filter(o => o.name.toLowerCase().includes(supQ.trim().toLowerCase())
        || (o.category || '').includes(supQ.trim())).slice(0, 20)
    : []
  const subHits = subQ.trim()
    ? subOpts.filter(o => {
        const k = subQ.trim().toLowerCase()
        return o.code.toLowerCase().includes(k) || o.name.toLowerCase().includes(k)
          || (o.maker || '').toLowerCase().includes(k) || (o.industry_name || '').toLowerCase().includes(k)
          || (o.product || '').toLowerCase().includes(k)
      }).slice(0, 30)
    : []
  const prodHits = prodQ.trim()
    ? prodOpts.filter(o => o.name.toLowerCase().includes(prodQ.trim().toLowerCase())
        || o.part_no.toLowerCase().includes(prodQ.trim().toLowerCase())).slice(0, 20)
    : []

  const fetchDraftRecords = async () => {
    setLoadingRecords(true)
    try {
      // 草稿住Supabase(po_draft),审批通过才写进飞书采购表
      const res = await fetch(getApiUrl('/api/erp/podraft/list'))
      const data = await res.json()
      if (data.success) {
        const drafts = (data.items || []).map((r: any) => ({
          record_id: r.id,
          item_desc: r.item_desc || '未命名',
          order_no: r.order_no || '',
          draft_status: r.status === '已批准' ? '已审批' : r.status,
          qty: r.qty ?? '-',
          unit: r.unit || '',
          price: r.price ?? '-',
          supplier: r.supplier_name || '-',
          requester: r.requester || '',
          service_project: r.service_project || '',
          comment: r.approval_comment || '',
        }))
        setRecords(drafts)
      }
    } catch (e) {
      console.error('Failed to fetch records', e)
    } finally {
      setLoadingRecords(false)
    }
  }

  useEffect(() => {
    fetchDraftRecords()
  }, [])

  const loadDraft = async (id: string) => {
    setLoadingDraft(true)
    setDraftError('')
    try {
      const res = await fetch(getApiUrl('/api/erp/podraft/detail?id=' + encodeURIComponent(id)))
      const data = await res.json()
      if (!res.ok || !data.success) throw new Error(data.error || '草稿读取失败')
      const d = data.item
      if (!['草稿', '已驳回'].includes(d.status)) throw new Error('当前状态不能继续编辑，请刷新记录')
      setCurrentRecordId(d.id)
      setEditingStatus(d.status)
      setBoundMaterialCode(d.zb_code || d.rd_code || '')
      setItemDesc(d.item_desc ?? '')
      setSupplier(d.supplier_name ?? '')
      setSupplierRid(d.supplier_rid ?? '')
      setQty(String(d.qty ?? ''))
      setUnit(d.unit ?? 'pcs')
      setPrice(String(d.price ?? ''))
      setRequester(d.requester ?? '')
      setServiceProject(d.service_project ?? '')
      setPurpose(d.purpose ?? '批量')
      setRequiredDate(d.required_date ? String(d.required_date).slice(0, 10) : '')
      setRemark(d.remark ?? '')
      setBuyer(d.buyer ?? '')
      setTaxRate(String(d.tax_rate ?? '0.13'))
      setCurrency(d.currency ?? 'CNY')
      setShipAddr(d.ship_addr ?? '')
      setReceiver(d.receiver ?? '')
      setSubQ(''); setSupQ(''); setProdQ('')
      setSubOpen(false); setSupOpen(false); setProdOpen(false)
      window.scrollTo({ top: 0, behavior: 'smooth' })
    } catch (e) {
      setDraftError(e instanceof Error ? e.message : '草稿读取失败')
    } finally {
      setLoadingDraft(false)
    }
  }

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get('draft_id')
    if (id) void loadDraft(id)
  }, [])

  const validateForm = () => {
    if (!itemDesc.trim()) { alert('请填写采购标的（买什么）'); return false }
    if (!supplier.trim()) { alert('请填写供应商（从谁那里买）'); return false }
    if (!qty.trim()) { alert('请填写数量（买多少）'); return false }
    if (!requester.trim()) { alert('请填写请购人（谁找你开的）'); return false }
    if (!serviceProject.trim()) { alert('请填写服务项目（服务哪个项目）'); return false }
    if (purpose === '研发样品' && !requiredDate) { alert('研发采购必须填写需求到料时间（采购按此跟交期）'); return false }
    return true
  }

  const deleteDraft = async (rec: DraftRecord) => {
    if (deletingId || saving || submitting || loadingDraft) return
    if (!window.confirm(`确定删除“${rec.item_desc}”的请购草稿吗？删除后无法恢复。`)) return
    setDeletingId(rec.record_id)
    try {
      const response = await fetch(getApiUrl('/api/erp/podraft/delete'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: rec.record_id }),
      })
      const data = await response.json()
      if (!response.ok || !data.success) throw new Error(data.error || '删除失败')
      setRecords(prev => prev.filter(item => item.record_id !== rec.record_id))
      if (currentRecordId === rec.record_id || new URLSearchParams(window.location.search).get('draft_id') === rec.record_id) {
        // 删除当前正在编辑的单据后离开编辑状态，避免误保存成新单。
        window.location.replace(window.location.pathname)
        return
      }
      alert('草稿已删除')
    } catch (e) {
      alert(e instanceof Error ? e.message : '网络异常，请刷新核对是否已删除后再重试')
    } finally { setDeletingId(null) }
  }

  // 保存草稿核心:成功返回record_id,失败返回null(handleSaveDraft和一键提交共用)
  const saveDraftCore = async (silent = false): Promise<string | null> => {
    if (deletingId || loadingDraft || draftError || !validateForm()) return null
    setSaving(true)
    try {
      let by = ''
      try { by = JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch {}
      const body: Record<string, any> = {
        item_desc: itemDesc,
        supplier_rid: supplierRid || null,
        supplier_name: supplier,
        qty, unit, price,
        requester,
        service_project: serviceProject,
        purpose, remark, buyer,
        required_date: requiredDate || null,
        tax_rate: taxRate,
        amount_incl_tax: amountInclTax,
        currency,
        ship_addr: shipAddr,
        receiver,
        by,
      }
      if (currentRecordId) {
        body.id = currentRecordId
        if (editingStatus) body.expected_status = editingStatus
      }
      const res = await fetch(getApiUrl('/api/erp/podraft/save'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = await res.json()
      if (data.success) {
        setCurrentRecordId(data.id)
        if (!currentRecordId) setEditingStatus('草稿')
        await fetchDraftRecords()
        if (!silent) alert(data.message)
        return data.id
      }
      alert(`保存失败: ${data.error}`)
      return null
    } catch {
      alert('网络错误，请重试')
      return null
    } finally {
      setSaving(false)
    }
  }

  const handleSaveDraft = () => { saveDraftCore(false) }

  const handleSubmit = async (recordId?: string) => {
    // 表单提交必须先保存最新编辑；列表中的其他草稿按已保存内容提交。
    if (deletingId || loadingDraft || draftError) return
    let rid = recordId
    if (!rid || rid === currentRecordId) {
      rid = (await saveDraftCore(true)) || undefined
      if (!rid) return
    }
    setSubmitting(true)
    try {
      const res = await fetch(getApiUrl('/api/erp/podraft/submit'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: rid }),
      })
      const data = await res.json()
      if (data.success) {
        await fetchDraftRecords()
        if (!recordId || recordId === currentRecordId) {
          setItemDesc('')
          setSupplier('')
          setQty('')
          setUnit('pcs')
          setPrice('')
          setRequester('')
          setServiceProject('')
          setPurpose('批量')
          setRemark('')
          setCurrentRecordId(null)
          setEditingStatus(null)
          setBoundMaterialCode('')
          setSupplierRid('')
          window.history.replaceState(null, '', window.location.pathname)
        }
        alert(data.notified ? '已提交审批，飞书通知已发送' : '已提交审批，请到审批中心处理')
      } else {
        alert(`提交失败: ${data.error}`)
      }
    } catch {
      alert('网络错误，请重试')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      {/* 顶部导航 */}
      <div className="bg-white border-b sticky top-0 z-10 px-4 h-14 flex items-center shadow-sm">
        <Button variant="ghost" size="sm" onClick={() => router.back()} className="text-slate-600">
          <ChevronLeft className="h-4 w-4 mr-1" />
          返回 ERP
        </Button>
        <div className="h-4 w-px bg-slate-200 mx-2" />
        <span className="font-semibold text-slate-800">采购请购草单</span>
      </div>

      <div className="flex-1 flex flex-col lg:flex-row h-[calc(100vh-3.5rem)]">
        {/* 左侧：草单表单 */}
        <div className="flex-1 p-4 lg:p-6 overflow-y-auto">
          <Card className="max-w-2xl mx-auto shadow-lg border-0">
            <CardHeader className="pb-4">
              <CardTitle className="text-lg">{currentRecordId ? '编辑请购草单' : '新建请购草单'}</CardTitle>
              <p className="text-xs text-slate-400 mt-1">标 * 为必填项</p>
            </CardHeader>
            <CardContent className="space-y-4">

              {/* 采购标的 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">
                  采购标的 <span className="text-red-500">*</span>
                  <span className="text-slate-400 font-normal ml-1">（买什么·从子件建档选,确保门禁/编码对得上）</span>
                </label>
                <div className="relative mb-1.5">
                  <input
                    type="text"
                    className="w-full rounded-md border border-cyan-300 bg-cyan-50/40 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-cyan-500"
                    placeholder="🔍 搜子件：ZB码 / 名称 / 厂牌 / 業界通稱"
                    value={subQ}
                    disabled={!!boundMaterialCode || loadingDraft}
                    onChange={(e) => { setSubQ(e.target.value); setSubOpen(true) }}
                    onFocus={() => setSubOpen(true)}
                  />
                  {subOpen && subHits.length > 0 && (
                    <div className="absolute z-30 mt-1 w-full max-h-72 overflow-y-auto bg-white border border-slate-200 rounded-md shadow-lg">
                      {subHits.map(o => (
                        <button key={o.code} type="button"
                          onClick={() => {
                            setItemDesc(prev => prev.trim() ? `${prev.trim()},${o.name}` : o.name)
                            setSubQ(''); setSubOpen(false)
                          }}
                          className="w-full text-left px-3 py-2 hover:bg-cyan-50 border-b border-slate-50 last:border-0">
                          <div className="flex items-center gap-2 text-sm">
                            <span className="font-mono text-xs text-emerald-700">{o.code}</span>
                            <span className="font-medium text-slate-800">{o.name}</span>
                            {o.grade && <span className={`text-[10px] px-1 py-0.5 rounded ${o.grade === '研发' ? 'bg-violet-100 text-violet-700' : 'bg-slate-100 text-slate-600'}`}>{o.grade}</span>}
                            <span className={`ml-auto text-[10px] px-1.5 py-0.5 rounded ${o.approved ? 'bg-emerald-100 text-emerald-700' : 'bg-red-100 text-red-600'}`}>
                              {o.approved ? '✓可采' : '⚠未审批·不可采'}
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-500 mt-0.5">
                            {[o.maker && `厂牌:${o.maker}`, o.industry_name && `通称:${o.industry_name}`,
                              o.maker_part_no && `型号:${o.maker_part_no}`, o.type && `类型:${o.type}`,
                              o.product && `用于:${o.product}`].filter(Boolean).join(' · ') || '档案待补'}
                          </div>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <textarea
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent resize-none"
                  rows={3}
                  placeholder="从上方搜索选择子件(可多选,逗号分隔);服务/资产类可直接手填"
                  value={itemDesc}
                  disabled={!!boundMaterialCode || loadingDraft}
                  onChange={(e) => setItemDesc(e.target.value)}
                />
                {boundMaterialCode && <p className="text-xs text-slate-500 mt-1">关联物料：{boundMaterialCode}。此草稿保留原物料关联；更换物料请另建请购。</p>}
              </div>

              {/* 供应商 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">
                  供应商 <span className="text-red-500">*</span>
                  <span className="text-slate-400 font-normal ml-1">（从谁那里买·从供应商表选）</span>
                </label>
                <div className="relative mb-1.5">
                  <input
                    type="text"
                    className="w-full rounded-md border border-amber-300 bg-amber-50/40 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-amber-500"
                    placeholder="🔍 搜供应商：名称 / 类别"
                    value={supQ}
                    onChange={(e) => { setSupQ(e.target.value); setSupOpen(true) }}
                    onFocus={() => setSupOpen(true)}
                  />
                  {supOpen && supHits.length > 0 && (
                    <div className="absolute z-30 mt-1 w-full max-h-56 overflow-y-auto bg-white border border-slate-200 rounded-md shadow-lg">
                      {supHits.map(o => (
                        <button key={o.record_id} type="button"
                          onClick={() => { setSupplier(o.name); setSupplierRid(o.record_id); setSupQ(''); setSupOpen(false) }}
                          className="w-full text-left px-3 py-2 hover:bg-amber-50 border-b border-slate-50 last:border-0 flex items-center gap-2 text-sm">
                          <span className="text-slate-800">{o.name}</span>
                          {o.category && <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-500">{o.category}</span>}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <input
                  type="text"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent"
                  placeholder="从上方搜索选择(写入采购表供应商链接);新供应商可手填"
                  value={supplier}
                  onChange={(e) => { setSupplier(e.target.value); setSupplierRid('') }}
                />
                {supplierRid && <p className="text-[11px] text-emerald-600 mt-0.5">✓ 已关联供应商档案</p>}
              </div>

              {/* 数量 + 单位 */}
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">
                    数量 <span className="text-red-500">*</span>
                    <span className="text-slate-400 font-normal ml-1">（买多少）</span>
                  </label>
                  <input
                    type="text"
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent"
                    placeholder="如 1800"
                    value={qty}
                    onChange={(e) => setQty(e.target.value)}
                  />
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">单位</label>
                  <select
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent bg-white"
                    value={unit}
                    onChange={(e) => setUnit(e.target.value)}
                  >
                    <option value="pcs">pcs</option>
                    <option value="套">套</option>
                    <option value="个">个</option>
                    <option value="kg">kg</option>
                    <option value="m">m</option>
                    <option value="箱">箱</option>
                  </select>
                </div>
              </div>

              {/* 未税单价 + 含税单价(填一个自动算另一个) + 税率 + 金额 */}
              <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                <TaxPriceInputs price={price} onPriceChange={setPrice} taxRate={taxRate}
                  labelClassName="block text-sm font-medium text-slate-700 mb-1"
                  inputClassName="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent" />
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">税率</label>
                  <select
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                    value={taxRate}
                    onChange={(e) => setTaxRate(e.target.value)}
                  >
                    <option value="0.13">13%</option>
                    <option value="0.09">9%</option>
                    <option value="0.06">6%</option>
                    <option value="0.03">3%</option>
                    <option value="0">0%</option>
                  </select>
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">金额(含税)·自动</label>
                  <input
                    type="text" readOnly
                    className="w-full rounded-md border border-emerald-200 bg-emerald-50/50 px-3 py-2 text-sm font-mono text-emerald-800"
                    value={amountInclTax ? `¥${amountInclTax}` : '—'}
                  />
                </div>
              </div>

              {/* 采购主体 + 币种 */}
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">采购主体 <span className="text-red-500">*</span></label>
                  <select
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                    value={buyer}
                    onChange={(e) => setBuyer(e.target.value)}
                  >
                    {SITE.COMPANY_ENTITIES.map(b => <option key={b} value={b}>{b}</option>)}
                  </select>
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1">交易币种</label>
                  <select
                    className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                    value={currency}
                    onChange={(e) => setCurrency(e.target.value)}
                  >
                    <option value="CNY">CNY 人民币</option>
                    <option value="USD">USD 美元</option>
                  </select>
                </div>
              </div>

              {/* 收货地址:选项实时来自飞书采购表 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">收货地址
                  <span className="text-slate-400 font-normal ml-1">（选项实时同步飞书,可手填）</span>
                </label>
                <select
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                  value={addrOpts.includes(shipAddr) ? shipAddr : (shipAddr ? '__custom__' : '')}
                  onChange={(e) => { if (e.target.value !== '__custom__') setShipAddr(e.target.value) }}
                  title={shipAddr}
                >
                  <option value="">-- 选择收货地址 --</option>
                  {addrOpts.map(a => <option key={a} value={a} title={a}>{a}</option>)}
                  {shipAddr && !addrOpts.includes(shipAddr) && <option value="__custom__">（手填）{shipAddr}</option>}
                </select>
                <input
                  type="text"
                  className="w-full mt-1 rounded-md border border-slate-200 px-3 py-1.5 text-xs text-slate-600 focus:outline-none focus:ring-1 focus:ring-blue-400"
                  placeholder="也可在这里手填/修改完整地址"
                  value={shipAddr}
                  onChange={(e) => setShipAddr(e.target.value)}
                />
              </div>

              {/* 收货人:选项实时来自飞书,可现场新增 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">收货人
                  <span className="text-slate-400 font-normal ml-1">（新增会同步写进飞书选项）</span>
                </label>
                <div className="flex gap-2">
                  <select
                    className="flex-1 rounded-md border border-slate-300 px-3 py-2 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-blue-500"
                    value={receiver}
                    onChange={(e) => setReceiver(e.target.value)}
                  >
                    <option value="">-- 选择收货人 --</option>
                    {recvOpts.map(x => <option key={x} value={x}>{x}</option>)}
                  </select>
                  <button
                    type="button" onClick={addReceiver} disabled={addingRecv}
                    className="px-3 py-2 text-sm rounded-md border border-blue-300 text-blue-600 hover:bg-blue-50 disabled:opacity-50 whitespace-nowrap"
                  >
                    {addingRecv ? '…' : '＋新增'}
                  </button>
                </div>
              </div>

              {/* 请购人 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">
                  请购人 <span className="text-red-500">*</span>
                  <span className="text-slate-400 font-normal ml-1">（自动取登录账号,可改成实际请购人）</span>
                </label>
                <input
                  type="text"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent"
                  placeholder="如：张三"
                  value={requester}
                  onChange={(e) => setRequester(e.target.value)}
                />
              </div>

              {/* 服务项目 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">
                  服务项目 <span className="text-red-500">*</span>
                  <span className="text-slate-400 font-normal ml-1">（服务哪个项目·从产品表选）</span>
                </label>
                <div className="relative mb-1.5">
                  <input
                    type="text"
                    className="w-full rounded-md border border-indigo-300 bg-indigo-50/40 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500"
                    placeholder="🔍 搜产品：名称 / 料号"
                    value={prodQ}
                    onChange={(e) => { setProdQ(e.target.value); setProdOpen(true) }}
                    onFocus={() => setProdOpen(true)}
                  />
                  {prodOpen && prodHits.length > 0 && (
                    <div className="absolute z-30 mt-1 w-full max-h-56 overflow-y-auto bg-white border border-slate-200 rounded-md shadow-lg">
                      {prodHits.map(o => (
                        <button key={o.name + o.part_no} type="button"
                          onClick={() => { setServiceProject(o.name); setProdQ(''); setProdOpen(false) }}
                          className="w-full text-left px-3 py-2 hover:bg-indigo-50 border-b border-slate-50 last:border-0 flex items-center gap-2 text-sm">
                          <span className="font-mono text-xs text-indigo-600">{o.part_no || '—'}</span>
                          <span className="text-slate-800">{o.name}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <input
                  type="text"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent"
                  placeholder="从上方搜索选择;非产品类服务可手填(如 办公/厂务)"
                  value={serviceProject}
                  onChange={(e) => setServiceProject(e.target.value)}
                />
              </div>

              {/* 采购目的 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">采购目的</label>
                <select
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent bg-white"
                  value={purpose}
                  onChange={(e) => setPurpose(e.target.value)}
                >
                  {/* 必须与飞书「采购目的」单选的实际选项一致。
                      原来的 样品/补货/紧急 飞书里没有,选了会写不进去。 */}
                  <option value="批量">批量（量产用料，计入可用库存）</option>
                  <option value="研发样品">研发样品（可入库，不计入量产可用量）</option>
                  <option value="模具">模具（资产，不进物料仓）</option>
                </select>
              </div>

              {/* 需求到料时间:研发必填(采购按此排交期),量产选填 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">
                  需求到料时间{purpose === '研发样品'
                    ? <span className="text-red-500"> *（研发采购必填，采购按此跟交期）</span>
                    : <span className="text-slate-400 font-normal ml-1">（选填，填了采购好排期）</span>}
                </label>
                <input
                  type="date"
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 bg-white"
                  value={requiredDate}
                  onChange={(e) => setRequiredDate(e.target.value)}
                />
              </div>

              {/* 备注 */}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1">备注</label>
                <textarea
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent resize-none"
                  rows={2}
                  placeholder="其他补充信息（选填）"
                  value={remark}
                  onChange={(e) => setRemark(e.target.value)}
                />
              </div>

              {/* 操作按钮 */}
              <div className="flex gap-3 pt-2">
                <Button
                  className="flex-1 bg-slate-600 hover:bg-slate-700"
                  onClick={handleSaveDraft}
                  disabled={saving || submitting || loadingDraft || !!draftError || !!deletingId}
                >
                  {saving ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Save className="h-4 w-4 mr-2" />}
                  保存草稿
                </Button>
                <Button
                  className="flex-1 bg-blue-600 hover:bg-blue-700"
                  onClick={() => handleSubmit()}
                  disabled={submitting || saving || loadingDraft || !!draftError || !!deletingId}
                  title={currentRecordId ? '提交当前草稿审批' : '自动保存草稿并提交审批'}
                >
                  {submitting ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Send className="h-4 w-4 mr-2" />}
                  提交审批
                </Button>
              </div>

              {loadingDraft && <p role="status" className="text-sm text-blue-600">正在读取草稿…</p>}
              {draftError && <p role="alert" className="text-sm text-red-600">{draftError}。请重新选择草稿，或刷新重试。</p>}
              {currentRecordId && (
                <p className="text-xs text-slate-400 text-center">
                  当前草稿 ID: {currentRecordId}
                </p>
              )}
            </CardContent>
          </Card>
        </div>

        {/* 右侧：草单列表 */}
        <div className="w-full lg:w-96 bg-white border-l border-slate-200 flex flex-col">
          <div className="p-4 border-b border-slate-100 flex items-center justify-between bg-slate-50">
            <h3 className="font-semibold text-slate-800 flex items-center gap-2">
              <FileText className="h-4 w-4 text-blue-600" />
              我的请购草单
            </h3>
            <Button variant="ghost" size="icon" onClick={fetchDraftRecords} disabled={loadingRecords}>
              <RefreshCw className={`h-4 w-4 text-slate-500 ${loadingRecords ? 'animate-spin' : ''}`} />
            </Button>
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-3">
            {records.length === 0 && !loadingRecords && (
              <div className="text-center py-8 text-slate-400 text-sm">
                暂无请购草单
              </div>
            )}

            {records.map((rec) => (
              <Card key={rec.record_id} className="border border-slate-100 shadow-sm hover:shadow-md transition-shadow">
                <CardContent className="p-3">
                  <div className="flex justify-between items-start mb-2">
                    <div className="font-medium text-slate-900 text-sm truncate flex-1 mr-2">
                      {rec.item_desc}
                    </div>
                    <span className={`text-xs px-2 py-0.5 rounded-full whitespace-nowrap ${STATUS_COLORS[rec.draft_status] || 'bg-slate-100 text-slate-600'}`}>
                      {rec.draft_status}
                    </span>
                  </div>

                  <div className="text-xs text-slate-500 space-y-0.5 mb-3">
                    <div>数量: {rec.qty} {rec.unit} | 单价: {rec.price}元</div>
                    {rec.supplier && rec.supplier !== '-' && <div>供应商: {rec.supplier}</div>}
                    {rec.requester && <div>请购人: {rec.requester}</div>}
                    {rec.service_project && <div>服务项目: {rec.service_project}</div>}
                    {rec.comment && <div className="text-red-500">审批意见: {rec.comment}</div>}
                  </div>

                  {['草稿', '已驳回'].includes(rec.draft_status) && (
                    <div className="space-y-2">
                    <Button size="sm" variant="outline" className="h-7 text-xs w-full"
                      disabled={saving || submitting || loadingDraft || !!deletingId}
                      onClick={() => {
                        if (!window.confirm('打开此草稿将替换当前表单，请确认已保存当前修改。')) return
                        window.history.replaceState(null, '', '?draft_id=' + encodeURIComponent(rec.record_id))
                        void loadDraft(rec.record_id)
                      }}>继续编辑</Button>
                    <Button
                      size="sm"
                      className="h-7 text-xs w-full bg-blue-600 hover:bg-blue-700"
                      onClick={() => handleSubmit(rec.record_id)}
                      disabled={submitting || saving || loadingDraft || !!draftError || !!deletingId}
                    >
                      {submitting ? <Loader2 className="h-3 w-3 mr-1.5 animate-spin" /> : <Send className="h-3 w-3 mr-1.5" />}
                      提交审批
                    </Button>
                    <Button size="sm" variant="outline" className="h-7 text-xs w-full text-red-600"
                      disabled={saving || submitting || loadingDraft || !!deletingId}
                      onClick={() => deleteDraft(rec)}>
                      {deletingId === rec.record_id ? '删除中…' : '删除草稿'}
                    </Button>
                    </div>
                  )}
                </CardContent>
              </Card>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
