// Mail drafts live only in SOAI's own mail store, not in the person's mailbox drafts folder,
// so the reply is the only place the person can read them.

export const DRAFT_TOOLS=['draft_mail','draft_mail_reply']
// Any one of these counts as having checked orders, the delivery plan or open purchases.
export const PLANNING_READS=['get_planning_summary','get_delivery_board','erp_get','supabase_query','feishu_records']
const SCHEDULE=/交期|交付|交货|到货|出货|发货|排产|导入|量产时间|上线时间/

export const SCHEDULE_LOOKUP_ERROR='草稿未保存：邮件写到了交期、交付或导入时间，本轮还没查ERP。'
  +'先查现状：get_planning_summary（各产品需求、库存、在途、缺口和卡着的采购单）、get_delivery_board（交付计划），'
  +'订单和采购单明细用 erp_get / supabase_query / feishu_records。把查到的现状数字和暂定安排写进正文并标明“待确认”；'
  +'资料里没有日期也不要编，写清还缺什么、由谁确认。然后重新写草稿。'

/** True when a draft mentions schedules but this job has not looked at ERP planning data yet. */
export function scheduleWithoutLookup(name,args,used) {
  if (!DRAFT_TOOLS.includes(name)) return false
  const text=(name==='draft_mail'?String(args.subject??'')+'\n':'')+String(args.body??'')
  return SCHEDULE.test(text) && !PLANNING_READS.some(tool=>used?.has(tool))
}

/** The latest draft of each email; the same recipients and subject again is a revision. */
export function latestDrafts(drafts) {
  const byEmail=new Map()
  for (const draft of drafts) byEmail.set(JSON.stringify([draft.to??[],draft.cc??[],draft.subject??'']),draft)
  return [...byEmail.values()]
}

// Compare text without layout: whitespace, markdown marks and JSON escapes do not count.
const plain=value=>String(value??'').replace(/\\[nrt]/g,'').replace(/\\"/g,'"').replace(/[\s*#>`|_~]/g,'')

function shown(draft,text) {
  const reply=plain(text)
  const lines=String(draft.body??'').split('\n').map(plain).filter(line=>line.length>=4)
  if (!lines.length) return reply.includes(plain(draft.body))
  return lines.filter(line=>reply.includes(line)).length>=Math.ceil(lines.length*0.8)
}

const CLAIM=/(?:保存|存|放)(?:在|进|到|入)了?(?:(?:你的|您的|本人的?)?(?:企业微信)?邮箱(?:的|里的?)?)?草稿箱/g

/** Says the draft is in the mailbox drafts folder, unless the sentence negates it. */
export function claimsMailbox(text) {
  const value=String(text??'')
  for (const match of value.matchAll(CLAIM)) {
    if (!/[不没未别非]/.test(value.slice(Math.max(0,match.index-8),match.index))) return true
  }
  return false
}

export function draftIssues(drafts,text) {
  return {missing:latestDrafts(drafts).filter(draft=>!shown(draft,text)),claim:claimsMailbox(text)}
}

export function draftSteer({missing,claim}) {
  return '系统核对（邮件草稿）：草稿只保存在SOAI，不在本人邮箱的草稿箱，本人只能从你的回复里看到草稿。'
    +(missing.length?'请在回复里贴出草稿全文：收件人、抄送、主题、附件和正文原文，不要只给摘要。':'')
    +(claim?'回复里不能说草稿已存进邮箱草稿箱，请改正。':'')
}

export function draftText(draft) {
  return ['收件人：'+(draft.to??[]).join('、'),
    ...(draft.cc?.length?['抄送：'+draft.cc.join('、')]:[]),
    '主题：'+(draft.subject??''),
    ...(draft.attachments?.length?['附件：'+draft.attachments.map(a=>a.name).join('、')]:[]),
    '',String(draft.body??'')].join('\n')
}

/** Last resort after the model's turn: add what the reply still lacks, so the person always sees the draft. */
export function withDrafts(text,drafts) {
  const {missing,claim}=draftIssues(drafts,text)
  if (!missing.length && !claim) return text
  const notes=missing.length
    ?['草稿全文（只保存在 SOAI，你的邮箱草稿箱里看不到；要改或要发直接告诉我）：',...missing.map(draftText)]
    :['注：草稿只保存在 SOAI，你的邮箱草稿箱里看不到。']
  return text+'\n\n---\n'+notes.join('\n\n')
}
