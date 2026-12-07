'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { ChevronLeft, ChevronRight, Search, RefreshCw, Boxes, Inbox } from 'lucide-react'
import { getApiUrl, API_ENDPOINTS } from '@/lib/api-config'
import { MaterialCode } from '@/components/erp/MaterialCode'
import { MaterialCodesPanel } from '@/components/erp/MaterialCodesPanel'
import { activeCodes, type NewCode } from '@/lib/material-codes'

interface MaterialItem {
  kind: string
  code: string
  material_codes?: NewCode[]   // 新料号(8 位),子件才有;两套号多对多所以是列表
  name: string
  stage: string
  category: string
  maker: string
  maker_part_no: string
  industry_name: string
  related: string
}

const PAGE_SIZE = 50

const KIND_CLS: Record<string, string> = {
  子件: 'bg-violet-100 text-violet-700',
  产品: 'bg-blue-100 text-blue-700',
}

const STAGE_CLS: Record<string, string> = {
  研发: 'bg-amber-100 text-amber-700',
  量产: 'bg-emerald-100 text-emerald-700',
  小批量: 'bg-sky-100 text-sky-700',
  结束: 'bg-slate-200 text-slate-500',
}

export default function MaterialListPage() {
  const router = useRouter()
  const [items, setItems] = useState<MaterialItem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [kindFilter, setKindFilter] = useState<'全部' | '子件' | '产品'>('全部')
  const [stageFilter, setStageFilter] = useState<'全部' | '研发' | '量产'>('全部')
  const [newCodeFilter, setNewCodeFilter] = useState<'全部' | '已编' | '未编'>('全部')
  const [page, setPage] = useState(0)
  const [tab, setTab] = useState<'物料' | '新料号对照'>('物料')
  const [stale, setStale] = useState(false)

  const fetchItems = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const res = await fetch(getApiUrl(API_ENDPOINTS.ERP_MATERIAL_LIST))
      const data = await res.json()
      if (data.success) {
        setItems(data.items || [])
      } else {
        setError(data.error || '加载失败')
      }
    } catch (e) {
      setError('请求失败，请稍后重试')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchItems()
  }, [fetchItems])

  // 本地筛选：搜索 + 类型 + 阶段
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return items.filter((it) => {
      if (kindFilter !== '全部' && it.kind !== kindFilter) return false
      if (stageFilter === '研发' && it.stage !== '研发') return false
      if (stageFilter === '量产' && it.stage !== '量产') return false
      if (newCodeFilter !== '全部') {
        if (it.kind !== '子件') return false
        if ((activeCodes(it.material_codes).length > 0) !== (newCodeFilter === '已编')) return false
      }
      if (q) {
        const hay = [it.code, ...activeCodes(it.material_codes).map((c) => c.code), it.name, it.maker, it.industry_name, it.related, it.category]
          .join(' ')
          .toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [items, query, kindFilter, stageFilter, newCodeFilter])

  // 子件 ZB → 名称(新料号对照里后端没取到名称时补上)
  const zbNames = useMemo(
    () => Object.fromEntries(items.filter((it) => it.kind === '子件' && it.code).map((it) => [it.code, it.name])),
    [items],
  )

  // 对照改过以后切回物料列表时重新取一次
  useEffect(() => {
    if (tab === '物料' && stale) {
      setStale(false)
      fetchItems()
    }
  }, [tab, stale, fetchItems])

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const safePage = Math.min(page, pageCount - 1)
  const paged = filtered.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE)

  useEffect(() => {
    setPage(0)
  }, [query, kindFilter, stageFilter, newCodeFilter])

  const kindBtn = (v: '全部' | '子件' | '产品', label: string) => (
    <button
      onClick={() => setKindFilter(v)}
      className={`px-3 h-8 text-sm rounded-md border transition-colors ${
        kindFilter === v
          ? 'bg-violet-600 text-white border-violet-600'
          : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
      }`}
    >
      {label}
    </button>
  )

  const stageBtn = (v: '全部' | '研发' | '量产', label: string) => (
    <button
      onClick={() => setStageFilter(v)}
      className={`px-3 h-8 text-sm rounded-md border transition-colors ${
        stageFilter === v
          ? 'bg-emerald-600 text-white border-emerald-600'
          : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
      }`}
    >
      {label}
    </button>
  )

  const newCodeBtn = (v: '全部' | '已编' | '未编', label: string) => (
    <button
      onClick={() => setNewCodeFilter(v)}
      className={`px-3 h-8 text-sm rounded-md border transition-colors ${
        newCodeFilter === v
          ? 'bg-violet-600 text-white border-violet-600'
          : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
      }`}
    >
      {label}
    </button>
  )

  const tabBtn = (v: '物料' | '新料号对照') => (
    <button
      onClick={() => setTab(v)}
      className={`px-4 h-9 text-sm border-b-2 -mb-px transition-colors ${
        tab === v ? 'border-violet-600 text-violet-700 font-medium' : 'border-transparent text-slate-500 hover:text-slate-700'
      }`}
    >
      {v}
    </button>
  )

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      {/* 顶部 */}
      <div className="bg-white border-b sticky top-0 z-20 px-4 h-16 flex items-center justify-between shadow-sm">
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" onClick={() => router.push('/erp')} className="text-slate-600">
            <ChevronLeft className="h-4 w-4 mr-1" />
            返回 ERP
          </Button>
          <div className="h-4 w-px bg-slate-200 mx-2"></div>
          <h1 className="font-bold text-xl text-slate-900 flex items-center gap-2">
            <Boxes className="h-5 w-5 text-violet-600" />
            系统物料列表
          </h1>
        </div>

        <div className={`flex items-center gap-3 ${tab === '物料' ? '' : 'invisible'}`}>
          <div className="relative w-64 md:w-80">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input
              placeholder="搜索名称、料号、厂牌..."
              className="pl-9 h-9 bg-slate-50 border-slate-200 focus:bg-white transition-colors"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <Button
            variant="ghost"
            size="icon"
            onClick={fetchItems}
            disabled={loading}
            className="text-slate-500"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
          </Button>
        </div>
      </div>

      {/* 主体 */}
      <div className="flex-1 container mx-auto p-4 md:p-6 max-w-7xl">
        <div className="flex items-center gap-1 border-b border-slate-200 mb-4">
          {tabBtn('物料')}
          {tabBtn('新料号对照')}
        </div>

        {tab === '新料号对照' ? (
          <MaterialCodesPanel zbNames={zbNames} onChanged={() => setStale(true)} />
        ) : (
        <>
        {/* 筛选栏 */}
        <div className="flex flex-wrap items-center gap-3 mb-4">
          <div className="flex items-center gap-1.5">
            <span className="text-sm text-slate-500 mr-1">类型</span>
            {kindBtn('全部', '全部')}
            {kindBtn('子件', '子件')}
            {kindBtn('产品', '产品')}
          </div>
          <div className="h-5 w-px bg-slate-200"></div>
          <div className="flex items-center gap-1.5">
            <span className="text-sm text-slate-500 mr-1">阶段</span>
            {stageBtn('全部', '全部')}
            {stageBtn('研发', '研发')}
            {stageBtn('量产', '量产')}
          </div>
          <div className="h-5 w-px bg-slate-200"></div>
          <div className="flex items-center gap-1.5">
            <span className="text-sm text-slate-500 mr-1">新料号</span>
            {newCodeBtn('全部', '全部')}
            {newCodeBtn('已编', '已编')}
            {newCodeBtn('未编', '未编')}
          </div>
          <div className="ml-auto text-sm text-slate-400">
            共 {filtered.length} 条
          </div>
        </div>

        {/* 表格 */}
        <div className="bg-white rounded-lg border border-slate-200 shadow-sm overflow-hidden">
          <Table>
            <TableHeader className="bg-slate-50">
              <TableRow>
                <TableHead className="w-[80px]">类型</TableHead>
                <TableHead className="w-[160px]">
                  料号
                  <span className="block text-[10px] font-normal text-slate-400">新料号 / ZB</span>
                </TableHead>
                <TableHead className="min-w-[150px]">名称</TableHead>
                <TableHead className="w-[90px]">阶段</TableHead>
                <TableHead className="w-[110px]">分类</TableHead>
                <TableHead className="hidden md:table-cell min-w-[150px]">厂牌 / 通称</TableHead>
                <TableHead className="hidden lg:table-cell min-w-[130px]">关联产品 / 客户</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {loading && filtered.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="h-32 text-center text-slate-500">加载中...</TableCell>
                </TableRow>
              ) : error ? (
                <TableRow>
                  <TableCell colSpan={7} className="h-32 text-center text-red-500">{error}</TableCell>
                </TableRow>
              ) : paged.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={7} className="h-32 text-center text-slate-500">
                    <div className="flex flex-col items-center justify-center">
                      <Inbox className="h-8 w-8 text-slate-300 mb-2" />
                      {query || kindFilter !== '全部' || stageFilter !== '全部' ? '未找到匹配物料' : '暂无数据'}
                    </div>
                  </TableCell>
                </TableRow>
              ) : (
                paged.map((it, idx) => (
                  <TableRow key={`${it.kind}-${it.code}-${idx}`} className="hover:bg-slate-50/50">
                    <TableCell>
                      <Badge className={KIND_CLS[it.kind] || 'bg-slate-100 text-slate-600'}>{it.kind}</Badge>
                    </TableCell>
                    <TableCell>
                      {it.kind === '子件' ? (
                        <MaterialCode zb={it.code} codes={it.material_codes} />
                      ) : (
                        <span className="font-medium font-mono text-violet-700">{it.code || '-'}</span>
                      )}
                    </TableCell>
                    <TableCell className="font-medium text-slate-900">{it.name || '-'}</TableCell>
                    <TableCell>
                      {it.stage ? (
                        <Badge className={STAGE_CLS[it.stage] || 'bg-slate-100 text-slate-600'}>{it.stage}</Badge>
                      ) : (
                        <span className="text-slate-300">-</span>
                      )}
                    </TableCell>
                    <TableCell className="text-slate-600">{it.category || '-'}</TableCell>
                    <TableCell className="hidden md:table-cell text-slate-600">
                      {it.kind === '子件' ? (
                        <span>
                          {it.maker || '-'}
                          {it.industry_name ? <span className="text-slate-400"> · {it.industry_name}</span> : null}
                        </span>
                      ) : (
                        <span className="text-slate-300">-</span>
                      )}
                    </TableCell>
                    <TableCell className="hidden lg:table-cell text-slate-600">{it.related || '-'}</TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </div>

        {/* 分页 */}
        {pageCount > 1 && (
          <div className="flex items-center justify-between mt-4">
            <div className="text-sm text-slate-500">
              第 {safePage + 1} / {pageCount} 页
            </div>
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={safePage <= 0}
                onClick={() => setPage((p) => Math.max(0, p - 1))}
              >
                <ChevronLeft className="h-4 w-4 mr-1" />
                上一页
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={safePage >= pageCount - 1}
                onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
              >
                下一页
                <ChevronRight className="h-4 w-4 ml-1" />
              </Button>
            </div>
          </div>
        )}
        </>
        )}
      </div>
    </div>
  )
}
