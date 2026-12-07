'use client'

import { useState, useEffect } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { 
  Table, 
  TableBody, 
  TableCell, 
  TableHead, 
  TableHeader, 
  TableRow 
} from '@/components/ui/table'
import { 
  ChevronLeft, 
  ExternalLink, 
  Search, 
  Package, 
  Plus, 
  RefreshCw,
  Copy,
  Info
} from 'lucide-react'
import { 
  Sheet, 
  SheetContent, 
  SheetHeader, 
  SheetTitle, 
  SheetTrigger,
  SheetDescription
} from '@/components/ui/sheet'
import { useRouter } from 'next/navigation'
import { getApiUrl, API_ENDPOINTS } from '@/lib/api-config'
import { SITE } from '@/lib/site'

export default function MaterialLibraryPage() {
  const router = useRouter()
  // 飞书表单链接 (申请料号)
  const FORM_URL = SITE.MATERIAL_APPLY_FORM_URL

  const [records, setRecords] = useState<any[]>([])
  const [loading, setLoading] = useState(false)
  const [query, setQuery] = useState('')
  const [isSheetOpen, setIsSheetOpen] = useState(false)

  const fetchRecords = async (searchQuery: string = '') => {
    setLoading(true)
    try {
      const url = `${getApiUrl(API_ENDPOINTS.ERP_MATERIAL_RECORDS)}?query=${encodeURIComponent(searchQuery)}`
      const res = await fetch(url)
      const data = await res.json()
      if (data.success) {
        setRecords(data.records)
      }
    } catch (e) {
      console.error('Failed to fetch materials', e)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    const timer = setTimeout(() => {
      fetchRecords(query)
    }, 500)
    return () => clearTimeout(timer)
  }, [query])

  const copyCode = (code: string) => {
    navigator.clipboard.writeText(code)
    // 可以加一个 toast 提示，这里从简
  }

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      {/* 顶部导航 */}
      <div className="bg-white border-b sticky top-0 z-20 px-4 h-16 flex items-center justify-between shadow-sm">
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" onClick={() => router.push('/erp')} className="text-slate-600">
            <ChevronLeft className="h-4 w-4 mr-1" />
            返回 ERP
          </Button>
          <div className="h-4 w-px bg-slate-200 mx-2"></div>
          <h1 className="font-bold text-xl text-slate-900 flex items-center gap-2">
            <Package className="h-5 w-5 text-purple-600" />
            成品料号申请
          </h1>
        </div>

        <div className="flex items-center gap-3">
          <div className="relative w-64 md:w-80 hidden md:block">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
            <Input 
              placeholder="搜索料号、名称、客户..." 
              className="pl-9 h-9 bg-slate-50 border-slate-200 focus:bg-white transition-colors"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>

          <Button 
            variant="ghost" 
            size="icon" 
            onClick={() => fetchRecords(query)} 
            disabled={loading}
            className="text-slate-500"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
          </Button>
          
          <Sheet open={isSheetOpen} onOpenChange={setIsSheetOpen}>
            <SheetTrigger asChild>
              <Button className="bg-purple-600 hover:bg-purple-700 shadow-md h-9">
                <Plus className="h-4 w-4 mr-2" />
                申请新料号
              </Button>
            </SheetTrigger>
            <SheetContent side="right" className="w-full sm:max-w-2xl p-0 flex flex-col border-l-0 shadow-2xl">
              <SheetHeader className="p-6 border-b bg-slate-50">
                <div className="flex justify-between items-center">
                   <div>
                     <SheetTitle className="text-xl font-bold">新料号申请</SheetTitle>
                     <SheetDescription>请填写下方表单，提交后需等待审核通过</SheetDescription>
                   </div>
                   <Button variant="outline" size="sm" asChild className="text-xs">
                      <a href={FORM_URL} target="_blank" rel="noreferrer">
                        <ExternalLink className="h-3 w-3 mr-1" />
                        外部打开
                      </a>
                   </Button>
                </div>
              </SheetHeader>
              <div className="flex-1 overflow-hidden">
                <iframe 
                  src={FORM_URL} 
                  className="w-full h-full border-0"
                  allow="camera; microphone; geolocation"
                  title="申请料号表单"
                />
              </div>
            </SheetContent>
          </Sheet>
        </div>
      </div>

      {/* 列表主体 */}
      <div className="flex-1 container mx-auto p-4 md:p-6 max-w-7xl">
        <div className="md:hidden mb-4">
           <Input 
              placeholder="搜索料号、名称、客户..." 
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
        </div>

        <div className="bg-white rounded-lg border border-slate-200 shadow-sm overflow-hidden">
          <Table>
            <TableHeader className="bg-slate-50">
              <TableRow>
                <TableHead className="w-[180px]">料号</TableHead>
                <TableHead className="min-w-[150px]">产品名称</TableHead>
                <TableHead className="w-[120px]">客户</TableHead>
                <TableHead className="w-[100px]">形态</TableHead>
                <TableHead className="w-[120px]">绕线方式</TableHead>
                <TableHead className="hidden md:table-cell">说明</TableHead>
                <TableHead className="w-[80px] text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {records.length === 0 && !loading ? (
                <TableRow>
                  <TableCell colSpan={7} className="h-32 text-center text-slate-500">
                    <div className="flex flex-col items-center justify-center">
                      <Info className="h-8 w-8 text-slate-300 mb-2" />
                      {query ? '未找到相关料号' : '暂无数据'}
                    </div>
                  </TableCell>
                </TableRow>
              ) : (
                records.map((rec) => (
                  <TableRow key={rec.id} className="hover:bg-slate-50/50">
                    <TableCell className="font-medium font-mono text-purple-700">
                      {rec.code}
                    </TableCell>
                    <TableCell className="font-medium text-slate-900">
                      {rec.name || '-'}
                    </TableCell>
                    <TableCell>
                      {rec.client ? (
                        <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-blue-50 text-blue-700">
                          {rec.client}
                        </span>
                      ) : '-'}
                    </TableCell>
                    <TableCell className="text-slate-600 text-sm">{rec.form || '-'}</TableCell>
                    <TableCell className="text-slate-600 text-sm">{rec.winding || '-'}</TableCell>
                    <TableCell className="hidden md:table-cell text-slate-500 text-xs max-w-xs truncate" title={rec.desc}>
                      {rec.desc || '-'}
                    </TableCell>
                    <TableCell className="text-right">
                      <Button 
                        variant="ghost" 
                        size="sm" 
                        className="h-8 w-8 p-0 text-slate-400 hover:text-purple-600"
                        onClick={() => copyCode(rec.code)}
                        title="复制料号"
                      >
                        <Copy className="h-4 w-4" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </div>
        
        {loading && (
          <div className="py-4 text-center text-sm text-slate-400">
            加载中...
          </div>
        )}
        
        <div className="mt-4 text-xs text-center text-slate-400">
          共显示 {records.length} 条记录
        </div>
      </div>
    </div>
  )
}
