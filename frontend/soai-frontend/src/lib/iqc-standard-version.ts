/** The applied inspection snapshot and the current configured material standard. */
export interface IqcStandardUpdate {
  current: string | null
  latest: string | null
  changed: boolean
  can_reapply: boolean
  fingerprint: string
  latest_fingerprint: string | null
  has_evidence: boolean
  content_changed_same_version?: boolean
}

export interface IqcStandardSyncStats {
  refreshed: number
  preserved: number
  unchanged: number
  conflicts: number
  archived?: number
  items?: { id: string; iqc_no?: string; action: string; error?: string }[]
}

/** Distinguish a changed definition from an unchanged printed version number. */
export function standardChangeLabel(update: IqcStandardUpdate): string {
  const sameVersion = update.content_changed_same_version
    ?? (!!update.current && update.current === update.latest && update.changed)
  return sameVersion ? `v${update.latest || '?'}版本号未变，标准内容已更新` : `现行标准 v${update.latest || '?'}`
}

/** Report pending alignment and archived evidence separately from completed inspections. */
export function standardSyncSummary(stats: IqcStandardSyncStats): string {
  const summary = `待检单已更新${stats.refreshed || 0}张 · 已归档旧快照${stats.archived || 0}份 · 保留历史检验单${stats.preserved || 0}张 · 无需更新${stats.unchanged || 0}张 · 并发冲突${stats.conflicts || 0}张`
  const conflicts = (stats.items || []).filter(row => row.action === 'conflicts').slice(0, 5)
    .map(row => `${row.iqc_no || row.id}${row.error ? `：${row.error}` : ''}`)
  return summary + (conflicts.length ? `；请重新载入核对：${conflicts.join('；')}` : '')
}
