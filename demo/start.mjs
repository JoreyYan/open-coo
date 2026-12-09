#!/usr/bin/env node
/**
 * 一条命令起演示:假数据后端 + ERP 前端,不需要任何账号、数据库或密钥。
 *
 *   node demo/start.mjs
 *
 * 做三件事:
 *   1. 前端配置还是空的(没部署过)就换成演示配置(虚构公司"示例磁电");已经填过的不动;
 *   2. 前端没装依赖就 npm install(第一次要几分钟);
 *   3. 起演示后端(6001)和前端开发服务器(3000),打开 http://localhost:3000 随便输个邮箱密码登录。
 */
import { spawn } from 'node:child_process'
import { copyFileSync, existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const FRONT = join(HERE, '..', 'frontend', 'soai-frontend')
const CONF = join(FRONT, 'site_config.json')
const isWin = process.platform === 'win32'

function configIsEmpty() {
  if (!existsSync(CONF)) return true
  const d = JSON.parse(readFileSync(CONF, 'utf-8'))
  return Object.entries(d).every(([k, v]) => k.startsWith('_') || v === '' || (Array.isArray(v) && v.length === 0))
}

if (configIsEmpty()) {
  copyFileSync(join(HERE, 'site_config.demo.json'), CONF)
  console.log('前端配置换成了演示配置(虚构公司"示例磁电")。部署自己的公司时再改 frontend/soai-frontend/site_config.json。')
} else {
  console.log('前端配置已经填过,不动它。演示数据里的公司名可能和你的配置对不上,不影响使用。')
}

// npm 在 Windows 上是 npm.cmd,要经过 shell 才找得到;node 本身不要经过 shell
// (process.execPath 一般在 C:\Program Files 下,带空格,经过 shell 会被拆开)。
function npm(args, opts = {}) {
  return spawn('npm', args, { stdio: 'inherit', shell: isWin, ...opts })
}

async function main() {
  if (!existsSync(join(FRONT, 'node_modules'))) {
    console.log('第一次运行:安装前端依赖(npm install),要几分钟……')
    const code = await new Promise((r) => npm(['install', '--no-audit', '--no-fund'], { cwd: FRONT }).on('exit', r))
    if (code !== 0) process.exit(code ?? 1)
  }
  const api = spawn(process.execPath, [join(HERE, 'server.mjs')], { stdio: 'inherit' })
  const web = npm(['run', 'dev'], { cwd: FRONT, env: { ...process.env, NEXT_PUBLIC_API_URL: 'http://127.0.0.1:6001' } })
  const stop = () => { api.kill(); web.kill(); process.exit(0) }
  process.on('SIGINT', stop)
  process.on('SIGTERM', stop)
  web.on('exit', stop)
  api.on('exit', stop)
  // 开发服务器第一次打开每个页面都要现编译,先替用户把常用页面编一遍,免得登录后对着白屏等。
  console.log('\n正在预热页面(第一次要一两分钟)……')
  await warm(['/login', '/', '/erp', '/erp/delivery', '/erp/quality-issues', '/erp/loadtest', '/erp/coo/matters'])
  console.log('\n  演示站: http://localhost:3000  (任意邮箱、密码登录)\n  飞书里的一天: http://127.0.0.1:6001/feishu\n  按 Ctrl+C 退出。\n')
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function warm(paths) {
  for (let i = 0; i < 150; i++) {
    try { if ((await fetch('http://localhost:3000/login')).ok) break } catch { /* 还没起来 */ }
    await sleep(2000)
  }
  for (const p of paths) {
    try { await fetch('http://localhost:3000' + p, { redirect: 'manual' }) } catch { /* 预热失败不要紧 */ }
  }
}

main()
