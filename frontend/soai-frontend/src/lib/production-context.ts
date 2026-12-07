/** Active production filters are attached only while their view is mounted. */
export type ProductionFilters = Partial<Record<'company' | 'line' | 'station' | 'product_code' | 'since' | 'until', string>>

let active: ProductionFilters | null = null

/** Publish one view's filters and clear only that view's instance on unmount. */
export function exposeProductionFilters(filters: ProductionFilters) {
  active = filters
  return () => { if (active === filters) active = null }
}

/** Snapshot filters at message submission; values grant no identity or permissions. */
export function productionPageContext() {
  return active ? { kind: 'production', filters: { ...active } } : undefined
}

/** Use the same inclusive China day boundaries for tables, charts and exports. */
export function appendProductionDates(params: URLSearchParams, from: string, to: string) {
  if (from) params.set('from', `${from}T00:00:00+08:00`)
  if (to) params.set('to', `${to}T23:59:59.999999+08:00`)
}

/** 热机数据筛选：all 全部 / cold 不含热机(hot=0) / only 只看热机(hot=only) */
export type HotMode = 'all' | 'cold' | 'only'

export function appendHotMode(params: URLSearchParams, mode: HotMode) {
  if (mode === 'cold') params.set('hot', '0')
  else if (mode === 'only') params.set('hot', 'only')
}
