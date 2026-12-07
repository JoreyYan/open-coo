/** Recorded ERP tasks and business evidence; display does not trigger verification. */
export type Task = { task_no: string; title: string; status: string; owner?: string; detail?: string; ref?: string; due_date?: string; done_note?: string }
export type Party = { id: string; display_name: string; kind: string; matter_count?: number; profile?: { roles?: string[]; job_title?: string; responsibilities?: string; organization_id?: string }; identities?: { channel: string; external_id: string; verified_at?: string }[] }
export type Criterion = { id: string; description: string; scope_quote: string; object_id: string }
export type Plan = { goal?: string; scope?: string; criteria?: Criterion[]; roles?: { party_id: string; role: string }[]; objects?: { id: string; kind: string; label: string; locator: Record<string, unknown> }[]; dependencies?: string[]; commitments?: { id: string; party_id: string; description: string; due_at?: string; state: string }[] }
export type Verification = { state: string; unmet_criteria: { id: string; reason: string }[]; checked_at?: string }
export type Receipt = { current: boolean; all_met: boolean; closed: boolean; summary: string; recorded_at: string; results: { criterion_id: string; result: string; source_event_ids: string[]; note: string }[] }
export type MatterItem = { task: Task; matter: { revision: number; task_epoch: number; plan: Plan }; verification: Verification; latest_verification?: Receipt | null; interaction_party_ids?: string[] }
export type SourcePerson = { verified: boolean; party_id?: string; display_name?: string; candidate_display_name?: string; channel: string; external_id?: string; reason?: string }
export type Evidence = { id: string; kind: string; occurred_at?: string | null; recorded_at: string; actor?: { name?: string; email?: string; principal_id?: string }; source: { channel: string; source_id: string; uri?: string; actor_id?: string }; source_person?: SourcePerson | null; payload: Record<string, unknown> }
export type MatterDetail = MatterItem & { success: boolean; events: Evidence[]; parties: Party[]; event_total: number; next_event_offset: number | null }
export type MatterList = { success: boolean; people: Party[]; items: MatterItem[]; viewer: { name?: string; email?: string; surface?: string } }

/** Original send time does not establish when an edited message version was produced. */
export function messageRecord(event: Evidence): { text: string; sentAt?: string; capturedAt: string } {
  const record = event.payload.record
  return { text: record && typeof record === 'object' && 'text' in record && typeof record.text === 'string' ? record.text : '',
    sentAt: typeof event.payload.original_sent_at === 'string' ? event.payload.original_sent_at : undefined,
    capturedAt: event.recorded_at }
}

/** Keep original history registration separate from its later ledger import. */
export function importedReports(event: Evidence): { text: string; waiting: string; recordedAt?: string; actor: string }[] {
  const reports = event.payload.reports
  if (!Array.isArray(reports)) return []
  return reports.flatMap(value => {
    if (!value || typeof value !== 'object' || !value.report || typeof value.report !== 'object') return []
    const text = typeof value.report.text === 'string' ? value.report.text : ''
    const waiting = typeof value.report.waiting_on === 'string' ? value.report.waiting_on : ''
    return text || waiting ? [{ text, waiting, recordedAt: typeof value.original_recorded_at === 'string' ? value.original_recorded_at : undefined, actor: typeof value.original_actor === 'string' ? value.original_actor : '未记录' }] : []
  })
}

/** Empty, outdated or incomplete evidence cannot produce a completed badge. */
export function verificationLabel(item: MatterItem): { label: string; tone: 'good' | 'warn' | 'neutral' } {
  const criteria = item.matter.plan?.criteria || []
  const last = item.latest_verification
  if (!criteria.length) return { label: '未建立核验计划', tone: 'neutral' }
  if (!last || !last.current) return { label: last ? '核验已过期' : '待证据核验', tone: 'warn' }
  const complete = last.all_met && criteria.every(c => last.results.some(r => r.criterion_id === c.id && r.result === 'met' && r.source_event_ids.length > 0))
  if (complete && item.verification.state === 'satisfied') return { label: '完成条件已满足', tone: 'good' }
  return { label: item.verification.state === 'incomplete' ? '完成条件未满足' : '证据待补全', tone: 'warn' }
}

/** Only HTTP links are exposed as clickable evidence sources. */
export function sourceLink(uri?: string): string | undefined {
  if (!uri) return undefined
  try { const value = new URL(uri); return ['https:', 'http:'].includes(value.protocol) ? value.href : undefined } catch { return undefined }
}

/** Reject error or malformed service replies instead of displaying an empty completed ledger. */
export async function readMatterResponse(response: Response, detail: boolean): Promise<MatterDetail | MatterList> {
  let body: unknown
  try { body = await response.json() } catch { throw new Error(`台账返回格式异常（HTTP ${response.status}）`) }
  if (!response.ok || !body || typeof body !== 'object' || !('success' in body) || body.success !== true) {
    const error = body && typeof body === 'object' && 'error' in body && typeof body.error === 'string' ? body.error : '台账读取失败'
    throw new Error(`${error}（HTTP ${response.status}）`)
  }
  if (detail ? !('events' in body && Array.isArray(body.events) && 'task' in body && 'matter' in body && 'parties' in body && Array.isArray(body.parties)) : !('people' in body && Array.isArray(body.people) && 'items' in body && Array.isArray(body.items))) throw new Error('台账数据不完整，请稍后重试')
  return body as MatterDetail | MatterList
}
