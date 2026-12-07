/**
 * 发往后端 /api/ 的请求,自动带上登录令牌。
 *
 * 为什么是在 fetch 上统一做,而不是每个页面自己拼请求头:
 * 后端有一道总闸(backend/auth_gate.py),业务接口默认都要身份。页面里有近三百处
 * fetch,靠每一处"记得带"迟早漏;漏了的那一处在总闸打开拦截后就是一个坏掉的页面。
 * 所以规则和后端对称:默认带,例外写在名单里。
 *
 * 只动这三件事,其余原样交还给浏览器:
 *   1. 请求是发给我们自己后端的 /api/…,且调用方没有自己写 Authorization → 补上登录令牌
 *   2. 被总闸以"未登录"拒掉(401 且带 X-Auth-Gate: login)→ 刷新令牌后原样重发一次
 *      只认总闸的标记:业务接口自己回的 401 不重发,免得把一次业务拒绝变成反复刷新令牌
 *   3. 下载链接(<a href>)带不了请求头 → 另写一份 cookie,后端只在 GET 时认它
 */
import { API_BASE_URL } from './api-config'

/** 这些路径不补令牌:供应商门户用自己的门户令牌;登录接口本身不需要,刷新接口更不能套进重发逻辑。 */
const SKIP = ['/api/supplier/', '/api/auth/']
const GATE_HEADER = 'X-Auth-Gate'
const COOKIE = 'soai_at'

type FetchFn = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>

export interface AuthFetchDeps {
  fetch: FetchFn
  getToken: () => string
  refresh: () => Promise<boolean>
  origin: () => string
  apiBase: string
}

/** 是我们后端的接口就返回路径,否则 null。第三方地址、站内非 /api/ 的请求一律不碰。 */
export function apiPathOf(url: string, origin: string, apiBase: string): string | null {
  let target: URL
  let backend = ''
  try {
    target = new URL(url, origin)
    backend = apiBase ? new URL(apiBase, origin).origin : ''
  } catch {
    return null
  }
  if (target.origin !== origin && target.origin !== backend) return null
  return target.pathname.startsWith('/api/') ? target.pathname : null
}

function replayable(body: RequestInit['body']): boolean {
  return !(typeof ReadableStream !== 'undefined' && body instanceof ReadableStream)
}

export function createAuthFetch(deps: AuthFetchDeps): FetchFn {
  return async function authFetch(input, init) {
    const request = typeof Request !== 'undefined' && input instanceof Request ? input : null
    const url = typeof input === 'string' ? input : request ? request.url : String(input)
    const path = apiPathOf(url, deps.origin(), deps.apiBase)
    if (!path || SKIP.some(prefix => path.startsWith(prefix))) return deps.fetch(input, init)

    const headers = new Headers(init?.headers ?? request?.headers)
    if (headers.has('Authorization')) return deps.fetch(input, init)
    const token = deps.getToken()
    if (!token) return deps.fetch(input, init)

    const send = (accessToken: string) => {
      const withToken = new Headers(headers)
      withToken.set('Authorization', `Bearer ${accessToken}`)
      return deps.fetch(request ? request.clone() : input, { ...init, headers: withToken })
    }

    const response = await send(token)
    if (response.status !== 401 || response.headers.get(GATE_HEADER) !== 'login') return response
    if (!replayable(init?.body)) return response
    if (!(await deps.refresh())) return response
    const renewed = deps.getToken()
    return renewed && renewed !== token ? send(renewed) : response
  }
}

function storedToken(): string {
  try {
    return JSON.parse(localStorage.getItem('auth_session') || '{}').access_token || ''
  } catch {
    return ''
  }
}

let refresher: (() => Promise<boolean>) | null = null

/** AuthContext 把自己的刷新函数交过来;没交之前被拒的请求不重发。 */
export function setAuthRefresher(fn: (() => Promise<boolean>) | null) {
  refresher = fn
}

/**
 * 把登录令牌同步成 cookie,只给下载链接用。
 * Path=/api:不随页面和静态资源请求发出去。后端只在 GET/HEAD 时认它,写操作必须带请求头。
 */
export function syncAuthCookie(accessToken: string | null) {
  if (typeof document === 'undefined') return
  const secure = window.location.protocol === 'https:' ? '; Secure' : ''
  document.cookie = accessToken
    ? `${COOKIE}=${accessToken}; Path=/api; Max-Age=3600; SameSite=Lax${secure}`
    : `${COOKIE}=; Path=/api; Max-Age=0; SameSite=Lax${secure}`
}

export function installAuthFetch() {
  if (typeof window === 'undefined') return
  const marked = window as typeof window & { __soaiAuthFetch?: boolean }
  if (marked.__soaiAuthFetch) return
  marked.__soaiAuthFetch = true
  const native = window.fetch.bind(window)
  window.fetch = createAuthFetch({
    fetch: native,
    getToken: storedToken,
    refresh: () => (refresher ? refresher() : Promise.resolve(false)),
    origin: () => window.location.origin,
    apiBase: API_BASE_URL,
  })
}

// 模块一加载就装上:子组件的首次请求发生在 AuthProvider 的 effect 之前,等 effect 再装就晚了。
installAuthFetch()
