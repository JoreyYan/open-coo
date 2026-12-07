'use client'

// 料号显示(各页面共用):新料号为主(大字),ZB 为辅(下面一行灰色小字)。
// 一个 ZB 对多个新号时显示第一个 + "+N",鼠标悬停看全部;还没编新号的照旧显示 ZB,标「未编新号」。
import { activeCodes, type NewCode } from '@/lib/material-codes'

export function MaterialCode({ zb, codes, showMissing = true }: {
  zb: string
  codes?: NewCode[] | null
  showMissing?: boolean
}) {
  const list = activeCodes(codes)
  if (list.length === 0) {
    return (
      <span className="inline-flex flex-col leading-tight">
        <span className="font-mono font-medium text-violet-700">{zb || '-'}</span>
        {showMissing && zb && <span className="text-[11px] text-slate-400">未编新号</span>}
      </span>
    )
  }
  const likely = list.some(c => c.confidence === '较可能')
  const title = list.map(c => `${c.code} ${c.name}${c.confidence === '较可能' ? '(待核对)' : ''}`).join('\n')
    + (zb ? `\n—— 系统内部编码 ${zb}` : '')
  return (
    <span className="inline-flex flex-col leading-tight" title={title}>
      <span className="whitespace-nowrap">
        <span className="font-mono font-semibold text-violet-700">{list[0].code}</span>
        {list.length > 1 && <span className="text-xs text-slate-500 ml-1">+{list.length - 1}</span>}
        {likely && <span className="ml-1 text-[10px] px-1 rounded bg-amber-100 text-amber-700 align-middle">待核对</span>}
      </span>
      {zb && <span className="font-mono text-[11px] text-slate-400">{zb}</span>}
    </span>
  )
}
