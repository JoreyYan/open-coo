/** Durable replacements for the COO clock; business rules retain China time. */
const format=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'})

export function routineSlots(previous,now,{scheduled=true,ingest=true,catchupMs=300000}={}) {
  const result=[]
  const start=Math.max(Math.floor(previous/60000)+1,Math.floor((now-catchupMs)/60000))
  for (let minute=start;minute<=Math.floor(now/60000);minute++) {
    const stamp=format.format(new Date(minute*60000)),hour=Number(stamp.slice(11,13)),part=Number(stamp.slice(14,16))
    const add=action=>result.push({action,event_id:`routine:${action}:${stamp}`,run_at:minute*60000})
    if (ingest && hour%6===0 && part===7) add('poll')
    if (!scheduled) continue
    if (hour===8 && part===30) add('morning')
    if (hour===17 && part===30) add('evening')
    if (((Math.floor((minute*60000+8*3600000)/86400000)+4)%7)===0 && hour===20 && part===30) add('weekly-meeting')
    if (part===15) add('watch')
    add('schedule')
  }
  return result
}

/** Stable China-time slots catch missed mailbox reviews after restart. */
export function mailReviewSlots(now,{scheduled=true,hours=[8,12,15,18],minute=0}={}) {
  if (!Array.isArray(hours)||!hours.length||new Set(hours).size!==hours.length||hours.some(hour=>!Number.isInteger(hour)||hour<0||hour>23)
    ||!Number.isInteger(minute)||minute<0||minute>59) throw new Error('Invalid mail review times')
  if (!scheduled) return []
  const day=format.format(new Date(now)).slice(0,10)
  return [...hours].sort((a,b)=>a-b).map(hour=>{
    const time=`${String(hour).padStart(2,'0')}:${String(minute).padStart(2,'0')}`
    return {action:'mail-review',event_id:`routine:mail-review:${day}:${time}`,run_at:Date.parse(`${day}T${time}:00+08:00`)}
  }).filter(slot=>now>=slot.run_at)
}

/** Hourly COO review slots (China time). After a restart only the latest missed slot runs, never a backlog. */
export function reviewSlots(previous,now,{hours=[8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23]}={}) {
  if (!Array.isArray(hours)||!hours.length||hours.some(hour=>!Number.isInteger(hour)||hour<0||hour>23)) throw new Error('Invalid COO review hours')
  const wanted=new Set(hours),first=Math.min(...hours),last=Math.max(...hours)
  let latest=null
  for (let hour=Math.floor(previous/3600000)+1;hour<=Math.floor(now/3600000);hour++) {
    const stamp=format.format(new Date(hour*3600000)),local=Number(stamp.slice(11,13))
    if (wanted.has(local)) latest={hour:local,stamp:stamp.slice(0,13)+':00',run_at:hour*3600000,
      kind:local===first?'full':'delta',evening:local===last}
  }
  return latest?[{...latest,event_id:'coo-review:'+latest.stamp}]:[]
}

export function groupProgressSlot(now) {
  const run_at=Math.floor(now/1200000)*1200000
  return {event_id:'routine:group-progress:'+format.format(new Date(run_at)),run_at}
}

export const routineActions=['morning','evening','watch','poll','schedule','preview','post','remind','receipt','evening-dispatch','poll-manual','mail-review','group-progress','weekly-meeting']
