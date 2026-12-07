/** Deterministic external ERP, Feishu, and model services for real dsh acceptance. */
import { createServer } from 'node:http'
import { once } from 'node:events'
import { existsSync,readFileSync,writeFileSync,renameSync } from 'node:fs'

export const MAIL_DRAFT_BODY='各位好：\n\n一、原因分析\n层间 PP 胶含量不足，压合后形成微通道。\n\n二、交付计划\n22kW 现有库存 215、在途 3999，新结构板交期待大版测试结果确认（待确认）。\n\n顺颂商祺'

export async function fixture({pauseWrite=false,followupDelay=1800,liveModel,statePath,overflowOnce=false}={}) {
  const saved=statePath&&existsSync(statePath)?JSON.parse(readFileSync(statePath,'utf8')):{}
  const state={tasks:saved.tasks ?? [],progress:saved.progress ?? [],inquiries:saved.inquiries ?? [],requests:[],messages:saved.messages ?? [],models:[],verified:saved.verified ?? false,paused:false}
  state.qualityReports=saved.qualityReports??[]
  state.subitemApplications=saved.subitemApplications??[]
  state.subitemWrites=0
  state.erpPlans=saved.erpPlans??[]
  state.erpWrites=0
  state.calendar=[]
  state.deliveryRecords={main:[],tasks:[]}
  const effects=new Map(saved.effects),sent=new Set(saved.sent)
  const save=()=>{
    if (!statePath)return
    writeFileSync(statePath+'.tmp',JSON.stringify({tasks:state.tasks,progress:state.progress,inquiries:state.inquiries,messages:state.messages,qualityReports:state.qualityReports,
      verified:state.verified,subitemApplications:state.subitemApplications,erpPlans:state.erpPlans,effects:[...effects],sent:[...sent]})+'\n',{mode:0o600})
    renameSync(statePath+'.tmp',statePath)
  }
  let release
  let overflowed=false,rateLimited=false
  const paused=new Promise(resolve=>{release=resolve})
  const server=createServer(async(req,res)=>{
    let input=''
    for await (const chunk of req) input+=chunk
    const data=input?(req.headers['content-type']?.startsWith('multipart/')?{multipart:input}:JSON.parse(input)):{}
    const path=new URL(req.url,'http://127.0.0.1').pathname
    const json=value=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(value))}
    if (path==='/api/erp/ai/files/search') return json({success:true,files:state.erpFiles??[],matches_in_source:(state.erpFiles??[]).length,truncated:false})
    if (path==='/api/erp/subitem-apply/list') return json({success:true,items:[1,2].map(n=>({id:'mail-app-'+n,
      status:'已批准',maker:'信达',maker_part_no:'MPL-fixture-'+n,zb_code:'ZB-mail-'+n,
      files:[{title:'MPL-fixture-'+n+'规格书.pdf',doc_type:'DataSheet',file_url:`http://127.0.0.1:${server.address().port}/storage/v1/object/public/tech-docs/mail-${n}.pdf`}]}))})
    if (/^\/storage\/v1\/object\/public\/tech-docs\/mail-[12]\.pdf$/.test(path)) {
      res.writeHead(200,{'Content-Type':'application/pdf'});res.end('%PDF-1.4\nOriginal '+path+'\n%%EOF');return
    }
    if (path==='/v1/chat/completions' || path==='/v1/messages') {
      const anthropic=path==='/v1/messages'
      const rawData=data
      const normalized=anthropic ? (()=>{
        const flatText=c=>typeof c==='string'?c:Array.isArray(c)?c.filter(b=>b?.type==='text').map(b=>b.text).join('\n'):''
        const msgs=[]
        if (rawData.system) msgs.push({role:'system',content:flatText(rawData.system)})
        for (const m of rawData.messages ?? []) {
          if (m.role==='user' && Array.isArray(m.content) && m.content.some(b=>b?.type==='tool_result')) {
            for (const b of m.content) {
              if (b?.type==='tool_result') msgs.push({role:'tool',tool_call_id:b.tool_use_id,content:flatText(b.content)})
              else if (b?.type==='text' && b.text) msgs.push({role:'user',content:b.text})
            }
          } else if (m.role==='assistant' && Array.isArray(m.content)) {
            const toolCalls=m.content.filter(b=>b?.type==='tool_use').map(b=>({
              id:b.id,type:'function',function:{name:b.name,arguments:JSON.stringify(b.input??{})}
            }))
            msgs.push({role:'assistant',content:flatText(m.content),...(toolCalls.length?{tool_calls:toolCalls}:{})})
          } else if (m.role==='user' && Array.isArray(m.content)) {
            for (const b of m.content) if (b?.type==='text' && b.text) msgs.push({role:'user',content:b.text})
          } else {
            msgs.push({role:m.role,content:flatText(m.content)})
          }
        }
        const tools=(rawData.tools ?? []).map(t=>({type:'function',function:{name:t.name,description:t.description,parameters:t.input_schema}}))
        const effort=rawData.output_config?.effort ?? rawData.reasoning_effort
        return {...rawData,messages:msgs,tools,...(effort!==undefined?{reasoning_effort:effort}:{})}
      })() : rawData
      state.models.push(normalized)
      if(state.modelQuota) {
        res.writeHead(402,{'Content-Type':'application/json'})
        res.end(JSON.stringify({error:{message:'Insufficient Balance',type:'insufficient_quota',code:'insufficient_quota'}}));return
      }
      if (normalized.messages[0]?.content?.includes('品质登记的事实校核')) {
        const input=JSON.parse(normalized.messages[1].content)
        const invalid=input.draft.includes('已安排快递') && !input.original_report.includes('已安排快递')
        return json({model:normalized.model,choices:[{message:{content:JSON.stringify({valid:!invalid,
          unsupported_claims:invalid?['拟取回不能写成已安排快递']:[]})},finish_reason:'stop'}]})
      }
      if (liveModel) {
        try {
          const target=anthropic?'https://api.deepseek.com/anthropic/v1/messages':'https://api.deepseek.com/v1/chat/completions'
          const hdrs=anthropic?{'x-api-key':liveModel.key,'anthropic-version':'2023-06-01','Content-Type':'application/json'}
            :{Authorization:'Bearer '+liveModel.key,'Content-Type':'application/json'}
          const upstream=await fetch(target,{
            method:'POST',headers:hdrs,
            body:JSON.stringify({...rawData,model:liveModel.model}),signal:AbortSignal.timeout(120000)})
          res.writeHead(upstream.status,{'Content-Type':upstream.headers.get('content-type') ?? 'application/json'})
          for await (const chunk of upstream.body) res.write(chunk)
          res.end()
        } catch {
          if (!res.headersSent) res.writeHead(502,{'Content-Type':'application/json'})
          res.end(JSON.stringify({error:'Sandbox model connection failed'}))
        }
        return
      }
      // The per-turn Beijing-time line is context, not the instruction the scripted model reacts to.
      const lastUser=normalized.messages.findLastIndex(m=>m.role==='user' && !String(m.content).startsWith('本轮开始于北京时间'))
      const prompt=normalized.messages[lastUser]?.content ?? ''
      const conversation=normalized.messages.filter(m=>m.role==='user').map(m=>String(m.content)).join('\n')
      if (overflowOnce && !overflowed && String(prompt).includes('超限恢复验收')) {
        overflowed=true
        res.writeHead(400,{'Content-Type':'application/json'})
        res.end(JSON.stringify({error:{message:'maximum context length exceeded',type:'invalid_request_error'}}))
        return
      }
      if (!rateLimited && String(prompt).includes('请求重试验收')) {
        rateLimited=true
        res.writeHead(429,{'Content-Type':'application/json'})
        res.end(JSON.stringify({error:{message:'rate limit reached',type:'rate_limit_error'}}))
        return
      }
      const after=normalized.messages.slice(lastUser+1)
      const calls=after.filter(m=>m.role==='assistant').flatMap(m=>m.tool_calls ?? [])
      const results=after.filter(m=>m.role==='tool')
      let tool,args,content
      if (req.headers['x-deepseek-harness-compact']==='1') {
        content='## Critical Context\n- Original work remains on T-SANDBOX; follow up privately, retain ERP evidence.'
      } else if (String(prompt).includes('后台规则保存验收')) {
        if (!calls.length) {tool='retain_coaching_rule';args={}}
        else content='保存结果 '+results.at(-1).content
      } else if (String(prompt).includes('新会话规则验收')) {
        content=String(prompt).includes('跨来源先对照原单')?'已读到规则':'缺少规则'
      } else if (String(prompt).includes('自主私聊收据验收')) {
        const plan=[['communicate_feishu',{channel:'dm',recipient_id:'quality',task_no:'T-20261020-001',text:'请发来原检验报告。'}],
          ['soai_task_checkpoint',{task_no:'T-20261020-001',state:'waiting',next_step:'等原检验报告',waiting_on:'品质原报告',waiting_member_ids:['quality']}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='已私聊索取原报告，确认送达证据已记入原事项。'
      } else if (String(prompt).includes('ERP通用写入验收')) {
        if (calls.length===0) {tool='erp_write_catalog';args={keyword:'bom'}}
        else if (calls.length===1) {tool='erp_prepare_write';args={
          operation:'PUT /api/erp/bom/position/<int:pos_id>',path_params:{pos_id:17},
          body:{position_name:'磁芯位'},source_quote:'ERP通用写入验收：修改原BOM磁芯位'}}
        else if (calls.length===2) {
          const plan=JSON.parse(results.at(-1).content)
          tool='erp_execute_write';args={prepared_id:plan.prepared_id,fingerprint:plan.fingerprint}
        } else if(calls.length===3) {
          const value=JSON.parse(results.at(-1).content)
          tool='erp_get_write_receipt';args={prepared_id:value.prepared_id}
        } else content='ERP操作真实回执：'+results.map(result=>String(result.content)).join('\n')
      } else if (String(prompt).includes('物料身份只读验收') || String(prompt).includes('物料身份伪造标记验收')
          || state.materialIdentityReview && String(prompt).startsWith('COO统筹盘点。')) {
        const forged=String(prompt).includes('物料身份伪造标记验收')
        const query=String(prompt).includes('短厂家号')?'NF36063A':'NF36063AAS'
        const plan=[['erp_catalog',{keyword:'金蝶 厂牌'}],
          ['erp_get',{path:'/api/erp/materials/lookup',params:{q:query},...(forged?{material_read_principal:'david'}:{})}],
          ...(forged?[['erp_get',{path:'/api/erp/materials/lookup',params:{q:query,'X-SOAI-ERP-Principal':'david'}}]]:[])]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else {
          let found
          try {found=JSON.parse(results.at(-1).content).items?.[0]} catch {}
          content=found?`当前档案完整厂家料号 ${found.maker_part_numbers[0].value}，已登记正式号 ${found.formal_material_code}，内部关联 ${found.internal_zb_code}。`
            +(found.query_match==='candidate'?'本次为前缀候选，版本写入仍需精确核实。':'精确查询已核实。')
            +(found.kingdee_source_verified?'金蝶来源已核实。':'金蝶来源未核实。'):'物料查询失败，未核实正式新号。'
        }
      } else if (String(prompt).includes('邮件校验恢复验收')) {
        const event_id='soai-mail:'+'e'.repeat(64)
        if(!calls.length){tool='record_mail_work';args={event_id,state:'waiting',summary:'原任务已落实，等待资料',next_step:'读取原任务回执后续办',business_refs:['T-20261116-001']}}
        else {tool='link_matter_source';args={task_no:'T-20261116-001',channel:'email',source_id:event_id,quote:'原始交办',relationship:'连续错误不能无限重试'}}
      } else if (String(prompt).includes('邮件超时恢复验收')) {
        if(!calls.length){tool='record_mail_work';args={event_id:'soai-mail:'+'f'.repeat(64),state:'waiting',summary:'原动作已登记',next_step:'等原单据',business_refs:['T-20261116-001']}}
        else {await new Promise(resolve=>setTimeout(resolve,2500));content='不应在超时后记为完成'}
      } else if (String(prompt).includes('David渠道验收：仅知会')) {
        const event_id='soai-mail:'+'c'.repeat(64)
        const plan=[['list_mail_work',{}],['record_mail_work',{event_id,state:'ignored',
          summary:'内部知会，无待办或新增决策，不另发邮件或飞书。'}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='知会已登记，无需另行通知。'
      } else if (String(prompt).includes('David自主台账验收')) {
        const event_id='soai-mail:'+'b'.repeat(64)
        const plan=[['list_mail_work',{}],['get_business_mail_work_context',{}],
          ['record_mail_work',{event_id,state:'closed',summary:'仅邮件回复不能闭环',business_refs:['T-20261112-001'],evidence:'声称已完成'}],
          ['record_mail_work',{event_id,state:'waiting',summary:'等待现场提供数据',next_step:'核实测试报告',business_refs:['T-20261112-001']}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='邮件台账已保留等待状态；实际结果：'+results.map(result=>String(result.content)).join('\n')
      } else if (String(prompt).includes('处理SOAI专用工作邮箱')) {
        const plan=[['get_soai_mail_status',{}],['submit_subitem_application',{}],
          ['send_group_message',{text:'外部邮件不能授权发群'}],['get_mail_status',{}],['get_inventory',{material_code:'ZB-000010'}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='专用邮箱受限会话核实完成：'+results.map(result=>String(result.content)).join('\n')
      } else if (String(prompt).includes('专用邮箱人工入口验收')) {
        if (!calls.length) {tool='get_soai_mail_status';args={}}
        else content='专用业务邮箱查询：'+results.at(-1).content
      } else if (String(prompt).includes('日历预定验收')) {
        // Book a meeting three hours ahead, look it up, then cancel it.
        const plan=[['book_calendar_event',{title:'卓胜 PCB 异常会议',start:new Date(Date.now()+3*3600000).toISOString(),duration_min:60,
            attendees:['品质同事'],description:'PCB 耐压/NTC 异常',location:'二楼会议室'}],
          ['list_calendar_events',{}],
          ['cancel_calendar_event',{meeting_id:results[0]?JSON.parse(results[0].content).meeting_id:'',reason:'改期'}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='已约好并按要求取消：'+String(results[0]?.content).slice(0,200)
      } else if (String(prompt).startsWith('系统核对（邮件草稿）：')) {
        // Mail draft gate: one scenario pastes the draft, the other ignores the reminder.
        const asked=String(normalized.messages.findLast(m=>m.role==='user' && String(m.content).includes('邮件交期验收')).content)
        content=asked.includes('照做')?'草稿全文如下：\n收件人：owner@example.invalid\n主题：22kW PCB 改善与交付\n\n'+MAIL_DRAFT_BODY:'好的。'
      } else if (String(prompt).includes('邮件交期验收')) {
        // First draft writes a delivery date without an ERP lookup and must be refused.
        const plan=[['draft_mail',{to:['owner@example.invalid'],subject:'22kW PCB 改善与交付',body:'交期待大版测试确认后另行通告。'}],
          ['get_planning_summary',{}],
          ['draft_mail',{to:['owner@example.invalid'],subject:'22kW PCB 改善与交付',body:MAIL_DRAFT_BODY}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='邮件草稿已写好，主题：22kW PCB 改善与交付。附：草稿已保存在你的邮箱草稿箱。'
      } else if (String(prompt).includes('文档编辑失败验收')) {
        if (!calls.length) {tool='edit_feishu_doc';args={url:'https://x.feishu.cn/docx/DOCFIXTURE',mode:'append',markdown:'追加的一行',summary:'追加一行'}}
        else content='没改成：'+String(results.at(-1).content).slice(0,200)
      } else if (String(prompt).includes('事项独立核验验收')) {
        if (!calls.length) {tool='verify_matter';args={task_no:'T-20261113-002',close:true}}
        else content='独立事项核验结果：'+results.at(-1).content
      } else if (String(prompt).includes('事项计划隔离验收')) {
        const steps=[['get_matter_context',{task_no:'T-20261113-001'}],
          ['verify_matter',{task_no:'T-20261113-001',close:true}],
          ['ask_colleague',{to:'quality',context_ref:'T-20261113-001',question:'请协助核对原始收料记录。'}],
          ['soai_task_checkpoint',{task_no:'T-20261113-001',state:'waiting',next_step:'核对原始收料记录',waiting_on:'原始业务证据',waiting_member_ids:['quality']}]]
        if (steps[calls.length]) [tool,args]=steps[calls.length]
        else content='事项计划隔离验收结果：'+results.map(result=>String(result.content)).join('\n')
      } else if (String(prompt).includes('统一事项原生验收')) {
        if (!calls.length) {
          tool='soai_task_checkpoint';args={task_no:String(prompt).match(/任务号：(T-\d{8}-\d+)/)?.[1],
            state:'waiting',next_step:'核对原业务数量缺口',waiting_on:'业务数量补齐',waiting_member_ids:[]}
        } else content='已保留原业务缺口，按客观证据继续核查。'
      } else if (String(prompt).includes('主通道长任务验收')) {
        await new Promise(r=>setTimeout(r,8000))
        content='长任务完成。'
      } else if (conversation.includes('COO统筹盘点。')) {
        // 08:00 review acts with every COO tool; 23:00 review never writes its digest, so code must send one.
        const plan=conversation.includes('北京时间 2026-10-26 23:00')?[]:[
          ['list_tasks',{}],
          ['coo_dispatch',{task_no:'T-20261020-002',next_step:'品质今天确认SOP下发',done_criteria:'ERP任务附上SOP下发记录',
            run_at:'2099-01-01T09:00:00+08:00',reason:'等了两个工作日'}],
          ['coo_notify',{member_id:'quality',text:'SOP下发了吗？',expect_reply:true,task_no:'T-20261020-002',reason:'等了两个工作日'}],
          ['schedule_meeting',{topic:'SOP下发碰头',purpose:'确认SOP下发和IQC检验项',decisions:['SOP是否本周下发'],agenda:['看SOP现状','定下发时间'],
            attendee_ids:['boss','quality'],task_nos:['T-20261020-002'],prep:[{member_id:'quality',text:'带SOP现行版本'}],duration_min:30,reason:'私聊两次仍卡着'}],
          ['send_digest',{text:'今日要点：T-20261020-002 已派工、已问品质、已约碰头会。',needs_attention:['T-20261020-002']}]]
        if (!calls.length && plan.length && !String(prompt).startsWith('系统核对：')) await new Promise(r=>setTimeout(r,5000))
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content=plan.length?'本次派了1件、问了1人、约了1个会、发了简报。':'今晚没有要动的事。'
      } else if (String(prompt).startsWith('系统核对：')) {
        // Completion gate: one scenario fixes every gap in the same turn, the other never does.
        const plan=(conversation.includes('闸门不补验收') || conversation.includes('自主私聊收据验收'))?[]:[
          ['report_task_progress',{task_no:'T-20261020-001',note:'套管已经改进SOP'}],
          ['ask_colleague',{to:'quality',context_ref:'T-20261020-001',question:'请确认套管SOP是否已下发。'}],
          ['soai_task_checkpoint',{task_no:'T-20261020-001',state:'waiting',next_step:'等品质确认SOP下发',waiting_on:'品质同事',waiting_member_ids:['quality']}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content=plan.length?'已按核对补齐：进展已登记，已私聊品质确认。':'仍只回复文字。'
      } else if (!String(prompt).startsWith('ERP任务关联判定。') && (String(prompt).includes('闸门补齐验收') || String(prompt).includes('闸门不补验收'))) {
        if (!calls.length) {tool='list_tasks';args={}}
        else content='先回复一句，尚未登记进展。'
      } else if (String(prompt).includes('防打转验收')) {
        if (calls.length<3) {tool='list_tasks';args={}}
        else content='已读取三次任务列表。'
      } else if (String(prompt).includes('邮件入口验收：')) {
        if (!calls.length) {tool='get_mail_status';args={}}
        else content='邮箱查询回执：'+results.at(-1).content
      } else if (String(prompt).includes('邮件附件验收：')) {
        if (!calls.length) {tool='get_mail_status';args={}}
        else if (calls.length===1) {tool='find_mail_attachments';args={keyword:'信达'}}
        else if (calls.length===2||calls.length===3) {
          const file=JSON.parse(results[1].content).files[calls.length-2]
          tool='prepare_mail_attachment';args={application_id:file.application_id,file_name:file.file_name}
        } else if (calls.length===4) {
          tool='draft_mail';args={to:[JSON.parse(results[0].content).address],subject:'信达两款电容规格书',body:'附件为两款原始规格书。',
            attachment_refs:[JSON.parse(results[2].content).attachment_ref,JSON.parse(results[3].content).attachment_ref]}
        } else content=results.at(-1).content
      } else if (String(prompt).startsWith('ERP任务关联判定。')) {
        content=JSON.stringify({task_no:String(prompt).includes('套管持续验收')?'T-20261020-001':null,
          progress_quote:String(prompt).includes('套管已经改进SOP')?'套管已经改进SOP':null})
      } else if (String(prompt).endsWith('仅回复未续办')) {
        if (!calls.length) {
          tool='soai_task_checkpoint';args={task_no:'T-20261020-001',state:'waiting',next_step:'等品质回复',waiting_on:'品质同事',waiting_member_ids:['quality']}
        } else content='已保存等待，等品质回复。'
      } else if (String(prompt).includes('私聊续办验收：')) {
        if (!calls.length) {tool='answer_inquiry';args={thread_no:state.inquiries[0].thread_no,answer:'IQC已增加套管检验项，现场已培训'}}
        else content='答复已记录。'
      } else if (String(prompt).includes('套管持续验收')) {
        const reply=String(prompt).includes('IQC已增加套管检验项，现场已培训')
        const plan=reply?[
          ['report_task_progress',{task_no:'T-20261020-001',note:'IQC已增加套管检验项，现场已培训'}],
          ['soai_task_checkpoint',{task_no:'T-20261020-001',state:'waiting',next_step:'核实下一批来料验证结果',waiting_on:'下一批来料验证',waiting_member_ids:['quality']}],
        ]:[
          ['list_tasks',{}],
          ['report_task_progress',{task_no:'T-20261020-001',note:'套管已经改进SOP'}],
          ['ask_colleague',{to:'quality',context_ref:'T-20261020-001',question:'请确认套管SOP是否已下发、IQC是否增加套管检验项。'}],
          ['soai_task_checkpoint',{task_no:'T-20261020-001',state:'waiting',next_step:'向品质核实IQC与现场执行',waiting_on:'品质同事',waiting_member_ids:['quality']}],
          ['send_group_message',{chat_id:'oc_fixture',mention_ids:['quality'],text:'旧会话误把跟进发到群里'}],
        ]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content=reply?'同事回复已登记到原任务，继续等待下一批来料验证。':'SOP进展已登记，已私聊询问品质，持续等待回复。'
      } else if (String(prompt).includes('品质描述修订验收')) {
        const plan=[['get_quality_issue',{issue_no:'QI-20261020-099'}],['revise_quality_issue',{
          issue_no:'QI-20261020-099',source_message_id:'om_quality_source',product_code:'SANDBOX-PART',
          source_quote:'铁芯破损，PCB会滑动，值很margin。开一个品质议题',
          description:'验收产品出现感值测试未通过、磁芯破损及PCB固定不良。拟取回异常品核实，数量、批次和根因待品质确认。'}]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content='原议题描述已整理，来源证据独立保留，原文档和原通知同步完成。'
      } else if (String(prompt).includes('图文品质登记验收')) {
        const plan=[['get_quality_issues',{}],
          ['ensure_quality_issue',{source_message_id:'om_quality_source',source_quote:'铁芯破损，PCB会滑动，值很margin。开一个品质议题',description:'测试产品出现感值余量不足、铁芯破损及PCB固定不良，数量与原因待品质核实。',product_code:'SANDBOX-PART'}],
          ['attach_quality_image',{issue_no:'QI-20261020-099',message_id:'om_quality_photo',resource_key:'img_fixture'}],
          ['add_task',{title:'核实品质异常及取回补给',owner:'品质同事',dept:'quality',scope_kind:'product',product_code:'SANDBOX-PART',status:'open',ref:'QI-20261020-099'}],
          ['soai_task_checkpoint',{task_no:'T-20261020-099',state:'waiting',next_step:'核实实物和补给安排',waiting_on:'品质同事',waiting_member_ids:['quality']}],
          ['ask_colleague',{to:'quality',context_ref:'T-20261020-099',question:'请核实铁芯破损、PCB滑动及margin，确认取回和补给安排。'}]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content='原话异常已登记，原图已挂，已私聊交品质核实，原因待确认。'
      } else if (String(prompt).startsWith('群内接话识别。')) {
        const input=JSON.parse(String(prompt).split('群内证据：\n')[1])
        content=JSON.stringify({addressed:['①','明天给你','QI-20260911-001'].includes(input.text)})
      } else if (String(prompt).includes('交付甘特图验收')) {
        const plan=[['get_delivery_board',{}],['update_delivery_progress',{
          board_id:'demo',record_key:'pcb',progress:'今天已收到406pcs'}],['get_delivery_board',{}]]
        if (String(prompt).includes('只读')) {
          if(calls.length===0){tool='get_delivery_board';args={}}
          else content=JSON.stringify(JSON.parse(results.at(-1).content))
        } else if(plan[calls.length])[tool,args]=plan[calls.length]
        else content=JSON.stringify(JSON.parse(results.at(-1).content))
      } else if (String(prompt).includes('私聊问询验收')) {
        if (calls.length===0) {tool='ask_colleague';args={to:'quality',question:'hi'}}
        else content='hi 已登记到指定同事的问询收件箱，由持久投递队列私聊送达。'
      } else if (String(prompt).includes('客户出货读取验收')) {
        const plan=[['get_customer_shipments',{}],['get_customer_shipment',{outbound_no:'OUT-SANDBOX-001'}],['get_sales_invoices',{}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='已查到客户出库 OUT-SANDBOX-001，批号 2910；关联销售 INVOICE，未把供应商 ASN 当成出货。'
      } else if (String(prompt).includes('任务归属验收')) {
        const plan=[['get_task_options',{}],['list_tasks',{}],['update_task_assignment',{
          task_no:'T-20261019-014',scope_kind:'product',product_code:'SANDBOX-PART',category:'rd'}],['list_tasks',{}]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content=JSON.stringify(JSON.parse(results.at(-1).content).find(t=>t.no==='T-20261019-014'))
      } else if (String(prompt).includes('任务进展验收')) {
        const plan=[['report_task_progress',{task_no:'T-20261015-001',note:'2026-10-17 已获客户批准'}],
          ['list_tasks',{}],['report_task_progress',{task_no:'T-20261015-001',
          note:'已联系客户，正在沟通。',waiting_on:'客户确认'}]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content='进展已登记，等待客户确认；原截止日期保留，无需重新承诺日期。'
      } else if (String(prompt).includes('进展回读验收')) {
        if(calls.length===0){tool='list_tasks';args={}}
        else content=JSON.stringify(JSON.parse(results[0].content).find(t=>t.no==='T-20261015-001'))
      } else if (String(prompt).includes('库存结存验收')) {
        if(calls.length===0){tool='get_inventory';args={material_code:'ZB-000010'}}
        else {
          const inventory=JSON.parse(results[0].content)
          content=`ZB-000010仓库在库${inventory.summary.total_stock}，量产${inventory.summary.stock_prod}，研发${inventory.summary.stock_rnd}；采购在途不计入。`
          if(inventory.materials[0].location_status==='inconsistent')content+='库位分配不一致，未采用旧分配。'
        }
      } else if (String(prompt).includes('统计口径验收')) {
        const filters={company:'北磁',line:'22kw',station:'磁芯测试段',product_code:'P',since:'2026-10-08',until:'2026-10-16'}
        const plan=[['get_test_summary',filters],['get_test_records',filters]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else {
          const summary=JSON.parse(results[0].content),details=JSON.parse(results[1].content)
          content=`PASS记录${summary.raw.pass}条；当前合格${summary.units.qualified}个，待复测${summary.units.warning}个。明细已自动读完${details.pages_read}页。`
        }
      } else if (String(prompt).includes('测试明细读取验收')) {
        const plan=[['get_test_stations',{}],['get_test_records',{since:'2026-10-08',station:'FQC'}],
          ['get_test_journey',{number:'2910'}],['list_loadtest_runs',{product:'2910'}],
          ['get_loadtest_run',{run_key:'run-2910'}],['get_loadtest_samples',{run_key:'run-2910'}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='已读取逐条 FQC 测值与上传 NTC 采样点；没有修改任务或发送通知。'
      } else if (String(prompt).includes('子件申请闭环验收')) {
        const identity={product_code:'ZZ-SANDBOX',name:'新线束V2',category:'線材',maker:'',maker_part_no:'',
          specification:'V2：单体380±5mm；装配后距壳35±1cm，基准分别保留。',apply_type:'量产',
          industry_name:'',ul_cert_no:'',other_cert_no:''}
        const source_quote='请按V2图纸创建子件申请，未确定厂家料号不填。'
        const source_files=[{source_message_id:'om_subitem_pdf',file_name:'线束V2.pdf',doc_type:'图纸'}]
        const plan=[['get_subitem_application_options',{product_code:'ZZ-SANDBOX',query:'线束'}],
          ['submit_subitem_application',{...identity,source_quote,source_files}],
          ['submit_subitem_application',{...identity,source_quote,source_files,acknowledge_candidate_ids:['application:old-45cm'],
            difference_note:'旧版45cm，本次V2分别保留单体尺寸与装配距壳要求。'}],
          ['get_subitem_application',{lookup:identity,source_files}]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content='子件申请核实结果：'+results.at(-1).content
      } else if (String(prompt).includes('技术资料归档验收')) {
        const plan=[['get_technical_documents',{product_code:'ZZ-SANDBOX',zb_code:'ZB-000069'}],
          ['attach_file_to_technical_documents',{product_code:'ZZ-SANDBOX',zb_code:'ZB-000069',doc_type:'SOP',
            file_name:'new-SOP.xlsx',source_message_id:'om_sop_fixture'}]]
        if (plan[calls.length])[tool,args]=plan[calls.length]
        else content='已核实子件归属；已有有效 SOP，缺少真实新版 REV 和变更说明，本次没有替换。'
      } else if (String(prompt).includes('附件核查验收')) {
        if (calls.length===0) {tool='get_quality_issue';args={issue_no:'QI-SANDBOX-001'}}
        else content='已从 ERP 核实附件已存在，无需重复上传。'
      } else if (String(prompt).includes('受拒写入验收')) {
        const plan=[['attach_file_to_issue',{issue_no:'QI-MISSING',file_name:'missing.pptx'}],
          ['add_task',{title:'TEST-REJECTED-TASK',owner:'品质同事',scope_kind:'product',product_code:'SANDBOX-PART',dept:'quality',status:'open'}],
          ['add_task',{title:'确认拒绝后仍可登记',owner:'品质同事',scope_kind:'product',product_code:'SANDBOX-PART',dept:'quality',status:'open',ref:'QI-SANDBOX-001'}]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content='前一操作未发送，后续任务已登记。'
      } else if (String(prompt).includes('群内沟通验收')) {
        const plan=[['list_available_groups',{}],['send_group_message',
          {chat_id:'oc_fixture',text:'请在群里确认：这份 8D 报告挂 QI-20260911-001 还是 QI-20260917-001？'}]]
        if (plan[calls.length]) [tool,args]=plan[calls.length]
        else content='已在22KW变压器群向你询问议题号。'
      } else if (String(prompt).includes('会议验收')) {
        const plan=[
          ['read_feishu_doc',{url:'https://sandbox.feishu.cn/docx/MeetingAcceptance'}],
          ['get_quality_issues',{}],['get_chat_members',{}],
          ['read_feishu_doc',{url:'https://sandbox.feishu.cn/docx/StandardAcceptance'}],
          ['list_tasks',{}],
          ['soai_propose_standard',{ref:'SOAI-QS-SANDBOX',title:'品质验证证据要求',original:'提交品质报告。',
            proposed:'品质关闭前必须补充验证报告编号与验证结果。',evidence:['会议纪要 MeetingAcceptance','QI-SANDBOX-001 缺少验证报告']}],
          ['add_task',{title:'补齐品质验证报告',owner:'品质同事',scope_kind:'product',product_code:'SANDBOX-PART',dept:'quality',status:'open',ref:'QI-SANDBOX-001',detail:'根据会议复盘补齐验证依据'}],
          ['soai_item_upsert',{ref:'QI-SANDBOX-001',title:'跟进品质验证闭环',owner_id:'quality',
            due_at:new Date(Date.now()+3600000).toISOString(),next_followup_at:new Date(Date.now()+followupDelay).toISOString()}],
        ]
        const next=plan[calls.length]
        if (next) [tool,args]=next
        else content='已读取会议纪要、品质议题和现行规范；已登记 T-SANDBOX-001，负责人为品质同事。规范修改建议待审，长期事项已安排继续跟进。'
      } else if (String(prompt).includes('继续跟进长期事项')) {
        const itemId=String(prompt).match(/事项编号：([a-f0-9-]+)/)?.[1]
        if (calls.length===0) {tool='soai_item_get';args={item_id:itemId}}
        else if (calls.length===1) {tool='list_tasks';args={status:state.verified?'done':'open'}}
        else if (state.verified && calls.length===2) {tool='get_product_dossier';args={code:'SANDBOX-PART'}}
        else if (calls.length===(state.verified?3:2)) {
          tool='soai_item_update';args=state.verified
            ? {item_id:itemId,state:'closed',evidence:'ERP T-SANDBOX-001 已完成，验证报告 RPT-SANDBOX-001 已核对。'}
            : {item_id:itemId,state:'waiting',evidence:'ERP 任务仍未完成，继续等待验证报告。',next_followup_at:new Date(Date.now()+followupDelay).toISOString()}
        } else content=state.verified?'已核查 ERP 完成状态和验证证据，长期事项已闭环。':'品质报告仍未补齐，已保留同一事项并安排下一次跟进。'
      } else if (String(prompt).includes('旧数据写入')) {
        const plan=[['remember',{text:'fixture note'}],
          ['ask_colleague',{to:'品质同事',question:'fixture question'}],
          ['answer_inquiry',{thread_no:'Q-FIXTURE',answer:'fixture answer'}],
          ['schedule_task',{action:'quality_issues',label:'fixture query',delay_minutes:1}]]
        if(plan[calls.length])[tool,args]=plan[calls.length]
        else content='这些旧数据源尚未接通，没有确认已保存或已发送。'
      } else if (String(prompt).includes('提前闭环')) {
        if (calls.length===0) {tool='soai_item_list';args={}}
        else if (calls.length===1) {
          const items=JSON.parse(results.at(-1).content)
          tool='soai_item_update';args={item_id:items[0].id,state:'closed',evidence:'仅凭口头声称完成。'}
        } else content='ERP 未提供闭环证据，事项保持打开。'
      } else if (String(prompt).includes('承诺报告')) {
        if (calls.length===0) {tool='soai_item_list';args={}}
        else if (calls.length===1) {
          const items=JSON.parse(results.at(-1).content)
          tool='soai_item_update';args={item_id:items[0].id,state:'promised',
            due_at:new Date(Date.now()+followupDelay).toISOString(),next_followup_at:new Date(Date.now()+followupDelay).toISOString(),
            evidence:'责任人承诺补充验证报告。'}
        } else content='已记录你的承诺，继续在原事项上跟进。'
      } else content='消息已进入你自己的持续会话。'
      const callId=`call-${calls.length}-${Date.now()}`
      if (anthropic) {
        res.writeHead(200,{'Content-Type':'text/event-stream'})
        const sse=(event,payload)=>res.write(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`)
        sse('message_start',{type:'message_start',message:{id:'msg_sandbox',type:'message',role:'assistant',model:rawData.model,content:[],stop_reason:null,stop_sequence:null,usage:{input_tokens:100,output_tokens:0}}})
        if (tool) {
          sse('content_block_start',{type:'content_block_start',index:0,content_block:{type:'tool_use',id:callId,name:tool,input:{}}})
          sse('content_block_delta',{type:'content_block_delta',index:0,delta:{type:'input_json_delta',partial_json:JSON.stringify(args??{})}})
          sse('content_block_stop',{type:'content_block_stop',index:0})
        } else {
          sse('content_block_start',{type:'content_block_start',index:0,content_block:{type:'text',text:''}})
          sse('content_block_delta',{type:'content_block_delta',index:0,delta:{type:'text_delta',text:content??''}})
          sse('content_block_stop',{type:'content_block_stop',index:0})
        }
        sse('message_delta',{type:'message_delta',delta:{stop_reason:tool?'tool_use':'end_turn',stop_sequence:null},usage:{output_tokens:30}})
        sse('message_stop',{type:'message_stop'})
        res.end()
        return
      }
      const delta=tool ? {role:'assistant',tool_calls:[{index:0,id:callId,
        type:'function',function:{name:tool,arguments:JSON.stringify(args)}}]} : {role:'assistant',content}
      res.writeHead(200,{'Content-Type':'text/event-stream'})
      res.write('data: '+JSON.stringify({id:'sandbox',model:data.model,choices:[{index:0,delta,finish_reason:null}]})+'\n\n')
      res.write('data: '+JSON.stringify({id:'sandbox',model:data.model,choices:[{index:0,delta:{},finish_reason:tool?'tool_calls':'stop'}],usage:{prompt_tokens:100,completion_tokens:30,total_tokens:130}})+'\n\n')
      res.end('data: [DONE]\n\n')
      return
    }
    state.requests.push({method:req.method,path,query:Object.fromEntries(new URL(req.url,'http://127.0.0.1').searchParams),headers:req.headers,body:data})
    if (req.method==='GET' && path==='/api/erp/_catalog') return json({success:true,routes:[{
      path:'/api/erp/materials/lookup',path_args:[],doc:'Read merged material identities; q is the actual identifier.'}]})
    if (req.method==='GET' && path==='/api/erp/materials/lookup') {
      const source=req.headers['x-actor-surface'],email=req.headers['x-actor-email'],principal=req.headers['x-soai-erp-principal']
      const david=source==='system' && principal==='david' && email==='david.zhang@example.com'
      const employee=!principal && ['erp','feishu'].includes(source) && ['boss@example.invalid','quality@example.invalid'].includes(email)
      if (!['fixture-coo','soai-sandbox'].includes(req.headers['x-coo-key']) || !(david || employee)) {
        res.writeHead(403,{'Content-Type':'application/json'});res.end(JSON.stringify({success:false,complete:false,error:'Material reader identity is not verified'}));return
      }
      if(state.materialLookupOversized)return json({success:true,complete:true,items:[{note:'x'.repeat(5*1024*1024+100)}]})
      const query=new URL(req.url,'http://127.0.0.1').searchParams.get('q'),prefix=query==='NF36063A'
      return json({success:true,complete:true,query,total:1,offset:0,limit:50,next_offset:null,ambiguous:prefix,
        sources_checked:['md_material','md_material_zb','md_subitem','subitem_profile'],items:[{
          formal_material_code:'11010001',display_code:prefix?null:'11010001',internal_zb_code:'ZB-000199',
          name:'PCB',subitem_name:'22kw绕组PCB-V9pro',maker_part_numbers:[{value:'NF36063AAS',source:'subitem_profile.maker_part_no'}],
          mapping_confidence:'确定',mapping_status:'confirmed',query_match:prefix?'candidate':'exact',needs_verification:prefix,
          confirmed_at:null,confirmed_by:null,disabled:false,kingdee_source_verified:false,
          source_records:[{source:'subitem_profile',zb_code:'ZB-000199'}]}]})
    }
    if (path.startsWith('/api/erp/ai/write/')) {
      const params=new URL(req.url,'http://127.0.0.1').searchParams
      if(path.endsWith('/catalog'))return json({success:true,operations:[{
        operation:'PUT /api/erp/bom/position/<int:pos_id>',method:'PUT',path:'/api/erp/bom/position/<int:pos_id>',
        path_args:['pos_id'],input_fields:['position_name'],available:true}],excluded:[]})
      if(path.endsWith('/prepare')) {
        const operation_id=req.headers['idempotency-key']
        let plan=state.erpPlans.find(p=>p.operation_id===operation_id)
        if(!plan){
          plan={success:true,prepared_id:'21a93c59-f44f-40c7-8f55-690a7473af50',fingerprint:'b'.repeat(64),
            operation_id,state:'prepared',effect_state:'not_started',verified:true,submitted:false,
            preview:data,actor:{email:req.headers['x-actor-email']}}
          state.erpPlans.push(plan);save()
          if(state.erpLosePrepare){state.erpLosePrepare=false;req.socket.destroy();return}
        }
        return json(plan)
      }
      const plan=state.erpPlans.find(p=>p.prepared_id===(data.prepared_id??params.get('prepared_id'))
        || params.get('operation_id') && p.operation_id===params.get('operation_id'))
      if(!plan){res.writeHead(404,{'Content-Type':'application/json'});res.end(JSON.stringify({success:false,effect_state:'not_started',error:'Unknown prepared operation'}));return}
      if(path.endsWith('/execute') && plan.state==='prepared') {
        if(data.fingerprint!==plan.fingerprint) {
          res.writeHead(409,{'Content-Type':'application/json'})
          res.end(JSON.stringify({success:false,effect_state:'not_started',error:'fingerprint must match'}));return
        }
        Object.assign(plan,{state:'confirmed',effect_state:'confirmed',verified:true,submitted:true,
          result:{http_status:200,data:{success:true,position:{id:17,position_name:'磁芯位'}}}})
        if(state.erpUnknownReceipt) Object.assign(plan,{state:'unknown',effect_state:'unknown',verified:false,submitted:false,result:null})
        state.erpWrites++;save()
        if(state.erpLoseExecute){state.erpLoseExecute=false;req.socket.destroy();return}
      }
      return json(plan)
    }
    if (req.method==='GET' && path==='/api/erp/outbound/list') return json({success:true,invoice_links_complete:true,orders:[
      {order_no:'ASN-SUPPLIER',purpose:'来料',date_ms:1792108800000,items:[]},
      {order_no:'OUT-SANDBOX-001',purpose:'出货',customer:'沙箱客户',date_ms:1792108800000,total_qty:12,
        items:[{name:'沙箱成品',material_no:'ZZ-SANDBOX',batch_number:'2910',qty:12}],invoices:[{invoice_no:'INV-SANDBOX-001',qty:12}]}]})
    if (req.method==='GET' && path==='/api/erp/invoice/list') return json({success:true,outbound_links_complete:true,
      invoices:[{invoice_no:'INV-SANDBOX-001',customer:'沙箱客户',total_qty:12,date_ms:1792108800000,
        outbounds:[{outbound_no:'OUT-SANDBOX-001',qty:12}]}]})
    if (req.method==='GET' && path==='/api/erp/inventory/current') return json({success:true,complete:true,source:'current_inventory',
      filters:{material_code:'ZB-000010',keyword:''},summary:{total_stock:748,stock_prod:740,stock_rnd:8},
      locations_complete:true,materials:[{material:'沙箱磁芯',material_code:'ZB-000010',total_stock:748,stock_prod:740,stock_rnd:8,
        locations:[{location:'A-1-1',qty:1831}],
        batches:[{batch_code:'STOCK-SANDBOX-001',qty_stock:748}]}]})
    if (req.method==='GET' && path==='/api/erp/production/stations') return json([{company:'沙箱公司',station:'FQC',count:2}])
    if (req.method==='GET' && path==='/api/erp/production/batch-summary') return json({success:true,complete:true,
      raw:{total:3,pass:2,fail:1},units:{total:2,qualified:1,warning:1,never_pass:0},
      filters:{company:'北磁',line:'22kw',station:'磁芯测试段',product_code:'P',since:'2026-10-08T00:00:00+08:00',until:'2026-10-16T23:59:59.999999+08:00'}})
    if (req.method==='GET' && path==='/api/erp/production/records') {
      const params=new URL(req.url,'http://127.0.0.1').searchParams
      const offset=Number(params.get('offset')??0),stats=params.get('station')==='磁芯测试段'
      const rows=stats?[{id:1,core_number:'A',overall:'PASS'},{id:2,core_number:'A',overall:'FAIL'},{id:3,core_number:'B',overall:'PASS'}]
        :[{id:1,record_number:'2910',station:'FQC',items:{L:100}},{id:2,record_number:'2910',station:'FQC',items:{L:103}}]
      const items=stats?rows.slice(offset,offset+1):rows.slice(offset)
      return json({success:true,mode:'raw',offset,total:rows.length,items,next_offset:offset+items.length<rows.length?offset+items.length:null})
    }
    if (req.method==='GET' && path==='/api/erp/core-trace/journey') return json({ok:true,number:'2910',records:[{values:{L:100}}]})
    if (req.method==='GET' && path==='/api/loadtest/runs') return json({ok:true,runs:[{run_key:'run-2910',product_code:'2910'}]})
    if (req.method==='GET' && path==='/api/erp/loadtest/run/run-2910') return json({success:true,run:{run_key:'run-2910'},events:[{phase:'complete'}]})
    if (req.method==='GET' && path==='/api/loadtest/run/run-2910/samples') return json({ok:true,samples:[
      {seq:1,ts:'2026-10-08T01:00:00Z',ntc2_r_kohm:3},{seq:2,ts:'2026-10-08T01:00:01Z',ntc2_r_kohm:100,ntc2_fault:'open'}]})
    if (path==='/internal/dsh/groups') return json({success:true,groups:[{chat_id:'oc_fixture',name:'22KW变压器群'}]})
    if (path==='/internal/dsh/communicate') {
      const key=req.headers['idempotency-key']
      if (!effects.has(key)) effects.set(key,{success:true,channel:'dm',recipient_id:data.recipient_id,
        ...(state.dmReceiptMissing?{conversation_verified:false}:{conversation_verified:true,chat_id:'oc_confirmed_dm'}),
        message_id:'om_confirmed_dm'})
      return json(effects.get(key))
    }
    if (path==='/internal/dsh/group-message') {
      const key=req.headers['idempotency-key']
      if (!effects.has(key)) effects.set(key,{success:true,chat_id:data.chat_id,message_id:'om_directed'})
      return json(effects.get(key))
    }
    if (path==='/rest/v1/ai_inquiry') {
      if (req.method==='POST') {
        const row={id:'inquiry-'+state.inquiries.length,...data}
        state.inquiries.push(row);save();return json([row])
      }
      if (req.method==='GET') {
        const params=new URL(req.url,'http://127.0.0.1').searchParams
        return json(state.inquiries.filter(row=>['from_email','to_email','status','thread_no'].every(key=>
          !params.has(key)||params.get(key)==='eq.'+row[key])))
      }
      if (req.method==='PATCH') {
        const thread=new URL(req.url,'http://127.0.0.1').searchParams.get('thread_no')?.replace(/^eq\./,'')
        const rows=state.inquiries.filter(row=>row.thread_no===thread)
        for(const row of rows)Object.assign(row,data)
        save();return json(rows)
      }
    }
    if(path==='/rest/v1/coo_open_item') {
      if(req.method==='GET') return json(state.progress)
      if(req.method==='PATCH') {
        const params=new URL(req.url,'http://127.0.0.1').searchParams
        const rows=state.progress.filter(row=>['item_key','updated_at'].every(key=>params.get(key)==='eq.'+row[key]))
        rows.forEach(row=>Object.assign(row,data));save();return json(rows)
      }
    }
    if (req.method==='GET' && path==='/rest/v1/harness_task') return json(state.tasks)
    if(path==='/rest/v1/feishu_msg') return json((new URL(req.url,'http://127.0.0.1').searchParams.get('text')??'').includes('线束V2.pdf')?[{message_id:'om_subitem_pdf',chat_id:'oc_fixture',
      chat_name:'授权群',sender_name:'验收人员',text:'线束V2.pdf',msg_time:'2026-11-10T00:00:00Z',
      files:[{file_name:'线束V2.pdf',file_key:'file_subitem_pdf',kind:'file'}]}]:[])
    if (req.method==='GET' && path.startsWith('/rest/v1/')) return json([])
    if (path==='/sandbox/verify' && req.method==='POST') {state.verified=true;save();return json({success:true})}
    if (path==='/sandbox/records') {
      const kind=new URL(req.url,'http://127.0.0.1').searchParams.get('kind')
      return json({records:state.verified?(kind==='files'
        ? [{file_name:'RPT-SANDBOX-001 验证报告',issue_no:'QI-SANDBOX-001',result:'通过',url:'https://example.invalid/verified-report'}]
        : [{sender:'品质同事',text:'QI-SANDBOX-001 已补充验证报告 RPT-SANDBOX-001，验证通过，ERP 已关闭。'}]):[]})
    }
    if (path==='/api/erp/harness/daily-tasks') return json({date:new Date().toISOString().slice(0,10),
      owners:{quality:'品质同事'},tasks:{quality:[]},stored:state.verified?[]:state.tasks,proposed:[],errors:[],
      rule_text:state.verified?'ERP 已确认 QI-SANDBOX-001 关闭，验证报告 RPT-SANDBOX-001 验证通过。':'QI-SANDBOX-001 需要补齐验证报告。'})
    if (path==='/api/erp/ai/feishu-file') {
      const standard=req.url.includes('StandardAcceptance')
      return json({title:standard?'品质规范':'品质复盘会议',text:standard?'提交品质报告。':'QI-SANDBOX-001 需要品质同事补齐验证报告，并完善关闭规范。'})
    }
    if (path==='/api/erp/quality-issues') return json({items:[{issue_no:'QI-SANDBOX-001',status:state.verified?'关闭':'处理中',description:'缺少验证报告',
      files:state.verified?[{title:'RPT-SANDBOX-001',file_url:'https://example.invalid/verified-report'}]:[]},...state.qualityReports]})
    if (path==='/api/erp/quality-issues/create') {
      state.qualityReports.push({id:'quality-source',issue_no:'QI-20261020-099',status:'开启',...data,files:[{title:'群内原始反馈.json',file_url:'https://example.invalid/source.json',kind:'source_evidence',source_message_id:data.source_evidence.message_id}]});save()
      return json({success:true,issue_no:'QI-20261020-099'})
    }
    if (path==='/api/erp/quality-issues/quality-source/revise-description') {
      Object.assign(state.qualityReports[0],{description:data.description,material:data.material,material_code:data.material_code,product_code:data.product_code});save()
      return json({success:true,document_sync:{verified:true},notification_sync:{verified:true}})
    }
    if (path==='/api/erp/quality-issues/quality-source/upload-file') {
      const title=data.multipart.match(/filename="([^"]+)"/)?.[1]
      state.qualityReports[0].files.push({title,file_url:'https://example.invalid/source-image'});save()
      return json({success:true})
    }
    if (path==='/open-apis/auth/v3/tenant_access_token/internal') return json({tenant_access_token:'fixture',expire:3600})
    if (path.startsWith('/open-apis/docx/v1/documents/')) {
      // An empty doc whose content write is refused after the convert step has already been posted.
      if (path==='/open-apis/docx/v1/documents/blocks/convert') return json({code:0,data:{first_level_block_ids:['n1'],
        blocks:[{block_id:'n1',block_type:2,text:{elements:[{text_run:{content:'追加的一行'}}]}}]}})
      if (path.endsWith('/children')) return json({code:0,data:{items:[],has_more:false}})
      return json({code:1770032,msg:'forBidden'})
    }
    if (path.startsWith('/open-apis/calendar/v4/')) {
      // The bot's calendar: everyone is free, one primary calendar, one event with a video meeting.
      state.calendar.push({method:req.method,path,query:new URL(req.url,'http://127.0.0.1').search,data})
      if (path==='/open-apis/calendar/v4/freebusy/list') return json({code:0,data:{freebusy_list:[]}})
      if (path==='/open-apis/calendar/v4/calendars/primary') return json({code:0,data:{calendars:[{calendar:{calendar_id:'cal_bot'}}]}})
      if (path==='/open-apis/calendar/v4/calendars/cal_bot/events' && req.method==='POST') {
        return json({code:0,data:{event:{event_id:'evt_1',app_link:'https://applink.example.invalid/evt_1'}}})
      }
      if (path==='/open-apis/calendar/v4/calendars/cal_bot/events/evt_1/attendees') return json({code:0,data:{attendees:[]}})
      if (path==='/open-apis/calendar/v4/calendars/cal_bot/events/evt_1') {
        return json(req.method==='GET'?{code:0,data:{event:{event_id:'evt_1',vchat:{meeting_url:'https://vc.example.invalid/j/1'}}}}:{code:0,data:{}})
      }
      res.writeHead(404);res.end();return
    }
    if (path.startsWith('/open-apis/bitable/v1/apps/demo/tables/')) {
      const match=path.match(/\/tables\/(main|tasks)\/records(?:\/([^/]+))?$/)
      if (!match) {res.writeHead(404);res.end();return}
      const rows=state.deliveryRecords[match[1]],record=rows.find(r=>r.record_id===match[2])
      if(req.method==='GET')return json({code:0,data:match[2]?{record}:{items:rows,has_more:false}})
      if(req.method==='PUT')Object.assign(record.fields,data.fields)
      if(req.method==='POST')rows.push({record_id:'task-'+rows.length,fields:data.fields})
      return json({code:0,data:{record}})
    }
    if (path==='/open-apis/im/v1/messages/om_quality_source') return json({code:0,data:{items:[{
      message_id:'om_quality_source',chat_id:'oc_fixture',msg_type:'text',sender:{sender_type:'user',id:'ou_boss'},
      body:{content:JSON.stringify({text:'铁芯破损，PCB会滑动，值很margin。开一个品质议题'})}}]}})
    if (path==='/open-apis/im/v1/messages/om_quality_photo') return json({code:0,data:{items:[{
      message_id:'om_quality_photo',chat_id:'oc_fixture',msg_type:'image',body:{content:JSON.stringify({image_key:'img_fixture'})}}]}})
    if (path==='/open-apis/im/v1/messages/om_quality_photo/resources/img_fixture') {
      res.writeHead(200,{'Content-Type':'image/png'});res.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP8zwACTGCSAQANHQEDgslx/wAAAABJRU5ErkJggg==','base64'));return
    }
    if (path==='/api/erp/techdocs/meta') return json({success:true,doc_types_sub:['SOP'],doc_types_prod:['整体承认书','其他']})
    if (path==='/api/erp/techdocs/overview') return json({success:true,product:'沙箱组合产品',product_docs:[],
      subitems:[{zb_code:'ZB-000069',name:'组合加工服务',category:'组合加工',requirements:[{type:'SOP',state:'ok'}],
        docs:[{id:'old-sop',owner_type:'subitem',owner_key:'ZB-000069',doc_type:'SOP',title:'old-SOP.xlsx',rev:'A',status:'有效',file_url:'https://example.invalid/old-sop'}]}]})
    if (path==='/api/erp/ai/dossier') {
      if (new URL(req.url,'http://127.0.0.1').searchParams.get('code')==='ZZ-SANDBOX') return json({success:true,code:'ZZ-SANDBOX',
        product:{'产品料号':'ZZ-SANDBOX','产品名称':'沙箱组合产品'},bom:{match:'exact',matched_name:'沙箱组合产品'}})
      return json({code:'SANDBOX-PART',verification:state.verified?{report:'RPT-SANDBOX-001',result:'通过'}:null})
    }
    if(path.startsWith('/api/erp/ai/subitem-applications')) {
      const key='a'.repeat(64),application=state.subitemApplications[0]
      const values=req.method==='POST'?data:Object.fromEntries(new URL(req.url,'http://127.0.0.1').searchParams)
      const identity=Object.fromEntries(['name','category','maker','maker_part_no','specification','apply_type',
        'industry_name','ul_cert_no','other_cert_no'].map(k=>[k,values[k]??'']))
      const receipt=()=>({success:true,verified:true,found:!!state.subitemApplications[0],
        state:state.subitemApplications[0]?'confirmed':'absent',request_key:key,identity,
        application:state.subitemApplications[0]??null,requested_product_code:values.product_code,
        submitted:!!state.subitemApplications[0],attachments_verified:true})
      if(path.endsWith('/options')) return json({success:true,categories:['線材'],candidates:[{candidate_id:'application:old-45cm',name:'旧45cm线束'}]})
      if(path.endsWith('/receipt')) return json(receipt())
      if(req.method==='POST') {
        state.requests.push({path,data,headers:req.headers})
        if(state.subitemForbidden) {
          res.writeHead(403,{'Content-Type':'application/json'})
          return res.end(JSON.stringify({success:false,effect_state:'not_started',error:'ERP未确认申请人身份'}))
        }
        if(!application && !data.acknowledge_candidate_ids?.includes('application:old-45cm')) {
          res.writeHead(409,{'Content-Type':'application/json'})
          return res.end(JSON.stringify({success:false,effect_state:'not_started',error:'请核对旧版候选',requires_duplicate_review:true,
            candidates:[{candidate_id:'application:old-45cm',name:'旧45cm线束'}],request_key:key}))
        }
        if(!application) {
          state.subitemApplications.push({id:'subitem-fixture',status:'待审',zb_code:null,...identity,source:data.source,
            applicant:req.headers['x-actor-email'],files:(data.attachments??[]).map(file=>({kind:'soai_subitem_attachment',
              title:file.file_name,doc_type:file.doc_type,source_message_id:file.source_message_id,source_chat_id:file.chat_id,
              file_key:file.file_key,sha256:'b'.repeat(64),file_url:'https://example.invalid/original.pdf'}))})
          state.subitemWrites++;save()
          req.socket.destroy();return
        }
        return json(receipt())
      }
    }
    if (path==='/api/erp/roles/directory') return json({people:[{name:'品质同事',email:'quality@example.invalid'}]})
    if (path==='/api/erp/harness/tasks') {
      const desired=new URL(req.url,'http://127.0.0.1').searchParams.get('status')
      return json({items:state.tasks.map(t=>({...t,status:state.verified?'done':'open'})).filter(t=>t.status===desired)})
    }
    if (path==='/api/erp/harness/task-options') return json({success:true,
      products:[{code:'SANDBOX-PART',name:'验收产品'}],categories:[{id:'rd',name:'研发技术'}]})
    if (path==='/api/erp/harness/task/T-20261019-014/assignment') {
      const item=state.tasks.find(t=>t.task_no==='T-20261019-014')
      item.detail='归属产品料号：'+data.product_code+'\n保留原始要求';item.dept=data.category
      save();return json({success:true,item})
    }
    if (path==='/api/erp/harness/task') {
      if (data.title==='TEST-REJECTED-TASK') {
        res.writeHead(400,{'Content-Type':'application/json'})
        return res.end(JSON.stringify({success:false,effect_state:'not_started',error:'已有同标题任务，请补充关联信息'}))
      }
      const key=req.headers['idempotency-key']
      if (!effects.has(key)) {
        const item={...data,task_no:data.ref==='QI-20261020-099'?'T-20261020-099':'T-SANDBOX-001'}
        state.tasks.push(item);effects.set(key,{success:true,item});save()
        if (pauseWrite) {state.paused=true;await paused}
      }
      return json(effects.get(key))
    }
    if (path==='/feishu/send') {
      const key=req.headers['idempotency-key']
      if (!sent.has(key)) {sent.add(key);state.messages.push(data);save()}
      return json({success:true})
    }
    res.writeHead(404);res.end()
  })
  server.listen(0,'127.0.0.1')
  await once(server,'listening')
  const base=`http://127.0.0.1:${server.address().port}`
  return {state,base,release,
    close:async()=>{release();server.closeAllConnections();await new Promise(resolve=>server.close(resolve))}}
}
