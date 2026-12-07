import {mailResolved} from './mail-ledger.mjs'

/** Preserve partial mailbox work when validation cannot converge or a turn times out. */
export function mailRejections(store,job,name,taskNo) {
  return store.db.prepare(`SELECT request_json,value FROM effects WHERE state='rejected'
    AND json_extract(request_json,'$.job_id')=? AND json_extract(request_json,'$.name')=?
    AND COALESCE(json_extract(request_json,'$.args.task_no'),'')=?`).all(job.id,name,taskNo??'')
}

/** Record execution failure separately from business completion; no existing write is replayed. */
export function preserveMailWork(store,ledger,job,reason,now=Date.now()) {
  const event=ledger.eventFor(job),row=ledger.get(event)
  if (!row || mailResolved(row.state)) return
  const effects=store.db.prepare(`SELECT id,state,request_json,value FROM effects
    WHERE json_extract(request_json,'$.job_id')=? ORDER BY rowid`).all(job.id)
  const refs=new Set(row.business_refs)
  for(const effect of effects) {
    if(effect.state!=='done')continue
    const request=JSON.parse(effect.request_json),value=JSON.parse(effect.value??'null')
    for(const ref of [value?.task_no,value?.thread_no,request.args?.task_no,request.args?.context_ref]) {
      if(typeof ref==='string')for(const no of ref.matchAll(/\b(?:T|Q)-\d{8}-\d+\b/g))refs.add(no[0])
    }
  }
  const counts=state=>effects.filter(effect=>effect.state===state).length
  const rejected=effects.filter(effect=>effect.state==='rejected').at(-1)
  const detail=rejected?String(JSON.parse(rejected.value??'{}')?.error??'校验未通过').slice(0,250):''
  const summary=`本轮办理中断：${reason}；已取得成功回执${counts('done')}项，校验拒绝${counts('rejected')}项，待核回执${counts('pending')}项。`
  const recovery={job_id:job.id,reason,last_rejection:detail,effects:effects.map(({id,state,request_json})=>({id,state,name:JSON.parse(request_json).name}))}
  ledger.record(event,{state:'action',summary:[row.summary,summary].filter(Boolean).join('\n'),
    business_refs:[...refs],evidence:[row.evidence,JSON.stringify(recovery)].filter(Boolean).join('\n'),
    next_step:row.next_step||'核对这封原信对应的业务事项，补记尚未登记的进展。'},now,job.id)
  return recovery
}

/** Queue at most one immediate continuation when a turn times out with no uncertain pending writes. */
export function autoContinueMailWork(store,ledger,job,now=Date.now()) {
  const event=ledger.eventFor(job),row=ledger.get(event)
  if (!row || mailResolved(row.state)) return null
  let ctx={}
  try {ctx=JSON.parse(job.context_json||'{}')||{}} catch {}
  if (ctx.auto_continued) return null
  if (store.db.prepare("SELECT 1 FROM effects WHERE state='pending' AND json_extract(request_json,'$.job_id')=? LIMIT 1").get(job.id)) return null
  return ledger.followup(event,
    '上一轮因单轮时间上限未完成台账收口，已成功的业务操作回执已保留；请核对已完成动作，切勿重复建单或重发问询，直接补完剩余动作并调用 record_mail_work 收口。',
    {id:'auto-continue:'+job.id},now,true,{auto_continued:true})
}

/** Explain the affected mail and saved progress without suggesting that the mailbox itself failed. */
export function mailFailureNotice(ledger,job) {
  const event=ledger.eventFor(job),row=ledger.get(event)
  if (!row || mailResolved(row.state) || ['waiting','processed'].includes(row.state)) return null
  const hasPendingEffect=Boolean(ledger.db.prepare("SELECT 1 FROM effects WHERE state='pending' AND json_extract(request_json,'$.job_id')=? LIMIT 1").get(job.id))
  if (!hasPendingEffect && ledger.db.prepare(`SELECT 1 FROM jobs WHERE source='business-mail' AND state IN ('pending','running')
    AND id!=? AND (event_id=? OR json_extract(context_json,'$.mail_event_id')=?) LIMIT 1`).get(job.id,event,event)) return null
  const refs=row.business_refs?.filter(ref=>/^(T|QI)-\d{8}-\d+$/.test(ref))
  const subject=row.subject??'业务邮件'
  if (String(job.error).startsWith('mail-validation-limit:')) {
    // Evidence filing remains in the review queue. Uncertain business writes still require attention.
    if (row.state==='action' && /引用不在原始来源|引用须对应当前事项|originals_on_page/.test(job.error) && !hasPendingEffect) return null
    return `《${subject}》的原邮件已保存，部分信息未能登记到${refs?.join('、')||'业务台账'}。请按原件核对进展。`
  }
  return `《${subject}》的处理被中断。原邮件和已有操作记录已保留${refs?.length?'，关联 '+refs.join('、'):''}。`
}

const RECOVERY_STATE_LABEL={waiting:'等待跟进',filed:'已归档',closed:'已闭环',ignored:'无需办理',processed:'已处理'}

/** If an earlier failure notice was sent for this mail, return a one-time recovery notice once continuation succeeds. */
export function mailRecoveryNotice(store,ledger,job,personId) {
  const mailEvent=ledger.eventFor(job),row=ledger.get(mailEvent)
  if (!row || ['action','failed','received'].includes(row.state)) return null
  const prior=store.db.prepare(`SELECT j.id AS failed_job_id FROM deliveries d
    JOIN jobs j ON j.source='business-mail'
      AND (j.event_id=? OR json_extract(j.context_json,'$.mail_event_id')=?)
      AND j.id!=?
      AND d.job_id LIKE 'business-mail-failed:' || j.id || ':' || ? || '%'
    WHERE d.user_id=? ORDER BY d.rowid DESC LIMIT 1`).get(mailEvent,mailEvent,job.id,personId,personId)
  if (!prior) return null
  const refs=row.business_refs?.filter(ref=>/^(T|QI|Q)-\d{8}-\d+$/.test(ref))
  const label=RECOVERY_STATE_LABEL[row.state]??row.state
  return {
    key:`business-mail-recovered:${prior.failed_job_id}:${personId}`,
    text:`《${row.subject??'业务邮件'}》已自动续办完成（状态：${label}${refs?.length?'，关联 '+refs.join('、'):''}）。`,
  }
}

export function notifyMailRecovery(store,ledger,job,administrators) {
  for (const person of administrators) {
    const notice=mailRecoveryNotice(store,ledger,job,person.id)
    if (notice) store.notify(notice.key,person.id,'feishu',notice.text)
  }
}
