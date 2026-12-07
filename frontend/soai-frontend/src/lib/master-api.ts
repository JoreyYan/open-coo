// 主数据维护接口(/api/erp/master/*):客户 / 收货地址 / 出货主体 / 供应商 / 产品 / 子件。
// 都要登录:带 Supabase 登录 token,过期自动刷新一次(同 ww-auth-fetch)。后端自己核验身份和「主数据维护」角色。
import { useCallback, useMemo } from 'react'
import { useAuth } from '@/contexts/AuthContext'
import { getApiUrl } from '@/lib/api-config'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'

export type MasterKind = 'customer' | 'address' | 'seller' | 'supplier' | 'product' | 'subitem'
export type MasterValue = string | number | boolean | string[] | null

export interface MasterRow {
  id: string
  active?: boolean
  disabled?: boolean
  disabled_at?: string | null
  disabled_by?: string | null
  updated_at?: string
  updated_by?: string | null
  created_by?: string | null
  source?: string
  [col: string]: MasterValue | undefined
}

export interface ChangeLog {
  id: number
  at: string
  action: 'create' | 'update' | 'disable' | 'enable'
  actor: string | null
  via: string | null
  authority: string | null
  changes: Record<string, [MasterValue, MasterValue]>
  note: string | null
}

export interface FieldMeta { label: string; type: string; required: boolean }
export interface MasterMeta {
  can_edit: boolean
  authority: 'feishu' | 'md'
  choices: Record<string, string[]>
  fields: Record<MasterKind, Record<string, FieldMeta>>
}

export interface WriteResult {
  id: string
  row: MasterRow
  changed?: Record<string, [MasterValue, MasterValue]>
  feishu?: { synced: boolean; pending: boolean; note: string | null }
  warning?: string | null
}

export interface PartNoPreview {
  part_no: string
  auto_part_no: string
  major_version: string
  serial_no: number | null
  serial_estimated: boolean
  duplicate: { id: string; name: string | null; part_no: string | null; blocks: boolean } | null
  errors: Record<string, string>
}

export function useMasterApi() {
  const { refreshToken } = useAuth()
  const call = useCallback(async <T,>(path: string, body?: unknown): Promise<T> => {
    const res = await wwAuthFetch(getApiUrl(path), {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    }, refreshToken)
    let data: { success?: boolean; error?: string } & Record<string, unknown>
    try { data = await res.json() } catch { throw new Error(`服务器返回异常(${res.status})`) }
    if (!res.ok || !data.success) throw new Error(data.error || `请求失败(${res.status})`)
    return data as unknown as T
  }, [refreshToken])

  return useMemo(() => ({
    meta: () => call<MasterMeta>('/api/erp/master/meta'),
    list: (kind: MasterKind) => call<{ items: MasterRow[]; can_edit: boolean }>(`/api/erp/master/${kind}`),
    get: (kind: MasterKind, id: string) =>
      call<{ item: MasterRow; log: ChangeLog[]; can_edit: boolean }>(`/api/erp/master/${kind}/${encodeURIComponent(id)}`),
    create: (kind: MasterKind, values: Record<string, MasterValue>) =>
      call<WriteResult>(`/api/erp/master/${kind}`, { values }),
    update: (kind: MasterKind, id: string, values: Record<string, MasterValue>, baseUpdatedAt?: string) =>
      call<WriteResult>(`/api/erp/master/${kind}/${encodeURIComponent(id)}`, { values, base_updated_at: baseUpdatedAt }),
    setDisabled: (kind: MasterKind, id: string, disabled: boolean, reason?: string) =>
      call<WriteResult>(`/api/erp/master/${kind}/${encodeURIComponent(id)}/${disabled ? 'disable' : 'enable'}`, { reason }),
    previewProduct: (values: Record<string, MasterValue>, id?: string) =>
      call<PartNoPreview>('/api/erp/master/product/preview', { values, id }),
  }), [call])
}

/** 保存结果的一句话:飞书副本是否跟上 */
export function writeNote(res: WriteResult): string {
  if (res.feishu && !res.feishu.synced) return '已保存;飞书副本稍后自动补上'
  if (res.warning) return '已保存;ERP 列表稍后同步'
  return '已保存'
}
