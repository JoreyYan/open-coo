// 新料号(基础物料清单 8 位料号)↔ ZB 对照:/api/erp/materials/*。
// 2026-10-29 起新料号为主显示、ZB 为辅;ZB 仍是系统内部关联键。两套号多对多,所以一律按列表处理。
// 都要登录:带 Supabase 登录 token,过期自动刷新一次。写入要「主数据维护」角色,后端自己核验。
import { useCallback, useMemo } from 'react'
import { useAuth } from '@/contexts/AuthContext'
import { getApiUrl } from '@/lib/api-config'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'

/** 某个 ZB 对应的新料号(列表接口里随子件一起返回) */
export interface NewCode {
  code: string
  name: string
  confidence: '确定' | '较可能'
  disabled: boolean
}

export interface MaterialLink {
  id: number
  material_code: string
  zb_code: string
  zb_name?: string
  confidence: '确定' | '较可能'
  note: string | null
  created_by: string | null
  confirmed_at: string | null
  confirmed_by: string | null
}

export interface Material {
  code: string
  name: string
  description: string | null
  unit: string | null
  project: string | null
  attr: string | null
  maker: string | null
  legacy_name: string | null
  note: string | null
  disabled: boolean
  source: string
  updated_at: string
  updated_by: string | null
  zbs: MaterialLink[]
}

export class MaterialApiError extends Error {
  needSql: boolean
  constructor(msg: string, needSql = false) { super(msg); this.needSql = needSql }
}

export function useMaterialCodesApi() {
  const { refreshToken } = useAuth()
  const call = useCallback(async <T,>(path: string, body?: unknown): Promise<T> => {
    const res = await wwAuthFetch(getApiUrl(path), {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    }, refreshToken)
    let data: { success?: boolean; error?: string; need_sql?: boolean } & Record<string, unknown>
    try { data = await res.json() } catch { throw new MaterialApiError(`服务器返回异常(${res.status})`) }
    if (!res.ok || !data.success) throw new MaterialApiError(data.error || `请求失败(${res.status})`, Boolean(data.need_sql))
    return data as unknown as T
  }, [refreshToken])

  return useMemo(() => {
    const at = (code: string) => `/api/erp/materials/${encodeURIComponent(code)}`
    return {
      list: () => call<{ items: Material[]; can_edit: boolean }>('/api/erp/materials'),
      create: (values: Record<string, unknown>) => call<{ item: Material }>('/api/erp/materials', { values }),
      update: (code: string, values: Record<string, unknown>) => call<{ item: Material }>(at(code), { values }),
      setDisabled: (code: string, disabled: boolean) =>
        call<{ item: Material }>(`${at(code)}/${disabled ? 'disable' : 'enable'}`, {}),
      addZb: (code: string, zb_code: string, note?: string) =>
        call<{ link: MaterialLink }>(`${at(code)}/zb`, { zb_code, note }),
      confirmZb: (code: string, zb: string) =>
        call<{ link: MaterialLink }>(`${at(code)}/zb/${encodeURIComponent(zb)}/confirm`, {}),
      removeZb: (code: string, zb: string) =>
        call<{ link: MaterialLink }>(`${at(code)}/zb/${encodeURIComponent(zb)}/remove`, {}),
    }
  }, [call])
}

/** 在用的新号(停用的不显示) */
export function activeCodes(codes?: NewCode[] | null): NewCode[] {
  return (codes || []).filter(c => !c.disabled)
}
