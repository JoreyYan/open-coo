/** Align imported samples by product serial; unlabelled measurements remain visibly unassociated. */
export function iqcSampleRows(checks: { samples?: string[]; sample_serials?: string[] }[]) {
  const codes = Array.from(new Set(checks.flatMap(c => (c.sample_serials || []).filter(Boolean))))
  const anonymous = new Set<number>()
  checks.forEach(c => (c.samples || []).forEach((_, i) => { if (!c.sample_serials?.[i]) anonymous.add(i) }))
  return [
    ...codes.flatMap(code => {
      const matches = checks.map(c => (c.sample_serials || []).flatMap((value, i) => value === code ? [i] : []))
      const count = Math.max(...matches.map(indices => indices.length))
      return Array.from({ length: count }, (_, occurrence) => ({ key: `serial:${code}:${occurrence}`, serial: code,
        indices: matches.map(indices => indices[occurrence] ?? -1) }))
    }),
    ...Array.from(anonymous).sort((a, b) => a - b).map(index => ({ key: `unbound:${index}`, serial: '',
      indices: checks.map(c => !c.sample_serials?.[index] && index < (c.samples?.length || 0) ? index : -1) })),
  ]
}
