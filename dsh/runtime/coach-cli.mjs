/** Operator-only, local to the service volume. Read JSON from stdin to avoid shell quoting and process-list disclosure. */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { Store } from './store.mjs'
import { enqueue, receipt } from './operator-coaching.mjs'
const path=join(process.env.SOAI_DSH_STATE??'', 'soai.sqlite')
if (!process.env.SOAI_DSH_STATE) throw Error('Existing SOAI service volume required')
const [action,id]=process.argv.slice(2)
if (action!=='send' && !(action==='status' && id)) throw Error('Usage: coach-cli.mjs send < request.json | status JOB_ID')
const store=new Store(path,{access:action==='status'?'read':'write'})
try {
  if (action==='send') console.log(JSON.stringify(receipt(enqueue(store,JSON.parse(readFileSync(0,'utf8'))))))
  else console.log(JSON.stringify(receipt(store.job(id))))
} finally {store.close()}
