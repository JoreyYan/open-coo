/** Local sandbox supervisor; company business endpoints are never configured. */
import { parseArgs } from 'node:util'
import { resolve } from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { fixture } from './sandbox-services.mjs'
import { setupSandbox } from './sandbox-setup.mjs'

const {values}=parseArgs({options:{'live-model':{type:'boolean'},state:{type:'string',default:'.sandbox'},port:{type:'string',default:'8765'}}})
if (values['live-model'] && !process.env.SOAI_LIVE_MODEL_KEY) throw new Error('SOAI_LIVE_MODEL_KEY is required for live-model mode')
const liveModel=values['live-model']?{key:process.env.SOAI_LIVE_MODEL_KEY,model:process.env.SOAI_LIVE_MODEL ?? 'deepseek-v4-flash'}:undefined
const directory=resolve(values.state)
mkdirSync(directory,{recursive:true})
const external=await fixture({followupDelay:30000,liveModel,statePath:join(directory,'services.json')})
const {path}=setupSandbox(directory,external.base,{port:Number(values.port),modelMode:liveModel?'live':'replay'})
let child,stopping=false
function start() {
  const env={}
  for(const key of ['PATH','SystemRoot','SYSTEMROOT','TEMP','TMP','PATHEXT','HOME','USERPROFILE']) if(process.env[key])env[key]=process.env[key]
  child=spawn(process.execPath,[fileURLToPath(new URL('./main.mjs',import.meta.url)),path],
    {env,windowsHide:true,stdio:['ignore','pipe','inherit']})
  child.stdout.on('data',data=>process.stdout.write(data))
  child.once('exit',code=>{
    if(!stopping && code===75)start()
    else if(!stopping){stopping=true;void external.close().then(()=>{process.exitCode=code??1})}
  })
}
async function stop() {
  if(stopping)return
  stopping=true
  child?.kill('SIGTERM')
  await external.close()
}
process.on('SIGINT',()=>void stop());process.on('SIGTERM',()=>void stop())
process.stdout.write('SOAI sandbox · '+(liveModel?'live model + simulated business':'replayed model + simulated business')+'\n')
start()
