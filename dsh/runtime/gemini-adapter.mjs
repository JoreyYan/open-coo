/** Native Google Gemini 4 LlmAdapter for dsh with automatic quota fallback to DeepSeek. */
import { randomUUID } from 'node:crypto'
import { LlmAdapter, LlmError } from '@deepseek-ai/dsh-llm'

const DEFAULT_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta'
const DEFAULT_CONTEXT_WINDOW = 1048576
const DEFAULT_MAX_TOKENS = 32768
const DEFAULT_COOLDOWN_MS = 15 * 60 * 1000
const MAX_THOUGHT_SIGNATURES = 2000

const GEMINI_MODELS = [
  { id: 'gemini-4-neon', name: 'Gemini 4 Neon', description: 'Balanced flagship for daily COO orchestration and tool calling.' },
  { id: 'gemini-4-carbon', name: 'Gemini 4 Carbon', description: 'Deep reasoning flagship for complex strategic analysis.' },
  { id: 'gemini-4-argon', name: 'Gemini 4 Argon', description: 'High-speed strong reasoning model.' },
  { id: 'gemini-4-hydrogen', name: 'Gemini 4 Hydrogen', description: 'Ultra-fast lightweight model for classification and quick text.' },
]

/** Sanitize a JSON Schema object into Gemini's supported OpenAPI-subset schema. */
export function sanitizeGeminiSchema(schema) {
  if (!schema || typeof schema !== 'object' || Array.isArray(schema)) {
    return { type: 'OBJECT', properties: {} }
  }
  const out = {}
  let rawType = schema.type
  let nullable = Boolean(schema.nullable)
  if (Array.isArray(rawType)) {
    const nonNull = rawType.filter(t => t !== 'null')
    if (nonNull.length < rawType.length) nullable = true
    rawType = nonNull[0] ?? 'string'
  }
  if (!rawType) {
    if (schema.properties) rawType = 'object'
    else if (schema.items) rawType = 'array'
    else if (schema.enum || schema.const !== undefined) rawType = 'string'
    else rawType = 'string'
  }
  const typeUpper = String(rawType).toUpperCase()
  const allowedTypes = new Set(['STRING', 'NUMBER', 'INTEGER', 'BOOLEAN', 'ARRAY', 'OBJECT'])
  out.type = allowedTypes.has(typeUpper) ? typeUpper : 'STRING'
  if (nullable) out.nullable = true
  if (typeof schema.description === 'string' && schema.description.trim()) {
    out.description = schema.description
  }
  if (schema.const !== undefined && out.type === 'STRING') {
    out.enum = [String(schema.const)]
  } else if (Array.isArray(schema.enum) && schema.enum.length > 0 && out.type === 'STRING') {
    out.enum = schema.enum.map(v => String(v))
  }
  if (typeof schema.format === 'string' && ['enum', 'date-time'].includes(schema.format)) {
    out.format = schema.format
  }
  if (out.type === 'OBJECT') {
    const props = {}
    if (schema.properties && typeof schema.properties === 'object') {
      for (const [key, val] of Object.entries(schema.properties)) {
        props[key] = sanitizeGeminiSchema(val)
      }
    }
    out.properties = props
    if (Array.isArray(schema.required) && schema.required.length > 0) {
      const validRequired = schema.required.filter(k => typeof k === 'string' && Object.prototype.hasOwnProperty.call(props, k))
      if (validRequired.length > 0) out.required = validRequired
    }
  } else if (out.type === 'ARRAY') {
    out.items = schema.items ? sanitizeGeminiSchema(schema.items) : { type: 'STRING' }
  }
  return out
}

/** Detect quota exhaustion, rate-limit, billing, or transient overload errors that should fail over to DeepSeek. */
export function isGeminiFallbackError(status, bodyText = '') {
  if (status === 402 || status === 429 || status === 503) return true
  const text = String(bodyText ?? '')
  if (/RESOURCE_EXHAUSTED|QUOTA_EXCEEDED|RATE_LIMIT_EXCEEDED|INSUFFICIENT_QUOTA|BILLING_DISABLED|free_tier/i.test(text)) {
    return true
  }
  if (status === 403 && /quota|billing|limit|credit|exceeded|disabled/i.test(text)) {
    return true
  }
  return false
}

function extractTextFromBlocks(blocks) {
  if (!Array.isArray(blocks)) return ''
  const parts = []
  for (const block of blocks) {
    if (!block || typeof block !== 'object') continue
    if (block.type === 'text' && typeof block.text === 'string') parts.push(block.text)
    else if (block.type === 'image') parts.push('[image]')
    else if (block.type === 'file') parts.push('[file]')
  }
  return parts.join('\n')
}

function parseToolResultPayload(text, isError) {
  const trimmed = String(text ?? '').trim()
  if (trimmed) {
    try {
      const parsed = JSON.parse(trimmed)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        return isError ? { error: true, ...parsed } : parsed
      }
    } catch {
      // Plain text tool output; wrap below.
    }
  }
  return isError ? { error: trimmed || 'tool error' } : { result: trimmed }
}

function parseToolCallArgs(rawArgs) {
  if (!rawArgs) return {}
  if (typeof rawArgs === 'object' && !Array.isArray(rawArgs)) return rawArgs
  try {
    const parsed = JSON.parse(String(rawArgs))
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed
  } catch {
    // Fallback to empty object if malformed.
  }
  return {}
}

/** Build a Gemini generateContent request body from canonical dsh GenerateOptions. */
export function buildGeminiRequest(options, thoughtSignatureStore) {
  const systemParts = []
  if (typeof options.system === 'string' && options.system.trim()) {
    systemParts.push(options.system)
  }

  const contents = []
  const toolNameByCallId = new Map()

  const pushContent = (role, parts) => {
    if (!parts || parts.length === 0) return
    const prev = contents[contents.length - 1]
    if (prev && prev.role === role) {
      prev.parts.push(...parts)
    } else {
      contents.push({ role, parts: [...parts] })
    }
  }

  for (const msg of options.messages ?? []) {
    if (!msg) continue
    if (msg.role === 'system') {
      const text = extractTextFromBlocks(msg.content)
      if (text.trim()) systemParts.push(text)
      continue
    }
    if (msg.role === 'developer') {
      const text = extractTextFromBlocks(msg.content)
      if (text.trim()) pushContent('user', [{ text }])
      continue
    }
    if (msg.role === 'user') {
      const text = extractTextFromBlocks(msg.content)
      pushContent('user', [{ text: text || ' ' }])
      continue
    }
    if (msg.role === 'assistant') {
      const parts = []
      const replaySigs = msg.source?.replayState?.response?.thoughtSignatures ?? {}
      for (const block of msg.content ?? []) {
        if (!block || typeof block !== 'object') continue
        if (block.type === 'text' && block.text) {
          parts.push({ text: block.text })
        } else if (block.type === 'tool-call') {
          toolNameByCallId.set(block.id, block.name)
          const part = {
            functionCall: {
              name: block.name,
              args: parseToolCallArgs(block.arguments),
            },
          }
          const sig = replaySigs[block.id] ?? thoughtSignatureStore?.get(block.id) ?? 'skip_thought_signature_validator'
          part.thoughtSignature = sig
          parts.push(part)
        }
      }
      if (parts.length > 0) pushContent('model', parts)
      continue
    }
    if (msg.role === 'tool') {
      const callId = msg.toolCallId ?? msg.source?.callId
      const name = toolNameByCallId.get(callId) ?? 'tool'
      const text = extractTextFromBlocks(msg.content)
      pushContent('user', [{
        functionResponse: {
          name,
          response: parseToolResultPayload(text, Boolean(msg.isError)),
        },
      }])
    }
  }

  if (contents.length === 0) {
    contents.push({ role: 'user', parts: [{ text: ' ' }] })
  }

  const generationConfig = {
    maxOutputTokens: Math.min(options.maxTokens ?? DEFAULT_MAX_TOKENS, 65536),
  }
  if (typeof options.temperature === 'number') generationConfig.temperature = options.temperature
  if (Array.isArray(options.stop) && options.stop.length > 0) {
    generationConfig.stopSequences = options.stop.slice(0, 5)
  }

  if (options.reasoningEffort === 'off') {
    generationConfig.thinkingConfig = { thinkingLevel: 'LOW', includeThoughts: false }
  } else if (options.reasoningEffort === 'low') {
    generationConfig.thinkingConfig = { thinkingLevel: 'LOW', includeThoughts: true }
  } else if (options.reasoningEffort === 'high') {
    generationConfig.thinkingConfig = { thinkingLevel: 'MEDIUM', includeThoughts: true }
  } else if (options.reasoningEffort === 'max') {
    generationConfig.thinkingConfig = { thinkingLevel: 'HIGH', includeThoughts: true }
  }

  const body = { contents, generationConfig }
  if (systemParts.length > 0) {
    body.systemInstruction = { parts: [{ text: systemParts.join('\n\n') }] }
  }
  if (Array.isArray(options.tools) && options.tools.length > 0) {
    body.tools = [{
      functionDeclarations: options.tools.map(t => ({
        name: t.name,
        description: (t.description || t.name).slice(0, 4096),
        parameters: sanitizeGeminiSchema(t.parameters),
      })),
    }]
  }
  return body
}

/** Parse a Gemini SSE Response body into parsed JSON payloads. */
async function* readGeminiSse(body, signal) {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  try {
    while (true) {
      if (signal?.aborted) break
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split(/\r?\n/)
      buffer = lines.pop() ?? ''
      for (const rawLine of lines) {
        const line = rawLine.trim()
        if (!line || !line.startsWith('data:')) continue
        const payload = line.slice(5).trim()
        if (!payload || payload === '[DONE]') continue
        try {
          yield JSON.parse(payload)
        } catch {
          // Ignore malformed keepalive fragments.
        }
      }
    }
    const tail = (buffer + decoder.decode()).trim()
    if (tail.startsWith('data:')) {
      const payload = tail.slice(5).trim()
      if (payload && payload !== '[DONE]') {
        try { yield JSON.parse(payload) } catch {}
      }
    }
  } finally {
    reader.releaseLock()
  }
}

export class GeminiFallbackAdapter extends LlmAdapter {
  constructor(options = {}) {
    super()
    this.ctx = options.ctx
    this.provider = options.provider ?? 'gemini-official'
    this.baseUrl = (options.baseUrl || DEFAULT_BASE_URL).replace(/\/+$/, '')
    this.apiKeyEnv = options.apiKeyEnv ?? 'GEMINI_API_KEY'
    this.apiKeyOverride = options.apiKey
    this.fastModel = options.fastModel ?? 'gemini-4-hydrogen'
    this.tier2Model = options.tier2Model !== undefined ? options.tier2Model : (options.fastModel ?? 'gemini-4-hydrogen')
    this.fallbackProvider = options.fallbackProvider ?? 'deepseek-official'
    this.fallbackModel = options.fallbackModel ?? 'deepseek-v4-pro'
    this.fallbackFastModel = options.fallbackFastModel ?? 'deepseek-flash'
    this.cooldownMs = options.cooldownMs ?? DEFAULT_COOLDOWN_MS
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch
    this.now = options.now ?? (() => Date.now())
    this.logger = options.logger ?? console
    this.modelBlockedUntil = new Map()
    this.fallbackBlockedUntil = 0
    this.thoughtSignatures = new Map()
  }

  providerInfo(provider) {
    return { id: provider, name: 'Google Gemini Official (with DeepSeek Fallback)' }
  }

  async listModels(provider) {
    return GEMINI_MODELS.map(m => ({
      provider,
      id: m.id,
      name: m.name,
      description: m.description,
      inputModalities: ['text'],
    }))
  }

  async resolveModel(provider, model) {
    const known = GEMINI_MODELS.find(m => m.id === model)
    return {
      provider,
      id: model,
      name: known?.name ?? model,
      description: known?.description,
      inputModalities: ['text'],
      context: { contextWindow: DEFAULT_CONTEXT_WINDOW },
      defaultMaxTokens: DEFAULT_MAX_TOKENS,
      reasoning: {
        efforts: [
          { id: 'off', name: 'Off' },
          { id: 'low', name: 'Low' },
          { id: 'high', name: 'High' },
          { id: 'max', name: 'Max' },
        ],
        defaultEffort: 'high',
      },
    }
  }

  _rememberThoughtSignature(callId, sig) {
    if (!callId || !sig) return
    if (this.thoughtSignatures.size >= MAX_THOUGHT_SIGNATURES) {
      const oldest = this.thoughtSignatures.keys().next().value
      if (oldest !== undefined) this.thoughtSignatures.delete(oldest)
    }
    this.thoughtSignatures.set(callId, sig)
  }

  _resolveApiKey() {
    const raw = this.apiKeyOverride ?? process.env[this.apiKeyEnv] ?? ''
    return String(raw).trim()
  }

  _selectFallbackModel(options) {
    const isFast = options.model === this.fastModel
      || options.reasoningEffort === 'off'
      || !(Array.isArray(options.tools) && options.tools.length > 0) && options.model?.includes('hydrogen')
    return isFast ? this.fallbackFastModel : this.fallbackModel
  }

  async *_streamFallback(options, reason) {
    if (!this.fallbackProvider || !this.ctx?.llm) {
      throw new LlmError(`Gemini unavailable (${reason}) and no fallback provider configured`, 'RATE_LIMIT')
    }
    if (this.now() < this.fallbackBlockedUntil) {
      throw new LlmError(`Gemini temporarily busy (${reason}); fallback ${this.fallbackProvider} is in quota cooldown`, 'RATE_LIMIT')
    }
    const targetModel = this._selectFallbackModel(options)
    const forwarded = {
      ...options,
      provider: this.fallbackProvider,
      model: targetModel,
    }
    try {
      yield* this.ctx.llm.stream(forwarded)
    } catch (fbErr) {
      const msg = String(fbErr?.message ?? fbErr ?? '')
      if (fbErr?.code === 'QUOTA' || /dsh request failed:\s*QUOTA|Insufficient Balance|402/i.test(msg)) {
        this.fallbackBlockedUntil = this.now() + 15 * 60_000
        this.logger.warn?.(
          `[soai-gemini-llm] Fallback ${this.fallbackProvider} balance exhausted; converting to retryable RATE_LIMIT so Gemini stays active`
        )
        throw new LlmError(`Gemini temporarily busy (${reason}); fallback ${this.fallbackProvider} balance exhausted`, 'RATE_LIMIT')
      }
      throw fbErr
    }
  }

  _cooldownDurationMs(model, status, errText = '') {
    if (status === 503) return Math.min(this.cooldownMs, 30_000)
    if (status === 429 && !/BILLING_DISABLED|free_tier/i.test(errText)) {
      return Math.min(this.cooldownMs, 45_000)
    }
    if (model === this.tier2Model) return Math.min(this.cooldownMs, 3 * 60_000)
    return this.cooldownMs
  }

  async *stream(options) {
    const apiKey = this._resolveApiKey()
    if (!apiKey) {
      this.logger.warn?.(`[soai-gemini-llm] ${this.apiKeyEnv} missing; falling back to ${this.fallbackProvider}`)
      yield* this._streamFallback(options, 'missing-key')
      return
    }

    const candidates = [options.model]
    if (this.tier2Model && this.tier2Model !== options.model) {
      candidates.push(this.tier2Model)
    }

    const body = buildGeminiRequest(options, this.thoughtSignatures)
    const bodyJson = JSON.stringify(body)
    let response = null

    for (let i = 0; i < candidates.length; i += 1) {
      const candidateModel = candidates[i]
      if (this.now() < (this.modelBlockedUntil.get(candidateModel) ?? 0)) {
        continue
      }

      const url = `${this.baseUrl}/models/${encodeURIComponent(candidateModel)}:streamGenerateContent?alt=sse`
      let attempt
      try {
        const hdrTimeout = AbortSignal.timeout(this.headerTimeoutMs ?? 45_000)
        const reqSignal = options.signal ? AbortSignal.any([options.signal, hdrTimeout]) : hdrTimeout
        attempt = await this.fetchImpl(url, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'x-goog-api-key': apiKey,
          },
          body: bodyJson,
          signal: reqSignal,
        })
      } catch (error) {
        if (options.signal?.aborted) throw error
        if (this.fallbackProvider && this.ctx?.llm) {
          this.logger.warn?.(`[soai-gemini-llm] Gemini ${candidateModel} network error (${String(error?.message ?? error)}); falling back to ${this.fallbackProvider}`)
          yield* this._streamFallback(options, 'network-error')
          return
        }
        throw new LlmError(`Gemini request failed: ${String(error?.message ?? error)}`, 'NETWORK', { cause: error })
      }

      if (attempt.ok) {
        response = attempt
        break
      }

      const errText = await attempt.text().catch(() => '')
      if (isGeminiFallbackError(attempt.status, errText)) {
        const waitMs = this._cooldownDurationMs(candidateModel, attempt.status, errText)
        this.modelBlockedUntil.set(candidateModel, this.now() + waitMs)
        const nextGemini = candidates.slice(i + 1).find(m => this.now() >= (this.modelBlockedUntil.get(m) ?? 0))
        if (nextGemini) {
          this.logger.warn?.(
            `[soai-gemini-llm] Gemini ${candidateModel} hit quota/rate-limit (HTTP ${attempt.status}); ` +
            `switching immediately to ${nextGemini} (cooldown ${Math.round(waitMs / 1000)}s)`
          )
          continue
        }
        if (this.fallbackProvider && this.ctx?.llm) {
          this.logger.warn?.(
            `[soai-gemini-llm] Gemini ${candidateModel} hit quota/rate-limit (HTTP ${attempt.status}); ` +
            `auto-falling back to ${this.fallbackProvider}/${this._selectFallbackModel(options)} (cooldown ${Math.round(waitMs / 1000)}s)`
          )
          yield* this._streamFallback(options, `http-${attempt.status}`)
          return
        }
      }

      if (attempt.status === 400 && this.fallbackProvider && this.ctx?.llm) {
        this.logger.warn?.(
          `[soai-gemini-llm] Gemini ${candidateModel} HTTP 400 (${errText.slice(0, 180)}); falling back to ${this.fallbackProvider}`
        )
        yield* this._streamFallback(options, 'http-400-compat')
        return
      }

      const code = attempt.status === 401 || attempt.status === 403 ? 'AUTH'
        : attempt.status === 429 ? 'RATE_LIMIT'
        : attempt.status >= 500 ? 'SERVER'
        : 'INVALID_REQUEST'
      throw new LlmError(`Gemini HTTP ${attempt.status}: ${errText.slice(0, 400)}`, code, { status: attempt.status })
    }

    if (!response) {
      yield* this._streamFallback(options, 'cooldown')
      return
    }

    if (!response.body) {
      throw new LlmError('Gemini returned an empty response body', 'SERVER')
    }

    let nextIndex = 0
    let activeBlock = null // { index, type: 'text' | 'reasoning', text }
    let hasToolCalls = false
    let finishReason = 'STOP'
    let latestUsage = null
    const turnThoughtSignatures = {}

    const flushActive = function* () {
      if (!activeBlock) return
      const done = activeBlock
      activeBlock = null
      yield {
        type: 'block-end',
        index: done.index,
        block: { type: done.type, text: done.text },
      }
    }

    for await (const payload of readGeminiSse(response.body, options.signal)) {
      if (payload.usageMetadata) {
        const um = payload.usageMetadata
        const cached = Number(um.cachedContentTokenCount ?? 0)
        const promptTotal = Number(um.promptTokenCount ?? 0)
        const outputTokens = Number(um.candidatesTokenCount ?? 0)
        const reasoningTokens = um.thoughtsTokenCount !== undefined ? Number(um.thoughtsTokenCount) : undefined
        const totalTokens = um.totalTokenCount !== undefined ? Number(um.totalTokenCount) : undefined
        latestUsage = {
          inputTokens: Math.max(0, promptTotal - cached),
          outputTokens,
          ...(cached > 0 ? { cacheReadTokens: cached } : {}),
          ...(reasoningTokens !== undefined ? { reasoningTokens } : {}),
          ...(totalTokens !== undefined ? { totalTokens } : {}),
        }
      }

      const candidate = payload.candidates?.[0]
      if (!candidate) continue
      if (candidate.finishReason) finishReason = candidate.finishReason

      const parts = candidate.content?.parts ?? []
      for (const part of parts) {
        if (part.thought === true && typeof part.text === 'string' && part.text.length > 0) {
          if (activeBlock && activeBlock.type !== 'reasoning') {
            yield* flushActive()
          }
          if (!activeBlock) {
            activeBlock = { index: nextIndex++, type: 'reasoning', text: '' }
            yield { type: 'block-start', index: activeBlock.index, blockType: 'reasoning' }
          }
          activeBlock.text += part.text
          yield { type: 'reasoning-delta', index: activeBlock.index, text: part.text }
          continue
        }

        if (typeof part.text === 'string' && part.text.length > 0) {
          if (activeBlock && activeBlock.type !== 'text') {
            yield* flushActive()
          }
          if (!activeBlock) {
            activeBlock = { index: nextIndex++, type: 'text', text: '' }
            yield { type: 'block-start', index: activeBlock.index, blockType: 'text' }
          }
          activeBlock.text += part.text
          yield { type: 'text-delta', index: activeBlock.index, text: part.text }
          continue
        }

        if (part.functionCall && part.functionCall.name) {
          yield* flushActive()
          const index = nextIndex++
          const callId = part.functionCall.id || `gcall_${randomUUID().replace(/-/g, '').slice(0, 16)}`
          const name = String(part.functionCall.name)
          const argsJson = JSON.stringify(part.functionCall.args ?? {})
          if (part.thoughtSignature) {
            turnThoughtSignatures[callId] = part.thoughtSignature
            this._rememberThoughtSignature(callId, part.thoughtSignature)
          }
          hasToolCalls = true
          yield { type: 'block-start', index, blockType: 'tool-call' }
          yield { type: 'tool-call-delta', index, id: callId, name, argumentsDelta: argsJson }
          yield { type: 'block-end', index, block: { type: 'tool-call', id: callId, name, arguments: argsJson } }
        }
      }
    }

    yield* flushActive()

    if (latestUsage) {
      yield { type: 'usage', usage: latestUsage }
    }

    const reason = hasToolCalls
      ? { kind: 'tool-calls' }
      : finishReason === 'MAX_TOKENS'
        ? { kind: 'max-tokens' }
        : { kind: 'stop' }

    const replayState = Object.keys(turnThoughtSignatures).length > 0
      ? { response: { thoughtSignatures: turnThoughtSignatures } }
      : undefined

    yield { type: 'finish', reason, ...(replayState ? { replayState } : {}) }
  }
}

export const name = 'soai-gemini-llm'
export const inject = ['llm']

export function apply(ctx, cfg = {}) {
  const provider = cfg.provider ?? 'gemini-official'
  const adapter = new GeminiFallbackAdapter({
    ctx,
    provider,
    baseUrl: cfg.baseUrl,
    apiKeyEnv: cfg.apiKeyEnv ?? 'GEMINI_API_KEY',
    fastModel: cfg.fastModel ?? 'gemini-4-hydrogen',
    fallbackProvider: cfg.fallbackProvider ?? 'deepseek-official',
    fallbackModel: cfg.fallbackModel ?? 'deepseek-v4-pro',
    fallbackFastModel: cfg.fallbackFastModel ?? 'deepseek-flash',
    cooldownMs: cfg.cooldownMs ?? DEFAULT_COOLDOWN_MS,
    logger: ctx.logger ?? console,
  })
  ctx.llm.registerAdapter([provider], adapter)
  ctx.logger?.info?.(`[soai-gemini-llm] registered provider=${provider} fallback=${adapter.fallbackProvider}/${adapter.fallbackModel}`)
}
