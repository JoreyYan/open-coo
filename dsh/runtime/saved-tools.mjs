/** Tools SOAI builds for itself, and the gaps it cannot close alone.
 *
 * A saved tool is a Python script that already ran successfully once, kept under a name so any later session can
 * reuse it instead of rewriting it. It reaches company data only through the tool bridge, limited to the read-only
 * tools it declared when it was saved, and every call runs with the permissions of whoever is asking — a tool saved
 * in one person's session gives nobody else that person's access.
 *
 * What a script cannot do (a missing interface, a missing permission, a change to the ERP itself) is recorded as a
 * capability gap, so a person can see what SOAI was asked for and could not deliver. */
import { createHash } from 'node:crypto'

export const SAVED_TOOL_NAME=/^x_[a-z][a-z0-9_]{2,39}$/
export const SAVED_TOOL_LIMITS=Object.freeze({codeChars:32000,descriptionChars:400,uses:12,parameters:12})
export const GAP_KINDS=['needs_interface','needs_permission','needs_erp_change','needs_data','other']

/** A seatbelt, not a sandbox: a saved script has no reason to open its own network connections, start processes or
 * read the service environment, so those are refused at save time. Data comes through soai.call only. */
const REFUSED=[
  [/^[ \t]*(?:from|import)[ \t]+[^\n#]*\b(?:socket|ssl|http|urllib|urllib3|requests|httpx|aiohttp|websocket|websockets|ftplib|smtplib|poplib|imaplib|telnetlib|paramiko|subprocess|multiprocessing|ctypes|pty|importlib|pickle|marshal)\b/m,
    '自建工具不能自己联网或起进程（import 了网络/进程类模块）。数据只能通过 soai.call 取'],
  [/\bos\s*\.\s*(?:system|popen|exec[a-z]*|spawn[a-z]*|fork|kill|environ|getenv|putenv)\b/,
    '自建工具不能执行系统命令或读取服务环境变量'],
  [/(?<![\w.])(?:__import__|eval|exec|compile)\s*\(/,'自建工具不能动态执行代码（eval/exec/__import__）'],
  [/__(?:subclasses|builtins|globals|loader|spec)__/,'自建工具不能访问解释器内部对象'],
]

const clean=value=>String(value??'').replace(/\s+/g,' ').trim()

export class SavedTools {
  constructor(store) {
    this.store=store;this.db=store.db
    this.db.exec(`CREATE TABLE IF NOT EXISTS saved_tools(
      name TEXT NOT NULL,version INTEGER NOT NULL,description TEXT NOT NULL,parameters TEXT NOT NULL DEFAULT '{}',
      uses TEXT NOT NULL DEFAULT '[]',code TEXT NOT NULL,example_args TEXT NOT NULL DEFAULT '{}',
      state TEXT NOT NULL DEFAULT 'active',author_id TEXT NOT NULL,author_name TEXT NOT NULL DEFAULT '',job_id TEXT,
      created_at INTEGER NOT NULL,retired_reason TEXT,PRIMARY KEY(name,version));
      CREATE TABLE IF NOT EXISTS saved_tool_runs(id INTEGER PRIMARY KEY,name TEXT NOT NULL,version INTEGER NOT NULL,
        job_id TEXT,user_id TEXT,ok INTEGER NOT NULL,duration_ms INTEGER,error TEXT,at INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS saved_tool_runs_name ON saved_tool_runs(name,at);
      CREATE TABLE IF NOT EXISTS capability_gaps(id INTEGER PRIMARY KEY,gap_key TEXT NOT NULL UNIQUE,title TEXT NOT NULL,
        kind TEXT NOT NULL,detail TEXT NOT NULL,evidence TEXT NOT NULL DEFAULT '',state TEXT NOT NULL DEFAULT 'open',
        hits INTEGER NOT NULL DEFAULT 1,job_id TEXT,user_id TEXT,user_name TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL,resolution TEXT)`)
  }

  /** Reject a definition before anything runs. `readOnly` is the set of read tools this deployment really has. */
  check(definition,readOnly) {
    const name=String(definition.name??'')
    if (!SAVED_TOOL_NAME.test(name)) throw new Error('工具名须以 x_ 开头，只用小写字母、数字和下划线，总长 4–41 个字符，例如 x_wave_demand_check')
    const description=clean(definition.description)
    if (description.length<8) throw new Error('说明太短：写清这个工具回答什么问题、输入什么、输出什么')
    if (description.length>SAVED_TOOL_LIMITS.descriptionChars) throw new Error('说明过长，请控制在 '+SAVED_TOOL_LIMITS.descriptionChars+' 字以内')
    const code=String(definition.code??'')
    if (!code.trim()) throw new Error('脚本不能为空')
    if (code.length>SAVED_TOOL_LIMITS.codeChars) throw new Error('脚本过长（上限 '+SAVED_TOOL_LIMITS.codeChars+' 字符），拆成更小的工具')
    for (const [pattern,why] of REFUSED) if (pattern.test(code)) throw new Error(why)
    const parameters=definition.parameters??{}
    const keys=Object.keys(parameters)
    if (keys.length>SAVED_TOOL_LIMITS.parameters) throw new Error('参数过多，最多 '+SAVED_TOOL_LIMITS.parameters+' 个')
    for (const key of keys) {
      if (!/^[a-z][a-z0-9_]{0,39}$/.test(key)) throw new Error('参数名只用小写字母、数字和下划线：'+key)
      if (!clean(parameters[key])) throw new Error('参数 '+key+' 缺少说明')
    }
    const uses=[...new Set(definition.uses??[])]
    if (uses.length>SAVED_TOOL_LIMITS.uses) throw new Error('一个自建工具最多声明 '+SAVED_TOOL_LIMITS.uses+' 个取数工具')
    const refused=uses.filter(tool=>!readOnly.has(tool))
    if (refused.length) throw new Error('自建工具只能调用只读工具，不能声明：'+refused.join('、')+'。写入动作由你在会话里直接调用对应工具完成')
    return {name,description,code,uses:uses.sort(),
      parameters:Object.fromEntries(keys.map(key=>[key,clean(parameters[key])])),
      example_args:definition.example_args??{}}
  }

  /** Each save is a new version; earlier versions stay for comparison and are never rewritten. */
  save(definition,author,jobId,now=Date.now()) {
    return this.store.transaction(()=>{
      const last=this.db.prepare('SELECT max(version) v FROM saved_tools WHERE name=?').get(definition.name).v??0
      const first=this.db.prepare('SELECT author_id FROM saved_tools WHERE name=? ORDER BY version LIMIT 1').get(definition.name)
      this.db.prepare(`UPDATE saved_tools SET state='superseded' WHERE name=? AND state='active'`).run(definition.name)
      this.db.prepare(`INSERT INTO saved_tools(name,version,description,parameters,uses,code,example_args,author_id,author_name,job_id,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)`).run(definition.name,last+1,definition.description,JSON.stringify(definition.parameters),
        JSON.stringify(definition.uses),definition.code,JSON.stringify(definition.example_args),author.id,author.name??'',jobId??null,now)
      return {name:definition.name,version:last+1,is_new:!first}
    })
  }

  #view(row,withCode=false) {
    if (!row) return null
    const runs=this.db.prepare(`SELECT count(*) runs,sum(ok=0) failures,max(at) last_run_at FROM saved_tool_runs WHERE name=?`).get(row.name)
    const lastError=this.db.prepare(`SELECT error FROM saved_tool_runs WHERE name=? AND version=? AND ok=0 ORDER BY id DESC LIMIT 1`).get(row.name,row.version)
    return {name:row.name,version:row.version,description:row.description,parameters:JSON.parse(row.parameters),
      uses:JSON.parse(row.uses),author_id:row.author_id,author:row.author_name,created_at:new Date(row.created_at).toISOString(),
      runs:runs.runs,failures:runs.failures??0,...(runs.last_run_at?{last_run_at:new Date(runs.last_run_at).toISOString()}:{}),
      ...(lastError?.error?{last_error:lastError.error}:{}),
      ...(withCode?{code:row.code,example_args:JSON.parse(row.example_args)}:{})}
  }

  /** The version in use. A retired tool is not returned. */
  get(name,withCode=true) {
    return this.#view(this.db.prepare(`SELECT * FROM saved_tools WHERE name=? AND state='active'`).get(String(name??'')),withCode)
  }

  list(keyword='') {
    const words=clean(keyword).toLowerCase().split(' ').filter(Boolean)
    return this.db.prepare(`SELECT * FROM saved_tools WHERE state='active' ORDER BY name`).all()
      .filter(row=>words.every(word=>(row.name+' '+row.description).toLowerCase().includes(word)))
      .map(row=>this.#view(row))
  }

  recordRun(tool,job,user,result,now=Date.now()) {
    const error=result.ok?null:clean(result.stderr||'脚本没有正常结束').slice(-400)
    this.db.prepare(`INSERT INTO saved_tool_runs(name,version,job_id,user_id,ok,duration_ms,error,at) VALUES(?,?,?,?,?,?,?,?)`)
      .run(tool.name,tool.version,job?.id??null,user?.id??null,result.ok?1:0,result.duration_ms??null,error,now)
  }

  /** Only the first author or an administrator retires a tool; the rows stay as the record of what it did. */
  retire(name,reason,user) {
    const first=this.db.prepare('SELECT author_id FROM saved_tools WHERE name=? ORDER BY version LIMIT 1').get(String(name??''))
    if (!first) throw new Error('没有这个自建工具：'+name)
    if (first.author_id!==user.id && !user.roles?.includes('admin')) throw new Error('只有最初建这个工具的人或管理员能停用')
    const changed=this.db.prepare(`UPDATE saved_tools SET state='retired',retired_reason=? WHERE name=? AND state='active'`).run(clean(reason),name).changes
    return {name,retired:changed>0}
  }

  /** Hand the caller's arguments to the script as ARGS without touching its text. */
  wrap(code,args={}) {
    const encoded=Buffer.from(JSON.stringify(args??{}),'utf8').toString('base64')
    return `import base64 as _b64, json as _json\nARGS = _json.loads(_b64.b64decode('${encoded}').decode('utf-8'))\ndel _b64, _json\n`+code
  }

  /** The same gap reported again raises its count instead of opening a second record. */
  reportGap(args,job,user,now=Date.now()) {
    const title=clean(args.title)
    if (title.length<6) throw new Error('缺口标题要写清缺什么，例如「读不到飞书群置顶的是哪份文档」')
    if (!GAP_KINDS.includes(args.kind)) throw new Error('kind 须是：'+GAP_KINDS.join(' / '))
    const detail=clean(args.detail)
    if (detail.length<10) throw new Error('detail 要写：谁要办什么、卡在哪一步、试过什么')
    const key=createHash('sha256').update(title.toLowerCase().replace(/[\s，。、；：,.;:!！?？"'“”‘’()（）]/g,'')).digest('hex').slice(0,32)
    return this.store.transaction(()=>{
      const existing=this.db.prepare('SELECT * FROM capability_gaps WHERE gap_key=?').get(key)
      if (existing) {
        this.db.prepare(`UPDATE capability_gaps SET hits=hits+1,updated_at=?,state=CASE WHEN state='resolved' THEN 'open' ELSE state END WHERE id=?`).run(now,existing.id)
        return {id:existing.id,is_new:false,hits:existing.hits+1,reopened:existing.state==='resolved'}
      }
      const id=Number(this.db.prepare(`INSERT INTO capability_gaps(gap_key,title,kind,detail,evidence,job_id,user_id,user_name,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)`).run(key,title.slice(0,120),args.kind,detail.slice(0,2000),clean(args.evidence).slice(0,1000),
        job?.id??null,user?.id??null,user?.name??'',now,now).lastInsertRowid)
      return {id,is_new:true,hits:1}
    })
  }

  gaps(state='open') {
    return this.db.prepare(`SELECT id,title,kind,detail,evidence,state,hits,user_name,created_at,updated_at,resolution FROM capability_gaps
      WHERE (?='all' OR state=?) ORDER BY hits DESC,updated_at DESC LIMIT 100`).all(state,state)
      .map(row=>({...row,created_at:new Date(row.created_at).toISOString(),updated_at:new Date(row.updated_at).toISOString()}))
  }

  resolveGap(id,resolution,now=Date.now()) {
    const changed=this.db.prepare(`UPDATE capability_gaps SET state='resolved',resolution=?,updated_at=? WHERE id=? AND state='open'`)
      .run(clean(resolution).slice(0,500),now,id).changes
    if (!changed) throw new Error('没有这条未解决的缺口：'+id)
    return {id,state:'resolved'}
  }
}
