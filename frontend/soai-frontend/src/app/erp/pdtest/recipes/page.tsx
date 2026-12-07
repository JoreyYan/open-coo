'use client'
import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { useAuth } from '@/contexts/AuthContext'
import { API_BASE_URL } from '@/lib/api-config'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { fmtCNFull } from '@/lib/time'

type Stage = {stage:number; [key:string]:number|null}
type Recipe = {method:number; module_model:string; open_correction_enabled:boolean; stages:Stage[]}
type Entry = {recipe_id:string; revision:number; name:string; product_code:string; recipe:Recipe; digest:string; saved_at:string; demo:boolean}
type Channel = {channel_id:string;name:string;created_at:string;demo:boolean;revoked:boolean}
const counts:Record<number,number> = {1:2,2:2,3:1,4:3,5:3}
const fields = [
  ['voltage_v','电压 V',1,100],['frequency_hz','频率 Hz',1,1],['pd_range','PD量程',1,1],['pd_count','PD Count',1,1],
  ['pd_max_pc','PD Max pC（0关闭）',1,1],['pd_average_pc','PD Avg pC（0关闭）',1,1],
  ['current_high_a','电流上限 µA',1e6,.1],['current_low_a','电流下限 µA（0关闭）',1e6,.1],
  ['rise_s','升压 s',1,.1],['test_s','测试 s',1,.1],['fall_s','降压 s',1,.1],['delay_s','延时 s（0关闭）',1,.1],
  ['pause_s','暂停 s',1,.1],['flashover_a','Flashover mA（0关闭）',1e3,.1]
] as const
function blank(method=3,model='A195004'):Recipe{return {method,module_model:model,open_correction_enabled:false,
  stages:Array.from({length:counts[method]},(_,i)=>Object.fromEntries([['stage',i+1],...fields.filter(([k])=>k!=='flashover_a'||model==='A195004').map(([k])=>[k,null])]) as Stage)}}

export default function PDRecipes(){
  const {session}=useAuth();const token=session?.access_token
  const [rows,setRows]=useState<Entry[]>([]),[channels,setChannels]=useState<Channel[]>([])
  const [entry,setEntry]=useState<Entry|null>(null),[recipe,setRecipe]=useState<Recipe>(blank())
  const [name,setName]=useState(''),[product,setProduct]=useState(''),[station,setStation]=useState('')
  const [demo,setDemo]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState(''),[code,setCode]=useState('')
  const api=useCallback(async(path:string,body?:unknown)=>{if(!token)throw Error('请登录ERP。');const res=await fetch(API_BASE_URL+'/api/erp/pdtest/'+path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},body:body===undefined?undefined:JSON.stringify(body)});const data=await res.json();if(!res.ok||!data.ok)throw Error(data.error||'请求失败');return data},[token])
  const load=useCallback(async()=>{if(!token)return;try{const [a,b]=await Promise.all([api('recipes?demo='+(demo?'1':'0')),api('recipe-channels')]);setRows(a.items);setChannels(b.items)}catch(e){setError(String(e))}},[api,demo,token])
  useEffect(()=>{load()},[load])
  async function action(fn:()=>Promise<void>){if(busy)return;setBusy(true);setError('');setMessage('');try{await fn()}catch(e){setError(e instanceof Error?e.message:String(e))}finally{setBusy(false)}}
  function select(e:Entry){setEntry(e);setRecipe(structuredClone(e.recipe));setName(e.name);setProduct(e.product_code);setMessage('已载入线上 v'+e.revision+'；修改后发布新版本，历史版本不覆盖。')}
  function reset(method=3,model='A195004'){setEntry(null);setRecipe(blank(method,model));setName('');setProduct('');setMessage('填写产品要求的参数；电压、电流和PD限值不预填。也可导入仪器读回的配置JSON。')}
  function field(index:number,key:string,value:string,factor:number){setRecipe(old=>({...old,stages:old.stages.map((s,i)=>i===index?{...s,[key]:value===''?null:Number(value)/factor}:s)}))}
  const control='rounded-md border bg-white p-2 text-sm'
  return <main className="mx-auto max-w-6xl space-y-5 p-6 text-slate-800"><header className="flex flex-wrap items-center justify-between gap-3"><div><Link href="/erp/pdtest" className="text-sm text-blue-600">← PD测试记录</Link><h1 className="mt-3 text-2xl font-bold">PD 线上配方配置</h1><p className="mt-2 text-sm text-slate-500">ERP保存并发布版本 → 工位同步 → 仪器读回核对 → 测试记录保留当次线上版本</p></div><Link href="/erp/software?software=pdtest" className="text-sm text-blue-600">下载PD测试软件</Link></header>
    {error&&<p role="alert" className="rounded bg-red-50 p-3 text-red-700">{error}</p>}{message&&<p role="status" className="rounded bg-emerald-50 p-3 text-emerald-800">{message}</p>}
    <section className="space-y-4 rounded-xl border bg-white p-5"><div className="flex flex-wrap items-center justify-between gap-3"><h2 className="font-semibold">已发布配方</h2><div className="flex gap-3"><label className="flex items-center gap-2 text-xs text-slate-500"><input type="checkbox" checked={demo} onChange={e=>{setDemo(e.target.checked);reset()}}/>仅演示配方</label><Button disabled={busy} variant="outline" onClick={()=>load()}>刷新</Button><Button disabled={busy} onClick={()=>reset()}>新建配方</Button></div></div>
      <div className="overflow-auto"><table className="w-full text-left text-sm"><thead className="bg-slate-50 text-slate-500"><tr>{['配方 / 料号','版本','模块 / Method','发布时间',''].map(s=><th className="p-2" key={s}>{s}</th>)}</tr></thead><tbody>{rows.map(r=><tr key={r.recipe_id} className="border-b"><td className="p-2">{r.name}<p className="text-xs text-slate-400">{r.product_code||'—'}</p></td><td className="p-2">v{r.revision}</td><td className="p-2">{r.recipe.module_model} / {r.recipe.method}</td><td className="p-2 text-xs">{fmtCNFull(r.saved_at)}</td><td><Button variant="outline" size="sm" disabled={busy} onClick={()=>select(r)}>编辑新版本</Button></td></tr>)}{!rows.length&&<tr><td colSpan={5} className="p-6 text-center text-slate-400">暂无{demo?'演示':'生产'}配方；新建或导入仪器读回配置后发布。</td></tr>}</tbody></table></div></section>
    <section className="space-y-4 rounded-xl border bg-white p-5"><h2 className="font-semibold">{entry?entry.name+' · 基于 v'+entry.revision:'新建线上配方'}</h2>
      <div className="grid gap-4 md:grid-cols-2"><label className="space-y-1 text-sm">配方名称<Input value={name} maxLength={80} onChange={e=>setName(e.target.value)}/></label><label className="space-y-1 text-sm">产品料号<Input value={product} maxLength={200} onChange={e=>setProduct(e.target.value)}/></label>
        <label className="flex items-center gap-2 text-sm">高压模块<select className={control} value={recipe.module_model} onChange={e=>{if(!window.confirm('切换模块会清空编辑区参数，已发布版本不变。'))return;reset(recipe.method,e.target.value)}}><option>A195004</option><option>A195005</option></select></label>
        <label className="flex items-center gap-2 text-sm">Method<select className={control} value={recipe.method} onChange={e=>{if(!window.confirm('切换Method会清空编辑区参数，已发布版本不变。'))return;reset(Number(e.target.value),recipe.module_model)}}>{[1,2,3,4,5].map(n=><option key={n} value={n}>{n}</option>)}</select></label></div>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={recipe.open_correction_enabled} onChange={e=>setRecipe({...recipe,open_correction_enabled:e.target.checked})}/>启用Method电流开路归零</label>
      <p className="rounded bg-slate-50 p-3 text-xs text-slate-500">时间字段留空表示该Stage不适用；是否存在由仪器决定，下发时会核对。PD Max实际范围按仪器所选量程核对。可导入工作站导出的仪器配置JSON作为起点。</p>
      <label className="inline-block text-sm text-blue-600">导入仪器配置JSON<input className="ml-3 text-xs" type="file" accept=".json,application/json" onChange={e=>{const file=e.target.files?.[0];if(file)action(async()=>{if(file.size>128*1024)throw Error('配置JSON最大128KB。');const data=JSON.parse(await file.text());const r=data.recipe||data.record?.recipe||data.actual_recipe||data.document?.record?.recipe||data;if(!Array.isArray(r.stages)||!counts[r.method])throw Error('未找到Method/Stage配置。');setRecipe(r);setEntry(null);setMessage('已导入编辑区；核对后发布到ERP。')})}}/></label>
      <div className="grid gap-4 lg:grid-cols-3">{recipe.stages.map((s,index)=><fieldset key={index} className="space-y-3 rounded-lg border p-4"><legend className="px-2 font-semibold">Stage {s.stage}</legend>{fields.filter(([k])=>(k!=='flashover_a'||recipe.module_model==='A195004')&&(k!=='pause_s'||([2,5].includes(recipe.method)&&s.stage<counts[recipe.method]))).map(([key,title,factor,step])=><label key={key} className="block text-xs text-slate-600">{title}
        {key==='frequency_hz'||key==='pd_range'?<select className={control+' mt-1 w-full'} value={s[key]??''} onChange={e=>field(index,key,e.target.value,factor)}><option value="">请选择</option>{(key==='frequency_hz'?(recipe.module_model==='A195005'?[50,60]:[50,60,100,200,300,400,500,600]):(recipe.module_model==='A195005'?[1,2,3,4]:[1,2])).map(v=><option value={v} key={v}>{v}</option>)}</select>:<Input className="mt-1" type="number" step={step} value={s[key]==null?'':Number((s[key]!*factor).toPrecision(12))} onChange={e=>field(index,key,e.target.value,factor)} placeholder={key.endsWith('_s')?'不适用时留空':'必填'}/>}</label>)}</fieldset>)}</div>
      <Button disabled={busy} onClick={()=>action(async()=>{const result=await api('recipes',{name,product_code:product,recipe,recipe_id:entry?.recipe_id,expected_revision:entry?.revision||0,demo});select(result.item);await load();setMessage('已发布 '+result.item.name+' v'+result.item.revision+'。工位同步后可载入；不会自动修改正在使用的仪器配置。')})}>保存并发布{entry?'新版本':''}</Button>
    </section>
    <section className="space-y-4 rounded-xl border bg-white p-5"><h2 className="font-semibold">工位同步授权</h2><p className="text-sm text-slate-500">首次在这里生成一次同步码，填入PD软件的“线上配方”区域。同步码用于登记PD工位和读取{demo?'演示':'生产'}PD配方，可随时撤销。</p><div className="flex gap-3"><Input value={station} onChange={e=>setStation(e.target.value)} placeholder="工位名称，如 PD-A" maxLength={80}/><Button disabled={busy} onClick={()=>action(async()=>{const d=await api('recipe-channels',{name:station,demo});setCode(d.code);await load()})}>生成工位同步码</Button></div>
      {code&&<div className="space-y-2 rounded bg-amber-50 p-3"><p className="text-xs">同步码仅在创建时显示，请复制到对应工位。不要放进安装包或分享链接。</p><input aria-label="新工位同步码" className="w-full rounded border p-2 font-mono text-xs" readOnly value={code}/><Button variant="outline" onClick={()=>action(async()=>{await navigator.clipboard.writeText(code);setMessage('同步码已复制。')})}>复制同步码</Button></div>}
      <div className="divide-y">{channels.map(c=><div key={c.channel_id} className="flex items-center justify-between gap-3 py-2 text-sm"><span>{c.name} · {c.demo?'演示':'生产'} · {c.revoked?'已撤销':'已授权'}</span>{!c.revoked&&<Button disabled={busy} size="sm" variant="outline" onClick={()=>action(async()=>{await api('recipe-channels/'+c.channel_id+'/revoke',{});await load();setMessage('已撤销该工位后续工位登记与线上同步权限；工位本地已缓存的配方不会被远程删除。')})}>撤销同步权限</Button>}</div>)}</div></section>
  </main>
}
