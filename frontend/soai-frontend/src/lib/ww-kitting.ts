import { useCallback } from 'react'
import { useAuth } from '@/contexts/AuthContext'
import { getApiUrl } from '@/lib/api-config'
import { wwAuthFetch } from '@/lib/ww-auth-fetch'

export interface PlanLine { material_record_id: string; material_no: string; name: string; qty: number; issued_qty?: number; remaining_qty?: number }
export interface KittingData {
  order: { id: string; ww_no: string; supplier_name: string; status: string }
  plan: PlanLine[]; progress: PlanLine[]; revision: number; fingerprint: string; ready: boolean; confirmed: boolean; issuing: boolean
  confirmation?: { by: string; at: string; mode?: 'manual' | 'warehouse' } | null
  shipments: { id: string; order_no: string; incomplete: boolean; lines: { id: string; name: string; qty: number; batch_number: string }[] }[]
}
export function useWwApi() {
  const { refreshToken } = useAuth()
  const authenticatedFetch = useCallback((path: string, init: RequestInit) =>
    wwAuthFetch(getApiUrl(path), init, refreshToken), [refreshToken])
  const wwRequest = useCallback(async (path: string, body?: unknown) => {
    const response = await authenticatedFetch(path, { method: body === undefined ? 'GET' : 'POST',
      headers: { 'Content-Type': 'application/json' }, cache: 'no-store',
      ...(body === undefined ? {} : { body: JSON.stringify(body) }) })
    const data = await response.json()
    if (!response.ok || !data.success) throw new Error(data.error || '配料操作失败')
    return data
  }, [authenticatedFetch])
  return { wwRequest, authenticatedFetch }
}
