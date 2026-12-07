'use client'

import { useState, useEffect, Suspense } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ChevronLeft, ExternalLink, RefreshCw, FileText, CheckCircle, Loader2 } from 'lucide-react'
import { useRouter, useSearchParams } from 'next/navigation'
import { getApiUrl, API_ENDPOINTS } from '@/lib/api-config'
import { SITE } from '@/lib/site'

interface DraftImport {
  desc: string
  qty: string
  unit: string
  price: string
  remark: string
  purpose: string
  record_id: string
}

function ProcurementApplyInner() {
  const router = useRouter()
  const searchParams = useSearchParams()
  // 飞书表单链接
  const FORM_URL = SITE.PROCUREMENT_APPLY_FORM_URL

  const [records, setRecords] = useState<any[]>([])
  const [loading, setLoading] = useState(false)
  const [generatingId, setGeneratingId] = useState<string | null>(null)
  const [draftImport, setDraftImport] = useState<DraftImport | null>(null)

  const fetchRecentRecords = async () => {
    setLoading(true)
    try {
      const res = await fetch(getApiUrl(API_ENDPOINTS.ERP_RECENT_RECORDS))
      const data = await res.json()
      if (data.success) {
        setRecords(data.records)
      }
    } catch (e) {
      console.error('Failed to fetch records', e)
    } finally {
      setLoading(false)
    }
  }

  const handleGeneratePO = async (recordId: string) => {
    setGeneratingId(recordId)
    try {
      const res = await fetch(getApiUrl(API_ENDPOINTS.ERP_GENERATE_PO), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: recordId })
      })
      const data = await res.json()
      if (data.success) {
        // 刷新列表以更新状态
        await fetchRecentRecords()
      } else {
        alert(`生成失败: ${data.error}`)
      }
    } catch (e) {
      alert('网络错误，请重试')
    } finally {
      setGeneratingId(null)
    }
  }

  // 初始加载一次
  useEffect(() => {
    fetchRecentRecords()
  }, [])

  // 从草单审批跳转过来时，读取预填参数
  useEffect(() => {
    if (searchParams.get('from_draft') === '1') {
      setDraftImport({
        desc: searchParams.get('desc') || '',
        qty: searchParams.get('qty') || '',
        unit: searchParams.get('unit') || '',
        price: searchParams.get('price') || '',
        remark: searchParams.get('remark') || '',
        purpose: searchParams.get('purpose') || '',
        record_id: searchParams.get('record_id') || '',
      })
    }
  }, [searchParams])

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      {/* 顶部简易导航 */}
      <div className="bg-white border-b sticky top-0 z-10 px-4 h-14 flex items-center justify-between shadow-sm">
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" onClick={() => router.back()} className="text-slate-600">
            <ChevronLeft className="h-4 w-4 mr-1" />
            返回 ERP
          </Button>
          <div className="h-4 w-px bg-slate-200 mx-2"></div>
          <span className="font-semibold text-slate-800">填写采购申请单</span>
        </div>
        <Button variant="ghost" size="sm" asChild className="text-slate-500 text-xs">
          <a href={FORM_URL} target="_blank" rel="noreferrer">
            <ExternalLink className="h-3 w-3 mr-1" />
            在飞书打开
          </a>
        </Button>
      </div>

      {/* 草单导入提示条 */}
      {draftImport && (
        <div className="bg-blue-50 border-b border-blue-200 px-4 py-3">
          <div className="text-sm text-blue-800 font-medium mb-2">
            📋 已从草单导入内容，请确认后提交正式申购
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-x-6 gap-y-1 text-xs text-blue-700">
            {draftImport.desc && <span><b>采购内容：</b>{draftImport.desc}</span>}
            {draftImport.qty && <span><b>数量：</b>{draftImport.qty}</span>}
            {draftImport.unit && <span><b>单位：</b>{draftImport.unit}</span>}
            {draftImport.price && <span><b>单价：</b>{draftImport.price}</span>}
            {draftImport.purpose && <span><b>用途：</b>{draftImport.purpose}</span>}
            {draftImport.remark && <span><b>备注：</b>{draftImport.remark}</span>}
          </div>
        </div>
      )}

      <div className="flex-1 flex flex-col lg:flex-row h-[calc(100vh-3.5rem)]">
        {/* 左侧：嵌入表单 (占据大部分空间) */}
        <div className="flex-1 p-4 lg:p-6 overflow-hidden flex flex-col">
          <Card className="w-full h-full flex flex-col shadow-lg border-0 overflow-hidden bg-white">
            <iframe 
              src={FORM_URL} 
              className="w-full flex-1 border-0"
              allow="camera; microphone; geolocation"
              title="采购申请表单"
            />
          </Card>
        </div>

        {/* 右侧：最近提交记录与操作 (宽度固定) */}
        <div className="w-full lg:w-96 bg-white border-l border-slate-200 flex flex-col">
          <div className="p-4 border-b border-slate-100 flex items-center justify-between bg-slate-50">
            <h3 className="font-semibold text-slate-800 flex items-center gap-2">
              <FileText className="h-4 w-4 text-blue-600" />
              待处理申请
            </h3>
            <Button variant="ghost" size="icon" onClick={fetchRecentRecords} disabled={loading}>
              <RefreshCw className={`h-4 w-4 text-slate-500 ${loading ? 'animate-spin' : ''}`} />
            </Button>
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-3">
            {records.length === 0 && !loading && (
              <div className="text-center py-8 text-slate-400 text-sm">
                暂无最近记录
                <br />
                提交表单后请点击刷新
              </div>
            )}

            {records.map((rec) => (
              <Card key={rec.record_id} className="border border-slate-100 shadow-sm hover:shadow-md transition-shadow">
                <CardContent className="p-3">
                  <div className="flex justify-between items-start mb-2">
                    <div>
                      <div className="font-medium text-slate-900 text-sm">{rec.item_desc || '未命名物料'}</div>
                      <div className="text-xs text-slate-500 mt-0.5">单号: {rec.order_no}</div>
                    </div>
                    <div className="text-xs px-2 py-0.5 bg-slate-100 text-slate-600 rounded-full">
                      {rec.status}
                    </div>
                  </div>
                  
                  <div className="text-xs text-slate-500 mb-3 truncate">
                    供应商: {rec.supplier || '-'}
                  </div>

                  <div className="flex justify-end">
                    {rec.has_pdf ? (
                      <Button variant="outline" size="sm" className="h-7 text-xs bg-green-50 text-green-700 border-green-200 hover:bg-green-100 w-full" disabled>
                        <CheckCircle className="h-3 w-3 mr-1.5" />
                        采购单已生成
                      </Button>
                    ) : (
                      <Button 
                        size="sm" 
                        className="h-7 text-xs w-full bg-blue-600 hover:bg-blue-700"
                        onClick={() => handleGeneratePO(rec.record_id)}
                        disabled={generatingId === rec.record_id}
                      >
                        {generatingId === rec.record_id ? (
                          <>
                            <Loader2 className="h-3 w-3 mr-1.5 animate-spin" />
                            生成中...
                          </>
                        ) : (
                          '⚡ 生成采购单 PDF'
                        )}
                      </Button>
                    )}
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

export default function ProcurementApplyPage() {
  return (
    <Suspense>
      <ProcurementApplyInner />
    </Suspense>
  )
}
