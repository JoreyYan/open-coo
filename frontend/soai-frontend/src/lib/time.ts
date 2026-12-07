/** 后端时间统一按北京时间显示。
 *
 * 两个坑：
 *  1) Supabase/飞书回来的时间戳是 UTC，有的带 +00:00 有的裸串（裸串被 new Date() 当本地时间解析）
 *  2) 用 getHours() 取的是「浏览器所在时区」，工厂电脑时区设错就全错
 * 所以这里统一：裸串补 Z 当 UTC 解析 → 用 Intl 固定 Asia/Shanghai 输出。
 */
const TZ = 'Asia/Shanghai'

export function parseUTC(s?: string | number | null): Date | null {
  if (s === null || s === undefined || s === '') return null
  if (typeof s === 'number') return new Date(s)
  const str = String(s).trim()
  if (/^\d+$/.test(str)) return new Date(Number(str))
  // 没有时区标记(Z / +08:00 / -05:00)的裸串按 UTC 解析
  const hasTz = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(str)
  const d = new Date(hasTz ? str : str.replace(' ', 'T') + 'Z')
  return isNaN(d.getTime()) ? null : d
}

function parts(d: Date) {
  const f = new Intl.DateTimeFormat('zh-CN', {
    timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).formatToParts(d)
  const g = (t: string) => f.find(p => p.type === t)?.value || ''
  return { y: g('year'), M: g('month'), d: g('day'), h: g('hour'), m: g('minute'), s: g('second') }
}

/** 08-28 14:14（北京时间） */
export function fmtCN(v?: string | number | null): string {
  const d = parseUTC(v)
  if (!d) return '—'
  const p = parts(d)
  return `${p.M}-${p.d} ${p.h}:${p.m}`
}

/** 2026-08-28 14:14:33（北京时间） */
export function fmtCNFull(v?: string | number | null): string {
  const d = parseUTC(v)
  if (!d) return '—'
  const p = parts(d)
  return `${p.y}-${p.M}-${p.d} ${p.h}:${p.m}:${p.s}`
}

/** 2026-08-28（北京时间的日期） */
export function fmtCNDate(v?: string | number | null): string {
  const d = parseUTC(v)
  if (!d) return '—'
  const p = parts(d)
  return `${p.y}-${p.M}-${p.d}`
}

/** Date-input value for an existing timestamp, displayed in Asia/Shanghai. */
export function cnDateInput(ms?: number | null): string {
  return ms == null || !Number.isFinite(ms) ? '' : fmtCNDate(ms)
}

/** Parse a date input as Chinese midnight; blank or invalid dates return null. */
export function parseCNDateInput(value: string): number | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return null
  const ms = Date.parse(`${value}T00:00:00+08:00`)
  return Number.isFinite(ms) && cnDateInput(ms) === value ? ms : null
}

/** Chinese midnight of the supplied instant, or of the current day. */
export function startOfCNDay(ms: number = Date.now()): number {
  const start = parseCNDateInput(cnDateInput(ms))
  if (start == null) throw new RangeError('Invalid business date')
  return start
}

/** Start of a Chinese calendar month or Monday-based week. */
export function startOfCNPeriod(ms: number, period: 'week' | 'month'): number {
  const day = cnDateInput(ms)
  if (period === 'month') {
    const start = parseCNDateInput(`${day.slice(0, 7)}-01`)
    if (start == null) throw new RangeError('Invalid business date')
    return start
  }
  const weekday = new Date(`${day}T00:00:00Z`).getUTCDay()
  return startOfCNDay(ms) - ((weekday + 6) % 7) * 86400000
}
