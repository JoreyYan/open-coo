'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ArrowLeft, Loader2, ShieldCheck, Plus } from 'lucide-react'

interface Person { name: string; email: string }

// 顺序和说明由服务端下发(RoleApi 的 order/desc),这里只是"服务端还没答话"时的兜底;
// 配色仍然写死在前端(纯样式,后端不该管)。以前把角色清单整个写死在这里,后端加了
// project / finance 之后页面上根本不出现,管理员连人都加不了。
const ROLE_ORDER_FALLBACK = ['admin', 'project', 'procurement', 'quality', 'rnd', 'subitem_admin', 'master_data', 'finance']
const ROLE_DESC_FALLBACK: Record<string, string> = {
  admin: '能进这个页面、增删所有角色成员',
  project: '立项审批(新料号开不开;名单为空=只有 admin 能批)',
  procurement: '采购单审批权(名单为空=门禁未启用,所有人可批)',
  quality: '量产子件承认审批',
  rnd: '研发子件承认审批(研发物料采购的闸门)',
  subitem_admin: '删除待审子件、给已批准子件补充资料(权限管理员默认也有)',
  master_data: '在 ERP 里新建、修改、停用主数据(名单为空=只有权限管理员;新建子件仍走审批)',
  finance: 'AI 助手可见金额/客户/财务数据(名单为空=谁都不是)',
}
const ROLE_CLS: Record<string, string> = {
  admin: 'border-red-200 bg-red-50/40', procurement: 'border-amber-200 bg-amber-50/40',
  quality: 'border-emerald-200 bg-emerald-50/40', rnd: 'border-violet-200 bg-violet-50/40',
  subitem_admin: 'border-cyan-200 bg-cyan-50/40', finance: 'border-orange-200 bg-orange-50/40',
  project: 'border-fuchsia-200 bg-fuchsia-50/40', master_data: 'border-teal-200 bg-teal-50/40',
}

function myEmail(): string {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').email || '' } catch { return '' }
}

function NameRow({ email, initial, onSave }: { email: string; initial: string; onSave: (nm: string) => Promise<void> }) {
  const [v, setV] = useState(initial)
  const [saving, setSaving] = useState(false)
  return (
    <div className="flex items-center gap-2">
      <span className="font-mono text-xs text-slate-500 w-64 truncate" title={email}>{email}</span>
      <Input value={v} onChange={e => setV(e.target.value)} placeholder="姓名" className="h-7 text-sm flex-1" />
      {v !== initial && (
        <Button size="sm" className="h-7 text-xs" disabled={saving}
          onClick={async () => { setSaving(true); try { await onSave(v.trim()) } finally { setSaving(false) } }}>
          {saving ? <Loader2 className="h-3 w-3 animate-spin" /> : '保存'}
        </Button>
      )}
    </div>
  )
}

export default function RolesAdminPage() {
  const [email, setEmail] = useState('')
  const [roles, setRoles] = useState<Record<string, string[]>>({})
  const [labels, setLabels] = useState<Record<string, string>>({})
  const [order, setOrder] = useState<string[]>(ROLE_ORDER_FALLBACK)
  const [desc, setDesc] = useState<Record<string, string>>(ROLE_DESC_FALLBACK)
  const [isAdmin, setIsAdmin] = useState<boolean | null>(null)
  const [people, setPeople] = useState<Person[]>([])
  const [dirErr, setDirErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState('')
  const [toast, setToast] = useState('')
  const [pick, setPick] = useState<Record<string, string>>({})   // role → 选中/输入的邮箱

  function say(m: string) { setToast(m); setTimeout(() => setToast(''), 6000) }

  useEffect(() => {
    const me = myEmail()
    setEmail(me)
    Promise.all([
      fetch(`/api/erp/roles?me=${encodeURIComponent(me)}`).then(r => r.json()),
      fetch('/api/erp/roles/directory').then(r => r.json()).catch(() => ({ success: false, error: '网络错误' })),
    ]).then(([r1, r2]) => {
      if (r1.success) {
        setRoles(r1.roles || {}); setLabels(r1.labels || {}); setIsAdmin(!!r1.is_admin)
        if (Array.isArray(r1.order) && r1.order.length) setOrder(r1.order)
        if (r1.desc) setDesc(d => ({ ...d, ...r1.desc }))
      }
      if (r2.success) setPeople((r2.people || []).filter((p: Person) => p.email))
      else setDirErr(r2.error || '')
    }).finally(() => setLoading(false))
  }, [])

  const nameOf = (em: string) => people.find(p => p.email === em)?.name || ''

  async function change(action: 'add' | 'remove', role: string, target: string) {
    if (!target || !target.includes('@')) { say('❌ 请选择人员或输入邮箱'); return }
    setBusy(role + target)
    try {
      const d = await fetch(`/api/erp/roles/${action}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role, email: target, by: email }),
      }).then(r => r.json())
      if (d.success) { setRoles(d.roles || {}); setPick(p => ({ ...p, [role]: '' })); say(action === 'add' ? `✅ 已添加 ${target}` : `已移除 ${target}`) }
      else say(`❌ ${d.error}`)
    } finally { setBusy('') }
  }

  // 已知顺序在前,服务端多出来的角色接在后面 —— 以后加角色不用再改这个文件。
  // 用 order(服务端下发,已含兜底),不是常量:后端加了角色而前端没重新发版时,
  // 它照样会出现在页面上。
  const roleKeys = [...order, ...Object.keys(roles).filter(r => !order.includes(r))]

  if (loading) return <div className="min-h-screen bg-slate-50 flex items-center justify-center"><Loader2 className="h-8 w-8 animate-spin text-slate-400" /></div>

  if (isAdmin === false) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center">
        <div className="text-center">
          <ShieldCheck className="h-12 w-12 text-slate-300 mx-auto mb-3" />
          <p className="text-slate-600 font-medium">仅权限管理员可访问</p>
          <p className="text-sm text-slate-400 mt-1">当前账号 {email || '(未登录)'} 不在 admin 名单</p>
          <Link href="/erp"><Button variant="outline" size="sm" className="mt-4">返回 ERP</Button></Link>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50 py-6 px-4">
      <div className="max-w-3xl mx-auto space-y-4">
        <div className="flex items-center gap-3">
          <Link href="/erp"><Button variant="ghost" size="sm" className="gap-1"><ArrowLeft className="h-4 w-4" />返回 ERP</Button></Link>
          <div className="flex-1">
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2"><ShieldCheck className="h-6 w-6 text-red-600" />权限管理</h1>
            <p className="text-sm text-slate-500">角色成员维护 · 改动即时生效 · 仅 admin 可见</p>
          </div>
        </div>

        {toast && <div className="p-3 bg-slate-800 text-white rounded-md text-sm">{toast}</div>}
        {dirErr && (
          <div className="p-2.5 text-xs rounded-md bg-amber-50 border border-amber-200 text-amber-700">
            ⚠ 飞书通讯录未接通({dirErr.slice(0, 120)}) — 选人下拉不可用,可手输邮箱。给应用开通「通讯录·以应用身份读取通讯录」权限后自动恢复。
          </div>
        )}

        {roleKeys.map(role => (
          // 认不出的角色也要给个中性配色 —— ROLE_CLS 漏一个角色就是 undefined 拼进 className,
          // 卡片会直接丢边框。后端加角色不该让前端出现"半个卡片"。
          <div key={role} className={`bg-white rounded-xl shadow-sm border ${ROLE_CLS[role] || 'border-slate-200'} p-4`}>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-slate-800">{labels[role] || role}</span>
              <span className="text-[11px] text-slate-400">{desc[role]}</span>
              <span className="ml-auto text-xs text-slate-400">{(roles[role] || []).length} 人</span>
            </div>
            <div className="flex flex-wrap gap-1.5 mt-2.5">
              {(roles[role] || []).map(em => (
                <span key={em} className="text-xs px-2 py-1 rounded-full bg-white border border-slate-200 inline-flex items-center gap-1.5">
                  {nameOf(em) && <b className="text-slate-700">{nameOf(em)}</b>}
                  <span className="text-slate-500">{em}</span>
                  <button onClick={() => change('remove', role, em)}
                    disabled={busy === role + em}
                    className="text-slate-300 hover:text-red-500">×</button>
                </span>
              ))}
              {(roles[role] || []).length === 0 && <span className="text-xs text-slate-300">空(见角色说明的默认行为)</span>}
            </div>
            <div className="flex gap-2 mt-3">
              {people.length > 0 ? (
                <select
                  value={pick[role] || ''}
                  onChange={e => setPick(p => ({ ...p, [role]: e.target.value }))}
                  className="h-8 flex-1 rounded-md border border-slate-200 px-2 text-sm bg-white">
                  <option value="">— 从飞书通讯录选人 —</option>
                  {people.filter(p => !(roles[role] || []).includes(p.email)).map(p => (
                    <option key={p.email} value={p.email}>{p.name}（{p.email}）</option>
                  ))}
                </select>
              ) : (
                <Input value={pick[role] || ''} placeholder="输入邮箱"
                  onChange={e => setPick(p => ({ ...p, [role]: e.target.value }))}
                  className="h-8 flex-1 text-sm" />
              )}
              <Button size="sm" className="h-8 gap-1 bg-slate-800 hover:bg-slate-700"
                disabled={!!busy} onClick={() => change('add', role, (pick[role] || '').trim().toLowerCase())}>
                <Plus className="h-3.5 w-3.5" />添加
              </Button>
            </div>
          </div>
        ))}

        {/* 邮箱→姓名映射 */}
        <div className="bg-white rounded-xl shadow-sm border border-slate-200 p-4">
          <div className="flex items-center gap-2">
            <span className="font-semibold text-slate-800">姓名映射</span>
            <span className="text-[11px] text-slate-400">邮箱是关联键,姓名用于审批人/请购人等处展示;飞书通讯录接通后自动同步,这里可手工补</span>
          </div>
          <div className="space-y-1.5 mt-3 max-h-80 overflow-y-auto pr-1">
            {people.map(p => (
              <NameRow key={p.email} email={p.email} initial={p.name !== p.email.split('@')[0] ? p.name : ''}
                onSave={async (nm) => {
                  const d = await fetch('/api/erp/roles/set-name', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ email: p.email, name: nm, by: email }),
                  }).then(r => r.json())
                  if (d.success) { setPeople(ps => ps.map(x => x.email === p.email ? { ...x, name: nm || x.email.split('@')[0] } : x)); say(`✅ ${p.email} → ${nm || '(清除)'}`) }
                  else say(`❌ ${d.error}`)
                }} />
            ))}
          </div>
        </div>

        <p className="text-[11px] text-slate-400">
          说明:名单存在 Supabase role_member 表;第一次改动会把当前生效的默认名单固化进表。
          子件审批(品质/研发)、采购审批、本页访问权都实时读这里。
        </p>
      </div>
    </div>
  )
}
