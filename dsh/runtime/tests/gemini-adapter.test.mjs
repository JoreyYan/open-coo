import test from 'node:test'
import assert from 'node:assert/strict'
import {
  GeminiFallbackAdapter,
  buildGeminiRequest,
  isGeminiFallbackError,
  sanitizeGeminiSchema,
} from '../gemini-adapter.mjs'

function sseResponse(events, status = 200) {
  const encoder = new TextEncoder()
  const payload = events.map(e => `data: ${JSON.stringify(e)}\n\n`).join('')
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode(payload))
      controller.close()
    },
  })
  return new Response(stream, { status, headers: { 'Content-Type': 'text/event-stream' } })
}

test('sanitizeGeminiSchema strips unsupported keywords and preserves required fields', () => {
  const cleaned = sanitizeGeminiSchema({
    $schema: 'http://json-schema.org/draft-07/schema#',
    type: 'object',
    additionalProperties: false,
    properties: {
      task_no: { type: 'string', description: '任务号' },
      mode: { type: 'string', const: 'open' },
      note: { type: ['string', 'null'] },
      tags: { type: 'array' },
    },
    required: ['task_no', 'nonexistent'],
  })
  assert.equal(cleaned.type, 'OBJECT')
  assert.equal(cleaned.additionalProperties, undefined)
  assert.deepEqual(cleaned.required, ['task_no'])
  assert.deepEqual(cleaned.properties.mode.enum, ['open'])
  assert.equal(cleaned.properties.note.nullable, true)
  assert.equal(cleaned.properties.tags.items.type, 'STRING')
})

test('streams reasoning, text, tool-call with thoughtSignature, and replays thoughtSignature', async () => {
  const seenBodies = []
  let callIndex = 0
  const adapter = new GeminiFallbackAdapter({
    apiKey: 'test-key-not-real',
    fetchImpl: async (_url, init) => {
      seenBodies.push(JSON.parse(init.body))
      callIndex += 1
      if (callIndex === 1) {
        return sseResponse([
          {
            candidates: [{
              content: {
                role: 'model',
                parts: [
                  { thought: true, text: 'Checking inventory first.' },
                  { functionCall: { name: 'get_inventory', args: { sku: 'ZB001' } }, thoughtSignature: 'sig-abc-123' },
                ],
              },
              finishReason: 'STOP',
            }],
            usageMetadata: { promptTokenCount: 100, candidatesTokenCount: 25, thoughtsTokenCount: 10, totalTokenCount: 135 },
          },
        ])
      }
      return sseResponse([
        {
          candidates: [{
            content: { role: 'model', parts: [{ text: '库存充足，目前结存 120 件。' }] },
            finishReason: 'STOP',
          }],
          usageMetadata: { promptTokenCount: 180, candidatesTokenCount: 12, totalTokenCount: 192 },
        },
      ])
    },
  })

  const chunks1 = []
  for await (const ch of adapter.stream({
    provider: 'gemini-official',
    model: 'gemini-4-neon',
    reasoningEffort: 'high',
    system: '你是大飞',
    messages: [{ role: 'user', content: [{ type: 'text', text: '查一下 ZB001 库存' }] }],
    tools: [{
      name: 'get_inventory',
      description: '查询物料库存',
      parameters: { type: 'object', properties: { sku: { type: 'string' } }, required: ['sku'] },
    }],
  })) {
    chunks1.push(ch)
  }

  const toolEnd = chunks1.find(c => c.type === 'block-end' && c.block.type === 'tool-call')
  assert.ok(toolEnd, 'expected tool-call block-end')
  assert.equal(toolEnd.block.name, 'get_inventory')
  const finish1 = chunks1.find(c => c.type === 'finish')
  assert.equal(finish1.reason.kind, 'tool-calls')
  assert.equal(finish1.replayState.response.thoughtSignatures[toolEnd.block.id], 'sig-abc-123')

  // Turn 2: replay assistant tool-call + tool result
  const chunks2 = []
  for await (const ch of adapter.stream({
    provider: 'gemini-official',
    model: 'gemini-4-neon',
    messages: [
      { role: 'user', content: [{ type: 'text', text: '查一下 ZB001 库存' }] },
      {
        role: 'assistant',
        content: [toolEnd.block],
        source: { kind: 'model', provider: 'gemini-official', model: 'gemini-4-neon', replayState: finish1.replayState },
      },
      {
        role: 'tool',
        toolCallId: toolEnd.block.id,
        source: { kind: 'tool', callId: toolEnd.block.id },
        content: [{ type: 'text', text: JSON.stringify({ sku: 'ZB001', qty: 120 }) }],
      },
    ],
  })) {
    chunks2.push(ch)
  }

  // Verify thoughtSignature was replayed on turn 2 functionCall and functionResponse has tool name
  const turn2Contents = seenBodies[1].contents
  assert.equal(turn2Contents[1].parts[0].thoughtSignature, 'sig-abc-123')
  assert.equal(turn2Contents[2].parts[0].functionResponse.name, 'get_inventory')
  assert.equal(turn2Contents[2].parts[0].functionResponse.response.qty, 120)

  const textEnd = chunks2.find(c => c.type === 'block-end' && c.block.type === 'text')
  assert.equal(textEnd.block.text, '库存充足，目前结存 120 件。')
})

test('cascades gemini-4-neon 429 -> gemini-4-hydrogen -> deepseek-official with per-model cooldown', async () => {
  const seenUrls = []
  const fallbackCalls = []
  let fakeNow = 1_000_000
  let hydrogenShouldFail = false

  const fakeCtx = {
    llm: {
      async *stream(opts) {
        fallbackCalls.push({ provider: opts.provider, model: opts.model })
        yield { type: 'block-start', index: 0, blockType: 'text' }
        yield { type: 'text-delta', index: 0, text: '已自动切换到 DeepSeek 回复' }
        yield { type: 'block-end', index: 0, block: { type: 'text', text: '已自动切换到 DeepSeek 回复' } }
        yield { type: 'finish', reason: { kind: 'stop' } }
      },
    },
  }

  const adapter = new GeminiFallbackAdapter({
    ctx: fakeCtx,
    apiKey: 'test-key-not-real',
    fastModel: 'gemini-4-hydrogen',
    fallbackProvider: 'deepseek-official',
    fallbackModel: 'deepseek-v4-pro',
    fallbackFastModel: 'deepseek-flash',
    cooldownMs: 60_000,
    now: () => fakeNow,
    logger: { warn() {} },
    fetchImpl: async (url) => {
      seenUrls.push(url)
      if (url.includes('gemini-4-neon')) {
        return new Response(JSON.stringify({ error: { code: 429, status: 'RESOURCE_EXHAUSTED', message: 'Quota exceeded' } }), { status: 429 })
      }
      if (url.includes('gemini-4-hydrogen') && hydrogenShouldFail) {
        return new Response(JSON.stringify({ error: { code: 429, status: 'RESOURCE_EXHAUSTED', message: 'Hydrogen quota exceeded' } }), { status: 429 })
      }
      return sseResponse([
        {
          candidates: [{
            content: { role: 'model', parts: [{ text: 'Hydrogen 秒切成功' }] },
            finishReason: 'STOP',
          }],
        },
      ])
    },
  })

  // Call 1: neon hits 429 -> immediately switches to hydrogen and succeeds (no DeepSeek call!)
  const out1 = []
  for await (const ch of adapter.stream({
    provider: 'gemini-official',
    model: 'gemini-4-neon',
    messages: [{ role: 'user', content: [{ type: 'text', text: 'hello' }] }],
  })) out1.push(ch)

  assert.equal(seenUrls.length, 2)
  assert.ok(seenUrls[0].includes('gemini-4-neon'))
  assert.ok(seenUrls[1].includes('gemini-4-hydrogen'))
  assert.equal(fallbackCalls.length, 0)
  assert.equal(out1.find(c => c.type === 'block-end').block.text, 'Hydrogen 秒切成功')

  // Call 2 within neon cooldown: skips neon directly, calls hydrogen, and when hydrogen ALSO hits 429 -> falls back to DeepSeek!
  fakeNow += 10_000
  hydrogenShouldFail = true
  const out2 = []
  for await (const ch of adapter.stream({
    provider: 'gemini-official',
    model: 'gemini-4-neon',
    messages: [{ role: 'user', content: [{ type: 'text', text: 'hello again' }] }],
  })) out2.push(ch)

  assert.equal(seenUrls.length, 3, 'should skip neon in cooldown and only hit hydrogen')
  assert.ok(seenUrls[2].includes('gemini-4-hydrogen'))
  assert.deepEqual(fallbackCalls[0], { provider: 'deepseek-official', model: 'deepseek-v4-pro' })
  assert.equal(out2.find(c => c.type === 'block-end').block.text, '已自动切换到 DeepSeek 回复')

  // Call 3 while BOTH neon and hydrogen are in cooldown -> goes straight to DeepSeek without hitting Gemini
  fakeNow += 5_000
  const out3 = []
  for await (const ch of adapter.stream({
    provider: 'gemini-official',
    model: 'gemini-4-hydrogen',
    reasoningEffort: 'off',
    messages: [{ role: 'user', content: [{ type: 'text', text: 'classify' }] }],
  })) out3.push(ch)

  assert.equal(seenUrls.length, 3, 'both models in cooldown -> 0 Gemini HTTP requests')
  assert.deepEqual(fallbackCalls[1], { provider: 'deepseek-official', model: 'deepseek-flash' })
})

test('isGeminiFallbackError detects 429, 503, and 403 quota errors', () => {
  assert.equal(isGeminiFallbackError(429, ''), true)
  assert.equal(isGeminiFallbackError(503, ''), true)
  assert.equal(isGeminiFallbackError(403, 'BILLING_DISABLED'), true)
  assert.equal(isGeminiFallbackError(400, 'INVALID_ARGUMENT'), false)
})

test('buildGeminiRequest merges consecutive user/tool messages cleanly', () => {
  const req = buildGeminiRequest({
    system: 'sys1',
    messages: [
      { role: 'system', content: [{ type: 'text', text: 'sys2' }] },
      { role: 'user', content: [{ type: 'text', text: 'u1' }] },
      { role: 'user', content: [{ type: 'text', text: 'u2' }] },
    ],
  })
  assert.equal(req.systemInstruction.parts[0].text, 'sys1\n\nsys2')
  assert.equal(req.contents.length, 1)
  assert.equal(req.contents[0].parts.length, 2)
})

test('buildGeminiRequest attaches skip_thought_signature_validator on legacy unsigned tool-calls', () => {
  const req = buildGeminiRequest({
    messages: [
      { role: 'user', content: [{ type: 'text', text: '查一下任务' }] },
      {
        role: 'assistant',
        source: { kind: 'model', provider: 'deepseek-official', model: 'deepseek-v4-pro' },
        content: [
          { type: 'tool-call', id: 'legacy-ds-call-1', name: 'list_tasks', input: { status: 'open' } },
        ],
      },
      {
        role: 'tool',
        toolCallId: 'legacy-ds-call-1',
        content: [{ type: 'text', text: '{"tasks":[]}' }],
      },
    ],
  })
  assert.equal(req.contents[1].parts[0].thoughtSignature, 'skip_thought_signature_validator')
  assert.equal(req.contents[2].parts[0].functionResponse.name, 'list_tasks')
})

test('when DeepSeek fallback throws QUOTA (402), GeminiFallbackAdapter converts it to retryable RATE_LIMIT instead of freezing server', async () => {
  const fakeCtx = {
    llm: {
      async *stream() {
        const err = new Error('dsh request failed: QUOTA')
        err.code = 'QUOTA'
        throw err
      },
    },
  }
  const adapter = new GeminiFallbackAdapter({
    ctx: fakeCtx,
    apiKey: 'test-key-not-real',
    fastModel: 'gemini-4-hydrogen',
    fallbackProvider: 'deepseek-official',
    logger: { warn() {} },
    fetchImpl: async () => new Response(JSON.stringify({ error: { code: 503 } }), { status: 503 }),
  })
  await assert.rejects(
    async () => {
      for await (const _ of adapter.stream({
        provider: 'gemini-official',
        model: 'gemini-4-neon',
        messages: [{ role: 'user', content: [{ type: 'text', text: 'hi' }] }],
      })) { /* drain */ }
    },
    err => err.code === 'RATE_LIMIT' && err.message !== 'dsh request failed: QUOTA'
  )
})
