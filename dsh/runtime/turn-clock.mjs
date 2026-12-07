/** The line injected at the first step of each turn so the model knows the date; always Beijing time. */
const format=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',
  weekday:'long',hour:'2-digit',minute:'2-digit',hourCycle:'h23'})

// "本轮开始于" rather than "现在": earlier turns keep their own line in history and must not read as the present.
export function turnClock(now=new Date()) {
  const part=Object.fromEntries(format.formatToParts(now).map(p=>[p.type,p.value]))
  return `本轮开始于北京时间 ${part.year}-${part.month}-${part.day} ${part.weekday} ${part.hour}:${part.minute}`
}
