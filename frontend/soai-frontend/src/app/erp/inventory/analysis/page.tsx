'use client'

import { useState, useEffect } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { 
  Table, 
  TableBody, 
  TableCell, 
  TableHead, 
  TableHeader, 
  TableRow 
} from '@/components/ui/table'
import { ChevronLeft, RefreshCw, Calculator, Info } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { getApiUrl, API_ENDPOINTS } from '@/lib/api-config'
import {
  HoverCard,
  HoverCardContent,
  HoverCardTrigger,
} from "@/components/ui/hover-card"

export default function InventoryAnalysisPage() {
  const router = useRouter()
  const [records, setRecords] = useState<any[]>([])
  const [loading, setLoading] = useState(false)

  const fetchAnalysis = async () => {
    setLoading(true)
    try {
      const res = await fetch(getApiUrl(API_ENDPOINTS.ERP_INVENTORY_ANALYSIS))
      const data = await res.json()
      if (data.success) {
        setRecords(data.records)
      }
    } catch (e) {
      console.error('Failed to fetch analysis', e)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    fetchAnalysis()
  }, [])

  // 数据分组逻辑
  const groupedRecords = records.reduce((acc: any, rec) => {
    const productName = rec.related_product || '未关联产品'
    if (!acc[productName]) {
      acc[productName] = []
    }
    acc[productName].push(rec)
    return acc
  }, {})

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      <div className="bg-white border-b sticky top-0 z-20 px-4 h-16 flex items-center justify-between shadow-sm">
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" onClick={() => router.push('/erp')} className="text-slate-600">
            <ChevronLeft className="h-4 w-4 mr-1" />
            返回 ERP
          </Button>
          <div className="h-4 w-px bg-slate-200 mx-2"></div>
          <h1 className="font-bold text-xl text-slate-900 flex items-center gap-2">
            <Calculator className="h-5 w-5 text-blue-600" />
            库存历史回溯
          </h1>
        </div>
        <Button variant="outline" onClick={fetchAnalysis} disabled={loading}>
          <RefreshCw className={`h-4 w-4 mr-2 ${loading ? 'animate-spin' : ''}`} />
          重新计算
        </Button>
      </div>

      <div className="flex-1 container mx-auto p-4 md:p-8 max-w-6xl">
        <div className="mb-6">
           <h2 className="text-lg font-semibold text-slate-800">计算结果预览</h2>
           <p className="text-sm text-slate-500">
             系统已按关联产品为您自动分组。计算逻辑：遍历关联采购订单 &rarr; 拆分合并采购项 &rarr; 获取对应物料数量并求和。
           </p>
        </div>

        {records.length === 0 && !loading ? (
          <Card className="p-20 text-center text-slate-400">
            <Info className="h-10 w-10 mx-auto mb-2 opacity-20" />
            暂无数据或计算中...
          </Card>
        ) : (
          <div className="space-y-10">
            {Object.keys(groupedRecords).map((productName) => (
              <div key={productName} className="space-y-4">
                <div className="flex items-center gap-3 bg-slate-200/50 p-3 rounded-lg border border-slate-200">
                   <div className="h-2 w-2 rounded-full bg-blue-500" />
                   <h3 className="font-bold text-slate-900">{productName}</h3>
                   <span className="text-xs text-slate-500 bg-white px-2 py-0.5 rounded-full border border-slate-200">
                     {groupedRecords[productName].length} 种物料
                   </span>
                </div>
                
                <Card className="border-none shadow-sm overflow-hidden">
                  <Table>
                    <TableHeader className="bg-slate-50/50">
                      <TableRow>
                        <TableHead className="pl-6 w-[250px]">物料名称</TableHead>
                        <TableHead className="w-[180px]">物料序列号</TableHead>
                        <TableHead className="text-center w-[120px]">关联订单数</TableHead>
                        <TableHead className="text-right w-[150px]">历史总采购量</TableHead>
                        <TableHead className="w-[120px]">计算详情</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {groupedRecords[productName].map((rec: any) => (
                        <TableRow key={rec.id} className="hover:bg-slate-50/30">
                          <TableCell className="font-medium pl-6">{rec.name}</TableCell>
                          <TableCell>
                            <span className="font-mono text-xs text-blue-600 bg-blue-50 px-2 py-1 rounded">
                              {rec.serial_no || '无序列号'}
                            </span>
                          </TableCell>
                          <TableCell className="text-center text-slate-500 text-sm">
                            {rec.linked_count} 单
                          </TableCell>
                          <TableCell className="text-right font-bold text-slate-900">
                            {rec.total_history.toLocaleString()}
                          </TableCell>
                          <TableCell>
                            <HoverCard>
                              <HoverCardTrigger asChild>
                                <Button variant="ghost" size="sm" className="h-8 text-slate-400 text-xs">
                                  <Info className="h-3.5 w-3.5 mr-1" />
                                  查看来源
                                </Button>
                              </HoverCardTrigger>
                              <HoverCardContent className="w-80 bg-white shadow-2xl z-50 border border-slate-200 p-4">
                                <div className="space-y-3">
                                  <h4 className="text-sm font-bold text-slate-900 border-b pb-2">采购数据溯源</h4>
                                  <div className="max-h-60 overflow-y-auto pr-1">
                                    {rec.breakdown.length > 0 ? (
                                      rec.breakdown.map((line: string, i: number) => (
                                        <div key={i} className="text-xs text-slate-600 border-b border-slate-50 last:border-0 py-2 flex justify-between items-center">
                                          <span className="font-medium text-slate-400">{line.split(':')[0]}</span>
                                          <span className={`font-mono ${line.includes('未找到') || line.includes('错误') ? 'text-red-500 bg-red-50 px-1 rounded' : 'text-green-600 font-bold'}`}>
                                            {line.split(':')[1]}
                                          </span>
                                        </div>
                                      ))
                                    ) : (
                                      <div className="text-xs text-slate-400 py-4 text-center italic">该物料暂无关联采购记录</div>
                                    )}
                                  </div>
                                </div>
                              </HoverCardContent>
                            </HoverCard>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </Card>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
