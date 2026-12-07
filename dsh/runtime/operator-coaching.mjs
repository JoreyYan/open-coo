/** Only the production host CLI can enqueue this source. No company member identity is used. */
import { validate } from './config.mjs'
const id={type:'string',pattern:'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$'}
const rule={type:'object',additionalProperties:false,required:['key','text'],properties:{
  key:id,text:{type:'string',minLength:1,maxLength:1000},replaces:id}}
const check=validate({type:'object',additionalProperties:false,required:['thread','event','text'],properties:{
  thread:id,event:id,text:{type:'string',minLength:1,maxLength:16000},rule,
  tasks:{type:'array',uniqueItems:true,maxItems:15,items:{type:'string',pattern:'^T-[0-9]{8}-[0-9]+$'}},
  document:{type:'string',pattern:'^https://[a-zA-Z0-9-]+\\.(feishu\\.cn|larksuite\\.com)/(docx|docs|wiki)/[A-Za-z0-9]+$'}}})
const principal='operator:codex:'
export const isCoaching=job=>job?.source==='operator' && job.user_id.startsWith(principal)
export function enqueue(store,input) {
  if (!check(input) || !input.text.trim()) throw Error('Invalid coaching request')
  return store.accept(principal+input.thread,'operator',input.event,input.text,Date.now(),null,
    {tasks:input.tasks??[],document:input.document??null,rule:input.rule??null})
}
export function receipt(job) {
  if (!isCoaching(job)) throw Error('Coaching receipt not found')
  return {id:job.id,thread:job.user_id.slice(principal.length),event:job.event_id,state:job.state,
    attempts:job.attempts,reply:job.result,error:job.state==='failed'?job.error:null,
    previous_error:job.state!=='failed'?job.error:null}
}
const rulesKey='operator-coaching:standing-rules'
export function standingRules(store) {return JSON.parse(store.state(rulesKey)??'[]')}
export function ruleContext(store) {
  const rules=standingRules(store)
  return rules.length?'公司已登记的办理规则：\n'+rules.map(r=>'- '+r.text).join('\n')+'\n\n':''
}
export function retainRule(store,job) {
  if (!isCoaching(job)) throw Error('Rule requires an operator request')
  const rule=JSON.parse(job.context_json).rule
  if (!rule) throw Error('本轮没有指定长期规则')
  return store.transaction(()=>{
    const rules=standingRules(store),prior=rules.find(r=>r.key===rule.key)
    if (prior?.text===rule.text) return prior
    if ((prior?.revision??null)!==(rule.replaces??null)) throw Error('规则版本已变化，请核对现行版本')
    if (!prior && rules.length>=16) throw Error('已达16条长期规则，请先复核现行规则')
    const saved={key:rule.key,text:rule.text,revision:job.id}
    store.state(rulesKey,JSON.stringify([...rules.filter(r=>r.key!==rule.key),saved]))
    return saved
  })
}
