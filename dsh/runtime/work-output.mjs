/** Match a durable input to its own turn, including the provider's actual failure. */
export function workTurn(events,messageId) {
  const index=events.findLastIndex(e=>e.type==='user/message' && e.data.id===messageId)
  if (index<0) return null
  const turn=events.slice(0,index).findLast(e=>e.type==='turn/start')?.data.turn
  const end=events.slice(index).find(e=>e.type==='turn/end' && e.data.turn===turn)
  const assistant=events.slice(index).findLast(e=>e.type==='assistant/message' && e.data.turn===turn)
  const text=assistant?.data.message.content.filter(c=>c.type==='text').map(c=>c.text).join('\n')
  return {reason:end?.data.reason,text:end?.data.reason?.kind==='completed' && text?.trim()?text:null}
}

/** Report a stable failure category; raw provider diagnostics remain in the session log. */
export function incompleteResponse(events,messageId) {
  const reason=workTurn(events,messageId)?.reason
  if (reason?.kind==='error') return new Error('dsh request failed: '+reason.error.code)
  // Keep the stable category first (callers match on it); the hook's own words say which limit stopped the turn.
  if (reason?.kind==='aborted') return new Error('dsh work aborted: '+reason.reason?.kind
    +(typeof reason.reason?.reason==='string' && reason.reason.reason?' ('+reason.reason.reason+')':''))
  return new Error('dsh work ended without a completed response'+(reason?' ('+reason.kind+')':''))
}
