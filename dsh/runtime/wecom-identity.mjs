/** Resolve verified WeCom bindings to the current enterprise identity without trusting chat names. */
import { identity, validate } from './config.mjs'
import { selectedWecomAccount } from './wecom-account.mjs'

const identifier={type:'string',minLength:1,maxLength:256,pattern:'^[^\\s\\u0000-\\u001f\\u007f]+$'}
const validBindings=validate({type:'array',maxItems:1000,items:{type:'object',additionalProperties:false,
  required:['wecom_user_id','user_id'],properties:{wecom_user_id:identifier,user_id:identifier}}})
const validIdentifier=validate(identifier)

function jsonEnvironment(name,fallback) {
  try {return JSON.parse(process.env[name]??fallback)}
  catch {throw new Error(name+' contains invalid JSON; no WeCom identity was authorized')}
}

function currentIdentity(config,userId) {
  try {return identity(config,userId)}
  catch(error) {
    if (error.message==='Identity is unavailable or revoked') return null
    throw new Error('Enterprise identity verification is unavailable; WeCom access is suspended')
  }
}

/** Return an async sender-ID resolver; callers explain a null result as requiring an administrator binding.
 * The server-owned bindings use IDs from the authenticated bot stream. CLI creator IDs are not assumed
 * to share that namespace, and mailbox ownership never authorizes every person speaking to the bot. */
export function createWecomIdentityResolver(config) {
  const owner=config.wecomAccountOwner
  if (!validIdentifier(owner)) throw new Error('wecomAccountOwner must name one stable enterprise user ID')
  selectedWecomAccount(config)
  const bindings=jsonEnvironment('SOAI_WECOM_USER_BINDINGS_JSON','[]')
  if (!validBindings(bindings)) throw new Error('SOAI_WECOM_USER_BINDINGS_JSON must contain only verified sender and enterprise user IDs')
  const bySender=new Map(),users=new Set()
  for (const binding of bindings) {
    if (bySender.has(binding.wecom_user_id) || users.has(binding.user_id)) {
      throw new Error('SOAI_WECOM_USER_BINDINGS_JSON contains duplicate sender or enterprise user IDs')
    }
    bySender.set(binding.wecom_user_id,binding.user_id)
    users.add(binding.user_id)
  }
  return async sender=>{
    if (!validIdentifier(sender)) return null
    const userId=bySender.get(sender)
    if (!userId || !currentIdentity(config,owner)) return null
    const user=currentIdentity(config,userId)
    return user?.email?.trim()?user:null
  }
}
