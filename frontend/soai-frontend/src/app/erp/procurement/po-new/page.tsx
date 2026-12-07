'use client'

import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ChevronLeft, Loader2, Send, FileText } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { getApiUrl } from '@/lib/api-config'
import { TaxPriceInputs } from '@/components/erp/TaxPriceInputs'
import { SITE, DEFAULT_BUYER } from '@/lib/site'

interface SubOpt {
  code: string; name: string; type: string; product: string
  maker: string; industry_name: string; maker_part_no: string
  grade: string; approved: boolean
}
interface SupOpt {
  record_id: string; name: string; category: string
  contact?: string; code?: string; phone?: string; payment_method?: string
}

const INPUT = 'w-full rounded-md border border-slate-300 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 focus:border-transparent'
const LABEL = 'block text-sm font-medium text-slate-700 mb-1'

export default function PoNewPage() {
  const router = useRouter()

  // 采购标的(单物料:后端直接建单落一行;实测请购几乎没有真多标的)
  const [itemDesc, setItemDesc] = useState('')
  const [zbCode, setZbCode] = useState('')
  const [modelSpec, setModelSpec] = useState('')
  const [subOpts, setSubOpts] = useState<SubOpt[]>([])
  const [subQ, setSubQ] = useState('')
  const [subOpen, setSubOpen] = useState(false)

  // 供应商
  const [supplier, setSupplier] = useState('')
  const [supplierRid, setSupplierRid] = useState('')
  const [supInfo, setSupInfo] = useState<SupOpt | null>(null)
  const [supOpts, setSupOpts] = useState<SupOpt[]>([])
  const [supQ, setSupQ] = useState('')
  const [supOpen, setSupOpen] = useState(false)

  // 单据
  const [qty, setQty] = useState('')
  const [unit, setUnit] = useState('pcs')
  const [price, setPrice] = useState('')
  const [taxRate, setTaxRate] = useState('0.13')
  const [purpose, setPurpose] = useState('批量')
  const [serviceProject, setServiceProject] = useState('')
  const [buyer, setBuyer] = useState(DEFAULT_BUYER)
  const [shipAddr, setShipAddr] = useState('')
  const [receiver, setReceiver] = useState('')
  const [dueDate, setDueDate] = useState('')
  const [extraDesc, setExtraDesc] = useState('')
  const [remark, setRemark] = useState('')
  const [paymentMethod, setPaymentMethod] = useState('')
  const [paymentStatus, setPaymentStatus] = useState('待开单')
  const [engFee, setEngFee] = useState('')
  const [fixtureFee, setFixtureFee] = useState('')
  const [testFixtureFee, setTestFixtureFee] = useState('')

  // 选项
  const [purposeOpts, setPurposeOpts] = useState<string[]>([])
  const [buyerOpts, setBuyerOpts] = useState<string[]>([])
  const [addrOpts, setAddrOpts] = useState<string[]>([])
  const [recvOpts, setRecvOpts] = useState<string[]>([])
  const [payStatusOpts, setPayStatusOpts] = useState<string[]>([])

  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<{ order_no: string; pdf_url: string } | null>(null)
  const [msg, setMsg] = useState('')

  const amountInclTax = (() => {
    const q = parseFloat(qty), p = parseFloat(price), t = parseFloat(taxRate) || 0
    if (isNaN(q) || isNaN(p)) return ''
    return (q * p * (1 + t)).toFixed(2)
  })()

  useEffect(() => {
    fetch(getApiUrl('/api/erp/subitems')).then(r => r.json())
      .then(d => { if (d.success) setSubOpts(d.items || []) }).catch(() => {})
    fetch(getApiUrl('/api/erp/procurement/suppliers')).then(r => r.json())
      .then(d => { if (d.success) setSupOpts(d.items || []) }).catch(() => {})
    const fields = '收货地址,收货联系人,采购目的,采购主体,付款状态'
    fetch(getApiUrl('/api/erp/procurement/select-options?fields=' + encodeURIComponent(fields)))
      .then(r => r.json()).then(d => {
        if (!d.success) return
        const o = d.options || {}
        setAddrOpts(o['收货地址'] || []); setRecvOpts(o['收货联系人'] || [])
        setPurposeOpts(o['采购目的'] || []); setBuyerOpts(o['采购主体'] || [])
        setPayStatusOpts(o['付款状态'] || [])
      }).catch(() => {})
  }, [])

  // 收货人默认 SITE.DEFAULT_RECEIVER(取带电话的完整选项值);已填过就不覆盖
  useEffect(() => {
    if (receiver || recvOpts.length === 0) return
    const hit = recvOpts.find(x => !!SITE.DEFAULT_RECEIVER && x.startsWith(SITE.DEFAULT_RECEIVER))
    if (hit) setReceiver(hit)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recvOpts])

  const subHits = subQ.trim()
    ? subOpts.filter(o => {
        const k = subQ.trim().toLowerCase()
        return o.code.toLowerCase().includes(k) || o.name.toLowerCase().includes(k)
          || (o.maker || '').toLowerCase().includes(k)
          || (o.industry_name || '').toLowerCase().includes(k)
      }).slice(0, 20)
    : []
  const supHits = supQ.trim()
    ? supOpts.filter(o => o.name.toLowerCase().includes(supQ.trim().toLowerCase())
        || (o.category || '').includes(supQ.trim())).slice(0, 20)
    : []

  // 选完子件:把上次那张单的口径整套带出来,不让人从头填一遍
  async function pickSub(o: SubOpt) {
    setItemDesc(o.name); setZbCode(o.code)
    setModelSpec(o.maker_part_no || '')
    setSubQ(''); setSubOpen(false)
    try {
      const d = await fetch(getApiUrl('/api/erp/podraft/defaults?zb_code=' + encodeURIComponent(o.code)))
        .then(r => r.json())
      const f = (d && d.success && d.defaults) || {}
      if (f.supplier_name && !supplier) {
        setSupplier(f.supplier_name); setSupplierRid(f.supplier_rid || '')
        const hit = supOpts.find(x => x.record_id === f.supplier_rid || x.name === f.supplier_name)
        if (hit) { setSupInfo(hit); if (hit.payment_method) setPaymentMethod(hit.payment_method) }
      }
      if (f.price != null && !price) setPrice(String(f.price))
      if (f.unit) setUnit(f.unit)
      if (f.service_project && !serviceProject) setServiceProject(f.service_project)
      if (f.buyer) setBuyer(f.buyer)
      if (f.ship_addr && !shipAddr) setShipAddr(f.ship_addr)
      if (f.receiver && !receiver) setReceiver(f.receiver)
      if (f.tax_rate) setTaxRate(String(f.tax_rate))
      setMsg(f.from_po ? `已按上次采购单 ${f.from_po} 带出默认值,可直接改` : '这个子件没有历史采购单,请手工填')
    } catch {
      setMsg('')
    }
  }

  function pickSup(o: SupOpt) {
    setSupplier(o.name); setSupplierRid(o.record_id); setSupInfo(o)
    if (o.payment_method) setPaymentMethod(o.payment_method)
    setSupQ(''); setSupOpen(false)
  }

  async function submit() {
    if (!itemDesc.trim()) { setMsg('❌ 填采购标的'); return }
    if (!supplier.trim()) { setMsg('❌ 选供应商'); return }
    if (!(parseFloat(qty) > 0)) { setMsg('❌ 填数量'); return }
    let by = ''
    try { by = JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch {}
    if (!by) { setMsg('❌ 未登录'); return }
    setBusy(true); setMsg('')
    try {
      const body: Record<string, unknown> = {
        item_desc: itemDesc, zb_code: zbCode, model_spec: modelSpec,
        qty, unit, price, tax_rate: taxRate,
        supplier_name: supplier, supplier_rid: supplierRid || null,
        supplier_code: supInfo?.code || '', supplier_phone: supInfo?.phone || '',
        contact_person: supInfo?.contact || '',
        purpose, service_project: serviceProject, buyer,
        ship_addr: shipAddr, receiver, requester: by, by,
        extra_desc: extraDesc, remark,
        payment_method: paymentMethod, payment_status: paymentStatus,
        eng_fee: engFee || null, fixture_fee: fixtureFee || null,
        test_fixture_fee: testFixtureFee || null,
        due_ms: dueDate ? String(new Date(dueDate + 'T00:00:00').getTime()) : null,
      }
      const d = await fetch(getApiUrl('/api/erp/po/direct'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }).then(r => r.json())
      if (d.success) {
        setDone({ order_no: d.order_no, pdf_url: d.pdf_url || '' })
      } else setMsg(`❌ ${d.error || '下单失败'}`)
    } catch {
      setMsg('❌ 网络错误')
    } finally { setBusy(false) }
  }

  function again() {
    setDone(null); setItemDesc(''); setZbCode(''); setModelSpec('')
    setQty(''); setPrice(''); setExtraDesc(''); setRemark(''); setDueDate('')
    setEngFee(''); setFixtureFee(''); setTestFixtureFee(''); setMsg('')
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-3xl mx-auto">
        <Button variant="ghost" size="sm" onClick={() => router.back()} className="text-slate-600 mb-3">
          <ChevronLeft className="h-4 w-4 mr-1" />返回
        </Button>

        {done ? (
          <Card className="border-0 shadow-lg">
            <CardContent className="py-10 text-center space-y-4">
              <div className="text-lg font-semibold text-emerald-700">已下单 {done.order_no}</div>
              <p className="text-sm text-slate-500">
                采购单已生成(ERP 自建,不写飞书)。采购看板、物料规划在途、入库都能看到这张单。
              </p>
              <div className="flex items-center justify-center gap-3">
                {done.pdf_url && (
                  <Button asChild variant="outline">
                    <a href={done.pdf_url} target="_blank" rel="noreferrer">
                      <FileText className="h-4 w-4 mr-1" />查看采购单 PDF
                    </a>
                  </Button>
                )}
                <Button onClick={again} className="bg-blue-600 hover:bg-blue-700">再下一单</Button>
              </div>
              {!done.pdf_url && (
                <p className="text-xs text-amber-600">PDF 这次没生成出来(不影响单据),可在采购看板重试。</p>
              )}
            </CardContent>
          </Card>
        ) : (
          <Card className="border-0 shadow-lg">
            <CardHeader className="pb-4">
              <CardTitle className="text-lg">采购下单</CardTitle>
              <p className="text-xs text-slate-400 mt-1">
                直接开一张正式采购单(不走请购审批),提交即发单号并生成 PDF。标 * 必填;
                大部分字段会按所选子件/供应商自动带出,改一下就行。
              </p>
            </CardHeader>
            <CardContent className="space-y-4">

              {/* 采购标的 */}
              <div>
                <label className={LABEL}>
                  采购标的 <span className="text-red-500">*</span>
                  <span className="text-slate-400 font-normal ml-1">(从子件建档选,门禁/编码才对得上)</span>
                </label>
                <div className="relative mb-1.5">
                  <input type="text" className="w-full rounded-md border border-cyan-300 bg-cyan-50/40 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-cyan-500"
                    placeholder="🔍 搜子件:ZB码 / 名称 / 厂牌 / 業界通稱"
                    value={subQ}
                    onChange={e => { setSubQ(e.target.value); setSubOpen(true) }}
                    onFocus={() => setSubOpen(true)} />
                  {subOpen && subHits.length > 0 && (
                    <div className="absolute z-30 mt-1 w-full max-h-72 overflow-y-auto bg-white border border-slate-200 rounded-md shadow-lg">
                      {subHits.map(o => (
                        <button key={o.code} type="button" onClick={() => pickSub(o)}
                          className="w-full text-left px-3 py-2 hover:bg-cyan-50 border-b border-slate-50 last:border-0">
                          <div className="flex items-center gap-2 text-sm">
                            <span className="font-mono text-xs text-emerald-700">{o.code}</span>
                            <span className="font-medium text-slate-800">{o.name}</span>
                            <span className={`ml-auto text-[10px] px-1.5 py-0.5 rounded ${o.approved ? 'bg-emerald-100 text-emerald-700' : 'bg-red-100 text-red-600'}`}>
                              {o.approved ? '✓可采' : '⚠未审批·不可采'}
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-500 mt-0.5">
                            {[o.maker && `厂牌:${o.maker}`, o.maker_part_no && `型号:${o.maker_part_no}`,
                              o.product && `用于:${o.product}`].filter(Boolean).join(' · ') || '档案待补'}
                          </div>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <input className={INPUT} value={itemDesc} onChange={e => setItemDesc(e.target.value)}
                  placeholder="选中子件后自动填;服务/资产类可直接手填" />
                <div className="flex gap-3 mt-1 text-[11px] text-slate-500">
                  <span>子件编码: <span className="font-mono">{zbCode || '(手填,无编码)'}</span></span>
                  <span>型号规格: {modelSpec || '-'}</span>
                </div>
              </div>

              {/* 供应商 */}
              <div>
                <label className={LABEL}>供应商 <span className="text-red-500">*</span></label>
                <div className="relative mb-1.5">
                  <input type="text" className="w-full rounded-md border border-cyan-300 bg-cyan-50/40 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-cyan-500"
                    placeholder="🔍 搜供应商:名称 / 类别"
                    value={supQ}
                    onChange={e => { setSupQ(e.target.value); setSupOpen(true) }}
                    onFocus={() => setSupOpen(true)} />
                  {supOpen && supHits.length > 0 && (
                    <div className="absolute z-30 mt-1 w-full max-h-72 overflow-y-auto bg-white border border-slate-200 rounded-md shadow-lg">
                      {supHits.map(o => (
                        <button key={o.record_id} type="button" onClick={() => pickSup(o)}
                          className="w-full text-left px-3 py-2 hover:bg-cyan-50 border-b border-slate-50 last:border-0">
                          <div className="text-sm font-medium text-slate-800">{o.name}</div>
                          <div className="text-[11px] text-slate-500 mt-0.5">
                            {[o.category, o.code && `代码:${o.code}`, o.contact, o.phone,
                              o.payment_method].filter(Boolean).join(' · ') || '档案待补'}
                          </div>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <input className={INPUT} value={supplier} onChange={e => setSupplier(e.target.value)} />
                {supInfo && (
                  <div className="flex flex-wrap gap-3 mt-1 text-[11px] text-slate-500">
                    <span>代码: {supInfo.code || <span className="text-amber-600">档案里没有</span>}</span>
                    <span>电话: {supInfo.phone || <span className="text-amber-600">档案里没有</span>}</span>
                    <span>联系人: {supInfo.contact || '-'}</span>
                  </div>
                )}
              </div>

              {/* 数量/单位 */}
              <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                <div>
                  <label className={LABEL}>数量 <span className="text-red-500">*</span></label>
                  <input type="number" className={INPUT} value={qty} onChange={e => setQty(e.target.value)} />
                </div>
                <div>
                  <label className={LABEL}>单位</label>
                  <select className={INPUT + ' bg-white'} value={unit} onChange={e => setUnit(e.target.value)}>
                    {['pcs', '片', '个', '件', '套', 'kg', 'm', '箱'].map(u => <option key={u} value={u}>{u}</option>)}
                  </select>
                </div>
                <TaxPriceInputs price={price} onPriceChange={setPrice} taxRate={taxRate}
                  labelClassName={LABEL} inputClassName={INPUT} />
              </div>

              <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                <div>
                  <label className={LABEL}>税率</label>
                  <select className={INPUT + ' bg-white'} value={taxRate} onChange={e => setTaxRate(e.target.value)}>
                    {['0.13', '0.09', '0.06', '0.03', '0'].map(t => <option key={t} value={t}>{t}</option>)}
                  </select>
                </div>
                <div>
                  <label className={LABEL}>金额(含税)</label>
                  <input className={INPUT + ' bg-slate-50'} value={amountInclTax} readOnly placeholder="自动算" />
                </div>
                <div>
                  <label className={LABEL}>采购目的</label>
                  <select className={INPUT + ' bg-white'} value={purpose} onChange={e => setPurpose(e.target.value)}>
                    {(purposeOpts.length ? purposeOpts : ['批量', '研发样品', '预采购', '模具'])
                      .map(p => <option key={p} value={p}>{p}</option>)}
                  </select>
                </div>
                <div>
                  <label className={LABEL}>交期</label>
                  <input type="date" className={INPUT} value={dueDate} onChange={e => setDueDate(e.target.value)} />
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div>
                  <label className={LABEL}>服务项目</label>
                  <input className={INPUT} value={serviceProject} onChange={e => setServiceProject(e.target.value)}
                    placeholder="服务哪个项目/产品" />
                </div>
                <div>
                  <label className={LABEL}>采购主体</label>
                  <select className={INPUT + ' bg-white'} value={buyer} onChange={e => setBuyer(e.target.value)}>
                    {(buyerOpts.length ? buyerOpts : SITE.COMPANY_ENTITIES)
                      .map(b => <option key={b} value={b}>{b}</option>)}
                  </select>
                </div>
                <div>
                  <label className={LABEL}>收货地址</label>
                  <select className={INPUT + ' bg-white'} value={shipAddr} onChange={e => setShipAddr(e.target.value)}>
                    <option value="">請選擇</option>
                    {addrOpts.map(a => <option key={a} value={a}>{a}</option>)}
                  </select>
                </div>
                <div>
                  <label className={LABEL}>收货联系人</label>
                  <select className={INPUT + ' bg-white'} value={receiver} onChange={e => setReceiver(e.target.value)}>
                    <option value="">請選擇</option>
                    {recvOpts.map(a => <option key={a} value={a}>{a}</option>)}
                  </select>
                </div>
              </div>

              {/* 付款与费用 */}
              <div className="grid grid-cols-2 md:grid-cols-5 gap-4 border-t pt-4">
                <div>
                  <label className={LABEL}>付款方式</label>
                  <input className={INPUT} value={paymentMethod} onChange={e => setPaymentMethod(e.target.value)}
                    placeholder="选供应商带出" />
                </div>
                <div>
                  <label className={LABEL}>付款状态</label>
                  <select className={INPUT + ' bg-white'} value={paymentStatus} onChange={e => setPaymentStatus(e.target.value)}>
                    {(payStatusOpts.length ? payStatusOpts : ['待开单', '已开单，未付款', '已付款', '已取消'])
                      .map(p => <option key={p} value={p}>{p}</option>)}
                  </select>
                </div>
                <div>
                  <label className={LABEL}>工程费</label>
                  <input type="number" className={INPUT} value={engFee} onChange={e => setEngFee(e.target.value)} />
                </div>
                <div>
                  <label className={LABEL}>治具费</label>
                  <input type="number" className={INPUT} value={fixtureFee} onChange={e => setFixtureFee(e.target.value)} />
                </div>
                <div>
                  <label className={LABEL}>测试架费</label>
                  <input type="number" className={INPUT} value={testFixtureFee} onChange={e => setTestFixtureFee(e.target.value)} />
                </div>
              </div>

              <div>
                <label className={LABEL}>额外描述 <span className="text-slate-400 font-normal ml-1">(采购细节,会印在采购单上)</span></label>
                <input className={INPUT} value={extraDesc} onChange={e => setExtraDesc(e.target.value)} />
              </div>
              <div>
                <label className={LABEL}>备注</label>
                <input className={INPUT} value={remark} onChange={e => setRemark(e.target.value)} />
              </div>

              {msg && <div className="text-sm text-slate-600 bg-slate-50 rounded-md px-3 py-2">{msg}</div>}

              <div className="flex justify-end pt-2">
                <Button onClick={submit} disabled={busy} className="bg-blue-600 hover:bg-blue-700">
                  {busy ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Send className="h-4 w-4 mr-1" />}
                  下单并生成采购单
                </Button>
              </div>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  )
}
