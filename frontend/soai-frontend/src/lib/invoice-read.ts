/** Read-only invoice candidates distinguish a successful empty result from a failed request. */
export interface InvoiceReadState<T> {
  status: 'loading' | 'ready' | 'error'
  rows: T[]
  error: string
}

export function initialInvoiceRead<T>(): InvoiceReadState<T> {
  return { status: 'loading', rows: [], error: '' }
}

class InvoiceReadError extends Error {
  readonly transient: boolean
  constructor(message: string, transient: boolean) { super(message); this.transient = transient }
}

/** Retry a transient GET failure once; authentication, business and format errors remain visible. */
export async function readInvoiceRows<T>(path: string, field: string, signal: AbortSignal, fetcher: typeof fetch = fetch): Promise<T[]> {
  for (let attempt = 0; ; attempt++) {
    try {
      let response: Response
      try { response = await fetcher(path, { method: 'GET', cache: 'no-store', signal }) }
      catch (error: unknown) {
        if (signal.aborted) throw error
        throw new InvoiceReadError('网络连接失败，请重试', true)
      }
      let value: unknown
      try { value = await response.json() }
      catch {
        if (signal.aborted) throw new Error('Request cancelled')
        value = null
      }
      const data = value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
      if (response.status === 401) throw new InvoiceReadError('登录已失效，请重新登录后重试（HTTP 401）', false)
      if (response.status === 403) throw new InvoiceReadError('没有读取权限，请联系管理员核对（HTTP 403）', false)
      if (!response.ok) {
        const detail = typeof data?.error === 'string' ? `：${data.error}` : ''
        throw new InvoiceReadError(`读取失败（HTTP ${response.status}）${detail}`, response.status >= 500 || response.status === 408 || response.status === 429)
      }
      if (!data) throw new InvoiceReadError('服务器返回格式错误，未取得候选数据', false)
      if (data.success !== true) throw new InvoiceReadError(typeof data.error === 'string' ? data.error : '接口未成功返回候选数据', false)
      if (!Array.isArray(data[field])) throw new InvoiceReadError(`服务器返回格式错误：${field} 不是列表`, false)
      return data[field] as T[]
    } catch (error: unknown) {
      if (signal.aborted || !(error instanceof InvoiceReadError) || !error.transient || attempt >= 1) throw error
    }
  }
}

/** Only the latest request may publish rows, including when a previous fetch ignores cancellation. */
export class InvoiceReadChannel<T> {
  private generation = 0
  private controller: AbortController | null = null
  private readonly fetcher: typeof fetch

  constructor(fetcher: typeof fetch = fetch) { this.fetcher = fetcher }

  cancel() {
    this.generation++
    this.controller?.abort()
    this.controller = null
  }

  async load(path: string, field: string, changed: (state: InvoiceReadState<T>) => void): Promise<void> {
    this.cancel()
    const generation = this.generation
    const controller = new AbortController()
    this.controller = controller
    changed(initialInvoiceRead<T>())
    try {
      const rows = await readInvoiceRows<T>(path, field, controller.signal, this.fetcher)
      if (generation === this.generation && !controller.signal.aborted) changed({ status: 'ready', rows, error: '' })
    } catch (error: unknown) {
      if (generation === this.generation && !controller.signal.aborted) {
        changed({ status: 'error', rows: [], error: error instanceof Error ? error.message : '读取失败，请重试' })
      }
    }
  }
}
