import {esc,link,request} from './shared.js'
import {ic} from './icons.js'

export function protectionButton({meta,ex,current}) {
  const l4=!!current
  if(!l4&&(!meta?.source_id||ex?.intent!=='guard_fix'||ex.mode!=='continuous_regression'||!ex.guard_fix_verification?.passed))return ''
  const ref=l4?{origin:'L4',uid:current.uid}:{origin:'L3',inv_id:meta.inv_id,name:ex.name}
  return `<span class="wb-protect">
    <button type="button" class="border" data-protect="${esc(JSON.stringify(ref))}">${ic('shield',15)}一键沉淀为保护规则</button>
    <span role="status"></span></span>`
}

export function bindProtection(container,c) {
  container.querySelectorAll('[data-protect]').forEach(btn=>{
    btn.onclick=async()=>{
      const state=btn.nextElementSibling
      btn.disabled=true
      state.textContent='正在核对测试和来源…'
      try{
        const {rule}=await request('/api/memory',{...JSON.parse(btn.dataset.protect),action:'protect',project:c.p})
        btn.textContent='已保存保护规则'
        state.textContent=`已关联 ${rule.affected_files.length} 个文件。下次变更时可在来源页复验。`
      }catch(error){
        state.textContent=error.message||'保存失败，请重试。'
        btn.disabled=false
      }
    }
  })
}

export async function preflightHome(c,slot,resumeSlot){
  if(resumeSlot)resumeInvestigation(c.p,resumeSlot)
  if(!slot||!c.index.tracking)return
  const target={p:c.p,t:'project',view:'tracking'}
  try{
    const rows=await request('/api/tracking',{action:'preflight',project:c.p})
    if(!slot.isConnected)return
    const stat=c.main.querySelector('#about-tracking-stat p')
    if(stat)stat.textContent=rows.length?`已接入 ${rows.length} 个来源。进入本页时仅预检本地文件，不查询远程仓库。`:'尚未添加来源，可接入本地目录、同步文件夹或 Git 仓库。'
    const local=rows.filter(r=>r.kind!=='git')
    const affected=local.filter(r=>r.changed||r.error)
    if(!affected.length){slot.hidden=true;return}
    const summaries=affected.map(r=>r.advisor_summary).filter(Boolean)
    const count=field=>summaries.reduce((n,s)=>n+(s[field]?.length||0),0)
    const failed=count('reemerged'), stale=count('stale_rules'), checks=count('recommended_checks')
    const errors=affected.filter(r=>r.error).length
    const high=failed||summaries.some(s=>s.risk==='high')
    const headline=failed?`${failed} 项回归检查复发`:high?'有回归检查未通过':errors?`${errors} 个来源未完成预检`:
      summaries.length&&summaries.every(s=>s.risk==='checked')?'当前改动已通过建议检查':`${affected.length} 个本地来源有变化`
    const detail=errors?'请检查目录权限或同步状态。':summaries.length===1?summaries[0].summary:
      `涉及 ${checks} 项建议检查。进入来源页查看各项目的影响范围。`
    slot.dataset.risk=high?'high':errors?'incomplete':'review'
    slot.innerHTML=`${ic('shield',20)}<div><strong>${esc(headline)}</strong>
      <p>${esc(detail)}${stale?' · '+stale+' 条规则待复核':''}</p></div>${link(target,checks?'查看并复验':'查看来源','right','border')}`
    slot.hidden=false
  }catch(error){
    if(!slot.isConnected)return
    slot.hidden=false
    slot.innerHTML=`<div>暂时无法预检本地来源，请稍后重试。</div>${link(target,'查看来源','right','border')}`
  }
}

export async function resumeInvestigation(project,slot){
  if(!slot)return
  const target={p:project,t:'debug'}
  try{
    const data=await request('/api/investigator?project='+encodeURIComponent(project))
    if(!slot.isConnected)return
    const recent=(data.investigations||[])
      .filter(row=>row.project===project&&row.inv_id)
      .sort((a,b)=>String(b.updated_at||'').localeCompare(String(a.updated_at||'')))[0]
    if(!recent)return
    const route={...target,inv:recent.inv_id}
    const question=String(recent.question||'调查单')
    slot.innerHTML=`<section class="ag-resume"><div><small>最近的调查单</small>
      ${link(route,question.length>48?question.slice(0,48)+'…':question,'history')}</div>
      ${link(route,'继续调查','branch','border')}</section>`
  }catch{
    if(!slot.isConnected)return
    slot.innerHTML=`<p>暂时无法读取调查单。 ${link(target,'在调试页查看','right')}</p>`
  }
  slot.hidden=false
}
