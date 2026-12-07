'use client'
import { useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useWwApi } from '@/lib/ww-kitting'

type Row={source:'erp'|'legacy';po_key:string;order_no:string;supplier:string;date:string|number|null;
  currency:string;tax_rate:string;status:string;cancelled:boolean;line_no:number;material:string;code:string;spec:string;
  qty:string|number|null;unit:string;unit_price:string|number|null;amount?:string|null;editable:boolean;error?:string;fingerprint:string}
type History={id:string;line_no:number;old_price:string|number|null;new_price:string|number;actor:string;reason:string;
  status:string;error?:string;created_at:string;old_tax_rate?:string;pricing?:{basis:string;input_price:string;tax_rate:string}}
const show=(v:unknown)=>v===null||v===undefined||v===''?'—':String(v)
function day(v:Row['date']) {if(!v)return '';const d=new Date(v);return Number.isNaN(d.valueOf())?'':d.toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'})}
function rate(v:string) {const n=Number(v.replace('%',''));return Number.isFinite(n)?`${v.includes('%')?n:n*100}%`:v}
const filterColumns = [
  {title:'采购单 / 日期', fields:[{key:'order',label:'采购单号',value:(r:Row)=>r.order_no},{key:'date',label:'下单日期',value:(r:Row)=>day(r.date)||'日期未填'},{key:'line',label:'行号',value:(r:Row)=>r.line_no?String(r.line_no):'待核对'}]},
  {title:'供应商',fields:[{key:'supplier',label:'供应商',value:(r:Row)=>show(r.supplier)}]},
  {title:'物料 / 编码',fields:[{key:'material',label:'物料名称',value:(r:Row)=>show(r.material)},{key:'code',label:'物料编码',value:(r:Row)=>show(r.code)}]},
  {title:'规格型号',fields:[{key:'spec',label:'规格型号',value:(r:Row)=>show(r.spec)}]},
  {title:'数量 / 单位',fields:[{key:'qty',label:'数量',value:(r:Row)=>show(r.qty)},{key:'unit',label:'单位',value:(r:Row)=>r.unit||''}]},
  {title:'未税单价',fields:[{key:'price',label:'未税单价',value:(r:Row)=>show(r.unit_price)}]},
  {title:'币种',fields:[{key:'currency',label:'币种',value:(r:Row)=>r.currency||''}]},
  {title:'税率',fields:[{key:'tax',label:'税率',value:(r:Row)=>rate(r.tax_rate)}]},
  {title:'金额（含税）',fields:[{key:'amount',label:'含税金额',value:(r:Row)=>show(r.amount)}]},
  {title:'状态',fields:[{key:'state',label:'状态',value:(r:Row)=>r.cancelled?'已取消':r.status}]},
]

export default function PricesPage(){
  const {wwRequest,authenticatedFetch}=useWwApi()
  const [rows,setRows]=useState<Row[]>([]),[loading,setLoading]=useState(true),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const [search,setSearch]=useState(''),[supplier,setSupplier]=useState(''),[status,setStatus]=useState(''),[from,setFrom]=useState(''),[to,setTo]=useState(''),[page,setPage]=useState(1)
  const [fieldFilters,setFieldFilters]=useState<Record<string,string>>({})
  const [editing,setEditing]=useState<Row|null>(null),[value,setValue]=useState(''),[reason,setReason]=useState(''),[requestId,setRequestId]=useState(''),[busy,setBusy]=useState(false),[editError,setEditError]=useState('')
  const [basis,setBasis]=useState<'net'|'gross'>('net'),[taxPercent,setTaxPercent]=useState('0')
  const [historyRow,setHistoryRow]=useState<Row|null>(null),[history,setHistory]=useState<History[]>([]),[historyError,setHistoryError]=useState(''),[historyBusy,setHistoryBusy]=useState(false)
  async function load(){
    setLoading(true);setError('')
    try{const d=await wwRequest('/api/erp/procurement/prices');setRows(d.items||[])}
    catch(e){setError(e instanceof Error?e.message:'读取失败')}
    finally{setLoading(false)}
  }
  useEffect(()=>{setSearch(new URLSearchParams(window.location.search).get('q')||'');load()},[]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(()=>{setPage(1)},[search,supplier,status,from,to,fieldFilters])
  const suppliers=useMemo(()=>Array.from(new Set(rows.map(r=>r.supplier).filter(Boolean))).sort(),[rows])
  const filtered=useMemo(()=>rows.filter(r=>{
    const date=day(r.date),text=`${r.order_no} ${r.material} ${r.code} ${r.spec} ${r.supplier}`.toLowerCase()
    return text.includes(search.trim().toLowerCase())&&(!supplier||r.supplier===supplier)
      &&(!status||(status==='cancelled'?r.cancelled:status==='complete'?!r.cancelled&&r.status==='全部到货':!r.cancelled&&r.status!=='全部到货'))
      &&(!from||(!!date&&date>=from))&&(!to||(!!date&&date<=to))
      &&filterColumns.every(column=>column.fields.every(field=>{
        const query=(fieldFilters[field.key]||'').trim().toLowerCase()
        return !query||field.value(r).toLowerCase().includes(query)
      }))
  }),[rows,search,supplier,status,from,to,fieldFilters])
  const pages=Math.max(1,Math.ceil(filtered.length/50)),current=Math.min(page,pages)
  function edit(r:Row){setEditing(r);setBasis('net');setTaxPercent(rate(r.tax_rate).replace('%',''));setValue(r.unit_price===null?'':String(r.unit_price));setReason('');setRequestId(crypto.randomUUID());setEditError('')}
  async function save(){
    if(!editing)return
    setBusy(true);setEditError('')
    try{
      const d=await wwRequest('/api/erp/procurement/prices/change',{source:editing.source,po_key:editing.po_key,line_no:editing.line_no,
        fingerprint:editing.fingerprint,unit_price:value,price_basis:basis,tax_rate:taxPercent+'%',reason,request_id:requestId})
      setEditing(null);setNotice(d.warning||'单价及订单金额已更新，新版采购单 PDF 已生成。');await load()
    }catch(e){setEditError(e instanceof Error?e.message:'保存失败，请先核对修改记录')}
    finally{setBusy(false)}
  }
  async function openHistory(r:Row){
    setHistoryRow(r);setHistory([]);setHistoryBusy(true);setHistoryError('')
    try{const d=await wwRequest(`/api/erp/procurement/prices/history?source=${r.source}&po_key=${encodeURIComponent(r.po_key)}`);setHistory(d.items||[])}
    catch(e){setHistoryError(e instanceof Error?e.message:'读取失败')}
    finally{setHistoryBusy(false)}
  }
  async function reconcile(h:History){
    setHistoryBusy(true);setHistoryError('')
    try{const d=await wwRequest(`/api/erp/procurement/prices/reconcile/${h.id}`,{});setNotice(d.message);if(historyRow)await openHistory(historyRow);await load()}
    catch(e){setHistoryError(e instanceof Error?e.message:'核对失败')}
    finally{setHistoryBusy(false)}
  }
  async function pdf(r:Row){
    setBusy(true);setError('')
    try{
      const response=await authenticatedFetch('/api/erp/procurement/prices/pdf',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source:r.source,po_key:r.po_key})})
      if(response.headers.get('content-type')?.includes('application/json')){
        const d=await response.json();if(!response.ok||!d.success)throw new Error(d.error||'PDF生成失败')
        const a=document.createElement('a');a.href=d.url;a.target='_blank';a.rel='noopener';a.click()
      }else{
        if(!response.ok)throw new Error('PDF下载失败')
        const url=URL.createObjectURL(await response.blob());const a=document.createElement('a');a.href=url;a.download=`${r.order_no}.pdf`;a.click();setTimeout(()=>URL.revokeObjectURL(url),60000)
      }
    }catch(e){setError(e instanceof Error?e.message:'PDF下载失败')}
    finally{setBusy(false)}
  }
  const valid=value.trim()!==''&&Number.isFinite(Number(value))&&Number(value)>=0&&Number(value)<=1e12&&/^\d+(\.\d{1,12})?$/.test(value.trim())
  const taxValid=taxPercent.trim()!==''&&Number.isFinite(Number(taxPercent))&&Number(taxPercent)>=0&&Number(taxPercent)<=100
  const entered=Number(value),factor=1+Number(taxPercent)/100
  const net=basis==='net'?entered:entered/factor,gross=basis==='gross'?entered:entered*factor
  return <div className="min-h-screen bg-slate-50 p-6 space-y-4">
    <div className="flex justify-between items-start gap-4"><div><Link href="/erp/procurement/dashboard" className="text-sm text-blue-600">← 采购看板</Link>
      <h1 className="text-2xl font-bold mt-2">单价列表</h1><p className="text-sm text-slate-500 mt-2">按已下达采购单的物料行显示，包含历史采购单和 ERP 自建单。列表单价为未税价，修改时可选择含税或未税输入，金额为含税金额。</p></div>
      <Button onClick={load} disabled={loading||busy}>{loading?'读取中…':'刷新'}</Button></div>
    <div className="flex flex-wrap gap-3 rounded-lg bg-white p-4 border">
      <Input className="max-w-xs" placeholder="订单号、物料编码、名称或规格" value={search} onChange={e=>setSearch(e.target.value)} />
      <select aria-label="供应商筛选" className="border rounded-md p-2 max-w-xs" value={supplier} onChange={e=>setSupplier(e.target.value)}><option value="">全部供应商</option>{suppliers.map(s=><option key={s}>{s}</option>)}</select>
      <select aria-label="订单状态筛选" className="border rounded-md p-2" value={status} onChange={e=>setStatus(e.target.value)}><option value="">全部状态</option><option value="open">未交完</option><option value="complete">已交完</option><option value="cancelled">已取消</option></select>
      <label className="text-sm">下单起日<Input type="date" value={from} onChange={e=>setFrom(e.target.value)} /></label>
      <label className="text-sm">下单止日<Input type="date" value={to} onChange={e=>setTo(e.target.value)} /></label>
      <Button variant="outline" onClick={()=>{setSearch('');setSupplier('');setStatus('');setFrom('');setTo('');setFieldFilters({})}}>清空筛选</Button>
    </div>
    {from&&to&&from>to&&<p className="text-red-600">起始日期不能晚于截止日期。</p>}
    {error&&<p role="alert" className="p-3 bg-red-50 text-red-700">{error}</p>}
    {notice&&<p role="status" className="p-3 bg-emerald-50 text-emerald-800">{notice}</p>}
    <p className="text-sm text-slate-500">匹配 {filtered.length} 条物料行。修改订单价格会更新订单金额及 PDF；已开票、已付款记录需按财务流程另行处理。</p>
    <div className="overflow-x-auto border rounded-lg bg-white"><table className="w-full text-sm whitespace-nowrap">
      <thead className="bg-slate-100 text-left"><tr>{filterColumns.map(c=><th key={c.title} scope="col" className="p-3">{c.title}</th>)}<th scope="col" className="p-3">操作</th></tr>
        <tr>{filterColumns.map(c=><th key={c.title} className="px-3 pb-3 align-top"><div className="space-y-2">{c.fields.map(f=><Input key={f.key} aria-label={`筛选${f.label}`} placeholder={f.key==='date'?'日期如 2026-11':`筛选${f.label}`} className="min-w-[130px] h-8 bg-white font-normal" value={fieldFilters[f.key]||''} onChange={e=>setFieldFilters(previous=>({...previous,[f.key]:e.target.value}))}/>)}</div></th>)}<th className="px-3 pb-3 align-top"><Button variant="ghost" size="sm" onClick={()=>setFieldFilters({})}>清空列筛选</Button></th></tr>
      </thead>
      <tbody>{loading?<tr><td colSpan={11} className="p-8 text-center">正在读取…</td></tr>:filtered.slice((current-1)*50,current*50).map(r=><tr key={`${r.source}:${r.po_key}:${r.line_no}`} className="border-t hover:bg-slate-50">
        <td className="p-3 font-mono">{r.order_no}<div className="text-xs text-slate-400">{day(r.date)||'日期未填'} · 行{r.line_no||'待核对'}</div></td>
        <td className="p-3">{show(r.supplier)}</td><td className="p-3">{show(r.material)}<div className="text-xs text-slate-400">{show(r.code)}</div></td>
        <td className="p-3 max-w-xs whitespace-normal">{show(r.spec)}</td><td className="p-3">{show(r.qty)} {r.unit}</td><td className="p-3 font-mono">{show(r.unit_price)}</td><td className="p-3">{r.currency}</td><td className="p-3">{rate(r.tax_rate)}</td><td className="p-3 font-mono">{show(r.amount)}</td><td className="p-3">{r.cancelled?'已取消':r.status}</td>
        <td className="p-3"><div className="flex gap-2"><Button size="sm" disabled={!r.editable||busy} onClick={()=>edit(r)}>修改单价</Button><Button size="sm" variant="outline" disabled={busy} onClick={()=>pdf(r)}>新版PDF</Button><Button size="sm" variant="ghost" onClick={()=>openHistory(r)}>修改记录</Button></div>{r.error&&<div className="text-xs text-amber-700 whitespace-normal mt-1">{r.error}</div>}</td>
      </tr>)}{!loading&&!filtered.length&&<tr><td colSpan={11} className="p-8 text-center text-slate-500">没有符合条件的订单</td></tr>}</tbody>
    </table></div>
    <div className="flex justify-end items-center gap-3"><span>第 {current} / {pages} 页</span><Button variant="outline" disabled={current<=1} onClick={()=>setPage(current-1)}>上一页</Button><Button variant="outline" disabled={current>=pages} onClick={()=>setPage(current+1)}>下一页</Button></div>
    <Dialog open={!!editing} onOpenChange={v=>{if(!v&&!busy)setEditing(null)}}><DialogContent><DialogHeader><DialogTitle>修改订单单价</DialogTitle></DialogHeader>
      {editing&&<><p>{editing.order_no} · 第 {editing.line_no} 行 · {editing.material}</p><p className="text-sm text-slate-500">原未税单价 {show(editing.unit_price)} {editing.currency}；税率 {rate(editing.tax_rate)}。</p>
        <label>价格类型<select className="block border rounded-md p-2 w-full" disabled={busy} value={basis} onChange={e=>setBasis(e.target.value as 'net'|'gross')}><option value="net">未税价</option><option value="gross">含税价</option></select></label>
        <label>税率（%）<Input list="po-tax-rates" inputMode="decimal" value={taxPercent} disabled={busy} onChange={e=>setTaxPercent(e.target.value)} /><datalist id="po-tax-rates">{[0,1,3,6,9,13].map(n=><option key={n} value={n}/>)}</datalist></label>
        <label>新单价（{basis==='gross'?'含税':'未税'}）<Input value={value} disabled={busy} inputMode="decimal" onChange={e=>setValue(e.target.value)} /></label><p className="text-xs text-slate-500">支持 0 单价，最多十二位小数。</p>
        {valid&&taxValid&&<div className="rounded bg-slate-50 p-3 text-sm">未税单价：{net.toFixed(6)} · 含税单价：{gross.toFixed(6)}<br/>本行含税金额约：{(gross*Number(editing.qty)).toFixed(2)} {editing.currency}（以保存结果为准）</div>}
        <p className="text-sm text-amber-700">税率为整张采购单共用。更改税率会按其他行原未税单价重算整单金额。</p>
        <label>修改原因（必填）<Input value={reason} maxLength={500} disabled={busy} onChange={e=>setReason(e.target.value)} /></label>
        {editError&&<p role="alert" className="text-sm text-red-600">{editError}</p>}
        <p className="text-sm text-amber-700">保存会更新已下达订单，请将新版采购单交给供应商确认。</p>
        <div className="flex justify-end gap-2"><Button variant="outline" disabled={busy} onClick={()=>setEditing(null)}>取消</Button><Button disabled={busy||!valid||!taxValid||!reason.trim()} onClick={save}>{busy?'保存并生成PDF…':'确认修改'}</Button></div></>}
    </DialogContent></Dialog>
    <Dialog open={!!historyRow} onOpenChange={v=>{if(!v&&!historyBusy)setHistoryRow(null)}}><DialogContent className="max-w-3xl max-h-[85vh] overflow-auto"><DialogHeader><DialogTitle>{historyRow?.order_no} · 修改记录</DialogTitle></DialogHeader>
      {historyError&&<p role="alert" className="text-red-600 text-sm">{historyError}</p>}{historyBusy?<p>正在核对…</p>:history.length===0?<p>暂无修改记录</p>:history.map(h=><div key={h.id} className="border rounded p-3 text-sm space-y-1"><p>第 {h.line_no} 行：{show(h.old_price)} → <b>{h.new_price}</b> · {h.status==='applied'?'已生效':h.status==='failed'?'未生效':'待核对'}</p>{h.pricing&&<p>输入：{h.pricing.input_price}（{h.pricing.basis==='gross'?'含税':'未税'}）；税率 {rate(h.old_tax_rate||'0')} → {rate(h.pricing.tax_rate)}；上方价格为未税价</p>}<p>{h.actor} · {new Date(h.created_at).toLocaleString()}</p><p>原因：{h.reason}</p>{h.error&&<p className="text-red-600">{h.error}</p>}{h.status==='pending'&&<Button size="sm" variant="outline" onClick={()=>reconcile(h)}>核对保存结果</Button>}</div>)}
    </DialogContent></Dialog>
  </div>
}
