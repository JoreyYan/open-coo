'use client'

import { useEffect, useRef, useState } from 'react'

// 未税/含税单价联动:填一个自动算另一个,含税 = 未税 × (1+税率)。
// 系统里存的「单价」一直是未税价(金额(含税) = 数量×单价×(1+税率),采购单PDF同口径),
// 所以对外只收发未税价;含税价只是输入辅助。改税率时,保持最后手填的那一个不变、重算另一个。
export function fmtPrice(n: number): string {
  if (!isFinite(n)) return ''
  return String(Number(n.toFixed(6)))   // 6 位小数:含税反推未税再乘回去,金额到分不走样
}

export function TaxPriceInputs({ price, onPriceChange, taxRate, inputClassName = '', labelClassName = '' }: {
  price: string                              // 未税单价
  onPriceChange: (v: string) => void
  taxRate: string | number | null | undefined
  inputClassName?: string
  labelClassName?: string
}) {
  const t = parseFloat(String(taxRate ?? '')) || 0
  const [incl, setIncl] = useState(() => {
    const p = parseFloat(price)
    return price.trim() === '' || isNaN(p) ? '' : fmtPrice(p * (1 + t))
  })
  const lastEdited = useRef<'ex' | 'in'>('ex')
  const prevT = useRef(t)

  useEffect(() => {
    const taxChanged = prevT.current !== t
    prevT.current = t
    if (lastEdited.current === 'in') {
      const v = parseFloat(incl)
      const implied = incl.trim() === '' || isNaN(v) ? '' : fmtPrice(v / (1 + t))
      if (taxChanged) {
        if (implied !== price) onPriceChange(implied)   // 改税率:含税不动,重算未税
        return
      }
      if (implied === price) return                    // 刚由含税算出来的未税价,不回写含税
      lastEdited.current = 'ex'                        // 外部改了未税价(换记录/清空表单) → 以未税为准
    }
    const p = parseFloat(price)
    setIncl(price.trim() === '' || isNaN(p) ? '' : fmtPrice(p * (1 + t)))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [price, t])

  return (
    <>
      <div>
        <label className={labelClassName}>未税单价（元）</label>
        <input type="text" inputMode="decimal" className={inputClassName} placeholder="如 2.74"
          value={price}
          onChange={e => { lastEdited.current = 'ex'; onPriceChange(e.target.value) }} />
      </div>
      <div>
        <label className={labelClassName}>含税单价（元）</label>
        <input type="text" inputMode="decimal" className={inputClassName}
          placeholder={t ? `= 未税 × ${fmtPrice(1 + t)}` : '税率 0 时同未税'}
          value={incl}
          onChange={e => {
            lastEdited.current = 'in'
            const s = e.target.value
            setIncl(s)
            const v = parseFloat(s)
            onPriceChange(s.trim() === '' || isNaN(v) ? '' : fmtPrice(v / (1 + t)))
          }} />
      </div>
    </>
  )
}
