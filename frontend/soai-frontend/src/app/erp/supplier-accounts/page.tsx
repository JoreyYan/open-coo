'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Loader2, KeyRound, Plus, RefreshCw } from 'lucide-react'
import { SITE } from '@/lib/site'

interface Acc {
  id: string
  username: string
  supplier_record_id: string
  supplier_name: string
  active: boolean
  created_at: string
  roles?: string[]
}
const ROLE_LABEL: Record<string, string> = {
  orders: '订单发货', finance: '对账付款', production: '产线数据',
}
const ROLE_CLS: Record<string, string> = {
  orders: 'bg-indigo-100 text-indigo-700',
  finance: 'bg-amber-100 text-amber-700',
  production: 'bg-cyan-100 text-cyan-700',
}
interface Supplier { record_id: string; name: string; category?: string }

export default function SupplierAccountsPage() {
  const [accounts, setAccounts] = useState<Acc[]>([])
  const [suppliers, setSuppliers] = useState<Supplier[]>([])
  const [loading, setLoading] = useState(true)
  const [toast, setToast] = useState('')

  const [newRoles, setNewRoles] = useState<string[]>(['orders', 'finance'])
  const [supRid, setSupRid] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [creating, setCreating] = useState(false)

  async function load() {
    setLoading(true)
    try {
      const [a, s] = await Promise.all([
        fetch('/api/erp/supplier-accounts/list').then(r => r.json()),
        fetch('/api/erp/outbound/suppliers').then(r => r.json()),
      ])
      if (a.success) setAccounts(a.items || [])
      if (s.success) setSuppliers(s.suppliers || [])
    } finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  function note(m: string) { setToast(m); setTimeout(() => setToast(''), 6000) }

  async function create() {
    const sup = suppliers.find(s => s.record_id === supRid)
    if (!sup) { note('❌ 请选择供应商'); return }
    if (!username.trim() || password.length < 6) { note('❌ 账号必填,密码至少6位'); return }
    setCreating(true)
    try {
      const d = await fetch('/api/erp/supplier-accounts/create', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          username: username.trim(), password,
          supplier_record_id: sup.record_id, supplier_name: sup.name,
          roles: newRoles,
        }),
      }).then(r => r.json())
      if (d.success) {
        note(`✅ 已创建 ${username} → ${sup.name}。把账号密码和门户地址 ${SITE.PUBLIC_SITE_HOST}/supplier 发给对方`)
        setUsername(''); setPassword(''); setSupRid('')
        await load()
      } else note(`❌ ${d.error}`)
    } finally { setCreating(false) }
  }

  async function reset(acc: Acc) {
    const pw = prompt(`给 ${acc.username}(${acc.supplier_name}) 设置新密码(至少6位):`)
    if (!pw) return
    const d = await fetch(`/api/erp/supplier-accounts/${acc.id}/reset`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: pw }),
    }).then(r => r.json())
    note(d.success ? `✅ ${acc.username} 密码已重置` : `❌ ${d.error}`)
  }

  async function setRoles(acc: Acc, role: string) {
    const cur = acc.roles || ['orders', 'finance']
    const next = cur.includes(role) ? cur.filter(r => r !== role) : [...cur, role]
    if (next.length === 0) { note('❌ 至少保留一个模块'); return }
    const d = await fetch(`/api/erp/supplier-accounts/${acc.id}/roles`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ roles: next }),
    }).then(r => r.json())
    note(d.success ? `✅ ${acc.username} 权限已更新` : `❌ ${d.error}`)
    if (d.success) load()
  }

  async function rename(acc: Acc) {
    const v = window.prompt('新的登录账号名（密码不变）', acc.username)
    if (!v || v.trim() === acc.username) return
    const d = await fetch(`/api/erp/supplier-accounts/${acc.id}/rename`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: v.trim() }),
    }).then(r => r.json())
    note(d.success ? `✅ 已改名为 ${d.username}` : `❌ ${d.error}`)
    if (d.success) load()
  }

  async function toggle(acc: Acc) {
    const d = await fetch(`/api/erp/supplier-accounts/${acc.id}/toggle`, { method: 'POST' })
      .then(r => r.json())
    note(d.success ? `✅ ${acc.username} 已${d.active ? '启用' : '停用'}` : `❌ ${d.error}`)
    await load()
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-4xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp/asn"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />到货预告</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <KeyRound className="h-6 w-6 text-indigo-600" /> 供应商门户账号
            </h1>
            <p className="text-sm text-slate-500">给代工厂、原厂等供应商开账号；门户地址 {SITE.PUBLIC_SITE_HOST}/supplier</p>
          </div>
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} />刷新
          </Button>
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}

        <Card className="border-none shadow-md">
          <CardHeader className="pb-2"><CardTitle className="text-base">新建账号</CardTitle></CardHeader>
          <CardContent className="grid md:grid-cols-4 gap-3 items-end">
            <div className="space-y-1">
              <Label className="text-xs">供应商</Label>
              <select className="w-full border rounded-md px-2 py-2 text-sm bg-white"
                value={supRid} onChange={e => setSupRid(e.target.value)}>
                <option value="">— 选择 —</option>
                {suppliers.map(s => <option key={s.record_id} value={s.record_id}>{s.name}</option>)}
              </select>
            </div>
            <div className="space-y-1">
              <Label className="text-xs">登录账号</Label>
              <Input value={username} onChange={e => setUsername(e.target.value)} placeholder="如 hanrun" />
            </div>
            <div className="space-y-1">
              <Label className="text-xs">初始密码(≥6位)</Label>
              <Input value={password} onChange={e => setPassword(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label className="text-xs">可见模块</Label>
              <div className="flex gap-1 h-9 items-center">
                {['orders', 'finance', 'production'].map(r => {
                  const on = newRoles.includes(r)
                  return (
                    <button key={r} type="button"
                      onClick={() => setNewRoles(prev => on ? prev.filter(x => x !== r) : [...prev, r])}
                      className={`px-2 py-1 rounded text-xs border transition ${on ? ROLE_CLS[r] + ' border-transparent' : 'bg-white text-slate-400 border-slate-200'}`}>
                      {ROLE_LABEL[r]}
                    </button>
                  )
                })}
              </div>
            </div>
            <Button onClick={create} disabled={creating} className="bg-indigo-600 hover:bg-indigo-700">
              {creating ? <Loader2 className="h-4 w-4 animate-spin" /> : <><Plus className="h-4 w-4 mr-1" />创建</>}
            </Button>
          </CardContent>
        </Card>

        <Card className="border-none shadow-md">
          <CardContent className="p-0">
            {loading ? <div className="py-10 text-center text-slate-400"><Loader2 className="h-5 w-5 mx-auto animate-spin" /></div>
              : accounts.length === 0 ? <div className="py-10 text-center text-sm text-slate-400">还没有账号</div>
              : <table className="w-full text-sm">
                  <thead><tr className="border-b bg-slate-50 text-slate-500 text-xs">
                    <th className="text-left px-4 py-2">账号</th>
                    <th className="text-left px-4 py-2">供应商</th>
                    <th className="text-left px-4 py-2">可见模块（点击切换）</th>
                    <th className="text-center px-4 py-2">状态</th>
                    <th className="w-56" />
                  </tr></thead>
                  <tbody>{accounts.map(a => (
                    <tr key={a.id} className="border-b hover:bg-slate-50/60">
                      <td className="px-4 py-2.5 font-mono">{a.username}</td>
                      <td className="px-4 py-2.5">{a.supplier_name}</td>
                      <td className="px-4 py-2.5">
                        <div className="flex gap-1">
                          {['orders', 'finance', 'production'].map(r => {
                            const on = (a.roles || ['orders', 'finance']).includes(r)
                            return (
                              <button key={r} onClick={() => setRoles(a, r)}
                                className={`px-2 py-0.5 rounded text-[10px] border transition ${on ? ROLE_CLS[r] + ' border-transparent' : 'bg-white text-slate-300 border-slate-200'}`}>
                                {ROLE_LABEL[r]}
                              </button>
                            )
                          })}
                        </div>
                      </td>
                      <td className="px-4 py-2.5 text-center">
                        <Badge className={`text-[10px] ${a.active ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-200 text-slate-500'}`}>
                          {a.active ? '启用' : '停用'}
                        </Badge>
                      </td>
                      <td className="px-4 py-2.5 text-right whitespace-nowrap">
                        <Button variant="ghost" size="sm" className="h-7 text-xs mr-1" onClick={() => rename(a)}>改名</Button>
                        <Button variant="outline" size="sm" className="h-7 text-xs mr-1" onClick={() => reset(a)}>重置密码</Button>
                        <Button variant="ghost" size="sm" className="h-7 text-xs" onClick={() => toggle(a)}>
                          {a.active ? '停用' : '启用'}
                        </Button>
                      </td>
                    </tr>
                  ))}</tbody>
                </table>}
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
