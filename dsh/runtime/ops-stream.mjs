/** Real-time operational event stream + universal invariants + COO self-authored live watchers. */
import { createHash } from 'node:crypto'
import { REVIEW_USER } from './store.mjs'

export const WATCHER_NAME = /^w_[a-z][a-z0-9_]{2,39}$/
export const WATCHER_TABLES = new Set([
  'pdtest_runs', 'loadtest_runs', 'test_records', 'iqc_inspection',
  'supplier_asn', 'quality_issue', 'erp_po', 'ww_order', 'any',
])

const WATCHER_REFUSED = [
  [/^[ \t]*(?:from|import)[ \t]+[^\n#]*\b(?:socket|ssl|http|urllib|urllib3|requests|httpx|aiohttp|websocket|websockets|ftplib|smtplib|poplib|imaplib|telnetlib|paramiko|subprocess|multiprocessing|ctypes|pty|importlib|pickle|marshal)\b/m,
    '常驻探针不能自己联网或起子进程，取数统一走 soai.call / soai.query_all'],
  [/\bos\s*\.\s*(?:system|popen|exec[a-z]*|spawn[a-z]*|fork|kill|environ|getenv|putenv)\b/,
    '常驻探针不能执行系统命令或读取环境变量'],
  [/(?<![\w.])(?:__import__|eval|exec|compile)\s*\(/, '常驻探针不能动态执行代码'],
  [/__(?:subclasses|builtins|globals|loader|spec)__/, '常驻探针不能访问解释器内部对象'],
]

const clean = v => String(v ?? '').replace(/\s+/g, ' ').trim()

export class OpsStream {
  constructor(store) {
    this.store = store
    this.db = store.db
    this.db.exec(`
      CREATE TABLE IF NOT EXISTS ops_alert_history(
        fingerprint TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        summary TEXT NOT NULL,
        job_id TEXT,
        first_seen_at INTEGER NOT NULL,
        last_seen_at INTEGER NOT NULL
      );
      CREATE INDEX IF NOT EXISTS ops_alert_history_at ON ops_alert_history(last_seen_at);
      CREATE TABLE IF NOT EXISTS live_watchers(
        name TEXT PRIMARY KEY,
        version INTEGER NOT NULL,
        description TEXT NOT NULL,
        tables_json TEXT NOT NULL DEFAULT '["any"]',
        min_interval_sec INTEGER NOT NULL DEFAULT 300,
        uses_json TEXT NOT NULL DEFAULT '[]',
        code TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'active',
        author_id TEXT NOT NULL,
        author_name TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        last_run_at INTEGER,
        last_error TEXT
      );
    `)
  }

  checkWatcher(def, readOnlyTools) {
    const name = String(def.name ?? '').trim()
    if (!WATCHER_NAME.test(name)) {
      throw new Error('探针名须以 w_ 开头，仅含小写字母、数字和下划线（4–41 字符），如 w_pd_baking_gap')
    }
    const description = clean(def.description)
    if (description.length < 8 || description.length > 400) {
      throw new Error('探针说明需在 8–400 字之间，写清盯什么风险、何时触发')
    }
    const code = String(def.code ?? '')
    if (!code.trim() || code.length > 32000) {
      throw new Error('探针脚本不能为空且不超过 32000 字符')
    }
    for (const [pattern, why] of WATCHER_REFUSED) {
      if (pattern.test(code)) throw new Error(why)
    }
    const tables = [...new Set((def.tables?.length ? def.tables : ['any']).map(t => String(t).trim()))]
    for (const t of tables) {
      if (!WATCHER_TABLES.has(t)) throw new Error('不支持订阅该表事件：' + t)
    }
    const uses = [...new Set((def.uses ?? []).map(u => String(u).trim()))]
    if (uses.length > 12) throw new Error('单个探针最多声明 12 个只读工具')
    const bad = uses.filter(u => !readOnlyTools.has(u))
    if (bad.length) throw new Error('常驻探针只能调用只读工具，不允许：' + bad.join('、'))
    const minIntervalSec = Math.max(60, Math.min(86400, Number(def.min_interval_sec ?? 300) || 300))
    return { name, description, tables, minIntervalSec, uses: uses.sort(), code }
  }

  parseWatcherOutput(stdout, watcherName) {
    const lines = String(stdout ?? '').trim().split('\n').map(l => l.trim()).filter(Boolean)
    if (!lines.length) throw new Error('探针脚本必须 print 一行 JSON 对象，如 {"triggered":false}')
    let parsed
    try { parsed = JSON.parse(lines.at(-1)) }
    catch { throw new Error('探针最后一行输出必须是合法 JSON 对象') }
    if (!parsed || typeof parsed !== 'object' || typeof parsed.triggered !== 'boolean') {
      throw new Error('探针输出 JSON 必须包含布尔字段 triggered')
    }
    if (!parsed.triggered) return { triggered: false }
    const fp = clean(parsed.fingerprint || `${watcherName}:${JSON.stringify(parsed.summary ?? '')}`).slice(0, 140)
    const title = clean(parsed.title || `[自建探针 ${watcherName}] 触发异常预警`).slice(0, 160)
    const summary = clean(parsed.summary || title).slice(0, 800)
    return {
      triggered: true,
      impulse: {
        kind: 'live_watcher:' + watcherName,
        severity: parsed.severity === 'critical' ? 'critical' : 'high',
        fingerprint: `watcher:${watcherName}:${createHash('sha256').update(fp).digest('hex').slice(0, 20)}`,
        title,
        summary,
        evidence: parsed.evidence ?? null,
      },
    }
  }

  saveWatcher(def, author, now = Date.now()) {
    return this.store.transaction(() => {
      const prev = this.db.prepare('SELECT version FROM live_watchers WHERE name=?').get(def.name)
      const version = (prev?.version ?? 0) + 1
      this.db.prepare(`
        INSERT INTO live_watchers(name,version,description,tables_json,min_interval_sec,uses_json,code,state,author_id,author_name,created_at,last_error)
        VALUES(?,?,?,?,?,?,?,'active',?,?,?,NULL)
        ON CONFLICT(name) DO UPDATE SET
          version=excluded.version, description=excluded.description, tables_json=excluded.tables_json,
          min_interval_sec=excluded.min_interval_sec, uses_json=excluded.uses_json, code=excluded.code,
          state='active', author_id=excluded.author_id, author_name=excluded.author_name,
          created_at=excluded.created_at, last_error=NULL
      `).run(def.name, version, def.description, JSON.stringify(def.tables), def.minIntervalSec,
        JSON.stringify(def.uses), def.code, author.id, author.name ?? '', now)
      return { name: def.name, version, is_new: !prev, tables: def.tables, min_interval_sec: def.minIntervalSec }
    })
  }

  listWatchers(includeCode = false) {
    return this.db.prepare(`SELECT * FROM live_watchers WHERE state='active' ORDER BY name`).all().map(row => ({
      name: row.name,
      version: row.version,
      description: row.description,
      tables: JSON.parse(row.tables_json),
      min_interval_sec: row.min_interval_sec,
      uses: JSON.parse(row.uses_json),
      author: row.author_name || row.author_id,
      created_at: new Date(row.created_at).toISOString(),
      last_run_at: row.last_run_at ? new Date(row.last_run_at).toISOString() : null,
      ...(row.last_error ? { last_error: row.last_error } : {}),
      ...(includeCode ? { code: row.code } : {}),
    }))
  }

  dueWatchers(changedTables = [], now = Date.now()) {
    const changed = new Set(changedTables)
    return this.db.prepare(`SELECT * FROM live_watchers WHERE state='active' ORDER BY name`).all().filter(row => {
      const tables = JSON.parse(row.tables_json)
      const tableHit = tables.some(t => t !== 'any' && changed.has(t))
      const elapsed = !row.last_run_at || (now - row.last_run_at) >= row.min_interval_sec * 1000
      return tableHit || elapsed
    })
  }

  markWatcherRun(name, error = null, now = Date.now()) {
    this.db.prepare('UPDATE live_watchers SET last_run_at=?, last_error=? WHERE name=?')
      .run(now, error ? String(error).slice(0, 400) : null, name)
  }

  retireWatcher(name) {
    const changes = this.db.prepare(`UPDATE live_watchers SET state='retired' WHERE name=? AND state='active'`).run(String(name ?? '')).changes
    return { name, retired: changes > 0 }
  }

  /** Filter impulses to unseen fingerprints, record them, and enqueue an autonomous COO impulse job. */
  recordAndEnqueue(impulses, now = Date.now()) {
    if (!Array.isArray(impulses) || !impulses.length) return null
    return this.store.transaction(() => {
      const fresh = []
      for (const imp of impulses) {
        const fp = String(imp.fingerprint ?? '').trim()
        if (!fp) continue
        const seen = this.db.prepare('SELECT fingerprint FROM ops_alert_history WHERE fingerprint=?').get(fp)
        if (seen) {
          this.db.prepare('UPDATE ops_alert_history SET last_seen_at=? WHERE fingerprint=?').run(now, fp)
          continue
        }
        fresh.push(imp)
      }
      if (!fresh.length) return null
      const batchId = createHash('sha256').update(fresh.map(f => f.fingerprint).sort().join('|')).digest('hex').slice(0, 16)
      const eventId = `coo-review:ops:${batchId}`
      const userId = `${REVIEW_USER}:ops:${batchId}`
      const payload = JSON.stringify({
        action: 'ops-impulse',
        batch_id: batchId,
        detected_at: new Date(now).toISOString(),
        impulses: fresh,
      })
      const job = this.store.acceptWithinTransaction(userId, 'system', eventId, payload, now)
      for (const imp of fresh) {
        this.db.prepare(`INSERT INTO ops_alert_history(fingerprint,kind,title,summary,job_id,first_seen_at,last_seen_at)
          VALUES(?,?,?,?,?,?,?)`).run(imp.fingerprint, imp.kind, imp.title, imp.summary, job.id, now, now)
      }
      return { job, fresh_count: fresh.length, batch_id: batchId }
    })
  }

  recentAlerts(limit = 20) {
    return this.db.prepare('SELECT * FROM ops_alert_history ORDER BY first_seen_at DESC LIMIT ?').all(limit)
  }
}

export function opsImpulsePrompt(input, mainChatId) {
  return [
    '【COO 实时神经反射事件 · 产线与供应链异动】',
    '实时数据流刚刚捕获到以下尚未处理的运营异常 / 数据断流 / 守恒破口（均来自线上实时库表核实）：',
    JSON.stringify(input.impulses, null, 2),
    '',
    '请以公司 COO（张大飞）身份立即执行以下动作（不要等人类点名，不要纸上谈兵）：',
    '1. **二次核实与定量**：必要时用 `run_python` / `supabase_query` / `erp_get` 核对关联订单、涉及批次或责任人；',
    `2. **主动在主群或向责任人发预警**：使用 \`communicate_feishu\`（飞书主群 chat_id="${mainChatId}"，或私聊对应品质/生产/仓库负责人）直接摆出实测异常序列号、峰值数据、断流时长及风险定性；`,
    '3. **先读源码定位根因，自己动手改代码，跟工程师沟通必须说人话**：',
    '   - 发现字段缺失、工位断流或工序黑盒时，先用 `inspect_erp_code` 核对 `backend/` 接口与 `tools/` 工位客户端（如 `tools/pd-workstation/`）源码，搞清到底是工位本地配置未填、采集端未上传，还是后端接口未从配方自动兜底；严禁没看代码就给研发同事甩裸库表字段黑话！',
    '   - 凡可通过改进 ERP 后端/前端或你自身工具解决的（如后端自动回填配方料号、补齐巡航检查、新增登记接口），直接调用 `propose_erp_upgrade` 或 `propose_dafei_upgrade` 提 PR 发主群公示自动上线；确需现场工位配合的，用人话写清业务影响、具体代码文件位置与明确动作；',
    '   - 如需新增细粒度实时监控，调用 `register_live_watcher` 挂载常驻探针。',
    '注意：同一异常说清硬核事实、影响面和下一步动作即可，简洁有力，不刷屏。',
  ].join('\n')
}
