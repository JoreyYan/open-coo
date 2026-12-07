'use client'

import { useEffect, useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Plus, Download, Copy, ArrowLeft, RefreshCw } from 'lucide-react'
import Link from 'next/link'


interface Quote {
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
}

export default function QuotesListPage() {
  const [quotes, setQuotes] = useState<Quote[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  async function fetchQuotes() {
    setLoading(true)
    setError('')
    try {
      const res = await fetch('/api/erp/quotes')
      const data = await res.json()
      if (data.success) {
        setQuotes(data.quotes)
      } else {
        setError(data.error || '加载失败')
      }
    } catch (e) {
      setError('网络请求失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { fetchQuotes() }, [])

  function handleCopy(quote: Quote) {
    const text = `报价单号：${quote.quote_number}\n客户：${quote.customer}\n产品：${quote.product}\n有效期至：${quote.expires_at}`
    navigator.clipboard.writeText(text)
      .then(() => alert('已复制报价信息'))
  }

  return (
    <div className="min-h-screen bg-slate-50 py-8">
      <div className="container mx-auto px-4 max-w-6xl">
        {/* 顶部导航 */}
        <div className="flex items-center justify-between mb-6">
          <div className="flex items-center gap-3">
            <Link href="/erp">
              <Button variant="ghost" size="sm" className="gap-1">
                <ArrowLeft className="h-4 w-4" /> 返回 ERP
              </Button>
            </Link>
            <div>
              <h1 className="text-2xl font-bold text-slate-900">报价记录</h1>
              <p className="text-sm text-slate-500">共 {quotes.length} 条报价</p>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={fetchQuotes} disabled={loading}>
              <RefreshCw className={`h-4 w-4 mr-1 ${loading ? 'animate-spin' : ''}`} />
              刷新
            </Button>
            <Link href="/erp/quotes/new">
              <Button size="sm" className="bg-orange-600 hover:bg-orange-700">
                <Plus className="h-4 w-4 mr-1" /> 新建报价
              </Button>
            </Link>
          </div>
        </div>

        {error && (
          <div className="mb-4 p-3 bg-red-50 border border-red-200 rounded-md text-red-700 text-sm">
            {error}
          </div>
        )}

        {loading ? (
          <div className="text-center py-20 text-slate-400">加载中...</div>
        ) : quotes.length === 0 ? (
          <Card className="border-none shadow-md">
            <CardContent className="text-center py-20 text-slate-400">
              暂无报价记录，
              <Link href="/erp/quotes/new" className="text-orange-600 hover:underline ml-1">
                立即新建
              </Link>
            </CardContent>
          </Card>
        ) : (
          <Card className="border-none shadow-md">
            <CardContent className="p-0">
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b bg-slate-50 text-slate-600">
                      <th className="text-left px-4 py-3 font-medium">报价单号</th>
                      <th className="text-left px-4 py-3 font-medium">客户</th>
                      <th className="text-left px-4 py-3 font-medium">产品</th>
                      <th className="text-left px-4 py-3 font-medium">报价日期</th>
                      <th className="text-left px-4 py-3 font-medium">有效期至</th>
                      <th className="text-left px-4 py-3 font-medium">状态</th>
                      <th className="text-right px-4 py-3 font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {quotes.map((q) => (
                      <tr key={q.record_id} className="border-b hover:bg-slate-50 transition-colors">
                        <td className="px-4 py-3">
                          <Link
                            href={`/erp/quotes/${q.record_id}`}
                            className="font-mono text-orange-600 hover:underline font-medium"
                          >
                            {q.quote_number}
                          </Link>
                        </td>
                        <td className="px-4 py-3 text-slate-700">{q.customer}</td>
                        <td className="px-4 py-3 text-slate-700">
                          <div>{q.product}</div>
                          {q.part_number && (
                            <div className="text-xs text-slate-400 font-mono">{q.part_number}</div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-slate-500">{q.quote_date}</td>
                        <td className="px-4 py-3 text-slate-500">{q.expires_at}</td>
                        <td className="px-4 py-3">
                          <Badge
                            variant={q.is_valid ? 'default' : 'secondary'}
                            className={q.is_valid ? 'bg-green-100 text-green-700' : 'bg-gray-100 text-gray-500'}
                          >
                            {q.is_valid ? '有效' : '已过期'}
                          </Badge>
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="flex gap-1 justify-end">
                            {q.pdf_file_token && (
                              <Link href={`/erp/quotes/${q.record_id}`}>
                                <Button variant="ghost" size="sm" title="查看/下载">
                                  <Download className="h-4 w-4" />
                                </Button>
                              </Link>
                            )}
                            <Button
                              variant="ghost"
                              size="sm"
                              title="复制报价信息"
                              onClick={() => handleCopy(q)}
                            >
                              <Copy className="h-4 w-4" />
                            </Button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  )
}
