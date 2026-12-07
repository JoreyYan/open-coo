'use client'

import { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import {
  ArrowLeft, RefreshCw, Loader2, CheckCircle2, AlertTriangle, Link2,
} from 'lucide-react'

interface MainTable { table_id: string; name: string }
interface MetricsPreview {
  'Lx_2-3': number | null
  'Q_2-3': number | null
  'Lx_6-5': number | null
  'Q_6-5': number | null
}
interface ARow {
  test_record_id: string
  test_table_id: string
  test_table_name: string
  serial_code: string
  target_record_id: string
  序号: string
  测试时间: number
  产品: string
  产品结果: string
  metrics_preview: MetricsPreview
}
interface BRow {
  test_record_id: string
  test_table_id: string
  test_table_name: string
  测试时间: number
  产品: string
  产品结果: string
  metrics_preview: MetricsPreview
}

function fmtDT(ms: number) {
  if (!ms) return '—'
  const d = new Date(ms)
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function MetricsCell({ m }: { m: MetricsPreview }) {
  return (
    <div className="text-[10px] font-mono text-slate-500 leading-tight">
      <div>L 2-3: <b className="text-slate-700">{m['Lx_2-3']?.toFixed(2) ?? '—'}</b> · Q: <b className="text-slate-700">{m['Q_2-3']?.toFixed(1) ?? '—'}</b></div>
      <div>L 6-5: <b className="text-slate-700">{m['Lx_6-5']?.toFixed(2) ?? '—'}</b> · Q: <b className="text-slate-700">{m['Q_6-5']?.toFixed(1) ?? '—'}</b></div>
    </div>
  )
}

export default function TestSyncPage() {
  const router = useRouter()

  const [mainTables, setMainTables] = useState<MainTable[]>([])
  const [targetTid, setTargetTid] = useState('')
  const [loadingTables, setLoadingTables] = useState(true)

  const [previewLoading, setPreviewLoading] = useState(false)
  const [aPile, setAPile] = useState<ARow[]>([])
  const [bPile, setBPile] = useState<BRow[]>([])
  const [skipped, setSkipped] = useState<ARow[]>([])
  const [stats, setStats] = useState<any>(null)
  const [previewError, setPreviewError] = useState('')
  const [includeSynced, setIncludeSynced] = useState(false)
  const [onlyPass, setOnlyPass] = useState(true)  // A 堆同步时只同步 PASS

  const [syncing, setSyncing] = useState(false)
  const [syncResult, setSyncResult] = useState<any>(null)

  // B 堆每行的"输入序号" + 状态
  const [bInputs, setBInputs] = useState<Record<string, string>>({})
  const [bRowStatus, setBRowStatus] = useState<Record<string, { ok?: boolean; msg?: string; loading?: boolean }>>({})

  // 拉主表列表
  useEffect(() => {
    fetch('/api/erp/test-sync/main-tables')
      .then(r => r.json())
      .then(d => { if (d.success) setMainTables(d.tables || []) })
      .catch(() => {})
      .finally(() => setLoadingTables(false))
  }, [])

  async function handlePreview() {
    if (!targetTid) { setPreviewError('请先选目标主表'); return }
    setPreviewError(''); setPreviewLoading(true)
    setAPile([]); setBPile([]); setSkipped([]); setStats(null); setSyncResult(null)
    try {
      const r = await fetch('/api/erp/test-sync/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_main_table_id: targetTid, include_synced: includeSynced }),
      })
      const d = await r.json()
      if (!d.success) { setPreviewError(d.error || '拉取失败'); return }
      setAPile(d.a_pile || [])
      setBPile(d.b_pile || [])
      setSkipped(d.skipped_other_table || [])
      setStats(d.stats || null)
    } catch (e: any) {
      setPreviewError('网络请求失败：' + (e?.message || String(e)))
    } finally {
      setPreviewLoading(false)
    }
  }

  // 应用 PASS 过滤后实际要同步的子集
  const aPileToSync = useMemo(
    () => onlyPass ? aPile.filter(r => r.产品结果 === 'PASS') : aPile,
    [aPile, onlyPass]
  )
  const aFailCount = aPile.length - aPile.filter(r => r.产品结果 === 'PASS').length

  async function handleSyncA() {
    if (aPileToSync.length === 0) return
    setSyncing(true); setSyncResult(null)
    const allItems = aPileToSync.map(a => ({
      test_record_id: a.test_record_id,
      test_table_id: a.test_table_id,
      serial_code: a.serial_code,
      target_record_id: a.target_record_id,
    }))
    // 分批，避免一次同步太多条导致网关超时
    const BATCH = 8
    let written = 0
    let failedCount = 0
    const allFailed: any[] = []
    try {
      for (let i = 0; i < allItems.length; i += BATCH) {
        const batch = allItems.slice(i, i + BATCH)
        let d: any = null
        try {
          const r = await fetch('/api/erp/test-sync/sync-a-pile', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ target_main_table_id: targetTid, items: batch }),
          })
          d = await r.json()
        } catch {
          // 网关返回非 JSON（偶发超时等），这批先记为失败，继续后面的批次
          d = null
        }
        if (d && d.success) {
          written += d.written_count || 0
          failedCount += d.failed_count || 0
          if (Array.isArray(d.failed)) allFailed.push(...d.failed)
        } else {
          failedCount += batch.length
        }
        const doneCount = Math.min(i + BATCH, allItems.length)
        setSyncResult({
          success: true,
          written_count: written,
          failed_count: failedCount,
          failed: allFailed,
          progress: `${doneCount}/${allItems.length}`,
          partial: doneCount < allItems.length,
        })
      }
      // 同步完刷新预览，让已同步的记录隐藏
      await handlePreview()
    } catch (e: any) {
      setSyncResult({ success: false, error: '网络请求失败：' + (e?.message || String(e)), written_count: written })
    } finally {
      setSyncing(false)
    }
  }

  async function handleLinkB(row: BRow) {
    const seq = (bInputs[row.test_record_id] || '').trim()
    if (!seq) {
      setBRowStatus(p => ({ ...p, [row.test_record_id]: { ok: false, msg: '请输入序号' } }))
      return
    }
    setBRowStatus(p => ({ ...p, [row.test_record_id]: { loading: true } }))
    try {
      const r = await fetch('/api/erp/test-sync/link-b-row', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          target_main_table_id: targetTid,
          test_table_id: row.test_table_id,
          test_record_id: row.test_record_id,
          序号: seq,
        }),
      })
      const d = await r.json()
      if (d.success) {
        setBRowStatus(p => ({ ...p, [row.test_record_id]: { ok: true, msg: `已写入 ${d.fields_written?.length || 0} 字段` } }))
      } else {
        setBRowStatus(p => ({ ...p, [row.test_record_id]: { ok: false, msg: d.error || '失败' } }))
      }
    } catch (e: any) {
      setBRowStatus(p => ({ ...p, [row.test_record_id]: { ok: false, msg: '网络错误' } }))
    }
  }

  const targetName = useMemo(() =>
    mainTables.find(t => t.table_id === targetTid)?.name || '',
    [mainTables, targetTid])

  return (
    <div className="min-h-screen bg-slate-50 py-8 px-4">
      <div className="max-w-6xl mx-auto space-y-6">
        <div className="flex items-center gap-3">
          <Link href="/erp">
            <Button variant="ghost" size="sm" className="gap-1">
              <ArrowLeft className="h-4 w-4" /> 返回 ERP
            </Button>
          </Link>
          <div>
            <h1 className="text-2xl font-bold text-slate-900 flex items-center gap-2">
              <RefreshCw className="h-6 w-6 text-cyan-600" /> 测试数据同步
            </h1>
            <p className="text-sm text-slate-500">
              把测试系统采集的最新测试结果写入主表对应行
            </p>
          </div>
        </div>

        {/* 1. 选目标主表 */}
        <Card className="border-none shadow-md">
          <CardHeader className="pb-3">
            <CardTitle className="text-base">第 1 步：选目标主表</CardTitle>
            <CardDescription className="text-xs">
              选这次生产/测试对应的批次表（主表 base 的某张产品台账）
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid grid-cols-3 gap-3 items-end">
              <div className="col-span-2 space-y-1.5">
                <Label className="text-xs text-slate-500">目标主表 <span className="text-red-500">*</span></Label>
                <select
                  className="w-full h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm"
                  value={targetTid}
                  onChange={e => setTargetTid(e.target.value)}
                  disabled={loadingTables}
                >
                  <option value="">{loadingTables ? '加载中...' : '-- 选择主表 --'}</option>
                  {mainTables.map(t => (
                    <option key={t.table_id} value={t.table_id}>{t.name}</option>
                  ))}
                </select>
              </div>
              <Button
                onClick={handlePreview}
                disabled={!targetTid || previewLoading}
                className="bg-cyan-600 hover:bg-cyan-700"
              >
                {previewLoading ? (
                  <><Loader2 className="h-4 w-4 mr-2 animate-spin" /> 拉取中...</>
                ) : (
                  <><RefreshCw className="h-4 w-4 mr-2" /> 拉取预览</>
                )}
              </Button>
            </div>
            <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
              <input
                type="checkbox"
                checked={includeSynced}
                onChange={e => setIncludeSynced(e.target.checked)}
              />
              显示已同步记录（默认隐藏；勾上可强制重同步）
            </label>
            {stats?.synced_hidden_count > 0 && !includeSynced && (
              <p className="text-xs text-slate-400">
                已隐藏 <b className="text-slate-600">{stats.synced_hidden_count}</b> 条已同步记录
              </p>
            )}
            {previewError && (
              <div className="p-2 bg-red-50 border border-red-200 rounded text-sm text-red-700">{previewError}</div>
            )}
          </CardContent>
        </Card>

        {/* 2. 预览 + 同步 */}
        {stats && (
          <>
            {/* A 堆 */}
            <Card className="border-none shadow-md">
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between flex-wrap gap-2">
                  <div>
                    <CardTitle className="text-base flex items-center gap-2">
                      <CheckCircle2 className="h-5 w-5 text-green-600" />
                      A 堆：<span className="text-green-700">{stats.a_count}</span> 条可一键同步
                    </CardTitle>
                    <CardDescription className="text-xs">
                      已有序列码且命中目标主表「{targetName}」（{stats.total_main_records} 行）
                    </CardDescription>
                  </div>
                  {aPile.length > 0 && (
                    <div className="flex items-center gap-3 flex-wrap">
                      <label className="flex items-center gap-1.5 text-xs text-slate-600 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={onlyPass}
                          onChange={e => setOnlyPass(e.target.checked)}
                        />
                        只同步 PASS{aFailCount > 0 && <span className="text-red-500 ml-1">（跳过 {aFailCount} 条 FAIL）</span>}
                      </label>
                      <Button
                        onClick={handleSyncA}
                        disabled={syncing || aPileToSync.length === 0}
                        className="bg-green-600 hover:bg-green-700"
                      >
                        {syncing ? (
                          <><Loader2 className="h-4 w-4 mr-2 animate-spin" /> 同步中...</>
                        ) : (
                          <><CheckCircle2 className="h-4 w-4 mr-2" /> 一键同步 {aPileToSync.length} 条</>
                        )}
                      </Button>
                    </div>
                  )}
                </div>
              </CardHeader>
              {aPile.length > 0 && (
                <CardContent>
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="border-b text-slate-500">
                          <th className="text-left py-2 px-2 font-medium">测试时间</th>
                          <th className="text-left py-2 px-2 font-medium">序号</th>
                          <th className="text-left py-2 px-2 font-medium">产品</th>
                          <th className="text-left py-2 px-2 font-medium">关键指标</th>
                          <th className="text-center py-2 px-2 font-medium">结果</th>
                          <th className="text-left py-2 px-2 font-medium">序列码</th>
                        </tr>
                      </thead>
                      <tbody>
                        {aPile.map(r => (
                          <tr key={r.test_record_id} className="border-b last:border-0 hover:bg-green-50/30">
                            <td className="py-2 px-2 font-mono">{fmtDT(r.测试时间)}</td>
                            <td className="py-2 px-2 font-mono">{r.序号 || '—'}</td>
                            <td className="py-2 px-2">{r.产品 || '—'}</td>
                            <td className="py-2 px-2"><MetricsCell m={r.metrics_preview} /></td>
                            <td className="py-2 px-2 text-center">
                              <Badge variant={r.产品结果 === 'PASS' ? 'default' : 'destructive'} className="text-[10px]">
                                {r.产品结果 || '—'}
                              </Badge>
                            </td>
                            <td className="py-2 px-2 font-mono text-[10px] text-slate-400">{r.serial_code.slice(0, 16)}…</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </CardContent>
              )}
            </Card>

            {/* B 堆 */}
            {bPile.length > 0 && (
              <Card className="border-none shadow-md border-amber-200">
                <CardHeader className="pb-3">
                  <CardTitle className="text-base flex items-center gap-2">
                    <AlertTriangle className="h-5 w-5 text-amber-600" />
                    B 堆：<span className="text-amber-700">{stats.b_count}</span> 条需要手输序号
                  </CardTitle>
                  <CardDescription className="text-xs">
                    无序列码（扫码失败的）—— 在每行输入序号（如 <span className="font-mono">2602N0186</span>）→ 点关联，系统会查目标主表并写入，同时把序列码回写到测试数据
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs">
                      <thead>
                        <tr className="border-b text-slate-500">
                          <th className="text-left py-2 px-2 font-medium">测试时间</th>
                          <th className="text-left py-2 px-2 font-medium">产品</th>
                          <th className="text-left py-2 px-2 font-medium">关键指标</th>
                          <th className="text-center py-2 px-2 font-medium">结果</th>
                          <th className="text-left py-2 px-2 font-medium w-40">输入序号</th>
                          <th className="text-center py-2 px-2 font-medium w-24">操作</th>
                          <th className="text-left py-2 px-2 font-medium w-40">状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        {bPile.map(r => {
                          const status = bRowStatus[r.test_record_id]
                          return (
                            <tr key={r.test_record_id} className="border-b last:border-0 hover:bg-amber-50/30">
                              <td className="py-2 px-2 font-mono">{fmtDT(r.测试时间)}</td>
                              <td className="py-2 px-2">{r.产品 || '—'}</td>
                              <td className="py-2 px-2"><MetricsCell m={r.metrics_preview} /></td>
                              <td className="py-2 px-2 text-center">
                                <Badge variant={r.产品结果 === 'PASS' ? 'default' : 'destructive'} className="text-[10px]">
                                  {r.产品结果 || '—'}
                                </Badge>
                              </td>
                              <td className="py-2 px-2">
                                <Input
                                  className="h-7 text-xs"
                                  placeholder="2602N0186"
                                  value={bInputs[r.test_record_id] || ''}
                                  disabled={status?.ok || status?.loading}
                                  onChange={e => setBInputs(p => ({ ...p, [r.test_record_id]: e.target.value }))}
                                />
                              </td>
                              <td className="py-2 px-2 text-center">
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={status?.loading || status?.ok}
                                  onClick={() => handleLinkB(r)}
                                  className="h-7 text-xs"
                                >
                                  {status?.loading ? <Loader2 className="h-3 w-3 animate-spin" /> :
                                   status?.ok ? '已同步' :
                                   <><Link2 className="h-3 w-3 mr-1" /> 关联</>}
                                </Button>
                              </td>
                              <td className="py-2 px-2 text-[10px]">
                                {status?.ok && <span className="text-green-700">✓ {status.msg}</span>}
                                {status?.ok === false && <span className="text-red-700">✗ {status.msg}</span>}
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                </CardContent>
              </Card>
            )}

            {/* 跳过：在别的主表 */}
            {skipped.length > 0 && (
              <Card className="border-none shadow-md">
                <CardHeader className="pb-3">
                  <CardTitle className="text-base text-slate-600">
                    跳过：{stats.skipped_count} 条序列码不在此主表
                  </CardTitle>
                  <CardDescription className="text-xs">
                    可能属于其它批次。如需同步，请切换目标主表重新拉取
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  <div className="text-xs text-slate-500 space-y-1 max-h-40 overflow-y-auto">
                    {skipped.slice(0, 20).map(r => (
                      <div key={r.test_record_id} className="font-mono">
                        {fmtDT(r.测试时间)} · 序号 {r.序号 || '—'} · 产品 {r.产品 || '—'}
                      </div>
                    ))}
                    {skipped.length > 20 && <div className="text-slate-400">... 还有 {skipped.length - 20} 条</div>}
                  </div>
                </CardContent>
              </Card>
            )}

            {/* 同步结果 */}
            {syncResult && (
              <Card className={`border-2 ${syncResult.success && syncResult.failed_count === 0 ? 'border-green-300 bg-green-50/50' : 'border-amber-300 bg-amber-50/50'}`}>
                <CardHeader className="pb-3">
                  <CardTitle className="text-base">同步结果</CardTitle>
                </CardHeader>
                <CardContent className="space-y-2 text-sm">
                  {syncResult.success ? (
                    <>
                      <div>✅ 成功写入 <b className="text-green-700">{syncResult.written_count}</b> 条</div>
                      {syncResult.failed_count > 0 && (
                        <div>
                          ❌ 失败 <b className="text-red-700">{syncResult.failed_count}</b> 条：
                          <pre className="text-xs bg-red-50 p-2 rounded mt-1 overflow-x-auto">
                            {JSON.stringify(syncResult.failed, null, 2)}
                          </pre>
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="text-red-700">❌ {syncResult.error}</div>
                  )}
                  <Button variant="outline" size="sm" onClick={handlePreview}>
                    重新拉取预览
                  </Button>
                </CardContent>
              </Card>
            )}
          </>
        )}
      </div>
    </div>
  )
}
