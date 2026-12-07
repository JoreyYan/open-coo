'use client'

import { useEffect, useRef, useState } from 'react'
import dynamic from 'next/dynamic'
import { ArrowLeft, Loader2, RefreshCw } from 'lucide-react'
import { useAuth } from '@/contexts/AuthContext'
import { getApiUrl } from '@/lib/api-config'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'
import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import type { PdTestRun } from './PdTestDetail'
import type { LoadTestDetailData } from './LoadTestDetail'

const PdTestDetail = dynamic(() => import('./PdTestDetail').then(m => m.PdTestDetail), {
  loading: () => <ChartLoading title="PD 局放测试完整详情" />,
})
const LoadTestDetail = dynamic(() => import('./LoadTestDetail').then(m => m.LoadTestDetail), {
  loading: () => <ChartLoading title="拉载测试完整详情" />,
})

function ChartLoading({ title }: { title: string }) {
  return <SheetHeader className="p-5 text-left"><SheetTitle>{title}</SheetTitle>
    <SheetDescription>正在加载图表…</SheetDescription></SheetHeader>
}

export type UnitTestSelection = { kind: 'pd'; runId: string } | { kind: 'load'; runKey: string }
type Detail = { kind: 'pd'; run: PdTestRun } | { kind: 'load'; detail: LoadTestDetailData }
type State = { key: string; detail?: Detail; error?: string }

/** Open the existing ERP detail for the exact run selected on the unit trace. */
export function UnitTestDetailSheet({ selected, onSelect, onClose }: {
  selected: UnitTestSelection | null
  onSelect: (selection: UnitTestSelection) => void
  onClose: () => void
}) {
  const { refreshToken } = useAuth()
  const opener = useRef<HTMLElement | null>(null)
  const [state, setState] = useState<State>({ key: '' })
  const [retry, setRetry] = useState(0)
  const key = selected ? `${selected.kind}:${selected.kind === 'pd' ? selected.runId : selected.runKey}` : ''
  const kind = selected?.kind
  const runKey = selected?.kind === 'pd' ? selected.runId : selected?.runKey
  useEffect(() => {
    if (!kind || !runKey) return
    const controller = new AbortController()
    setState({ key })
    async function load() {
      try {
        const path = kind === 'pd' ? `/api/erp/pdtest/run/${encodeURIComponent(runKey!)}`
          : `/api/erp/loadtest/run/${encodeURIComponent(runKey!)}`
        const response = await wwAuthFetch(getApiUrl(path), { cache: 'no-store', signal: controller.signal }, refreshToken)
        if (response.status === 401) throw new Error('登录已失效，请重新登录后查看完整详情。')
        const result = await response.json()
        if (!response.ok || !(kind === 'pd' ? result.ok : result.success)) {
          throw new Error(result.error || '详情读取失败，请稍后重试。')
        }
        if ((kind === 'pd' ? result.run?.run_id : result.run?.run_key) !== runKey) {
          throw new Error('详情记录与当前选择不一致，请刷新后重试。')
        }
        if (!controller.signal.aborted) setState({ key, detail: kind === 'pd'
          ? { kind: 'pd', run: result.run } : { kind: 'load', detail: result } })
      } catch (error) {
        if (!controller.signal.aborted) setState({ key, error: error instanceof Error ? error.message : '详情读取失败，请稍后重试。' })
      }
    }
    void load()
    return () => controller.abort()
  }, [key, kind, runKey, retry, refreshToken])
  const current = state.key === key ? state : undefined
  const title = kind === 'pd' ? 'PD 局放测试完整详情' : '拉载测试完整详情'
  return <Sheet open={!!selected} onOpenChange={open => { if (!open) onClose() }}>
    <SheetContent side="right" className={`w-full overflow-y-auto ${kind === 'pd' ? 'sm:max-w-[1180px]' : 'sm:max-w-4xl p-0'}`}
      onOpenAutoFocus={() => { opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null }}
      onCloseAutoFocus={event => {
        event.preventDefault()
        if (opener.current?.isConnected) opener.current.focus({ preventScroll: true })
        opener.current = null
      }}>
      <div className={`sticky top-0 z-10 border-b bg-white px-4 py-2 pr-14 ${kind === 'pd' ? '-mx-6 -mt-6 mb-5' : ''}`}>
        <Button type="button" variant="ghost" size="sm" onClick={onClose}>
          <ArrowLeft className="mr-1 h-4 w-4" />返回产品追溯
        </Button>
      </div>
      {!current?.detail && <SheetHeader className={kind === 'load' ? 'px-5 py-4 border-b text-left' : 'text-left'}>
        <SheetTitle>{title}</SheetTitle>
        <SheetDescription>与 ERP 使用同一测试记录、曲线和参数详情。</SheetDescription>
      </SheetHeader>}
      {!current?.detail && !current?.error && <div role="status" className="flex items-center justify-center gap-2 p-12 text-sm text-slate-500">
        <Loader2 className="h-5 w-5 animate-spin" />正在读取曲线与原始记录…
      </div>}
      {current?.error && <div role="alert" className="m-5 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700">
        <p>{current.error}</p>
        <Button variant="outline" size="sm" className="mt-3" onClick={() => setRetry(value => value + 1)}>
          <RefreshCw className="mr-1 h-3.5 w-3.5" />重试
        </Button>
      </div>}
      {current?.detail?.kind === 'pd' && <PdTestDetail run={current.detail.run} />}
      {current?.detail?.kind === 'load' && <LoadTestDetail detail={current.detail.detail}
        onOpenRun={next => onSelect({ kind: 'load', runKey: next })} />}
    </SheetContent>
  </Sheet>
}
