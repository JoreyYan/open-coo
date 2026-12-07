'use client'

import { useEffect, useState } from 'react'
import { useRouter } from 'next/navigation'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { ArrowLeft, ArrowRight, Plus, Trash2, Loader2, Info, Eye } from 'lucide-react'
import Link from 'next/link'

interface FeishuRecord { record_id: string; name: string; full_name?: string }
interface Tier { qty_desc: string; unit_price: string }
/** 一个产品一行明细：产品 + 自己的梯度 + 备注 */
interface Line { product_record_id: string; tiers: Tier[]; notes: string }
interface CostInfo {
  cost_incl_tax: number
  default_margin_pct: number
  cost_notes: string
  suggested_25: number
  suggested_30: number
  suggested_35: number
}
interface Contact { name: string; email: string; phone?: string }

const newLine = (): Line => ({
  product_record_id: '',
  tiers: [{ qty_desc: '1~99 pcs', unit_price: '' }],
  notes: '',
})

export default function NewQuotePage() {
  const router = useRouter()
  const [step, setStep] = useState(1)

  // Step 1: 基本信息
  const [sellers, setSellers] = useState<FeishuRecord[]>([])
  const [selectedSeller, setSelectedSeller] = useState('')
  const [contacts, setContacts] = useState<Contact[]>([])
  const [sellerContact, setSellerContact] = useState('')
  const [customers, setCustomers] = useState<FeishuRecord[]>([])
  const [products, setProducts] = useState<FeishuRecord[]>([])
  const [selectedCustomer, setSelectedCustomer] = useState('')
  const [contactPerson, setContactPerson] = useState('')
  const [contactPhone, setContactPhone] = useState('')
  const [validityDays, setValidityDays] = useState('30')

  // Step 2: 产品明细（可多个产品，每个产品自己的梯度）
  const [lines, setLines] = useState<Line[]>([newLine()])
  const [costMap, setCostMap] = useState<Record<string, CostInfo>>({})
  const [loadingCost, setLoadingCost] = useState('')

  // Step 3
  const DEFAULT_TERMS = [
    '以上报价均为含税价（增值税税率13%），不含运费，运费另行核算。',
    '本报价单有效期 30 天，逾期请重新询价。',
    '如遇原材料价格大幅波动，本公司保留调整报价的权利，双方协商确认后执行。',
    '此报价包含关税与 DDP 运费，不再收取额外费用。',
  ]
  const [terms, setTerms] = useState<string[]>(DEFAULT_TERMS)
  const [notes, setNotes] = useState('')
  const [creator, setCreator] = useState('')

  const [submitting, setSubmitting] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [previewUrl, setPreviewUrl] = useState('')
  const [previewed, setPreviewed] = useState(false)
  const [submitError, setSubmitError] = useState('')

  useEffect(() => {
    fetch(`/api/erp/invoice/sellers`).then(r => r.json()).then(d => {
      if (d.success) {
        setSellers(d.sellers || [])
        if (d.sellers?.length && !selectedSeller) setSelectedSeller(d.sellers[0].record_id)
      }
    }).catch(() => {})
    fetch(`/api/erp/customers`).then(r => r.json())
      .then(d => { if (d.success) setCustomers(d.customers) }).catch(() => {})
    fetch(`/api/erp/quote/contacts`).then(r => r.json()).then(d => {
      if (d.success) {
        setContacts(d.items || [])
        setSellerContact(prev => prev || d.default || '')
      }
    }).catch(() => {})
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps

  // 选客户后拉产品（按客户过滤）
  useEffect(() => {
    if (!selectedCustomer) { setProducts([]); return }
    fetch(`/api/erp/products?customer_record_id=${selectedCustomer}`)
      .then(r => r.json())
      .then(d => { if (d.success) setProducts(d.products) })
      .catch(() => {})
    setLines([newLine()])
    setCostMap({})
  }, [selectedCustomer])

  async function loadCost(prid: string) {
    if (!prid || costMap[prid]) return
    setLoadingCost(prid)
    try {
      const d = await fetch(`/api/erp/quote/product-cost?product_record_id=${prid}`).then(r => r.json())
      if (d.success) setCostMap(m => ({ ...m, [prid]: d }))
    } catch { /* ignore */ } finally { setLoadingCost('') }
  }

  function updateLine(i: number, patch: Partial<Line>) {
    setLines(ls => ls.map((l, idx) => idx === i ? { ...l, ...patch } : l))
    setPreviewed(false)
  }
  function updateTier(li: number, ti: number, field: keyof Tier, value: string) {
    setLines(ls => ls.map((l, idx) => idx === li
      ? { ...l, tiers: l.tiers.map((t, j) => j === ti ? { ...t, [field]: value } : t) } : l))
    setPreviewed(false)
  }
  function fillSuggested(li: number, price: number) {
    setLines(ls => ls.map((l, idx) => idx === li
      ? { ...l, tiers: l.tiers.map((t, j) => j === 0 ? { ...t, unit_price: price.toFixed(2) } : t) } : l))
  }

  function buildPayload() {
    return {
      customer_record_id: selectedCustomer,
      seller_record_id: selectedSeller || null,
      seller_contact: sellerContact,
      contact_person: contactPerson,
      contact_phone: contactPhone,
      items: lines.filter(l => l.product_record_id).map(l => ({
        product_record_id: l.product_record_id,
        notes: l.notes,
        tiers: l.tiers.map(t => ({ qty_desc: t.qty_desc, unit_price: parseFloat(t.unit_price) || 0 })),
      })),
      validity_days: parseInt(validityDays) || 30,
      terms: terms.map(t => t.trim()).filter(Boolean),
      notes,
      creator,
    }
  }

  // 预览：后端渲染同一套模板回 PDF，前端用 blob 打开，不写飞书、不占单号
  async function handlePreview() {
    setPreviewing(true); setSubmitError('')
    try {
      const res = await fetch(`/api/erp/quote/preview`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(buildPayload()),
      })
      if (!res.ok) {
        const d = await res.json().catch(() => ({}))
        setSubmitError(d.error || '预览失败'); return
      }
      const blob = await res.blob()
      if (previewUrl) URL.revokeObjectURL(previewUrl)
      setPreviewUrl(URL.createObjectURL(blob))
      setPreviewed(true)
    } catch {
      setSubmitError('网络请求失败')
    } finally { setPreviewing(false) }
  }

  async function handleSubmit() {
    setSubmitting(true); setSubmitError('')
    try {
      const data = await fetch(`/api/erp/generate-quote`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(buildPayload()),
      }).then(r => r.json())
      if (data.success) router.push(`/erp/quotes/${data.record_id}`)
      else setSubmitError(data.error || '生成失败，请重试')
    } catch {
      setSubmitError('网络请求失败')
    } finally { setSubmitting(false) }
  }

  const validLines = lines.filter(l => l.product_record_id)
  const step1Valid = selectedSeller && selectedCustomer && validityDays
  const step2Valid = validLines.length > 0 && validLines.every(l =>
    l.tiers.every(t => t.qty_desc.trim() && t.unit_price.trim() && !isNaN(parseFloat(t.unit_price))))
  const nameOfProduct = (rid: string) => products.find(p => p.record_id === rid)?.name || ''

  return (
    <div className="min-h-screen bg-slate-50 py-8">
      <div className="container mx-auto px-4 max-w-3xl">
        <div className="flex items-center gap-3 mb-6">
          <Link href="/erp/quotes">
            <Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" /> 返回列表</Button>
          </Link>
          <h1 className="text-2xl font-bold text-slate-900">新建报价单</h1>
        </div>

        <div className="flex items-center gap-2 mb-6">
          {[{ n: 1, label: '基本信息' }, { n: 2, label: '产品与报价' }, { n: 3, label: '预览确认' }].map(({ n, label }) => (
            <div key={n} className="flex items-center gap-2">
              <div className={`w-7 h-7 rounded-full flex items-center justify-center text-sm font-bold transition-colors
                ${step === n ? 'bg-orange-600 text-white' : step > n ? 'bg-green-500 text-white' : 'bg-slate-200 text-slate-500'}`}>
                {step > n ? '✓' : n}
              </div>
              <span className={`text-sm ${step === n ? 'text-orange-600 font-medium' : 'text-slate-500'}`}>{label}</span>
              {n < 3 && <div className="w-8 h-px bg-slate-300 mx-1" />}
            </div>
          ))}
        </div>

        {/* ── Step 1 ── */}
        {step === 1 && (
          <Card className="border-none shadow-md">
            <CardHeader><CardTitle>基本信息</CardTitle></CardHeader>
            <CardContent className="space-y-5">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <Label>报价主体 <span className="text-red-500">*</span></Label>
                  <select className="w-full h-9 rounded-md border border-input bg-background px-3 text-sm"
                    value={selectedSeller} onChange={e => setSelectedSeller(e.target.value)}>
                    <option value="">{sellers.length === 0 ? '加载中...' : '-- 选择主体 --'}</option>
                    {sellers.map(s => <option key={s.record_id} value={s.record_id}>{s.name || s.full_name}</option>)}
                  </select>
                </div>
                <div className="space-y-1.5">
                  <Label>我方联系人 <span className="text-xs font-normal text-slate-400">（抬头电话/邮箱随人变）</span></Label>
                  <select className="w-full h-9 rounded-md border border-input bg-background px-3 text-sm"
                    value={sellerContact} onChange={e => setSellerContact(e.target.value)}>
                    {contacts.map(c => <option key={c.name} value={c.name}>{c.name}（{c.email}）</option>)}
                  </select>
                </div>
              </div>

              <div className="space-y-1.5">
                <Label>客户 <span className="text-red-500">*</span></Label>
                <select className="w-full h-9 rounded-md border border-input bg-background px-3 text-sm"
                  value={selectedCustomer} onChange={e => setSelectedCustomer(e.target.value)}>
                  <option value="">-- 选择客户 --</option>
                  {customers.map(c => <option key={c.record_id} value={c.record_id}>{c.name}</option>)}
                </select>
              </div>

              <div className="grid grid-cols-3 gap-4">
                <div className="space-y-1.5">
                  <Label>客户联系人</Label>
                  <Input placeholder="选填" value={contactPerson} onChange={e => setContactPerson(e.target.value)} />
                </div>
                <div className="space-y-1.5">
                  <Label>客户联系电话</Label>
                  <Input placeholder="选填" value={contactPhone} onChange={e => setContactPhone(e.target.value)} />
                </div>
                <div className="space-y-1.5">
                  <Label>有效期（天）</Label>
                  <Input type="number" min="1" value={validityDays} onChange={e => setValidityDays(e.target.value)} />
                </div>
              </div>
              <p className="text-xs text-slate-400">客户联系人/电话留空时，自动取客户档案里的值；档案也为空则 PDF 上留空。</p>

              <div className="flex justify-end pt-2">
                <Button onClick={() => setStep(2)} disabled={!step1Valid} className="bg-orange-600 hover:bg-orange-700">
                  下一步 <ArrowRight className="h-4 w-4 ml-1" />
                </Button>
              </div>
            </CardContent>
          </Card>
        )}

        {/* ── Step 2: 多产品 ── */}
        {step === 2 && (
          <Card className="border-none shadow-md">
            <CardHeader><CardTitle>产品与报价 <span className="text-sm font-normal text-slate-400">（一张单可放多个产品）</span></CardTitle></CardHeader>
            <CardContent className="space-y-5">
              {lines.map((line, li) => {
                const cost = costMap[line.product_record_id]
                return (
                  <div key={li} className="rounded-lg border border-slate-200 p-4 space-y-3">
                    <div className="flex items-center gap-2">
                      <span className="w-6 h-6 rounded-full bg-slate-800 text-white text-xs flex items-center justify-center shrink-0">{li + 1}</span>
                      <select className="flex-1 h-9 rounded-md border border-input bg-background px-3 text-sm"
                        value={line.product_record_id}
                        onChange={e => { updateLine(li, { product_record_id: e.target.value }); loadCost(e.target.value) }}>
                        <option value="">{selectedCustomer ? '-- 选择产品 --' : '请先选择客户'}</option>
                        {products.map(p => <option key={p.record_id} value={p.record_id}>{p.name}</option>)}
                      </select>
                      <Button variant="ghost" size="sm" className="text-slate-400 hover:text-red-500"
                        disabled={lines.length <= 1}
                        onClick={() => setLines(ls => ls.filter((_, i) => i !== li))}>
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>

                    {loadingCost === line.product_record_id && (
                      <div className="flex items-center gap-2 text-sm text-slate-500">
                        <Loader2 className="h-4 w-4 animate-spin" /> 加载成本数据...
                      </div>
                    )}
                    {cost && (
                      <div className="bg-orange-50 border border-orange-100 rounded-lg p-3 space-y-2">
                        <div className="flex items-center gap-1 text-xs font-medium text-orange-700">
                          <Info className="h-3.5 w-3.5" /> 成本参考（含税）¥{cost.cost_incl_tax.toFixed(2)}
                          {cost.cost_notes && <span className="ml-1 text-slate-400 font-normal">{cost.cost_notes}</span>}
                        </div>
                        <div className="flex gap-2 flex-wrap">
                          {[{ l: '25%', p: cost.suggested_25 }, { l: '30%', p: cost.suggested_30 }, { l: '35%', p: cost.suggested_35 }].map(({ l, p }) => (
                            <button key={l} onClick={() => fillSuggested(li, p)}
                              className="px-2.5 py-1 rounded-md bg-white border border-orange-200 text-xs hover:bg-orange-50">
                              {l} 毛利：<span className="font-bold text-orange-700">¥{p.toFixed(2)}</span>
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

                    <div className="space-y-2">
                      {line.tiers.map((tier, ti) => (
                        <div key={ti} className="flex gap-2 items-end">
                          <div className="flex-1 space-y-1">
                            {ti === 0 && <Label className="text-xs text-slate-500">数量区间</Label>}
                            <Input placeholder="如：1~99 pcs" value={tier.qty_desc}
                              onChange={e => updateTier(li, ti, 'qty_desc', e.target.value)} />
                          </div>
                          <div className="w-36 space-y-1">
                            {ti === 0 && <Label className="text-xs text-slate-500">含税单价（元）</Label>}
                            <Input type="number" step="0.01" placeholder="0.00" value={tier.unit_price}
                              onChange={e => updateTier(li, ti, 'unit_price', e.target.value)} />
                          </div>
                          <Button variant="ghost" size="sm" className="text-slate-400 hover:text-red-500 px-1"
                            disabled={line.tiers.length <= 1}
                            onClick={() => updateLine(li, { tiers: line.tiers.filter((_, j) => j !== ti) })}>
                            <Trash2 className="h-4 w-4" />
                          </Button>
                        </div>
                      ))}
                      {line.tiers.length < 6 && (
                        <Button variant="outline" size="sm" className="gap-1 h-7 text-xs"
                          onClick={() => updateLine(li, { tiers: [...line.tiers, { qty_desc: '', unit_price: '' }] })}>
                          <Plus className="h-3 w-3" /> 添加梯度
                        </Button>
                      )}
                    </div>

                    <Input placeholder="该产品备注（选填，显示在 PDF 备注列）" value={line.notes}
                      onChange={e => updateLine(li, { notes: e.target.value })} className="text-sm" />
                  </div>
                )
              })}

              <Button variant="outline" size="sm" className="gap-1"
                onClick={() => setLines(ls => [...ls, newLine()])} disabled={!selectedCustomer}>
                <Plus className="h-4 w-4" /> 添加产品
              </Button>

              <div className="flex justify-between pt-2">
                <Button variant="outline" onClick={() => setStep(1)}><ArrowLeft className="h-4 w-4 mr-1" /> 上一步</Button>
                <Button onClick={() => setStep(3)} disabled={!step2Valid} className="bg-orange-600 hover:bg-orange-700">
                  下一步 <ArrowRight className="h-4 w-4 ml-1" />
                </Button>
              </div>
            </CardContent>
          </Card>
        )}

        {/* ── Step 3: 预览确认 ── */}
        {step === 3 && (
          <Card className="border-none shadow-md">
            <CardHeader><CardTitle>预览 & 确认</CardTitle></CardHeader>
            <CardContent className="space-y-5">
              <div className="bg-slate-50 rounded-lg p-4 space-y-2 text-sm">
                <div className="flex gap-4"><span className="text-slate-500 w-20 shrink-0">客户</span>
                  <span className="font-medium">{customers.find(c => c.record_id === selectedCustomer)?.name}</span></div>
                <div className="flex gap-4"><span className="text-slate-500 w-20 shrink-0">我方联系人</span>
                  <span>{sellerContact}{contacts.find(c => c.name === sellerContact)?.email ? `（${contacts.find(c => c.name === sellerContact)?.email}）` : ''}</span></div>
                <div className="flex gap-4"><span className="text-slate-500 w-20 shrink-0">产品</span>
                  <span className="font-medium">{validLines.map(l => nameOfProduct(l.product_record_id)).join('、')}（{validLines.length} 款）</span></div>
                <div className="flex gap-4"><span className="text-slate-500 w-20 shrink-0">有效期</span><span>{validityDays} 天</span></div>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <Label>条款说明 <span className="text-xs text-slate-400 font-normal">（PDF 上按顺序编号）</span></Label>
                  <Button size="sm" variant="outline" type="button" className="h-7 text-xs"
                    onClick={() => { setTerms([...terms, '']); setPreviewed(false) }}>+ 添加条款</Button>
                </div>
                {terms.map((t, idx) => (
                  <div key={idx} className="flex items-start gap-2">
                    <span className="text-xs text-slate-400 font-mono pt-2 w-6 shrink-0 text-right">{idx + 1}.</span>
                    <Textarea rows={2} value={t} placeholder="条款内容" className="text-sm flex-1"
                      onChange={e => { const n = [...terms]; n[idx] = e.target.value; setTerms(n); setPreviewed(false) }} />
                    <Button size="sm" variant="ghost" type="button" className="h-8 w-8 p-0 text-slate-400 hover:text-red-600"
                      onClick={() => { setTerms(terms.filter((_, i) => i !== idx)); setPreviewed(false) }}>×</Button>
                  </div>
                ))}
                <Button size="sm" variant="ghost" type="button" className="h-7 text-xs text-slate-400"
                  onClick={() => setTerms(DEFAULT_TERMS)}>↻ 恢复默认 4 条</Button>
              </div>

              <div className="space-y-1.5">
                <Label>备注 <span className="text-xs text-slate-400 font-normal">（PDF 上独立高亮显示）</span></Label>
                <Textarea rows={3} value={notes} onChange={e => { setNotes(e.target.value); setPreviewed(false) }}
                  placeholder="例如：本次报价基于 XXX 数量预估，超量另议" />
              </div>

              <div className="space-y-1.5">
                <Label>创建人</Label>
                <Input placeholder="姓名（选填）" value={creator} onChange={e => setCreator(e.target.value)} className="w-48" />
              </div>

              {/* 预览区 */}
              <div className="space-y-2">
                <div className="flex items-center gap-2">
                  <Button variant="outline" onClick={handlePreview} disabled={previewing} className="gap-1">
                    {previewing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Eye className="h-4 w-4" />}
                    {previewing ? '生成预览中...' : previewed ? '重新预览' : '预览报价单'}
                  </Button>
                  {previewUrl && (
                    <>
                      <a href={previewUrl} target="_blank" rel="noopener noreferrer">
                        <Button variant="ghost" size="sm" className="text-slate-500">新窗口打开</Button>
                      </a>
                      <a href={previewUrl} download="报价单预览.pdf">
                        <Button variant="ghost" size="sm" className="text-slate-500">下载预览 PDF</Button>
                      </a>
                    </>
                  )}
                  {!previewed && <span className="text-xs text-amber-600">建议先预览确认无误再生成</span>}
                </div>
                {previewUrl && (
                  <iframe src={previewUrl} title="报价单预览" className="w-full rounded border" style={{ height: '70vh' }} />
                )}
              </div>

              {submitError && (
                <div className="p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm">{submitError}</div>
              )}

              <div className="flex justify-between pt-2">
                <Button variant="outline" onClick={() => setStep(2)} disabled={submitting}>
                  <ArrowLeft className="h-4 w-4 mr-1" /> 上一步
                </Button>
                <Button onClick={handleSubmit} disabled={submitting} className="bg-orange-600 hover:bg-orange-700 min-w-32">
                  {submitting ? <><Loader2 className="h-4 w-4 mr-2 animate-spin" /> 生成中...</> : '确认生成并保存'}
                </Button>
              </div>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  )
}
