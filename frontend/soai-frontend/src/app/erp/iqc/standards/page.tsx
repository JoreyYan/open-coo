'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, ClipboardList, ExternalLink, RefreshCw, Save, BookMarked } from 'lucide-react'
import { standardSyncSummary } from '@/lib/iqc-standard-version'
import { feishuDocExample } from '@/lib/site'

interface StdRow {
  scope_type: 'material' | 'product'
  scope_key: string
  name: string
  tag: string  // 量产成品 / 自采子件 / 已配置·未承认
  product?: string
  part_no?: string
  customer_part_no?: string
  doc_url?: string | null
  sheet_url?: string | null
  version?: string | null
  synced_at?: string | null
  spec_refs?: string[]
  item_count: number
  items?: { item: string; pin?: string; judge?: string; unit?: string }[]
}

interface SpecDoc {  // 公司规范登记表(tech_doc owner_type='company')里的现行版
  owner_key: string
  title?: string
  doc_type?: string
  rev?: string
  status?: string
  link_url?: string
}

interface SpecCover {  // 反查:一份规范牵着哪些品
  owner_key: string
  title?: string
  doc_type?: string
  status?: string
  count: number
  standards: { scope_key: string; name: string; ref: string; item_count: number }[]
}

type Edit = { doc: string; sheet: string; specs: string }

/** 'SOAI-QS-001 §8.1' → 'SOAI-QS-001'(与后端 _spec_doc_no / project_api 反查同一口径,统一大写比) */
function specDocNo(ref: string): string {
  return String(ref || '').trim().split(/[§#\s]/)[0].trim().toUpperCase()
}
function parseRefs(s: string): string[] {
  return String(s || '').split(/[,;、，；\n]+/).map(x => x.trim()).filter(Boolean)
}

function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}

export default function IqcStandardsPage() {
  const [rows, setRows] = useState<StdRow[]>([])
  const [specs, setSpecs] = useState<SpecDoc[]>([])
  const [covers, setCovers] = useState<SpecCover[] | null>(null)
  const [coverStat, setCoverStat] = useState<{ total: number; linked: number; unlinked: number } | null>(null)
  const [showCover, setShowCover] = useState(false)
  const [loading, setLoading] = useState(true)
  const [toast, setToast] = useState('')
  const [kw, setKw] = useState('')
  const [email, setEmail] = useState('')
  // 每行的编辑态: key = scope_type|scope_key
  const [edits, setEdits] = useState<Record<string, Edit>>({})
  const [busyKey, setBusyKey] = useState('')

  function say(m: string) { setToast(m); setTimeout(() => setToast(''), 8000) }
  const keyOf = (r: StdRow) => `${r.scope_type}|${r.scope_key}`

  async function load() {
    setLoading(true)
    try {
      const d = await fetch('/api/erp/iqc/standards', { cache: 'no-store' }).then(r => r.json())
      if (d.success) {
        setRows(d.items || [])
        setSpecs(d.specs || [])
        const e: Record<string, Edit> = {}
        for (const r of d.items || []) {
          e[`${r.scope_type}|${r.scope_key}`] = {
            doc: r.doc_url || '', sheet: r.sheet_url || '',
            specs: (r.spec_refs || []).join(', '),
          }
        }
        setEdits(e)
        loadCovers()
      } else say(`❌ ${d.error}(iqc_standard表建了吗?spec_refs列建了吗?)`)
    } finally { setLoading(false) }
  }

  // 规范覆盖:反查每份规范牵着哪些品(改规范前先看影响面)
  async function loadCovers() {
    try {
      const d = await fetch('/api/erp/iqc/standards/by-spec').then(r => r.json())
      if (d.success) {
        setCovers([...(d.items || []), ...(d.orphans || []).map((o: { doc: string; count: number; standards: SpecCover['standards'] }) => ({
          owner_key: o.doc, count: o.count, standards: o.standards, title: '(未登记到公司规范表)',
        }))])
        setCoverStat({ total: d.total_standards || 0, linked: d.linked || 0, unlinked: d.unlinked || 0 })
      }
    } catch { /* 覆盖面板是附加信息,取不到不影响主流程 */ }
  }
  useEffect(() => { setEmail(myEmail()); load() }, [])

  async function bind(r: StdRow) {
    const k = keyOf(r)
    const e = edits[k] || { doc: '', sheet: '', specs: '' }
    if (!e.sheet && !e.doc) { say('❌ 至少贴一个链接'); return }
    if (e.sheet && !/\/sheets\/[A-Za-z0-9]+/.test(e.sheet)) { say('❌ 表格链接格式不对,应含 /sheets/xxx'); return }
    setBusyKey(k + ':bind')
    try {
      const d = await fetch('/api/erp/iqc/standards/bind', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          scope_type: r.scope_type, scope_key: r.scope_key, scope_name: r.name,
          doc_url: e.doc, sheet_url: e.sheet, spec_refs: parseRefs(e.specs), by: email,
        }),
      }).then(x => x.json())
      if (d.success) {
        const warn = (d.unknown_specs || []).length
          ? ` ⚠️ ${(d.unknown_specs as string[]).join('、')} 不在公司规范登记表里,已照存但请核对`
          : ''
        say(`✅ 已保存链接,点「同步」解析检验项${warn}`); await load()
      } else say(`❌ ${d.error}`)
    } finally { setBusyKey('') }
  }

  async function sync(r: StdRow) {
    const k = keyOf(r)
    setBusyKey(k + ':sync')
    try {
      const d = await fetch('/api/erp/iqc/standards/sync', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope_type: r.scope_type, scope_key: r.scope_key, by: email }),
      }).then(x => x.json())
      if (d.success) {
        const extra = (d.updated_scopes?.length || 0) > 1 ? ` · 同一表格共${d.updated_scopes.length}个品一起更新` : ''
        const applied = d.inspections
          ? ` · ${standardSyncSummary(d.inspections)}`
          : ''
        say(`✅ 同步成功: v${d.version || '?'} · ${d.item_count}个检验项${extra}${applied}`); await load()
      }
      else say(`❌ ${d.error}`)
    } finally { setBusyKey('') }
  }

  const shown = rows.filter(r => {
    if (!kw.trim()) return true
    const s = kw.trim().toLowerCase()
    return [r.scope_key, r.name, r.product, r.part_no, r.customer_part_no, (r.spec_refs || []).join(' ')]
      .some(x => (x || '').toLowerCase().includes(s))
  })
  const nCfg = rows.filter(r => r.item_count > 0).length
  const nSpec = rows.filter(r => (r.spec_refs || []).length > 0).length
  const reg = new Set(specs.map(s => (s.owner_key || '').toUpperCase()))

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-6xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp/iqc"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />IQC</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><ClipboardList className="h-6 w-6 text-rose-600" />检验标准配置</h1>
            <p className="text-sm text-slate-500">只列 量产成品 与 自采+已承认 的ZB子件 · 每个品贴入飞书 说明文档+模板电子表格 链接 → 同步解析到系统 · 转IQC时自动按标准生成检验单(MIL-STD-1916抽样)</p>
            <p className="text-xs text-slate-500 mt-0.5">每份检验标准都该挂在它的来源 <b>品质规范</b> 下(SOAI-QS-xxx)。挂上后可反查「改这份规范会影响哪些品」,检验单也会把规范号一起快照留档。</p>
          </div>
          <div className="text-xs text-slate-500 text-right space-y-0.5">
            <div>已配置 <b className="text-rose-600">{nCfg}</b> / {rows.length}</div>
            <div>已挂规范 <b className={nSpec < nCfg ? 'text-amber-600' : 'text-emerald-600'}>{nSpec}</b> / {rows.length}</div>
          </div>
        </div>

        <Input value={kw} onChange={e => setKw(e.target.value)} placeholder="搜索 ZB码/名称/产品/料号/规范号..." className="max-w-sm bg-white" />

        {/* 规范覆盖:哪份规范牵着多少品 · 谁都没挂的还剩几个 */}
        {coverStat && (
          <div className="bg-white rounded-lg shadow-sm px-3 py-2">
            <button className="flex items-center gap-2 text-sm w-full text-left" onClick={() => setShowCover(v => !v)}>
              <BookMarked className="h-4 w-4 text-indigo-600" />
              <span className="font-medium text-slate-800">规范覆盖</span>
              <span className="text-xs text-slate-500">
                已挂规范的标准 <b>{coverStat.linked}</b> / {coverStat.total}
                {coverStat.unlinked > 0 && <> · <b className="text-amber-600">未挂规范 {coverStat.unlinked}</b></>}
              </span>
              <span className="ml-auto text-xs text-indigo-600">{showCover ? '收起' : '展开'}</span>
            </button>
            {showCover && (
              <div className="mt-2 space-y-1">
                {(covers || []).map(c => (
                  <div key={c.owner_key} className="flex items-baseline gap-2 text-xs border-t border-slate-100 pt-1">
                    <Link href="/erp/tech-docs" className="font-mono text-indigo-700 shrink-0 underline">{c.owner_key}</Link>
                    <span className={`shrink-0 ${c.count === 0 ? 'text-amber-600' : 'text-slate-500'}`}>{c.count} 个品</span>
                    <span className="text-slate-400 truncate">{c.title}</span>
                    <span className="ml-auto text-slate-400 truncate max-w-[45%]">
                      {c.standards.map(s => s.scope_key).join('、')}
                    </span>
                  </div>
                ))}
                {(covers || []).length === 0 && <div className="text-xs text-slate-400">还没有任何检验标准挂到规范上</div>}
                <div className="text-[11px] text-slate-400 pt-1">点规范号去 <Link href="/erp/tech-docs" className="text-indigo-600 underline">技术文档</Link> 看规范正文 · 改规范前先在这儿看影响面</div>
              </div>
            )}
          </div>
        )}

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm whitespace-pre-wrap">{toast}</div>}

        <datalist id="specdocs">
          {specs.map(s => <option key={s.owner_key} value={s.owner_key}>{s.title}</option>)}
        </datalist>

        {loading ? <div className="text-center py-16 text-slate-400"><Loader2 className="h-6 w-6 animate-spin mx-auto" /></div>
          : (
            <div className="space-y-2">
              {shown.map(r => {
                const k = keyOf(r)
                const e = edits[k] || { doc: '', sheet: '', specs: '' }
                const refs = parseRefs(e.specs)
                return (
                  <div key={k} className="bg-white rounded-lg shadow-sm p-3 space-y-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <Badge className={`text-[10px] ${r.tag === '量产成品' ? 'bg-indigo-100 text-indigo-700' : r.tag === '自采子件' ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>{r.tag}</Badge>
                      <span className="font-medium text-slate-800">{r.name}</span>
                      <span className="font-mono text-xs text-slate-400">{r.scope_type === 'material' ? r.scope_key : (r.part_no || '')}</span>
                      {r.customer_part_no && <span className="font-mono text-[10px] text-slate-400">客户 {r.customer_part_no}</span>}
                      {r.product && <span className="text-[11px] text-slate-400">· {r.product}</span>}
                      <span className="ml-auto text-[11px]">
                        {r.item_count > 0
                          ? <span className="text-emerald-700 font-medium">v{r.version || '?'} · {r.item_count}项 · {String(r.synced_at || '').slice(0, 16).replace('T', ' ')}</span>
                          : <span className="text-slate-400">未配置</span>}
                      </span>
                    </div>
                    <div className="grid md:grid-cols-2 gap-2">
                      <div className="flex items-center gap-1.5">
                        <span className="text-[11px] text-slate-500 w-16 shrink-0">说明文档</span>
                        <Input value={e.doc} onChange={ev => setEdits(x => ({ ...x, [k]: { ...e, doc: ev.target.value } }))}
                          placeholder={feishuDocExample('docx')} className="h-8 text-xs" />
                        {e.doc && <a href={e.doc} target="_blank" rel="noopener noreferrer"><ExternalLink className="h-3.5 w-3.5 text-indigo-500" /></a>}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[11px] text-slate-500 w-16 shrink-0">模板表格</span>
                        <Input value={e.sheet} onChange={ev => setEdits(x => ({ ...x, [k]: { ...e, sheet: ev.target.value } }))}
                          placeholder={feishuDocExample('sheets')} className="h-8 text-xs" />
                        {e.sheet && <a href={e.sheet} target="_blank" rel="noopener noreferrer"><ExternalLink className="h-3.5 w-3.5 text-indigo-500" /></a>}
                        <Button size="sm" variant="outline" className="h-8 text-xs gap-1 shrink-0" disabled={busyKey === k + ':bind'} onClick={() => bind(r)}>
                          {busyKey === k + ':bind' ? <Loader2 className="h-3 w-3 animate-spin" /> : <Save className="h-3 w-3" />}保存
                        </Button>
                        <Button size="sm" className="h-8 text-xs gap-1 shrink-0 bg-rose-600 hover:bg-rose-700" disabled={busyKey === k + ':sync' || !e.sheet} onClick={() => sync(r)}>
                          {busyKey === k + ':sync' ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}同步
                        </Button>
                      </div>
                    </div>
                    {/* 规范依据:这条标准是从哪份品质规范的哪一条来的 */}
                    <div className="flex items-start gap-1.5">
                      <span className="text-[11px] text-slate-500 w-16 shrink-0 pt-2">规范依据</span>
                      <div className="flex-1 space-y-1">
                        <Input list="specdocs" value={e.specs}
                          onChange={ev => setEdits(x => ({ ...x, [k]: { ...e, specs: ev.target.value } }))}
                          placeholder="SOAI-QS-001 §8.1  (多条用逗号隔开;§ 可省,只写文件号也认)"
                          className="h-8 text-xs" />
                        {refs.length > 0 && (
                          <div className="flex items-center gap-1 flex-wrap">
                            {refs.map(ref => {
                              const no = specDocNo(ref)
                              const ok = reg.has(no)
                              return (
                                <Badge key={ref} title={ok ? '已登记' : '不在公司规范登记表里'}
                                  className={`text-[10px] font-mono ${ok ? 'bg-indigo-50 text-indigo-700' : 'bg-amber-100 text-amber-700'}`}>
                                  {ref}{ok ? '' : ' ⚠'}
                                </Badge>
                              )
                            })}
                          </div>
                        )}
                        {refs.length === 0 && r.item_count > 0 && (
                          <div className="text-[11px] text-amber-600">⚠ 已配置检验项但没挂规范来源 —— 这条标准是依据哪份规范做的?</div>
                        )}
                      </div>
                    </div>
                    {(r.items || []).length > 0 && (
                      <details className="border-t pt-2 text-xs">
                        <summary className="cursor-pointer font-medium text-slate-700">检验项目与判定方式</summary>
                        <p className="py-2 text-slate-500">计量项填写实测数值，计数项逐个选择PASS或FAIL。在模板表格的“判定方式”列选择“计量”或“计数”，修改后点“同步”。</p>
                        <table className="w-full text-left">
                          <thead className="text-slate-500"><tr><th className="py-1">检验项目</th><th>测试端</th><th>判定方式</th><th>录入方式</th></tr></thead>
                          <tbody>{(r.items || []).map((item, index) => (
                            <tr key={index} className="border-t"><td className="py-1.5">{item.item}</td><td className="text-slate-500">{item.pin || '—'}</td><td>{item.judge || '未配置'}</td><td>{item.judge === '计数' ? 'PASS / FAIL' : `数值${item.unit ? `（${item.unit}）` : ''}`}</td></tr>
                          ))}</tbody>
                        </table>
                      </details>
                    )}
                  </div>
                )
              })}
              {shown.length === 0 && <div className="text-center py-16 text-slate-400 text-sm">没有符合条件的品(只显示 量产成品 和 自采+已承认 子件)</div>}
            </div>
          )}
      </div>
    </div>
  )
}
