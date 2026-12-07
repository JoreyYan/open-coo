'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { API_BASE_URL } from '@/lib/api-config'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { ArrowLeft, Download, Loader2, MonitorDown } from 'lucide-react'
import { SITE } from '@/lib/site'

interface ReleaseInfo {
  ok: boolean
  version: string
  notes: string
  file_name: string
  file_size: number
  published_at: number | null
  error?: string
}

function fmtSize(b: number) {
  if (!b) return '—'
  return `${(b / 1024 / 1024).toFixed(1)} MB`
}
function fmtTime(ms: number | null) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

export default function SoftwarePage() {
  const [info, setInfo] = useState<ReleaseInfo | null>(null)
  const [loading, setLoading] = useState(true)
  const [software, setSoftware] = useState<'smarton' | 'moduletest' | 'pdtest' | 'soai-rd'>('smarton')

  useEffect(() => {
    const selected = new URLSearchParams(window.location.search).get('software')
    if (selected === 'smarton' || selected === 'moduletest' || selected === 'pdtest' || selected === 'soai-rd') setSoftware(selected)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setInfo(null)
    fetch(`${API_BASE_URL}/api/erp/software/latest?software=${software}`, { signal: controller.signal })
      .then(r => r.json())
      .then(setInfo)
      .catch(() => { if (!controller.signal.aborted) setInfo(null) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [software])

  return (
    <div className="container mx-auto p-6 max-w-3xl space-y-4">
      <div className="flex items-center gap-3">
        <Link href="/erp"><Button variant="ghost" size="sm"><ArrowLeft className="h-4 w-4 mr-1" />返回 ERP</Button></Link>
        <div>
          <h1 className="text-2xl font-bold">软件下载</h1>
          <p className="text-sm text-slate-500">安装包来自发版通道，此页始终提供最新版本</p>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        {([['smarton', '变压器测试系统'], ['moduletest', '拉载测试'], ['pdtest', 'PD 局放测试'], ['soai-rd', 'SOAI 插件']] as const).map(([k, label]) => (
          <Button key={k} variant={software === k ? 'default' : 'outline'} size="sm"
                  onClick={() => { setSoftware(k); window.history.replaceState(null, '', `/erp/software?software=${k}`) }}>{label}</Button>
        ))}
      </div>

      <Card>
        <CardHeader className="pb-2"><CardTitle className="text-base flex items-center gap-2"><MonitorDown className="h-5 w-5 text-blue-600" />最新版本</CardTitle></CardHeader>
        <CardContent className="space-y-4">
          {loading ? (
            <div className="flex justify-center py-8"><Loader2 className="h-6 w-6 animate-spin text-slate-400" /></div>
          ) : !info?.ok ? (
            <div className="text-sm text-rose-600 py-4">获取版本信息失败：{info?.error || '网络错误'}</div>
          ) : (
            <>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
                <div><div className="text-xs text-slate-500">版本号</div><div className="font-mono font-bold text-lg">v{info.version}</div></div>
                <div><div className="text-xs text-slate-500">大小</div><div className="font-mono">{fmtSize(info.file_size)}</div></div>
                <div><div className="text-xs text-slate-500">发布时间</div><div>{fmtTime(info.published_at)}</div></div>
                <div><div className="text-xs text-slate-500">文件</div><div className="font-mono text-xs break-all">{info.file_name}</div></div>
              </div>
              {info.notes && <div className="text-sm text-slate-600 bg-slate-50 rounded px-3 py-2">更新说明：{info.notes}</div>}
              <a href={`${API_BASE_URL}/api/erp/software/download?software=${software}`}>
                <Button className="w-full h-12 text-base mt-2"><Download className="h-5 w-5 mr-2" />下载安装包 (zip)</Button>
              </a>
            </>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2"><CardTitle className="text-base">新机器部署步骤</CardTitle></CardHeader>
        <CardContent>
          {software === 'pdtest' ? (
            <ol className="text-sm text-slate-600 space-y-1.5 list-decimal list-inside">
              <li>完整解压 ZIP 到本地可写目录，双击 <span className="font-mono">Start.cmd</span>；已含运行环境，无需安装 Python。</li>
              <li>首次启动填写公司、产线和工位，使用“PD线上配方”页面生成的工位同步码登记；原有配置和记录继续保留。电脑需安装厂商 VISA 或 NI-VISA 驱动。</li>
              <li>在“PD 配方配置”中读取 Method、修改阶段参数、保存配方版本，再“下发仪器并读回核对”。</li>
              <li>输入产品序号，确认接线与防护后开始测试；测完自动上传，断网和重启后自动补传。</li>
              <li>到 <Link href="/erp/pdtest" className="text-blue-600 underline">PD 局放测试</Link> 查看曲线、配方版本、阶段参数与仪器结果。</li>
              <li>软件启动及每小时自动检查更新；测试结束且仪器通信断开后安装并重启，保留全部配置、历史和待补传记录。v0.4首次需手动安装新版，保留原软件的 <span className="font-mono">data</span> 目录。</li>
            </ol>
          ) : software === 'soai-rd' ? (
            <ol className="text-sm text-slate-600 space-y-1.5 list-decimal list-inside">
              <li>用于 Windows 版 Codex：记录研发进展，并按对话要求上传承认书、图纸、报告到 ERP 技术文档中心。</li>
              <li>下载 ZIP 后<b>完整解压</b>，双击 <span className="font-mono">安装SOAI插件.cmd</span>；包内自带 Python，无需另外安装。</li>
              <li>已安装的同事直接运行新版安装程序，沿用已保存的个人令牌；首次安装按提示配置本人令牌。</li>
              <li>安装完成后在 Codex <b>新开会话</b>，说“把这份承认书上传到技术文档中心，产品为 XXX，版本 B”。</li>
              <li>已有同类型文档时需说明实际变更；上传成功会返回文档 ID 和文件链接。单文件上限 50 MiB，上传承认书不等于审批通过。</li>
            </ol>
          ) : software === 'smarton' ? (
            <ol className="text-sm text-slate-600 space-y-1.5 list-decimal list-inside">
              <li>下载 zip，<b>完整解压</b>到本地磁盘，不要在压缩包里直接运行</li>
              <li>双击 <span className="font-mono">smarton.exe</span> 启动，浏览器自动打开</li>
              <li>首次启动填写 公司/产线/工段，注册工位</li>
              <li>到「工位参数下发」给新工位下发产品参数</li>
              <li>软件点「同步参数」→ 初始化 → 开始测试；之后自动检查更新</li>
            </ol>
          ) : (
            <ol className="text-sm text-slate-600 space-y-1.5 list-decimal list-inside">
              <li>下载 zip，<b>完整解压</b>到本地磁盘，不要在压缩包里直接运行</li>
              <li>先装硬件驱动：USB-CAN（{SITE.LOAD_POWER_BRAND}）、USB 转串口（测试模块 CLLC）。<b>驱动不随安装包自动安装</b></li>
              <li>双击 <span className="font-mono">moduletest.exe</span> 启动，浏览器自动打开测试页</li>
              <li>首次启动注册工位（公司/产线/工段）</li>
              <li>「测试模块」页点<b>刷新串口</b>选 CH340 口连接；换电脑 COM 号不同，软件会记住上次用的口</li>
              <li>输入产品序列号 → 设置拉载时间 → 开始；出问题看「运行日志」页，可一键上传诊断</li>
            </ol>
          )}
        </CardContent>
      </Card>

    </div>
  )
}
