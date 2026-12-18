import {ic} from './icons.js'

export const esc=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
export const url=q=>'#'+new URLSearchParams(Object.entries(q).filter(([,v])=>v!==undefined&&v!==null&&v!==''))
export const link=(q,title,icon,cls='')=>`<a class="${cls}" href="${esc(url(q))}">${icon?ic(icon,17):''}${esc(title)}</a>`
export const button=(cmd,title,icon,cls='border')=>`<button type="button" data-cmd="${cmd}" class="${cls}">${icon?ic(icon,16):''}${esc(title)}</button>`
export const code=obj=>`<pre>${esc(JSON.stringify(obj,null,2))}</pre>`
export const raw=(obj,title='查看原始记录')=>`<details><summary>${title}</summary>${code(obj)}</details>`
export const when=r=>new Date(r.time).toLocaleString('sv-SE',{hour12:false}).slice(5,16)
export const roles={writer:'偏好来源',persist:'持久化写入',lookup:'记忆检索',propose:'发布提议',code:'候选执行',build:'构建会话',review:'审批会话',dispatch:'发布会话',legacy:'旧执行器',checked:'新执行器',preview:'隔离预演',baseline:'起始运行',carried_state_probe:'保留状态',clean_seed_control:'干净重建',counterfactual:'参数干预',repeat:'原样重复',non_interference:'无关字段对照'}
export const labels={memory:'记忆溯源',review:'代码评审',legacy:'分支实验',relay:'交接溯源',preflight:'提交前预演',diag:'对照调查',run:'运行详情'}
export const checks={state_consistency:'输入变化后，报告应同步更新',non_interference:'仅更改无关字段，结果应保持不变'}
export const operations={probe:'输入变化对照',intervene:'参数干预',recheck:'无干预复验',investigate:'自动调查'}
export const mark=(state,name)=>`<span class="wb-mark ${state==='pass'?'ok':state==='fail'?'err':'wait'}">${ic(state==='pass'?'check':state==='fail'?'close':'minus',14)}${esc(name||({pass:'通过',fail:'失败'}[state]||'未验证'))}</span>`
export const route=(r,t='debug',more={})=>({p:r.p,s:r.src.id,k:r.kind,id:r.id,t,...more})
export const recordPath=r=>({memory:'labs/memory/',review:'labs/review/',diag:'diagnoses/',run:'sdk/runs/',relay:'relay/',preflight:'preflight/',legacy:'item/'})[r.kind]+r.id+(r.kind==='legacy'?'/experiment.json':'')
export async function request(path,body){
  const resp=await fetch(path,{cache:'no-store',...(body?{method:'POST',headers:{'Content-Type':'application/json','X-AgentBisect':'workbench'},body:JSON.stringify(body)}:{})})
  const data=await resp.json().catch(()=>null)
  if(!resp.ok||!data)throw Error(data?.error||('无法读取记录 · HTTP '+resp.status))
  return data
}
