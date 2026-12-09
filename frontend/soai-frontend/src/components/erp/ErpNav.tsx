'use client'

// ERP 顶部导航。
// 原来 11 个一级分组平铺,加上角标之后一行放不下,出了横向滚动条,「项目进展」被截成「目进展」。
// 改成 7 个业务域,每个域的下拉里用小标题分区——一级少了、结构反而更清楚,
// 以后再加模块也是往区里塞,不会再撑破导航条。
// 角标向上汇总到域(红/蓝/黄各一个,最多三个),明细角标仍挂在具体菜单项上。

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { useAuth } from '@/contexts/AuthContext'
import { ChevronDown, LogOut } from 'lucide-react'
import { SITE, LOGO_TEXT } from '@/lib/site'
import { useLocale } from '@/lib/i18n'

const EN_LABELS: Record<string, string> = {
  // Groups
  '订单交付': 'Orders & Delivery',
  '生产品质': 'Production & Quality',
  '采购供应': 'Procurement & Supply',
  '仓库': 'Warehouse',
  '项目研发': 'Projects & R&D',
  '财务中心': 'Finance',
  '设置': 'Settings',
  // Sections
  '订单与出货': 'Orders & Shipping',
  '交付与计划': 'Delivery & Planning',
  '基础资料': 'Master Data',
  '测试': 'Testing',
  '生产': 'Production',
  '品质': 'Quality',
  '采购': 'Purchasing',
  '供应商': 'Suppliers',
  '研发采购': 'R&D Purchasing',
  '出入库': 'Inbound & Outbound',
  '库存': 'Inventory',
  // Items
  '订单列表': 'Sales Orders',
  '新建订单': 'New Order',
  '出货单列表（INVOICE / PL）': 'Invoices / Packing Lists',
  '新建出货单': 'New Invoice',
  '报价记录': 'Quotes',
  '新建报价': 'New Quote',
  '交付计划': 'Delivery Plan',
  '历史INV关联': 'Historical INV Link',
  '物料规划（MRP）': 'Material Planning (MRP)',
  'Forecast · 物料需求': 'Forecast · Material Demand',
  '交付就绪度': 'Delivery Readiness',
  '产品统筹': 'Product Overview',
  '客户与收货地址': 'Customers & Addresses',
  '出货主体': 'Shippers / Sellers',
  '产品型号': 'Product Models',
  '子件资料': 'Subitems',
  '产线数据': 'Line Data',
  '拉载测试': 'Load Test',
  'PD局放测试': 'PD Partial Discharge',
  'PD线上配方': 'PD Online Recipes',
  '磁芯追溯': 'Core Traceability',
  '产品参数库': 'Product Parameter Lib',
  '工位参数下发': 'Station Deploy',
  '测试数据同步': 'Test Data Sync',
  '软件下载': 'Software Downloads',
  '产线合规检查': 'Line Compliance',
  '全检': 'Full Inspection',
  'IQC来料检验': 'IQC Inspection',
  '检验标准配置': 'IQC Standards',
  '品质异常单': 'Quality Issues',
  '数据巡航': 'Quality Patrol',
  '品质目标': 'Quality Goals',
  '技术文档中心': 'Tech Docs',
  '原材料子件承认申请': 'Subitem Approval',
  '采购看板': 'Procurement Board',
  '单价列表': 'Unit Prices',
  '采购对账': 'PO Reconciliation',
  '审批中心': 'Approval Center',
  '新建请购草单': 'New Requisition',
  '采购下单': 'Create PO',
  '委外工单列表': 'Subcontract Orders',
  '开委外生成单': 'New Subcontract Order',
  '供应商列表（对账主数据）': 'Suppliers (Recon)',
  '到货预告（供应商门户）': 'ASN (Supplier Portal)',
  '供应商账号管理': 'Supplier Accounts',
  '委外对账': 'Subcontract Recon',
  '研发物料采购': 'R&D Purchases',
  '入库记录': 'Inbound Records',
  '新建入库': 'New Inbound',
  '检验后入库': 'Inbound from IQC',
  '返工返回入库': 'Rework Return Inbound',
  '出库记录': 'Outbound Records',
  '新建出库申请': 'New Outbound',
  '实时库存': 'Current Inventory',
  '不良品库存': 'NG Inventory',
  '库存历史回溯': 'Inventory Analysis',
  '项目管理': 'Projects',
  'COO 任务看板': 'COO Task Board',
  '大飞周会主持台': 'Weekly Meeting Host',
  '系统物料列表': 'Material List',
  '研发进度': 'R&D Progress',
  '成品料号申请': 'Product Code Request',
  'BOM绑定': 'BOM Binding',
  'BOM列表': 'BOM List',
  '财务总览': 'Finance Overview',
  '往来对账 · 应收（客户）': 'AR Recon (Customers)',
  '往来对账 · 应付（供应商）': 'AP Recon (Suppliers)',
  '出货单（INVOICE / PL）': 'Invoices / PL',
  '供应商列表（账期主数据）': 'Suppliers (Terms)',
  '权限管理': 'Roles & Permissions',
  'AI 私聊回执': 'AI DM Receipts',
  // Badges & controls
  '待检验 + 新异常': 'Pending IQC + Open Issues',
  '处理中 + 待签核': 'In Progress + Pending Patrol',
  '待审批草单 + 待处理到货预告': 'Pending PO Drafts + ASNs',
  '在途采购单': 'Open POs',
  '未回复交期': 'No ETA Reply',
  'IQC已完成待入库': 'IQC Done · Pending Inbound',
  '待检验': 'Pending IQC',
  '开启': 'Open',
  '处理中': 'In Progress',
  '待签核的巡航报告': 'Pending Patrol Reports',
  '待审批草单': 'Pending PO Drafts',
  '待处理到货预告': 'Pending ASNs',
  '退出登录': 'Sign out',
  '登出': 'Sign out',
}

interface NavItem { label: string; href: string }
interface NavSection { title?: string; items: NavItem[] }
interface NavGroup { label: string; sections: NavSection[] }

const GROUPS: NavGroup[] = [
  {
    label: '订单交付',
    sections: [
      {
        title: '订单与出货',
        items: [
          { label: '订单列表', href: '/erp/orders' },
          { label: '新建订单', href: '/erp/orders/new' },
          { label: '出货单列表（INVOICE / PL）', href: '/erp/invoice' },
          { label: '新建出货单', href: '/erp/invoice/new' },
          { label: '报价记录', href: '/erp/quotes' },
          { label: '新建报价', href: '/erp/quotes/new' },
        ],
      },
      {
        title: '交付与计划',
        items: [
          { label: '交付计划', href: '/erp/delivery' },
          { label: '历史INV关联', href: '/erp/delivery/reconcile-inv' },
          { label: '物料规划（MRP）', href: '/erp/delivery/planning' },
          { label: 'Forecast · 物料需求', href: '/erp/delivery/forecast' },
          { label: '交付就绪度', href: '/erp/delivery/readiness' },
          { label: '产品统筹', href: '/erp/product-overview' },
        ],
      },
      {
        title: '基础资料',
        items: [
          { label: '客户与收货地址', href: '/erp/customers' },
          { label: '出货主体', href: '/erp/sellers' },
          { label: '产品型号', href: '/erp/products' },
          { label: '子件资料', href: '/erp/subitems' },
        ],
      },
    ],
  },
  {
    label: '生产品质',
    sections: [
      {
        title: '测试',
        items: [
          { label: '产线数据', href: '/erp/production' },
          { label: '拉载测试', href: '/erp/loadtest' },
          { label: 'PD局放测试', href: '/erp/pdtest' },
            { label: 'PD线上配方', href: '/erp/pdtest/recipes' },
          { label: '磁芯追溯', href: '/erp/core-trace' },
          { label: '产品参数库', href: '/erp/products-lib' },
          { label: '工位参数下发', href: '/erp/deploy' },
          { label: '测试数据同步', href: '/erp/test-sync' },
          { label: '软件下载', href: '/erp/software' },
          { label: '产线合规检查', href: '/erp/compliance' },
        ],
      },
      {
        title: '生产',
        items: [{ label: '全检', href: '/erp/full-inspections' }],
      },
      {
        title: '品质',
        items: [
          { label: 'IQC来料检验', href: '/erp/iqc' },
          { label: '检验标准配置', href: '/erp/iqc/standards' },
          { label: '品质异常单', href: '/erp/quality-issues' },
          { label: '数据巡航', href: '/erp/quality-patrol' },
          { label: '品质目标', href: '/erp/quality-goals' },
          { label: '技术文档中心', href: '/erp/tech-docs' },
          { label: '原材料子件承认申请', href: '/erp/subitem-apply' },
        ],
      },
    ],
  },
  {
    label: '采购供应',
    sections: [
      {
        title: '采购',
        items: [
          { label: '采购看板', href: '/erp/procurement/dashboard' },
            { label: '单价列表', href: '/erp/procurement/prices' },
          { label: '采购对账', href: '/erp/procurement/reconciliation' },
          { label: '审批中心', href: '/erp/procurement/review' },
          { label: '新建请购草单', href: '/erp/procurement/requisition' },
          { label: '采购下单', href: '/erp/procurement/po-new' },
          { label: '委外工单列表', href: '/erp/procurement/ww-orders' },
          { label: '开委外生成单', href: '/erp/procurement/ww-new' },
          // 「申请采购」嵌的是飞书采购表单,已停止接收,且提交只写飞书不进 ERP 流程,
          // 会变成拿不到单号也上不了看板的孤儿单。要恢复把这行注释去掉即可。
          // { label: '申请采购', href: '/erp/procurement/apply' },
        ],
      },
      {
        title: '供应商',
        items: [
          { label: '供应商列表（对账主数据）', href: '/erp/suppliers' },
          { label: '到货预告（供应商门户）', href: '/erp/asn' },
          { label: '供应商账号管理', href: '/erp/supplier-accounts' },
          { label: '委外对账', href: '/erp/subcontract' },
        ],
      },
      {
        title: '研发采购',
        items: [
          { label: '研发物料采购', href: '/erp/rd-purchase' },
        ],
      },
    ],
  },
  {
    label: '仓库',
    sections: [
      {
        title: '出入库',
        items: [
          { label: '入库记录', href: '/erp/inbound' },
          { label: '新建入库', href: '/erp/inbound/apply' },
          { label: '检验后入库', href: '/erp/inbound/from-iqc' },
          { label: '返工返回入库', href: '/erp/inbound/rework-return' },
          { label: '出库记录', href: '/erp/outbound' },
          { label: '新建出库申请', href: '/erp/outbound/apply' },
        ],
      },
      {
        title: '库存',
        items: [
          { label: '实时库存', href: '/erp/inventory/current' },
          { label: '不良品库存', href: '/erp/inventory/ng' },
          { label: '库存历史回溯', href: '/erp/inventory/analysis' },
        ],
      },
    ],
  },
  {
    label: '项目研发',
    sections: [
      {
        items: [
          { label: '项目管理', href: '/erp/project' },
          { label: 'COO 任务看板', href: '/erp/coo/tasks' },
          { label: '大飞周会主持台', href: '/erp/coo/meeting-host' },
          { label: '系统物料列表', href: '/erp/material-list' },
          { label: '研发进度', href: '/erp/rd-progress' },
          { label: '成品料号申请', href: '/erp/material/apply' },
          { label: '原材料子件承认申请', href: '/erp/subitem-apply' },
          { label: 'BOM绑定', href: '/erp/bom-binding' },
          { label: 'BOM列表', href: '/erp/bom-list' },
        ],
      },
    ],
  },
  {
    label: '财务中心',
    sections: [
      {
        items: [
          { label: '财务总览', href: '/erp/finance' },
          { label: '往来对账 · 应收（客户）', href: '/erp/recon?tab=ar' },
          { label: '往来对账 · 应付（供应商）', href: '/erp/recon' },
          { label: '委外对账', href: '/erp/subcontract' },
          { label: '出货单（INVOICE / PL）', href: '/erp/invoice' },
          { label: '供应商列表（账期主数据）', href: '/erp/suppliers' },
        ],
      },
    ],
  },
  {
    label: '设置',
    sections: [
      { items: [{ label: '权限管理', href: '/erp/admin/roles' },
                // 页面本身只对管理员开放(API 返回 403 → 页面显示「仅管理员可见」)。
                // GROUPS 是没有角色感知的静态常量,这里刻意不改成角色感知的 —— 那要新机制,
                // 而权限本来就该由接口兜,不该由菜单藏。
                { label: 'AI 私聊回执', href: '/erp/coo' }] },
    ],
  },
]

const itemsOf = (g: NavGroup) => g.sections.flatMap(s => s.items)

/** 当前路径属于哪个分组:全局取最长前缀匹配(避免 /erp/delivery 和 /erp/delivery/planning 抢) */
function activeGroupLabel(pathname: string): string {
  let best = ''
  let bestLen = -1
  for (const g of GROUPS) {
    for (const it of itemsOf(g)) {
      const href = it.href.split('?')[0]
      if ((pathname === href || pathname.startsWith(href + '/')) && href.length > bestLen) {
        best = g.label; bestLen = href.length
      }
    }
  }
  return best
}

export default function ErpNav() {
  const pathname = usePathname() || ''
  const { user, signOut } = useAuth()
  const [locale, setLocale] = useLocale()
  const tr = (s: string) => (locale === 'en' ? EN_LABELS[s] || s : s)
  const [open, setOpen] = useState<string | null>(null)
  const [menuPos, setMenuPos] = useState({ left: 0, top: 48 })
  const barRef = useRef<HTMLDivElement>(null)
  // 待处理到货预告数(供应商门户申报,未收货)
  const [asnCount, setAsnCount] = useState(0)
  const [iqcCount, setIqcCount] = useState(0)
  // 已完成IQC待入库数(IQC做完后提示仓管去入库)
  const [iqcDoneCount, setIqcDoneCount] = useState(0)
  // 在途采购单数(蓝)+未回复交期数(黄)
  const [poLive, setPoLive] = useState(0)
  const [poNoDue, setPoNoDue] = useState(0)
  // 待审批草单数(红)
  const [poApprove, setPoApprove] = useState(0)
  // 品质异常:开启(新问题,红) / 处理中(黄)
  const [qiOpen, setQiOpen] = useState(0)
  const [qiProc, setQiProc] = useState(0)
  // 数据巡航:待签核报告数(红=含警报,黄=无警报)
  const [patrolPending, setPatrolPending] = useState(0)
  const [patrolAlerts, setPatrolAlerts] = useState(0)

  useEffect(() => {
    const load = () => {
      fetch('/api/erp/asn/pending-count').then(r => r.json())
        .then(d => setAsnCount(d.count || 0)).catch(() => {})
      fetch('/api/erp/iqc/pending-count').then(r => r.json())
        .then(d => setIqcCount(d.count || 0)).catch(() => {})
      fetch('/api/erp/iqc/done-count').then(r => r.json())
        .then(d => setIqcDoneCount(d.count || 0)).catch(() => {})
      fetch('/api/erp/procurement/live-count').then(r => r.json())
        .then(d => { setPoLive(d.live || 0); setPoNoDue(d.no_due || 0) }).catch(() => {})
      fetch('/api/erp/podraft/pending-count').then(r => r.json())
        .then(d => setPoApprove(d.count || 0)).catch(() => {})
      fetch('/api/erp/quality-issues/open-count').then(r => r.json())
        .then(d => { setQiOpen(d.open || 0); setQiProc(d.processing || 0) }).catch(() => {})
      fetch('/api/erp/quality-patrol/pending-count').then(r => r.json())
        .then(d => { setPatrolPending(d.count || 0); setPatrolAlerts(d.alerts || 0) }).catch(() => {})
      // 进销存影子账每日对账:今天没跑过就顺带触发(后台执行,不等待)
      fetch('/api/erp/inv/daily-check').catch(() => {})
    }
    load()
    const t = setInterval(load, 5 * 60 * 1000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => { setOpen(null) }, [pathname])
  useEffect(() => {
    function onDown(e: MouseEvent) {
      if (barRef.current && !barRef.current.contains(e.target as Node)) setOpen(null)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [])

  function toggle(label: string, e: React.MouseEvent<HTMLButtonElement>) {
    if (open === label) { setOpen(null); return }
    const r = e.currentTarget.getBoundingClientRect()
    // 下拉用 fixed 浮层,躲开 nav 的裁剪;分区多的组要宽一些,向左躲开右边界
    const columns = GROUPS.find(g => g.label === label)?.sections.length || 1
    setMenuPos({ left: Math.max(0, Math.min(r.left, window.innerWidth - columns * 210)), top: r.bottom })
    setOpen(label)
  }

  // 域级角标:红(要处理)/蓝(在途)/黄(等回复或处理中)
  const groupBadges: Record<string, { n: number; cls: string; title: string }[]> = {
    '生产品质': [
      { n: iqcCount + qiOpen, cls: 'bg-red-500', title: '待检验 + 新异常' },
      { n: qiProc + patrolPending, cls: 'bg-amber-500', title: '处理中 + 待签核' },
    ],
    '采购供应': [
      { n: poApprove + asnCount, cls: 'bg-red-500', title: '待审批草单 + 待处理到货预告' },
      { n: poLive, cls: 'bg-blue-500', title: '在途采购单' },
      { n: poNoDue, cls: 'bg-amber-500', title: '未回复交期' },
    ],
    '仓库': [{ n: iqcDoneCount, cls: 'bg-red-500', title: 'IQC已完成待入库' }],
  }

  const Badge = ({ n, cls, title }: { n: number; cls: string; title: string }) =>
    n > 0 ? (
      <span title={tr(title)}
        className={`min-w-[18px] h-[18px] px-1 rounded-full ${cls} text-white text-[10px] font-bold flex items-center justify-center`}>
        {n > 99 ? '99+' : n}
      </span>
    ) : null

  // 菜单项上的明细角标
  function itemBadges(href: string) {
    const b: { n: number; cls: string; title: string }[] = []
    if (href === '/erp/iqc') b.push({ n: iqcCount, cls: 'bg-red-500', title: '待检验' })
    if (href === '/erp/quality-issues') {
      b.push({ n: qiOpen, cls: 'bg-red-500', title: '开启' })
      b.push({ n: qiProc, cls: 'bg-amber-500', title: '处理中' })
    }
    if (href === '/erp/quality-patrol')
      b.push({ n: patrolPending, cls: patrolAlerts > 0 ? 'bg-red-500' : 'bg-amber-500', title: '待签核的巡航报告' })
    if (href === '/erp/procurement/dashboard') {
      b.push({ n: poLive, cls: 'bg-blue-500', title: '在途采购单' })
      b.push({ n: poNoDue, cls: 'bg-amber-500', title: '未回复交期' })
    }
    if (href === '/erp/procurement/review') b.push({ n: poApprove, cls: 'bg-red-500', title: '待审批草单' })
    if (href === '/erp/asn') b.push({ n: asnCount, cls: 'bg-red-500', title: '待处理到货预告' })
    if (href === '/erp/inbound/from-iqc') b.push({ n: iqcDoneCount, cls: 'bg-red-500', title: 'IQC已完成待入库' })
    return b
  }

  const active = activeGroupLabel(pathname)
  const email = user?.email || ''
  const openGroup = GROUPS.find(g => g.label === open)
  // 下拉里高亮最长匹配那一项(否则 /erp/inbound 是所有入库子页的前缀,「入库记录」会一直亮)
  const bestHref = openGroup
    ? itemsOf(openGroup).reduce((best, x) => {
        const h = x.href.split('?')[0]
        return (pathname === h || pathname.startsWith(h + '/')) && h.length > best.length ? h : best
      }, '')
    : ''

  return (
    <div ref={barRef} className="sticky top-0 z-40 bg-white border-b border-slate-200 shadow-sm">
      <div className="max-w-[1400px] mx-auto px-4 flex items-center gap-1 h-12">
        <Link href="/erp" className="flex items-center gap-2 mr-3 shrink-0">
          <span className="w-7 h-7 rounded-lg bg-gradient-to-br from-blue-600 to-violet-600 text-white text-xs font-bold flex items-center justify-center">{LOGO_TEXT}</span>
          <span className="font-bold text-slate-900 text-sm hidden lg:inline">{SITE.COMPANY_SHORT} ERP</span>
        </Link>

        <nav className="flex items-center gap-0.5 flex-1 h-full min-w-0">
          {GROUPS.map(g => {
            const isOpen = open === g.label
            const isActive = active === g.label
            return (
              <button key={g.label}
                onClick={e => toggle(g.label, e)}
                className={`h-full px-2.5 text-sm flex items-center gap-1 border-b-2 transition-colors whitespace-nowrap shrink-0
                  ${isActive ? 'border-blue-600 text-blue-700 font-medium' : 'border-transparent text-slate-600 hover:text-slate-900'}`}>
                {tr(g.label)}
                {(groupBadges[g.label] || []).map((b, i) => <Badge key={i} {...b} />)}
                <ChevronDown className={`h-3.5 w-3.5 transition-transform ${isOpen ? 'rotate-180' : ''}`} />
              </button>
            )
          })}
        </nav>

        {openGroup && (
          <div className="fixed max-w-[100vw] overflow-x-auto bg-white border border-slate-200 rounded-b-lg shadow-lg py-2 z-50 flex gap-1"
            style={{ left: menuPos.left, top: menuPos.top }}>
            {openGroup.sections.map((sec, si) => (
              <div key={si} className="min-w-[200px]">
                {sec.title && (
                  <div className="px-4 pt-1 pb-1 text-[11px] font-medium text-slate-400 tracking-wide">{tr(sec.title)}</div>
                )}
                {sec.items.map(it => {
                  const h = it.href.split('?')[0]
                  const cur = h === bestHref && bestHref !== ''
                  return (
                    <Link key={it.href} href={it.href}
                      className={`px-4 py-1.5 text-sm whitespace-nowrap flex items-center gap-1.5
                        ${cur ? 'bg-blue-50 text-blue-700 font-medium' : 'text-slate-700 hover:bg-slate-50'}`}>
                      {tr(it.label)}
                      {itemBadges(it.href).map((b, i) => <Badge key={i} {...b} />)}
                    </Link>
                  )
                })}
              </div>
            ))}
          </div>
        )}

        <div className="flex items-center gap-2 shrink-0 ml-2">
          <button
            type="button"
            onClick={() => setLocale(locale === 'zh' ? 'en' : 'zh')}
            title={locale === 'zh' ? 'Switch to English' : '切换为中文'}
            className="text-xs font-medium text-slate-500 hover:text-slate-900 px-1.5 py-1 rounded hover:bg-slate-100"
          >
            {locale === 'zh' ? 'EN' : '中文'}
          </button>
          <span className="text-xs text-slate-500 hidden xl:inline">{email}</span>
          <span className="w-7 h-7 rounded-full bg-slate-200 text-slate-600 text-xs font-medium flex items-center justify-center uppercase"
            title={email}>
            {email ? email[0] : '?'}
          </span>
          <button
            onClick={async () => { await signOut(); window.location.href = '/login' }}
            className="flex items-center gap-1 text-xs text-slate-400 hover:text-red-600 px-1.5 py-1 rounded hover:bg-red-50"
            title={tr('退出登录')}>
            <LogOut className="h-3.5 w-3.5" />
            <span className="hidden xl:inline">{tr('登出')}</span>
          </button>
        </div>
      </div>
    </div>
  )
}
