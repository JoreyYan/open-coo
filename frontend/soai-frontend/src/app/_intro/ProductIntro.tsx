import Link from 'next/link'
import { SITE } from '@/lib/site'

// 演示站首页:产品介绍。只在 DEMO_MODE 下渲染(见 ../page.tsx)。默认英文,?lang=zh 看中文。
// 飞书场景页由假后端提供:线上是 open-coo-demo-api 的 /feishu,本机是 127.0.0.1:6001/feishu。
const REPO = 'https://github.com/JoreyYan/open-coo'
const API = (SITE.API_BASE_URL || '').replace(/\/+$/, '')
// 英文页链到英文版场景(?lang=en),动图也用 -en 那份;中文页保持原样。
const scene = (lang: IntroLang, s?: string) => {
  const q = [s && `scene=${s}`, lang === 'en' && 'lang=en'].filter(Boolean).join('&')
  return `${API}/feishu${q ? `?${q}` : ''}`
}
const gif = (lang: IntroLang, name: string) => `/intro/feishu-${name}${lang === 'en' ? '-en' : ''}.gif`

const FONT = { fontFamily: 'var(--font-inter), var(--font-noto-sc), system-ui, sans-serif' }

// 演示站配置里的 INTRO_*:起算日是公开的;联系邮箱和公司官网公开版留空,只在在线演示部署时填。
const INTRO = SITE as unknown as {
  INTRO_SINCE?: string
  INTRO_CONTACT_EMAIL?: string
  INTRO_COMPANY_NAME?: string
  INTRO_COMPANY_URL?: string
}
const SINCE = INTRO.INTRO_SINCE || ''
const EMAIL = INTRO.INTRO_CONTACT_EMAIL || ''
const WEBSITE = INTRO.INTRO_COMPANY_URL || ''
const host = (u: string) => u.replace(/^https?:\/\//, '').replace(/\/+$/, '')
const COMPANY = INTRO.INTRO_COMPANY_NAME || host(WEBSITE)

/** 起算日(北京时间零点)到现在过了几整天;起算日没配或写错返回 null */
function daysSince(iso: string): number | null {
  const start = Date.parse(`${iso}T00:00:00+08:00`)
  if (!iso || Number.isNaN(start)) return null
  return Math.max(0, Math.floor((Date.now() - start) / 86_400_000))
}

export type IntroLang = 'en' | 'zh'

const ZH = {
  nav: { run: '看它统筹', erp: 'ERP 演示', story: '文章', other: 'English', otherHref: '/', site: '官网' },
  badge: {
    tag: '开源',
    text: 'YC 中国 23 届被投企业 · 细分制造业 · 公司每天在跑的系统',
    textDays: (n: number) => `YC 中国 23 届被投企业 · 细分制造业 · 已在我们公司运行 ${n} 天`,
  },
  since: (y: number, m: number, d: number) => `${y} 年 ${m} 月 ${d} 日`,
  runningStat: (n: number, since: string) => ({ k: `${n} 天`, v: `已在我们公司每天运行，${since}上岗至今` }),
  contact: {
    eyebrow: '联系我们',
    title: '想让 AI 这样接管你的公司？',
    d: '或者只是想交流一下做法，欢迎写信。',
    site: '公司官网',
    builtBy: (name: string) => `由 ${name} 打造，公司每天在用`,
  },
  h1a: '让 AI 接管公司，',
  h1b: '全员向 AI 汇报。',
  sub: '飞书 + AI COO + ERP + 邮件。AI 掌握公司 90% 以上的上下文，由它来统筹每一天：盘点在办的事、约会开会、在群里拍板、做 DFMEA、盯产线，还会自己改 ERP。',
  subSmall: 'Let AI run the company. Everyone reports to the AI COO.',
  cta: { run: '▶ 看它统筹一天', erp: '进入 ERP 演示', code: '看源码 →' },
  note: `不用登录。数据全是虚构公司「${SITE.COMPANY_SHORT || '示例磁电'}」的。`,
  heroLabel: '飞书 · 它统筹公司的一天（仿制界面，虚构数据）',
  heroAlt: '每小时盘点发现卡住的事，它主动约会、群里讨论、会议纪要落成 ERP 任务、出 DFMEA 初稿、给老板发简报',
  stats: [
    { k: '3 个月', v: 'AI COO「张大飞」接管公司至今' },
    { k: '90%+', v: '公司的上下文在它手里：飞书群、会议、文档、邮件、ERP' },
    { k: '每天 08:30', v: '给每个人私聊一条「你名下的事」' },
    { k: '14 个', v: '它自己写、自己合并的改动（12 月 5 日至 10 日），探活没过的自动回滚' },
  ],
  runs: {
    eyebrow: '主动统筹',
    title: '不是等人来问，是它在统筹整个公司',
    sub: '大家在飞书群、会议、私聊和 ERP 里向它汇报。它每天主动推着事情走，到点追，追不动就换办法。',
    items: [
      { icon: '🕐', t: '每小时盘点', d: '把全公司在办的事过一遍。一张采购单催了 3 轮没进展，它换办法推，不再干等。' },
      { icon: '📅', t: '主动约会、进会', d: '查大家的忙闲，在飞书日历上约会，把要定的事和会前材料发到群里；进会实时转写，边听边拿 ERP 核对数字。' },
      { icon: '📝', t: '纪要变成活', d: '每条决定落成 ERP 任务，有负责人、有截止日期，读回回执；到点它来追。' },
      { icon: '💬', t: '群里讨论、私聊派活', d: '在哪儿被问就在哪儿答。供应商一句「周五修好」，它引用原话记下，并指出口头说法不能当交期。' },
      { icon: '🧪', t: '做专业活', d: '研发让它出 DFMEA：从 ERP 拿这个产品的全量资料包出初稿，借用的评分逐项标明是借用的。' },
      { icon: '📮', t: '给老板发简报', d: '自己拍板推进了哪些事、哪些要老板定，分开列。老板回一句话，它逐条去办，回执落账。' },
    ],
    link: '看这一段自动播放 →',
  },
  ctx: {
    eyebrow: '它凭什么能接管',
    title: '公司 90% 以上的上下文，都在它手里',
    sub: 'AI 很难接管一个人的上下文，但能接管一个组织的。制造业离不开 ERP，飞书里是人和人的沟通，邮件里是和外面的往来，三块拼起来，就是一家公司。',
    items: [
      { t: '飞书群', d: '各群消息收进台账，接着自己问过的话继续聊' },
      { t: '会议', d: '它约会、进会、转写、写纪要' },
      { t: '飞书文档和表格', d: '整篇读取，也能新建和写入' },
      { t: '每个人的汇报', d: '同事在飞书里向它汇报；工程师在 AI 编程工具里通过 MCP 汇报' },
      { t: '业务邮箱', d: '读来信，起草回复' },
      { t: 'ERP', d: '订单、交付、采购、库存、品质、产线测试、研发、财务对账' },
    ],
    foot1: '它不编数字。',
    foot2: '事实归 ERP，判断归助手。',
    foot3: '要改 ERP 里的东西，它先准备好操作，人点确认，再读回执。',
  },
  up: {
    eyebrow: '自主升级',
    title: '它自己盯产线，自己改 ERP，也改它自己',
    sub: '12 月 5 日到 10 日，它自己写、自己合并了 14 个改动：7 个改 ERP，6 个改它自己，1 个两边一起改。其中 4 个上线后健康检查没过，7 到 8 分钟内自动回滚，没有人需要出手。',
    steps: [
      '实时数据流盯着测试工位、拉载、局放、来料和出入库，发现不该发生的事',
      '先回头核对原始记录，把序列号和数据摆出来，@ 到负责人',
      '如果暴露出 ERP 自己有盲区：在隔离沙盒里写改进，过安全门禁，开 PR',
      '发到全员群公示 5 分钟，有人回一句「暂停」就停下',
      '没人反对就合并上线，再做健康探活；探活不过，自动回滚',
    ],
    guardTitle: '它干活的围栏',
    guards: [
      '碰不到鉴权和权限、密钥、部署配置，也碰不到它自己的升级和发版代码',
      '不能删表删列、清空数据，不能调金蝶的写接口',
      '公司打开「自主授权」开关才会动',
    ],
    link: '看它盯产线、自己改 ERP →',
    label: '飞书 · 全员群（仿制界面，虚构数据）',
    alt: '全员群里产线预警，然后它给 ERP 提改进、公示 5 分钟、合并、探活，再用新规则预警',
  },
  day: {
    eyebrow: '每个人的一天',
    title: '派活、汇报、开议题，都在飞书里',
    items: [
      { time: '08:30', d: '给每个人私聊「你名下的事」：要催的采购单、要关的品质议题、它的建议等你一句话。不在群里点名。' },
      { time: '09:12', d: '采购回一句「12/18 先发 1500 米，剩下 12/22 到」。它引用原话记进事项，重算哪一波料够了。' },
      { time: '10:40', d: '代工厂在群里发了一张击穿件照片，有人 @ 它。它就地开品质议题，照片和原话挂为证据，再私聊负责人。' },
      { time: '17:30', d: '收工前只提逾期和今天到期的，请人同步进展，不逼人改日期。' },
    ],
    link: '看每个人的一天 →',
    label: '飞书 · 私聊和品质群（仿制界面，虚构数据）',
    alt: '大飞在飞书里的一天：早上派工、回复记进展、群里看图开议题、收工前催办',
  },
  erp: {
    eyebrow: 'ERP 演示',
    title: '它背后的 ERP，直接点进去看',
    sub: '右下角的「大飞」按钮就是 AI COO，可以问它：22kW 这个月还能发多少台？卡在哪？（演示里的回答是写好的剧本，真实部署里是模型现查 ERP 现答。）',
    pages: [
      { href: '/erp', img: '/intro/dashboard.png', t: '总览', d: '今天要发多少、卡在哪、哪里亮红灯' },
      { href: '/erp/coo/matters', img: '/intro/coo-matters.png', t: 'AI COO 事项台账', d: '它在盯的每件事：谁负责、进展、证据' },
      { href: '/erp/quality-issues', img: '/intro/quality-issues.png', t: '品质议题', d: '群里一张照片开出来的议题，证据和处理都在' },
      { href: '/erp/delivery', img: '/intro/delivery.png', t: '交付计划', d: '客户要货、料够不够、哪一波缺什么' },
    ],
    more: [
      { href: '/erp/coo/meeting-host', t: '周一例会' },
      { href: '/erp/coo/tasks', t: '它派的任务' },
      { href: '/erp/orders', t: '客户订单' },
      { href: '/erp/inventory/current', t: '当前库存' },
      { href: '/erp/rd-progress', t: '研发进度' },
      { href: '/erp/loadtest', t: '拉载测试' },
    ],
  },
  read: {
    eyebrow: '读一读',
    title: '张大飞接管了公司 3 个月',
    d: '从群里发通知的机器人，长成了全员向他汇报的 AI COO：他是怎么一步步变好的。',
    href: `${REPO}/blob/main/docs/ai-coo-3-months.md`,
  },
  run: {
    eyebrow: '自己跑起来',
    title: '本机两分钟，不要任何账号',
    deployA: '正式部署见',
    deployB: '：一个脚本建库、建飞书表、发 Railway 和 Vercel。',
  },
  footer: { left: 'open-coo · AGPL-3.0 · 演示数据全是虚构的', readme: 'English', readmeHref: `${REPO}/blob/main/README.md`, issues: '提问题' },
}

type Copy = typeof ZH

const EN: Copy = {
  nav: { run: 'Watch it run', erp: 'ERP demo', story: 'Lessons', other: '中文', otherHref: '/?lang=zh', site: 'Website' },
  badge: {
    tag: 'Open source',
    text: 'YC China ’23 portfolio company · niche manufacturing · the system we run every day',
    textDays: (n: number) => `YC China ’23 portfolio company · niche manufacturing · running our company for ${n} days`,
  },
  since: (y: number, m: number, d: number) =>
    new Date(Date.UTC(y, m - 1, d)).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' }),
  runningStat: (n: number, since: string) => ({ k: `${n} days`, v: `running our company every day since ${since}` }),
  contact: {
    eyebrow: 'Talk to us',
    title: 'Want AI to run your company like this?',
    d: 'Or just want to compare notes? Drop us a line.',
    site: 'Company website',
    builtBy: (name: string) => `Built by ${name}, and run there every day`,
  },
  h1a: 'Let AI run the company.',
  h1b: 'Everyone reports to the AI COO.',
  sub: 'Feishu (Lark) + AI COO + ERP + email. The AI holds over 90% of the company’s context and runs the day: it reviews everything in flight, books meetings, settles things in group chats, drafts DFMEAs, watches the production line, and patches its own ERP.',
  subSmall: '让 AI 接管公司，全员向 AI 汇报。',
  cta: { run: '▶ Watch it run a day', erp: 'Open the ERP demo', code: 'Source code →' },
  note: `No sign-in. All data belongs to a fictional company, ${SITE.COMPANY_BRAND || 'Demo Magnetics'}. The product UI is in Chinese for now.`,
  heroLabel: 'Feishu · a day of the AI COO running the company (mock chat UI, made-up data)',
  heroAlt: 'The hourly review finds stuck work; it books a meeting, discusses in the group, turns the minutes into ERP tasks, drafts a DFMEA and briefs the boss',
  stats: [
    { k: '3 months', v: 'since the AI COO, “David Zhang”, took over the company' },
    { k: '90%+', v: 'of company context in its hands: chats, meetings, docs, email, ERP' },
    { k: '08:30 daily', v: 'a private message to everyone: “here’s what’s on your plate”' },
    { k: '14', v: 'changes it wrote and merged itself (Dec 5–10); failed health checks roll back on their own' },
  ],
  runs: {
    eyebrow: 'It runs the company',
    title: 'It doesn’t wait to be asked. It runs the whole company.',
    sub: 'People report to it in group chats, meetings, private messages and the ERP. Every day it pushes work forward, follows up when things are due, and changes tactics when they stall.',
    items: [
      { icon: '🕐', t: 'Hourly review', d: 'Goes through everything in flight across the company. A purchase order chased three times with no progress? It changes tactics instead of waiting.' },
      { icon: '📅', t: 'Books meetings, joins them', d: 'Checks calendars, books a Feishu meeting, posts the decisions needed and pre-reads to the group. In the meeting it transcribes live and checks numbers against the ERP.' },
      { icon: '📝', t: 'Minutes become work', d: 'Every decision becomes an ERP task with an owner and a due date, confirmed by read-back. When it’s due, it follows up.' },
      { icon: '💬', t: 'Group chats and DMs', d: 'Answers where it’s asked. When a supplier says “the press will be fixed Friday”, it quotes that and notes a verbal promise isn’t a delivery date.' },
      { icon: '🧪', t: 'Expert work', d: 'Asked for a DFMEA, it pulls the product’s full dossier from the ERP and drafts one, marking every borrowed rating as borrowed.' },
      { icon: '📮', t: 'Briefs the boss', d: 'Lists what it pushed forward on its own and what needs the boss’s call. One line back from the boss, and it works through each item and logs the receipts.' },
    ],
    link: 'Watch this play →',
  },
  ctx: {
    eyebrow: 'Why it can take over',
    title: 'Over 90% of the company’s context is in its hands',
    sub: 'AI struggles to take over one person’s context, but it can take over an organization’s. Manufacturing can’t run without an ERP; Feishu holds the conversations between people; email holds the conversations with the outside world. Put the three together and you have the company.',
    items: [
      { t: 'Feishu groups', d: 'Messages from every group go into a ledger; it picks up the threads it started' },
      { t: 'Meetings', d: 'It books them, joins, transcribes and writes the minutes' },
      { t: 'Feishu docs and sheets', d: 'Reads whole documents, and can create and write them' },
      { t: 'Everyone’s reports', d: 'People report to it in Feishu; engineers report from their AI coding tools over MCP' },
      { t: 'Business email', d: 'Reads incoming mail and drafts replies' },
      { t: 'ERP', d: 'Orders, delivery, purchasing, inventory, quality, line testing, R&D, AR/AP' },
    ],
    foot1: 'It doesn’t make up numbers. ',
    foot2: 'Facts belong to the ERP; judgment belongs to the assistant. ',
    foot3: 'To change anything in the ERP it prepares the action, a person confirms, and it reads back the receipt.',
  },
  up: {
    eyebrow: 'Self-upgrade',
    title: 'It watches the line, fixes the ERP, and fixes itself',
    sub: 'Between Dec 5 and 10 it wrote and merged 14 changes on its own: 7 to the ERP, 6 to its own code, 1 to both. Four failed the post-deploy health check and rolled back automatically within 7–8 minutes, with nobody stepping in.',
    steps: [
      'A live data stream watches test stations, load tests, partial discharge, incoming inspection and stock movements for things that shouldn’t happen',
      'It re-checks the raw records first, then posts the serial numbers and readings and @-mentions the owner',
      'If the ERP itself has a blind spot, it writes the fix in an isolated sandbox, passes the safety gates and opens a PR',
      'It posts the change to the company-wide group for 5 minutes; anyone replying “pause” stops it',
      'No objection: merge, deploy, run a health probe. If the probe fails, it rolls back automatically',
    ],
    guardTitle: 'Its guardrails',
    guards: [
      'Can’t touch auth and permissions, secrets, deploy config, or its own upgrade and release code',
      'Can’t drop tables or columns, wipe data, or call Kingdee write APIs',
      'Only acts once the company turns on the “autonomy” switch',
    ],
    link: 'Watch it guard the line and fix the ERP →',
    label: 'Feishu · company-wide group (mock chat UI, made-up data)',
    alt: 'A production alert in the company group, then it proposes an ERP fix, posts it for 5 minutes, merges, health-checks and alerts with the new rule',
  },
  day: {
    eyebrow: 'Everyone’s day',
    title: 'Assigning work, reporting, opening issues — all in Feishu',
    items: [
      { time: '08:30', d: 'Messages each person privately with what’s on their plate: POs to chase, quality issues to close, its suggestions waiting on a yes. Nobody gets called out in a group.' },
      { time: '09:12', d: 'Purchasing replies “1,500 m ships 12/18, the rest arrives 12/22”. It quotes that into the matter and recalculates which wave has enough material.' },
      { time: '10:40', d: 'The contract manufacturer posts a photo of a failed part and someone @-mentions it. It opens a quality issue right there with the photo and quote as evidence, then messages the owner.' },
      { time: '17:30', d: 'Before end of day it only raises what’s overdue or due today and asks for an update. It never pushes people to change dates.' },
    ],
    link: 'Watch everyone’s day →',
    label: 'Feishu · private chats and the quality group (mock chat UI, made-up data)',
    alt: 'A day of the AI COO in Feishu: morning assignments, progress replies, a quality issue opened from a photo, end-of-day follow-ups',
  },
  erp: {
    eyebrow: 'ERP demo',
    title: 'The ERP behind it. Click straight in.',
    sub: 'The “大飞” button in the bottom-right corner is the AI COO; try “22kW 这个月还能发多少台？卡在哪？” (how many 22 kW units can still ship this month, and what’s blocking them). Demo answers are scripted; in a real deployment the model queries the ERP live.',
    pages: [
      { href: '/erp', img: '/intro/dashboard.png', t: 'Overview', d: 'What ships today, what’s stuck, what’s red' },
      { href: '/erp/coo/matters', img: '/intro/coo-matters.png', t: 'AI COO matter ledger', d: 'Everything it’s tracking: owner, progress, evidence' },
      { href: '/erp/quality-issues', img: '/intro/quality-issues.png', t: 'Quality issues', d: 'Issues opened from a photo in a group chat, with evidence and actions' },
      { href: '/erp/delivery', img: '/intro/delivery.png', t: 'Delivery plan', d: 'What customers need, whether material is enough, what each wave is short of' },
    ],
    more: [
      { href: '/erp/coo/meeting-host', t: 'Weekly meeting' },
      { href: '/erp/coo/tasks', t: 'Tasks it assigned' },
      { href: '/erp/orders', t: 'Customer orders' },
      { href: '/erp/inventory/current', t: 'Current inventory' },
      { href: '/erp/rd-progress', t: 'R&D progress' },
      { href: '/erp/loadtest', t: 'Load tests' },
    ],
  },
  read: {
    eyebrow: 'Read',
    title: 'An AI as COO: ten rules we learned in production',
    d: 'Each rule is enforced in code, and most of them were forced on us by something that went wrong.',
    href: `${REPO}/blob/main/docs/lessons.md`,
  },
  run: {
    eyebrow: 'Run it yourself',
    title: 'Two minutes on your machine, no accounts',
    deployA: 'For a real deployment see',
    deployB: ': one script creates the database and Feishu tables and deploys to Railway and Vercel.',
  },
  footer: { left: 'open-coo · AGPL-3.0 · all demo data is made up', readme: '中文 README', readmeHref: `${REPO}/blob/main/README.zh-CN.md`, issues: 'Issues' },
}

function Frame({ src, alt, label }: { src: string; alt: string; label: string }) {
  return (
    <div className="overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-xl shadow-indigo-100/60">
      <div className="flex items-center gap-2 border-b border-zinc-100 bg-zinc-50 px-4 py-2.5">
        <span className="h-2.5 w-2.5 rounded-full bg-red-300" />
        <span className="h-2.5 w-2.5 rounded-full bg-amber-300" />
        <span className="h-2.5 w-2.5 rounded-full bg-emerald-300" />
        <span className="ml-2 truncate text-xs text-zinc-500">{label}</span>
      </div>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={src} alt={alt} className="block w-full" loading="lazy" />
    </div>
  )
}

function SectionTitle({ eyebrow, title, sub }: { eyebrow: string; title: string; sub?: string }) {
  return (
    <div className="mx-auto mb-10 max-w-3xl text-center">
      <div className="text-sm font-semibold tracking-wide text-indigo-600">{eyebrow}</div>
      <h2 className="mt-2 text-3xl font-bold tracking-tight text-zinc-900 md:text-4xl">{title}</h2>
      {sub && <p className="mt-4 text-base leading-7 text-zinc-600 md:text-lg">{sub}</p>}
    </div>
  )
}

export default function ProductIntro({ lang = 'en' }: { lang?: IntroLang }) {
  const c = lang === 'zh' ? ZH : EN
  const days = daysSince(SINCE)
  const [sy, sm, sd] = SINCE.split('-').map(Number)
  const stats = days === null ? c.stats : [c.runningStat(days, c.since(sy, sm, sd)), ...c.stats.slice(1)]
  const badgeText = days === null ? c.badge.text : c.badge.textDays(days)
  const hasContact = Boolean(EMAIL || WEBSITE)
  return (
    <div lang={lang === 'zh' ? 'zh-CN' : 'en'} className="min-h-screen bg-white text-zinc-900" style={FONT}>
      {/* 顶栏 */}
      <header className="sticky top-0 z-30 border-b border-zinc-100 bg-white/85 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-5">
          <a href="#top" className="flex items-center gap-2 font-semibold">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-indigo-600 text-sm text-white">C</span>
            open-coo
          </a>
          <nav className="flex items-center gap-1 text-sm text-zinc-600 md:gap-2">
            <a href={scene(lang)} className="hidden rounded-md px-3 py-1.5 hover:bg-zinc-100 sm:block">{c.nav.run}</a>
            <Link href="/erp" className="hidden rounded-md px-3 py-1.5 hover:bg-zinc-100 sm:block">{c.nav.erp}</Link>
            <a href={c.read.href} className="hidden rounded-md px-3 py-1.5 hover:bg-zinc-100 md:block">{c.nav.story}</a>
            {WEBSITE && (
              <a href={WEBSITE} className="hidden rounded-md px-3 py-1.5 hover:bg-zinc-100 md:block">{c.nav.site}</a>
            )}
            <Link href={c.nav.otherHref} className="rounded-md border border-zinc-200 px-3 py-1.5 hover:bg-zinc-100">{c.nav.other}</Link>
            <a href={REPO} className="rounded-md bg-zinc-900 px-3 py-1.5 font-medium text-white hover:bg-zinc-700">GitHub ★</a>
          </nav>
        </div>
      </header>

      {/* 首屏 */}
      <section
        id="top"
        style={{ background: 'radial-gradient(1100px 520px at 50% -8%, #e0e7ff 0%, #f5f7ff 38%, #ffffff 70%)' }}
      >
        <div className="mx-auto max-w-6xl px-5 pb-16 pt-16 md:pt-24">
          <div className="mx-auto max-w-4xl text-center">
            <div className="inline-flex flex-wrap items-center justify-center gap-2 rounded-full border border-indigo-100 bg-white/80 px-4 py-1.5 text-xs text-zinc-600 md:text-sm">
              <span className="font-semibold text-indigo-600">{c.badge.tag}</span>
              <span className="text-zinc-300">|</span>
              <span>{badgeText}</span>
            </div>
            <h1 className="mt-6 text-4xl font-bold leading-tight tracking-tight md:text-6xl">
              {c.h1a}
              <br className="hidden md:block" />
              {lang === 'en' ? ' ' : ''}
              <span className="text-indigo-600">{c.h1b}</span>
            </h1>
            <p className="mx-auto mt-6 max-w-3xl text-lg leading-8 text-zinc-600 md:text-xl">{c.sub}</p>
            <p className="mt-3 text-sm text-zinc-400">{c.subSmall}</p>
            <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
              <a
                href={scene(lang)}
                className="rounded-xl bg-indigo-600 px-6 py-3 text-base font-semibold text-white shadow-lg shadow-indigo-200 hover:bg-indigo-500"
              >
                {c.cta.run}
              </a>
              <Link
                href="/erp"
                className="rounded-xl border border-zinc-300 bg-white px-6 py-3 text-base font-semibold text-zinc-800 hover:border-zinc-400"
              >
                {c.cta.erp}
              </Link>
              <a href={REPO} className="rounded-xl px-4 py-3 text-base font-medium text-zinc-600 hover:text-zinc-900">
                {c.cta.code}
              </a>
            </div>
            <p className="mt-4 text-xs text-zinc-400">{c.note}</p>
            {WEBSITE && (
              <a href={WEBSITE} className="mt-3 inline-block text-sm font-medium text-indigo-600 hover:text-indigo-500">
                {c.contact.builtBy(COMPANY)} →
              </a>
            )}
          </div>

          <div className="mx-auto mt-14 max-w-5xl">
            <Frame src={gif(lang, 'run')} alt={c.heroAlt} label={c.heroLabel} />
          </div>
        </div>
      </section>

      {/* 数字 */}
      <section className="border-y border-zinc-100 bg-zinc-50/60">
        <div className="mx-auto grid max-w-6xl grid-cols-2 gap-6 px-5 py-10 md:grid-cols-4">
          {stats.map((s) => (
            <div key={s.k} className="text-center">
              <div className="text-3xl font-bold text-zinc-900 md:text-4xl">{s.k}</div>
              <div className="mt-2 text-sm leading-6 text-zinc-500">{s.v}</div>
            </div>
          ))}
        </div>
      </section>

      {/* 统筹 */}
      <section className="mx-auto max-w-6xl px-5 py-20">
        <SectionTitle eyebrow={c.runs.eyebrow} title={c.runs.title} sub={c.runs.sub} />
        <div className="grid gap-4 md:grid-cols-3">
          {c.runs.items.map((r) => (
            <div key={r.t} className="rounded-2xl border border-zinc-200 p-6 transition hover:border-indigo-200 hover:shadow-md">
              <div className="text-2xl">{r.icon}</div>
              <div className="mt-3 text-lg font-semibold">{r.t}</div>
              <p className="mt-2 text-sm leading-6 text-zinc-600">{r.d}</p>
            </div>
          ))}
        </div>
        <div className="mt-8 text-center">
          <a href={scene(lang)} className="font-semibold text-indigo-600 hover:text-indigo-500">{c.runs.link}</a>
        </div>
      </section>

      {/* 上下文 */}
      <section className="bg-zinc-950 text-white">
        <div className="mx-auto max-w-6xl px-5 py-20">
          <div className="mx-auto mb-10 max-w-3xl text-center">
            <div className="text-sm font-semibold tracking-wide text-indigo-300">{c.ctx.eyebrow}</div>
            <h2 className="mt-2 text-3xl font-bold tracking-tight md:text-4xl">{c.ctx.title}</h2>
            <p className="mt-4 text-base leading-7 text-zinc-400 md:text-lg">{c.ctx.sub}</p>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 md:grid-cols-3">
            {c.ctx.items.map((s) => (
              <div key={s.t} className="rounded-xl border border-white/10 bg-white/5 p-5">
                <div className="font-semibold">{s.t}</div>
                <div className="mt-1.5 text-sm leading-6 text-zinc-400">{s.d}</div>
              </div>
            ))}
          </div>
          <p className="mt-8 text-center text-sm text-zinc-400">
            {c.ctx.foot1}
            <span className="text-white">{c.ctx.foot2}</span>
            {c.ctx.foot3}
          </p>
        </div>
      </section>

      {/* 自主升级 */}
      <section className="mx-auto max-w-6xl px-5 py-20">
        <SectionTitle eyebrow={c.up.eyebrow} title={c.up.title} sub={c.up.sub} />
        <div className="grid items-center gap-10 md:grid-cols-2">
          <div>
            <ol className="space-y-4">
              {c.up.steps.map((u, i) => (
                <li key={u} className="flex gap-4">
                  <span className="flex h-7 w-7 flex-none items-center justify-center rounded-full bg-indigo-600 text-sm font-semibold text-white">
                    {i + 1}
                  </span>
                  <span className="pt-0.5 leading-7 text-zinc-700">{u}</span>
                </li>
              ))}
            </ol>
            <div className="mt-8 rounded-xl border border-amber-200 bg-amber-50 p-5">
              <div className="text-sm font-semibold text-amber-900">{c.up.guardTitle}</div>
              <ul className="mt-2 space-y-1.5 text-sm leading-6 text-amber-900/80">
                {c.up.guards.map((g) => (
                  <li key={g}>· {g}</li>
                ))}
              </ul>
            </div>
            <a href={scene(lang, 'ops')} className="mt-6 inline-block font-semibold text-indigo-600 hover:text-indigo-500">
              {c.up.link}
            </a>
          </div>
          <Frame src={gif(lang, 'ops')} alt={c.up.alt} label={c.up.label} />
        </div>
      </section>

      {/* 每个人的一天 */}
      <section className="bg-indigo-50/50">
        <div className="mx-auto max-w-6xl px-5 py-20">
          <SectionTitle eyebrow={c.day.eyebrow} title={c.day.title} />
          <div className="grid items-center gap-10 md:grid-cols-2">
            <Frame src={gif(lang, 'day')} alt={c.day.alt} label={c.day.label} />
            <div>
              <div className="space-y-5">
                {c.day.items.map((x) => (
                  <div key={x.time} className="flex gap-4">
                    <div className="w-14 flex-none pt-0.5 font-mono text-sm font-semibold text-indigo-600">{x.time}</div>
                    <div className="leading-7 text-zinc-700">{x.d}</div>
                  </div>
                ))}
              </div>
              <a href={scene(lang, 'day')} className="mt-6 inline-block font-semibold text-indigo-600 hover:text-indigo-500">
                {c.day.link}
              </a>
            </div>
          </div>
        </div>
      </section>

      {/* ERP 入口 */}
      <section className="mx-auto max-w-6xl px-5 py-20">
        <SectionTitle eyebrow={c.erp.eyebrow} title={c.erp.title} sub={c.erp.sub} />
        <div className="grid gap-5 md:grid-cols-2">
          {c.erp.pages.map((p) => (
            <Link
              key={p.href}
              href={p.href}
              className="group overflow-hidden rounded-2xl border border-zinc-200 transition hover:border-indigo-300 hover:shadow-lg"
            >
              <div className="aspect-[16/9] overflow-hidden border-b border-zinc-100 bg-zinc-50">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={p.img} alt={p.t} loading="lazy" className="h-full w-full object-cover object-top transition group-hover:scale-[1.02]" />
              </div>
              <div className="p-5">
                <div className="font-semibold group-hover:text-indigo-600">{p.t} →</div>
                <div className="mt-1 text-sm text-zinc-500">{p.d}</div>
              </div>
            </Link>
          ))}
        </div>
        <div className="mt-6 flex flex-wrap justify-center gap-2">
          {c.erp.more.map((m) => (
            <Link key={m.href} href={m.href} className="rounded-full border border-zinc-200 px-4 py-1.5 text-sm text-zinc-600 hover:border-indigo-300 hover:text-indigo-600">
              {m.t}
            </Link>
          ))}
        </div>
      </section>

      {/* 文章 + 自己部署 */}
      <section className="border-t border-zinc-100 bg-zinc-50/60">
        <div className={`mx-auto grid max-w-6xl gap-5 px-5 py-16 ${hasContact ? 'md:grid-cols-3' : 'md:grid-cols-2'}`}>
          <a href={c.read.href} className="rounded-2xl border border-zinc-200 bg-white p-7 transition hover:border-indigo-300 hover:shadow-md">
            <div className="text-sm font-semibold text-indigo-600">{c.read.eyebrow}</div>
            <div className="mt-2 text-xl font-bold">{c.read.title}</div>
            <p className="mt-2 text-sm leading-6 text-zinc-600">{c.read.d}</p>
          </a>
          <div className="rounded-2xl border border-zinc-200 bg-white p-7">
            <div className="text-sm font-semibold text-indigo-600">{c.run.eyebrow}</div>
            <div className="mt-2 text-xl font-bold">{c.run.title}</div>
            <pre className="mt-3 overflow-x-auto whitespace-pre-wrap break-all rounded-lg bg-zinc-900 p-4 text-xs leading-6 text-zinc-100">
{`git clone ${REPO}.git
cd open-coo
node demo/start.mjs`}
            </pre>
            <p className="mt-3 text-sm text-zinc-600">
              {c.run.deployA}{' '}
              <a href={`${REPO}/blob/main/DEPLOY.md`} className="font-medium text-indigo-600 hover:underline">DEPLOY.md</a>
              {c.run.deployB}
            </p>
          </div>
          {hasContact && (
            <div className="rounded-2xl bg-indigo-600 p-7 text-white shadow-lg shadow-indigo-200">
              <div className="text-sm font-semibold text-indigo-200">{c.contact.eyebrow}</div>
              <div className="mt-2 text-xl font-bold">{c.contact.title}</div>
              <p className="mt-2 text-sm leading-6 text-indigo-100">{c.contact.d}</p>
              {EMAIL && (
                <a href={`mailto:${EMAIL}`} className="mt-5 block break-all text-base font-semibold underline-offset-4 hover:underline">
                  ✉ {EMAIL}
                </a>
              )}
              {WEBSITE && (
                <a href={WEBSITE} className="mt-3 block text-sm text-indigo-100 hover:text-white">
                  {c.contact.site}: {host(WEBSITE)} →
                </a>
              )}
            </div>
          )}
        </div>
      </section>

      <footer className="border-t border-zinc-100">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-5 py-8 text-sm text-zinc-500">
          <div>{c.footer.left}</div>
          <div className="flex flex-wrap gap-4">
            {WEBSITE && <a href={WEBSITE} className="hover:text-zinc-900">{host(WEBSITE)}</a>}
            {EMAIL && <a href={`mailto:${EMAIL}`} className="hover:text-zinc-900">{EMAIL}</a>}
            <a href={REPO} className="hover:text-zinc-900">GitHub</a>
            <a href={c.footer.readmeHref} className="hover:text-zinc-900">{c.footer.readme}</a>
            <a href={`${REPO}/issues`} className="hover:text-zinc-900">{c.footer.issues}</a>
          </div>
        </div>
      </footer>
    </div>
  )
}
