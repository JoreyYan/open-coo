'use client'

import { useEffect, useState } from 'react'
import { useParams } from 'next/navigation'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ArrowLeft, Download, Copy } from 'lucide-react'
import Link from 'next/link'


interface QuoteDetail {
  record_id: string
  quote_number: string
  customer: string
  product: string
  part_number: string
  quote_date: string
  expires_at: string
  validity_days: number
  is_valid: boolean
  total_ref: number
  pdf_file_token: string
  notes: string
  creator: string
  tiers: { qty_desc: string; unit_price: number }[]
}

export default function QuoteDetailPage() {
  const { id } = useParams<{ id: string }>()
  const [quote, setQuote] = useState<QuoteDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!id) return
    fetch('/api/erp/quotes')
      .then(r => r.json())
      .then(data => {
        if (data.success) {
          const found = data.quotes.find((q: QuoteDetail) => q.record_id === id)
          if (found) {
            // 解析 tiers（后端存储为 JSON 字符串，已在列表接口中返回）
            try {
              const tiersStr = (found as any).tiers_json
              found.tiers = tiersStr ? JSON.parse(tiersStr) : []
            } catch {
              found.tiers = []
            }
            setQuote(found)
          } else {
            setError('未找到该报价记录')
          }
        } else {
          setError(data.error || '加载失败')
        }
      })
      .catch(() => setError('网络请求失败'))
      .finally(() => setLoading(false))
  }, [id])

  function handleCopy() {
    if (!quote) return
    const text = [
      `报价单号：${quote.quote_number}`,
      `客户：${quote.customer}`,
      `产品：${quote.product}（${quote.part_number}）`,
      `报价日期：${quote.quote_date}`,
      `有效期至：${quote.expires_at}`,
      quote.notes ? `备注：${quote.notes}` : '',
    ].filter(Boolean).join('\n')
    navigator.clipboard.writeText(text).then(() => alert('已复制报价信息'))
  }

  if (loading) {
    return (
      <div className="min-h-screen bg-slate-50 flex items-center justify-center text-slate-400">
        加载中...
      </div>
    )
  }

  if (error || !quote) {
    return (
      <div className="min-h-screen bg-slate-50 py-8">
        <div className="container mx-auto px-4 max-w-3xl">
          <Link href="/erp/quotes">
            <Button variant="ghost" size="sm" className="mb-4 gap-1">
              <ArrowLeft className="h-4 w-4" /> 返回列表
            </Button>
          </Link>
          <div className="p-4 bg-red-50 border border-red-200 rounded-md text-red-700">
            {error || '记录不存在'}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8">
      <div className="container mx-auto px-4 max-w-3xl">
        {/* 顶部导航 */}
        <div className="flex items-center justify-between mb-6">
          <div className="flex items-center gap-3">
            <Link href="/erp/quotes">
              <Button variant="ghost" size="sm" className="gap-1">
                <ArrowLeft className="h-4 w-4" /> 返回列表
              </Button>
            </Link>
            <div>
              <h1 className="text-xl font-bold text-slate-900 font-mono">{quote.quote_number}</h1>
              <Badge
                className={`mt-1 ${quote.is_valid ? 'bg-green-100 text-green-700' : 'bg-gray-100 text-gray-500'}`}
              >
                {quote.is_valid ? '有效' : '已过期'}
              </Badge>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={handleCopy} className="gap-1">
              <Copy className="h-4 w-4" /> 复制信息
            </Button>
            {quote.pdf_file_token && (
              <a
                href={`/api/erp/quote/download/${quote.pdf_file_token}`}
                target="_blank"
                rel="noopener noreferrer"
              >
                <Button size="sm" className="bg-orange-600 hover:bg-orange-700 gap-1">
                  <Download className="h-4 w-4" /> 下载 PDF
                </Button>
              </a>
            )}
          </div>
        </div>

        {/* 基本信息 */}
        <Card className="border-none shadow-md mb-4">
          <CardHeader className="pb-2">
            <CardTitle className="text-base">基本信息</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-2 gap-x-8 gap-y-3 text-sm">
              <div className="flex gap-2">
                <span className="text-slate-500 w-20 shrink-0">客户</span>
                <span className="font-medium">{quote.customer}</span>
              </div>
              <div className="flex gap-2">
                <span className="text-slate-500 w-20 shrink-0">报价日期</span>
                <span>{quote.quote_date}</span>
              </div>
              <div className="flex gap-2">
                <span className="text-slate-500 w-20 shrink-0">产品名称</span>
                <span className="font-medium">{quote.product}</span>
              </div>
              <div className="flex gap-2">
                <span className="text-slate-500 w-20 shrink-0">有效期至</span>
                <span>{quote.expires_at}（{quote.validity_days} 天）</span>
              </div>
              <div className="flex gap-2">
                <span className="text-slate-500 w-20 shrink-0">产品料号</span>
                <span className="font-mono text-xs">{quote.part_number || '—'}</span>
              </div>
              <div className="flex gap-2">
                <span className="text-slate-500 w-20 shrink-0">创建人</span>
                <span>{quote.creator || '—'}</span>
              </div>
            </div>
            {quote.notes && (
              <div className="mt-3 pt-3 border-t text-sm">
                <span className="text-slate-500">备注：</span>
                <span className="text-slate-700">{quote.notes}</span>
              </div>
            )}
          </CardContent>
        </Card>

        {/* 梯度报价 */}
        {quote.tiers && quote.tiers.length > 0 && (
          <Card className="border-none shadow-md mb-4">
            <CardHeader className="pb-2">
              <CardTitle className="text-base">梯度报价</CardTitle>
            </CardHeader>
            <CardContent>
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b text-slate-500">
                    <th className="text-left py-2 font-medium">序号</th>
                    <th className="text-left py-2 font-medium">数量区间</th>
                    <th className="text-right py-2 font-medium">含税单价（元）</th>
                  </tr>
                </thead>
                <tbody>
                  {quote.tiers.map((t, i) => (
                    <tr key={i} className="border-b last:border-0">
                      <td className="py-2 text-slate-400">{i + 1}</td>
                      <td className="py-2">{t.qty_desc}</td>
                      <td className="py-2 text-right font-bold text-orange-700">
                        ¥ {Number(t.unit_price).toFixed(2)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        )}

        {/* 无 PDF 提示 */}
        {!quote.pdf_file_token && (
          <div className="p-3 bg-yellow-50 border border-yellow-200 rounded-md text-yellow-700 text-sm">
            PDF 尚未生成或上传失败，请检查飞书 Bitable 记录。
          </div>
        )}
      </div>
    </div>
  )
}
