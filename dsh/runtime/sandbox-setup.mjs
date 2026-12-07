/** Reusable local-only deployment values for the demo and acceptance harness. */
import { mkdirSync,writeFileSync,existsSync } from 'node:fs'
import { join,resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

export const sandboxUsers=[
  {id:'boss',email:'boss@example.invalid',name:'验收负责人',roles:['admin'],active:true,feishuOpenId:'ou-boss',
    tokens:{browser:'sandbox-browser-boss-token',erp:'sandbox-erp-boss-token'}},
  {id:'quality',email:'quality@example.invalid',name:'品质同事',roles:[],active:true,feishuOpenId:'ou-quality',
    tokens:{browser:'sandbox-browser-quality-token',erp:'sandbox-erp-quality-token'}},
]

export function setupSandbox(temp,base,changes={}) {
  const stateDir=join(temp,'state');mkdirSync(stateDir,{recursive:true})
  const identitiesPath=join(temp,'identities.json')
  if (!existsSync(identitiesPath)) writeFileSync(identitiesPath,JSON.stringify(sandboxUsers,null,2)+'\n',{mode:0o600})
  const root=fileURLToPath(new URL('../',import.meta.url))
  const config={sandbox:true,host:'127.0.0.1',port:0,stateDir,identitiesPath,
    pythonPath:process.env.SOAI_TEST_PYTHON ?? process.env.SOAI_BUSINESS_PYTHON ??
      resolve(root,process.platform==='win32'?'../.venv-dsh/Scripts/python.exe':'../.venv-dsh/bin/python'),
    erpUrl:base,llmUrl:base+'/v1',feishuSendUrl:base+'/feishu/send',
    feishuVerificationToken:'sandbox-feishu-verification-token',model:'deepseek-v4-flash',modelMode:'replay',
    pollMs:100,leaseMs:5000,retryMs:1000,maxAttempts:3,followupMs:30000,
    turnTimeoutMs:180000,maxIpcBytes:2*1024*1024,maxRequestBytes:65536,...changes}
  const path=join(temp,'sandbox.json')
  writeFileSync(path,JSON.stringify(config,null,2)+'\n',{mode:0o600})
  return {path,config}
}
