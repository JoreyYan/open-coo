// 规格保存前的检查:等效 n 要用的符号必须在测试项里找得到,测试项符号不能重复。
// 与后端 backend/spec_check.py 是同一套规则,两边要改一起改。
// 工位按测试项的 symbol 找 A/B/C 算 n = √((A−B)/C);符号空了工位就算不出 n、也不报错
// (2026-10-22 代工厂磁芯检规格 v5 就这样,一下午没有 N 值)。

interface ItemLike { test_type?: string; pins?: string; symbol?: string | null }
interface ConfigLike {
  test_items?: ItemLike[]
  enable_eq_n?: boolean
  eq_n_vars?: { l_raw?: string; lk_raw?: string; l_aux?: string } | null
}

const ROLES = [
  { key: 'l_raw', def: 'A', desc: '原边电感,一般是 Lx_2-3' },
  { key: 'lk_raw', def: 'B', desc: '漏感,一般是 Lk_2-3' },
  { key: 'l_aux', def: 'C', desc: '副边电感,一般是 Lx_6-5' },
] as const

/** 与工位 _index_to_symbol 相同:0→A … 25→Z,26→AA */
function indexSymbol(idx: number): string {
  let n = idx, out = ''
  for (;;) {
    out = String.fromCharCode(65 + (n % 26)) + out
    n = Math.floor(n / 26) - 1
    if (n < 0) return out
  }
}

/** 与工位一致:没有 symbol 这个键时按位置补字母;有键但为空就是没有符号 */
export function effectiveSymbol(item: ItemLike, idx: number): string {
  if (!item || typeof item !== 'object') return ''
  if (!('symbol' in item)) return indexSymbol(idx)
  return String(item.symbol ?? '').trim().toUpperCase()
}

const label = (it: ItemLike) => `${it.test_type ?? ''}_${it.pins ?? ''}`

/** 等效 n 的 A/B/C 各对应哪个测试项(页面上显示用);找不到时 item 为 null */
export function eqnRoles(cfg: ConfigLike): { letter: string; desc: string; item: string | null }[] {
  const items = cfg.test_items || []
  return ROLES.map(r => {
    const letter = (String((cfg.eq_n_vars as Record<string, string | undefined> | null | undefined)?.[r.key] ?? r.def).trim().toUpperCase()) || r.def
    const i = items.findIndex((it, idx) => effectiveSymbol(it, idx) === letter)
    return { letter, desc: r.desc, item: i >= 0 ? label(items[i]) : null }
  })
}

/** → 问题列表;空 = 可以保存 */
export function specProblems(cfg: ConfigLike): string[] {
  const items = cfg.test_items || []
  const owners: Record<string, string[]> = {}
  items.forEach((it, idx) => {
    const s = effectiveSymbol(it, idx)
    if (s) (owners[s] ||= []).push(label(it))
  })
  const problems: string[] = []
  for (const [s, labels] of Object.entries(owners)) {
    if (labels.length > 1) problems.push(`符号 ${s} 重复了:${labels.join('、')},一个符号只能标一个测试项`)
  }
  if (cfg.enable_eq_n) {
    for (const r of eqnRoles(cfg)) {
      if (!r.item) problems.push(`开了等效 n 计算,要用符号 ${r.letter}(${r.desc}),但没有测试项标了 ${r.letter}`)
    }
  }
  return problems
}
