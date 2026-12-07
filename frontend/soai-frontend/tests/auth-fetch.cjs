const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const assert = require('node:assert/strict')
const ts = require('typescript')
const source = fs.readFileSync(path.join(__dirname, '../src/lib/auth-fetch.ts'), 'utf8')
const code = ts.transpileModule(source, {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText

const ORIGIN = 'https://erp.example.invalid'
function load(apiBase = '') {
  const context = {exports:{}, Headers, Request, URL, ReadableStream,
    require: () => ({API_BASE_URL: apiBase})}       // 没有 window:模块加载时不会去改全局 fetch
  vm.runInNewContext(code, context)
  return context.exports
}
/** replies: 每次请求依次回什么 {status, gate} */
function harness({replies = [{status:200}], token = 'old', refreshed = true, apiBase = ''} = {}) {
  const mod = load(apiBase)
  const state = {token, refreshes:0, calls:[]}
  const fetch = async (input, init = {}) => {
    const headers = new Headers(init.headers ?? (input instanceof Request ? input.headers : undefined))
    state.calls.push({url: input instanceof Request ? input.url : String(input),
      auth: headers.get('Authorization'), body: init.body, extra: headers.get('X-Extra')})
    const r = replies[Math.min(state.calls.length - 1, replies.length - 1)]
    return {status: r.status, headers: new Headers(r.gate ? {'X-Auth-Gate': r.gate} : {})}
  }
  const authFetch = mod.createAuthFetch({fetch, getToken: () => state.token, origin: () => ORIGIN, apiBase,
    refresh: async () => { state.refreshes++; if (refreshed) state.token = 'new'; return refreshed }})
  return {authFetch, state, mod}
}

;(async () => {
  // 归属判断:只有自己后端的 /api/ 才算
  const {apiPathOf} = load()
  assert.equal(apiPathOf('/api/erp/orders/list?x=1', ORIGIN, ''), '/api/erp/orders/list')
  assert.equal(apiPathOf('http://127.0.0.1:6001/api/erp/x', ORIGIN, 'http://127.0.0.1:6001'), '/api/erp/x')
  assert.equal(apiPathOf('https://open.feishu.cn/api/x', ORIGIN, ''), null)
  assert.equal(apiPathOf('/_next/static/chunk.js', ORIGIN, ''), null)
  assert.equal(apiPathOf('/apiary', ORIGIN, ''), null)

  // 自家接口:补令牌,保留调用方原有的头和请求体
  let h = harness()
  await h.authFetch('/api/erp/orders/list', {method:'POST', body:'unchanged', headers:{'X-Extra':'kept'}})
  assert.deepEqual(h.state.calls, [{url:'/api/erp/orders/list', auth:'Bearer old', body:'unchanged', extra:'kept'}])

  // 不该碰的:第三方、供应商门户、登录接口、调用方自己带了令牌、没登录
  for (const [url, init, token] of [
    ['https://open.feishu.cn/api/x', undefined, 'old'],
    ['/api/supplier/orders', undefined, 'old'],
    ['/api/auth/refresh', {method:'POST'}, 'old'],
    ['/api/erp/orders/list', undefined, ''],
  ]) {
    h = harness({token, replies:[{status:401, gate:'login'}]})
    await h.authFetch(url, init)
    assert.equal(h.state.calls.length, 1, url); assert.equal(h.state.calls[0].auth, null, url)
    assert.equal(h.state.refreshes, 0, url)
  }
  h = harness({replies:[{status:401, gate:'login'}]})
  await h.authFetch('/api/supplier/x', {headers:{Authorization:'Bearer portal-token'}})
  await h.authFetch('/api/erp/x', {headers:{Authorization:'Bearer callers-own'}})
  assert.deepEqual(h.state.calls.map(c => c.auth), ['Bearer portal-token', 'Bearer callers-own'])
  assert.equal(h.state.refreshes, 0)

  // 被总闸拒:刷新后原样重发一次,只一次
  h = harness({replies:[{status:401, gate:'login'}, {status:200}]})
  let r = await h.authFetch('/api/erp/orders/list', {method:'POST', body:'unchanged'})
  assert.equal(r.status, 200); assert.equal(h.state.refreshes, 1)
  assert.deepEqual(h.state.calls.map(c => [c.auth, c.body]), [['Bearer old','unchanged'], ['Bearer new','unchanged']])
  h = harness({replies:[{status:401, gate:'login'}]})
  r = await h.authFetch('/api/erp/orders/list')
  assert.equal(r.status, 401); assert.equal(h.state.calls.length, 2); assert.equal(h.state.refreshes, 1)

  // 刷新失败:不重发,把原来的 401 交回去
  h = harness({replies:[{status:401, gate:'login'}], refreshed:false})
  r = await h.authFetch('/api/erp/orders/list')
  assert.equal(r.status, 401); assert.equal(h.state.calls.length, 1)

  // 不是总闸拒的,一律不重发:业务自己的 401、登录服务不通的 503、其他状态
  for (const reply of [{status:401}, {status:503, gate:'unavailable'}, {status:403}, {status:409}, {status:500}, {status:200}]) {
    h = harness({replies:[reply]})
    await h.authFetch('/api/erp/orders/list', {method:'POST', body:'x'})
    assert.equal(h.state.calls.length, 1, JSON.stringify(reply)); assert.equal(h.state.refreshes, 0)
  }

  // 一次性的流式请求体没法重发
  h = harness({replies:[{status:401, gate:'login'}]})
  await h.authFetch('/api/erp/upload', {method:'POST', body:new ReadableStream()})
  assert.equal(h.state.calls.length, 1); assert.equal(h.state.refreshes, 0)

  // Request 对象也认;本地开发时后端在另一个端口也认
  h = harness({replies:[{status:401, gate:'login'}, {status:200}]})
  r = await h.authFetch(new Request(ORIGIN + '/api/erp/x', {method:'POST', body:'payload', headers:{'X-Extra':'kept'}}))
  assert.equal(r.status, 200)
  assert.deepEqual(h.state.calls.map(c => [c.auth, c.extra]), [['Bearer old','kept'], ['Bearer new','kept']])
  h = harness({apiBase:'http://127.0.0.1:6001'})
  await h.authFetch('http://127.0.0.1:6001/api/erp/x')
  assert.equal(h.state.calls[0].auth, 'Bearer old')

  console.log('Auth fetch checks passed: token attached only to own API, exclusions honoured, one bounded retry on gate rejection only.')
})().catch(error => { console.error(error); process.exit(1) })
