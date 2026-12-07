import {isCoaching,retainRule} from './operator-coaching.mjs'
import {businessCall} from './business.mjs'
export function coachingSetup(scope,{register,config,store}) {
  scope.tools.restrict({allow:[]})
  // These turns locate and verify supplied evidence under the interactive job time limit.
  scope.on('agent/request',async(_payload,next)=>({...await next(),reasoningEffort:'off'}))
  const task={type:'string',pattern:'^T-[0-9]{8}-[0-9]+$'}
  const tools={
    coaching_task:['读取本轮指定的原单和已登记证据，写入后可用来回读。',{task_no:task}],
    coaching_document:['按偏移或原文时间戳、关键词读取指定文档；next_offset指向下一段。',
      {anchor:{type:'string',minLength:1,maxLength:300},offset:{type:'integer',minimum:0}},[]],
    coaching_progress:['quote 必须逐字复制同一位发言人的同一段中的连续文字。不同时间戳分次登记。subject 须在原单及该段均出现。',
      {task_no:task,subject:{type:'string',minLength:2,maxLength:100},quote:{type:'string',minLength:1,maxLength:1500}}],
    retain_coaching_rule:['保存本轮指定的规则，供以后处理业务时读取。',{}]
  }
  for (const [name,[description,properties,required=Object.keys(properties)]] of Object.entries(tools)) {
    register({name,description,parameters:{type:'object',additionalProperties:false,properties,required}},
      (args,exec,job)=>{
        if (!isCoaching(job)) throw Error('仅限后台校正会话')
        if (name==='retain_coaching_rule') return retainRule(store,job)
        return businessCall(config,{operation:'operator_coaching',job_id:job.id,name,arguments:args,
          scope:JSON.parse(job.context_json),directory:job.coachingDirectory},exec.signal)
      },scope.tools)
  }
}
