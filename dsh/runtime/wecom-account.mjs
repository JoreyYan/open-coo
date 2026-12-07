/** Read the same server-volume authorizations and owner-level environment overrides as mail_tools._accounts. */
import {readFileSync,statSync} from 'node:fs'
import {join} from 'node:path'

const identifier=value=>typeof value==='string' && value.length>0 && value.length<=512 && !/[\s\u0000-\u001f\u007f]/u.test(value)
const dictionary=value=>value!==null && typeof value==='object' && !Array.isArray(value)

function accountsJson(text,source) {
  let accounts
  try {accounts=JSON.parse(text)} catch {throw new Error('WeCom '+source+' account configuration is not valid JSON')}
  if (!dictionary(accounts)) throw new Error('WeCom '+source+' account configuration must be keyed by verified user IDs')
  return accounts
}

/** Resolve only the explicitly selected account; environment entries replace complete owner entries. */
export function selectedWecomAccount(config) {
  let accounts={}
  const state=process.env.COO_MAIL_STATE_DIR || process.env.SOAI_DSH_STATE || config.stateDir
  if (state) {
    const path=join(state,'mail-accounts.json')
    let stat
    try {stat=statSync(path)} catch(error) {
      if (error.code!=='ENOENT') throw new Error('WeCom server-volume account configuration cannot be inspected')
    }
    if (stat) {
      if (!stat.isFile()) throw new Error('WeCom server-volume account configuration must be a regular file')
      if (process.platform!=='win32' && (stat.mode & 0o077)!==0) {
        throw new Error('WeCom server-volume account configuration must be readable only by its service owner')
      }
      let text
      try {text=readFileSync(path,'utf8')} catch {throw new Error('WeCom server-volume account configuration cannot be read')}
      accounts=accountsJson(text,'server-volume')
    }
  }
  const overrides=accountsJson(process.env.COO_MAIL_ACCOUNTS_JSON??'{}','environment')
  accounts={...accounts,...overrides}
  const owner=config.wecomAccountOwner
  if (!identifier(owner) || !Object.hasOwn(accounts,owner)) {
    throw new Error('WeCom chat requires an explicitly selected mailbox account owner')
  }
  const account=accounts[owner]
  if (!dictionary(account) || account.provider!=='wecom_cli' || !identifier(account.bot_id) || !identifier(account.creator_id)
    || typeof account.bot_secret!=='string' || !account.bot_secret.trim() || /[\r\n\u0000]/u.test(account.bot_secret)) {
    throw new Error('Selected WeCom account is incomplete or uses another provider')
  }
  return account
}
