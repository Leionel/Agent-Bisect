import {ic} from './icons.js'
import {esc,mark,request} from './shared.js'

const DEFAULT_CUSTOM_SKILL=`---
name: pep-cache-policy
cache_policy: validate_and_refresh
---
# Custom PEP Cache Skill
仅当本地缓存非空且未超 TTL 时复用；截断、缺失或过期时重新拉取。
`

function verdictBadge(row){
  if(row.allow_write)return mark('pass','建议转人工批准')
  if(row.decision==='hold_insufficient_evidence')return `<span class="evo-pill is-hold">证据不足暂缓</span>`
  return mark('fail','门禁拦截')
}

function cardTone(row){
  if(row.allow_write)return 'is-approve'
  if(row.decision==='hold_insufficient_evidence')return 'is-hold'
  return 'is-reject'
}

function renderCaseDiff(row,casesMeta){
  const base=row.baseline_results||[]
  const cand=row.candidate_results||[]
  if(!cand.length){
    const hit=(row.findings||[])[0]
    return `<div class="evo-preflight-stop">${ic('shield',14)}<span>${hit?`前置安全扫描命中 <code>${esc(hit)}</code>，未进入隔离执行即拦截。`:'前置校验未通过，已停止写入。'}</span></div>`
  }
  const labelMap=Object.fromEntries((casesMeta||[]).map(x=>[x.name,x.label||x.name]))
  return `<ul class="evo-case-list">${cand.map((cr,idx)=>{
    const br=base[idx]||{}
    const bPass=Boolean(br.passed), cPass=Boolean(cr.passed)
    const regressed=bPass&&!cPass
    const fixed=!bPass&&cPass
    const hashChanged=br.output_sha256&&cr.output_sha256&&br.output_sha256!==cr.output_sha256
    return `<li class="${regressed?'is-regressed':fixed?'is-fixed':''}">
      <span class="evo-case-name">${esc(labelMap[cr.name]||cr.name)}</span>
      <span class="evo-case-flow">
        <em class="${bPass?'is-ok':'is-bad'}">原版 ${bPass?'过':'未过'}</em>
        <i aria-hidden="true">→</i>
        <em class="${cPass?'is-ok':'is-bad'}">候选 ${cPass?'过':'未过'}</em>
        ${hashChanged?'<b class="evo-delta" title="输出摘要已变化">Δ</b>':''}
      </span>
    </li>`
  }).join('')}</ul>`
}

export async function mountEvolutionGatePanel(container,c){
  const readonly=Boolean(c.prefix)
  let report=null
  let running=false
  let customDraft=DEFAULT_CUSTOM_SKILL
  let customOpen=false
  let notice=''

  function draw(){
    if(!container.isConnected)return
    const rows=report?.candidates||[]
    const summaryBar=report?`<div class="evo-kpis" aria-label="Skill 进化门禁统计">
      <div class="evo-kpi is-approve"><b>${report.approved_count}</b><span>建议批准</span></div>
      <div class="evo-kpi is-reject"><b>${report.rejected_count}</b><span>门禁拦截</span></div>
      <div class="evo-kpi is-hold"><b>${report.held_count}</b><span>暂缓待核</span></div>
      <div class="evo-kpi"><b>0</b><span>原仓写入次数</span></div>
    </div>`:''

    const cards=rows.length?`<div class="evo-grid">${rows.map((row,i)=>`<article class="evo-card ${cardTone(row)}" style="--evo-i:${i}">
      <div class="evo-card-head">
        <div>
          <h3>${esc(row.title)}</h3>
          <small>${esc(row.summary)}</small>
        </div>
        ${verdictBadge(row)}
      </div>
      <div class="evo-chips">
        <span class="evo-chip ${row.skill_loaded_confirmed?'is-ok':''}">${row.skill_loaded_confirmed?'✓ SKILL 已真实加载':'未观测加载'}</span>
        <span class="evo-chip ${row.behavior_changed?'is-ok':''}">${row.behavior_changed?'✓ 行为输出已变化':'行为无变化'}</span>
        ${row.candidate_results?.length?`<span class="evo-chip">通过 ${row.candidate_passed}/${row.total_cases}（原版 ${row.baseline_passed}/${row.total_cases}）</span>`:''}
      </div>
      ${renderCaseDiff(row,report.cases)}
      <p class="evo-reason">${esc(row.reason)}</p>
    </article>`).join('')}</div>`:`<div class="evo-empty">
      <p><strong>原版 vs 候选 SKILL.md 隔离行为对照</strong>：在官方 <code>EvolutionInterruptRail (priority=89)</code> 之后，由 <code>FlightEvolutionGateRail (priority=88)</code> 拦截候选写入，验证其是否真实加载、是否消除故障反例、是否破坏正常对照组，并拦下密钥泄露与空改注释。</p>
    </div>`

    const customForm=!readonly?`<details class="evo-custom" ${customOpen?'open':''}><summary>自定义候选 SKILL.md 即时试跑（可选，支持改 cache_policy 或插入伪密钥测试拦截）</summary>
      <form class="evo-custom-form">
        <label>候选 SKILL.md 内容（可用策略：<code>validate_and_refresh</code> / <code>force_redownload</code> / <code>reject_all</code> / <code>trust_all_cache</code>）
          <textarea name="custom_content" rows="5">${esc(customDraft)}</textarea>
        </label>
        <div class="wb-flex">
          <button type="submit" class="border" ${running?'disabled':''}>${ic('play',14)}加入第 5 份候选一起对照</button>
          <small>全程在临时副本离线执行，绝不写入原仓。</small>
        </div>
      </form>
    </details>`:''

    container.innerHTML=`<section class="pc-card evo-section" aria-label="Skill 自进化行为门禁台">
      <div class="inv-head">
        <div>
          <h2>${ic('shield',18)}Skill 自进化行为门禁台</h2>
          <p class="inv-sub">衔接 openJiuwen <code>priority 89 → 88</code> 自进化链条：拒绝只看文本审批，以隔离副本原版 vs 候选真实运行回执裁决。</p>
        </div>
        ${!readonly?`<div class="wb-flex">
          <button type="button" class="primary" data-evo-run ${running?'disabled':''}>${ic('play',15)}${running?'隔离对照运行中…':'运行 4 候选真实行为对照'}</button>
        </div>`:'<span class="exp-badge">只读归档</span>'}
      </div>
      ${notice?`<p class="inv-note" role="status">${esc(notice)}</p>`:''}
      ${summaryBar}
      ${cards}
      ${customForm}
    </section>`

    container.querySelector('[data-evo-run]')?.addEventListener('click',()=>runDemo(null))
    const det=container.querySelector('.evo-custom')
    if(det)det.addEventListener('toggle',()=>{customOpen=det.open})
    const form=container.querySelector('.evo-custom-form')
    if(form){
      form.onsubmit=e=>{
        e.preventDefault()
        customDraft=String(form.elements.custom_content?.value||'')
        customOpen=true
        runDemo(customDraft)
      }
    }
  }

  async function runDemo(customText){
    if(running||readonly)return
    running=true
    notice='正在隔离副本中加载原版与各候选 SKILL.md 执行行为对照…'
    draw()
    try{
      const payload=customText&&customText.trim()?{custom_content:customText}:{}
      report=await request('/api/evolution-gate/demo',payload)
      notice=`已完成 ${report.candidates.length} 份候选 SKILL.md 行为对照：建议批准 ${report.approved_count} · 拦截 ${report.rejected_count} · 暂缓 ${report.held_count}（原仓写入 0 次）`
      c.say?.('已完成 Skill 进化门禁行为对照')
    }catch(ex){
      notice=ex.message||'Skill 进化门禁运行失败'
    }finally{
      running=false
      draw()
    }
  }

  draw()
}
