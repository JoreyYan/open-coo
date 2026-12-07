/** Explain incomplete IQC evidence against the inspection's own sampling plan. */
export interface IqcEvidenceCheck {
  item: string
  category?: string
  pin?: string
  tol_type?: string
  judge?: string
  vl?: string
  lower?: number | null
  upper?: number | null
  pass?: boolean | null
  samples?: unknown[]
  evidence_status?: string
  source_manifest?: { path: string; sha256: string; records: number }
}

export type IqcSamplingPlan = Record<string, { n: number }>

/** Keep imported measurements and expose the remaining planned input cells. */
export function prepareCheckSamples<T extends IqcEvidenceCheck>(checks: T[], sampling?: IqcSamplingPlan): T[] {
  return checks.map(item => {
    const n = item.tol_type === '目视' || item.source_manifest ? 0 : (sampling?.[`${item.vl || 'II'}|${item.judge || '计量'}`]?.n || 1)
    const samples = [...(item.samples || [])]
    while (samples.length < n) samples.push('')
    return { ...item, samples, pass: item.pass ?? null }
  })
}

/** Merge measurements only when the complete ordered item list still matches the page. */
export function mergeImportedCheckItems<T extends IqcEvidenceCheck>(current: T[], incoming: T[], indices: number[]): T[] {
  if (current.length !== incoming.length || indices.some(i => !Number.isInteger(i) || i < 0 || i >= current.length)) {
    throw new Error('导入返回的检验项目不一致，请先核对标准版本')
  }
  const selected = new Set(indices)
  for (let i = 0; i < current.length; i++) {
    if (current[i].item !== incoming[i].item || (current[i].pin || '') !== (incoming[i].pin || '')
      || current[i].category !== incoming[i].category || current[i].judge !== incoming[i].judge
      || current[i].lower !== incoming[i].lower || current[i].upper !== incoming[i].upper) {
      throw new Error('导入项目与当前页面不一致，请先核对标准版本')
    }
  }
  return current.map((item, i) => selected.has(i) ? incoming[i] : item)
}

export interface IqcMissingItem {
  index: number
  item: string
  pin: string
  category: string
  state: string
  reasons: string[]
  required: number | null
  valid: number
  missing: number | null
  blank: number
  invalid: number
  needs_limits: boolean
  needs_verdict: boolean
}

function isBlank(value: unknown): boolean {
  return value == null || (typeof value === 'string' && !value.trim())
}

/** Normalize explicit counting decisions without treating numbers as a verdict. */
export function countingSampleVerdict(value: unknown): 'PASS' | 'FAIL' | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toUpperCase()
  return normalized === 'PASS' || normalized === 'OK' ? 'PASS'
    : normalized === 'FAIL' || normalized === 'NG' ? 'FAIL' : null
}

function usableSample(value: unknown, counting: boolean): boolean {
  if (counting) return countingSampleVerdict(value) != null
  if (typeof value === 'number') return Number.isFinite(value)
  return typeof value === 'string'
    && /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(value.trim())
    && Number.isFinite(Number(value))
}

/** Preserve the server's PASS, FAIL and explicit non-applicable evidence rules. */
export function inspectionItemState(item: IqcEvidenceCheck, sampling?: IqcSamplingPlan): string {
  if (item.evidence_status === 'not_applicable') return '不适用'
  if (item.evidence_status === 'historical_confirmation' && item.pass === true
    && (item.tol_type === '目视' || item.judge === '计数')) return 'PASS'
  if (item.evidence_status === 'pending_spec') return '待补规格'
  if (item.evidence_status === 'supplier_report') return '供应商记录'
  if (item.category && item.tol_type !== '目视') {
    const samples = item.samples || []
    const required = sampling?.[`${item.vl || 'II'}|${item.judge || '计量'}`]?.n
    if (!required || samples.length < required || samples.some(s => !usableSample(s, item.judge === '计数'))) return '待补实测'
    if (item.judge !== '计数' && item.lower == null && item.upper == null) return '待补规格'
    if (item.judge === '计数') return item.pass === false || samples.some(s => countingSampleVerdict(s) === 'FAIL') ? 'FAIL' : 'PASS'
  }
  return item.pass === true ? 'PASS' : item.pass === false ? 'FAIL' : '待判定'
}

/** List every incomplete item by index so duplicate names remain individually actionable. */
export function inspectionMissingItems(checks: IqcEvidenceCheck[], sampling?: IqcSamplingPlan): IqcMissingItem[] {
  return checks.flatMap((item, index) => {
    const state = inspectionItemState(item, sampling)
    if (['PASS', 'FAIL', '不适用'].includes(state)) return []
    const structured = !!item.category && item.tol_type !== '目视'
    const required = structured ? (sampling?.[`${item.vl || 'II'}|${item.judge || '计量'}`]?.n || null) : 0
    let valid = 0, blank = 0, invalid = 0
    for (const value of item.samples || []) {
      if (isBlank(value)) blank += 1
      else if (usableSample(value, item.judge === '计数')) valid += 1
      else invalid += 1
    }
    const missing = required == null ? null : Math.max(required - valid, 0)
    const needsLimits = structured && item.judge !== '计数' && item.lower == null && item.upper == null
    let needsVerdict = item.pass !== true && item.pass !== false
    const reasons: string[] = []
    if (structured) {
      if (required == null) reasons.push('缺少抽样数量，请核对本单抽样方案')
      else if (missing) reasons.push(`需${required}个有效样本，已有${valid}个，尚缺${missing}个`)
      if (blank) reasons.push(`${blank}个样本栏未填写`)
      if (invalid) reasons.push(`${invalid}个样本值无效，${item.judge === '计数' ? '请选择PASS或FAIL' : '须填写有限数值'}`)
    }
    if (needsLimits) reasons.push('缺少规格上下限，请先核对并补齐检验标准')
    if (item.evidence_status === 'pending_spec') reasons.push('规格仍标记为待补，需核对有效规格依据')
    if (item.evidence_status === 'supplier_report') {
      reasons.push('仅有供应商记录，尚未形成我方检验结论')
      needsVerdict = true
    } else if (needsVerdict) reasons.push('尚未确认本项合格或不合格')
    return [{ index, item: item.item, pin: item.pin || '', category: item.category || '', state,
      reasons, required, valid, missing, blank, invalid, needs_limits: needsLimits, needs_verdict: needsVerdict }]
  })
}
