'use client'

// 回款确认弹窗。财务中心和往来对账两处都要用,所以抽出来——
// 复制两份的下场是某天只改了一处,两边的必填校验不一样。

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useAuth } from '@/contexts/AuthContext'
import { useWwApi } from '@/lib/ww-kitting'
import { Loader2, X } from 'lucide-react'

export interface ReceiptTarget {
  invoice_no: string
  customer?: string
  amount: number          // 该 INVOICE 应收
  received?: number       // 已回款累计
}

const money = (n?: number) => (n || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 })

export default function ReceiptConfirm(
  { target, onClose, onDone }: { target: ReceiptTarget; onClose: () => void; onDone: () => void },
) {
  const { user } = useAuth()
  const { authenticatedFetch } = useWwApi()
  const [operationId] = useState(() => crypto.randomUUID())
  const email = user?.email || ''
  const rest = Math.max(0, Math.round(((target.amount || 0) - (target.received || 0)) * 100) / 100)
  const [form, setForm] = useState({
    amount: String(rest),
    received_date: new Date().toISOString().slice(0, 10),
    settle_kind: '全额',
    reason: '', method: '电汇', note: '',
  })
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')

  async function submit() {
    if (!email) { setMsg('没取到登录账号,请重新登录'); return }
    const amt = parseFloat(form.amount)
    if (!(amt > 0)) { setMsg('回款金额必须大于 0'); return }
    if (form.settle_kind === '部分' && !form.reason.trim()) { setMsg('部分回款必须填原因'); return }
    setSaving(true)
    try {
      const d = await authenticatedFetch('/api/erp/ar/receipt', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          operation_id: operationId, invoice_no: target.invoice_no, customer: target.customer, due_amount: target.amount,
          amount: amt, received_date: form.received_date, settle_kind: form.settle_kind,
          reason: form.reason.trim(), method: form.method, note: form.note.trim(), by: email,
        }),
      }).then(r => r.json())
      if (d.success) { onDone(); onClose() } else setMsg(d.error || '登记失败')
    } catch { setMsg('网络错误') } finally { setSaving(false) }
  }

  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-[60] p-4"
      onClick={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className="bg-white rounded-xl shadow-xl w-full max-w-md p-4">
        <div className="flex items-center justify-between mb-3">
          <h3 className="font-bold text-slate-800">确认回款</h3>
          <button onClick={onClose} className="text-slate-400 hover:text-slate-600"><X className="h-4 w-4" /></button>
        </div>
        <div className="text-xs text-slate-500 mb-3">
          <span className="font-mono font-medium text-slate-700">{target.invoice_no}</span>
          {target.customer ? `　${target.customer}` : ''}
          　应收 <b className="tabular-nums text-slate-700">{money(target.amount)}</b>
          {(target.received || 0) > 0 && <>　已回 <b className="tabular-nums text-emerald-600">{money(target.received)}</b></>}
        </div>

        <div className="space-y-2.5">
          <div className="flex gap-2">
            {(['全额', '部分'] as const).map(k => (
              <button key={k}
                className={`flex-1 h-8 rounded border text-xs ${form.settle_kind === k
                  ? 'border-indigo-400 bg-indigo-50 text-indigo-700 font-medium'
                  : 'border-slate-200 text-slate-500'}`}
                onClick={() => setForm(p => ({ ...p, settle_kind: k }))}>{k}回款</button>
            ))}
          </div>
          <div>
            <label className="text-[11px] text-slate-500">本次到账金额</label>
            <Input type="number" value={form.amount} className="h-8 text-sm"
              onChange={e => setForm(p => ({ ...p, amount: e.target.value }))} />
          </div>
          <div className="flex gap-2">
            <div className="flex-1">
              <label className="text-[11px] text-slate-500">到账日期</label>
              <Input type="date" value={form.received_date} className="h-8 text-sm"
                onChange={e => setForm(p => ({ ...p, received_date: e.target.value }))} />
            </div>
            <div className="flex-1">
              <label className="text-[11px] text-slate-500">方式</label>
              <select value={form.method} className="w-full h-8 text-sm border rounded px-2"
                onChange={e => setForm(p => ({ ...p, method: e.target.value }))}>
                {['电汇', '承兑', '支票', '现金', '其他'].map(m => <option key={m}>{m}</option>)}
              </select>
            </div>
          </div>
          {form.settle_kind === '部分' && (
            <div>
              <label className="text-[11px] text-red-500">少回的原因（必填）</label>
              <Input value={form.reason} className="h-8 text-sm"
                placeholder="扣款 / 质量索赔 / 对方资金紧张 / 尾款未到期…"
                onChange={e => setForm(p => ({ ...p, reason: e.target.value }))} />
              <p className="text-[10px] text-slate-400 mt-0.5">少的钱是被扣了、被索赔了,还是对方缺钱,后续动作完全不同,不记等于没记。</p>
            </div>
          )}
          <div>
            <label className="text-[11px] text-slate-500">备注</label>
            <Input value={form.note} className="h-8 text-sm"
              onChange={e => setForm(p => ({ ...p, note: e.target.value }))} />
          </div>
        </div>

        {msg && <div className="text-xs text-red-500 mt-2">{msg}</div>}
        <div className="text-[11px] text-slate-400 mt-2">确认人:{email || '(未登录)'}</div>
        <div className="flex gap-2 mt-3">
          <Button variant="outline" className="flex-1 h-8 text-xs" onClick={onClose}>取消</Button>
          <Button className="flex-1 h-8 text-xs bg-emerald-600 hover:bg-emerald-700"
            disabled={saving} onClick={submit}>
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin mr-1" /> : null}确认到账
          </Button>
        </div>
      </div>
    </div>
  )
}
