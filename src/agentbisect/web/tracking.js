import {ic} from './icons.js'
import {esc,link,url,mark} from './shared.js'
import {conversation} from './conversation.js'
import {intent} from './agent-plan.js'
import {openConfirmModal} from './command_palette.js'
import {environment,stubOption} from './trial_evidence.js'

function renderTopologySvg(profile){
  const entries=(profile.agents?.length?profile.agents:(profile.entrypoints||[])).slice(0,4).map(x=>({
    label:String(x.id||x.class_name||x.kind||x.file||'entry').slice(0,18),
    sub:String(x.file||'').slice(0,22),
  }))
  if(!entries.length)entries.push({label:'repo_entry',sub:(profile.python_files?.[0]||'main.py').slice(0,22)})
  const tools=(profile.tools||[]).slice(0,6).map(t=>({
    label:String(t.name||'tool').slice(0,18),
    effect:t.effect||'unknown',
  }))
  const targets=[]
  for(const sf of (profile.state_files||[]).slice(0,3))targets.push({label:String(sf).slice(0,20),risk:'state'})
  for(const db of Object.keys(profile.sqlite_schemas||{}).slice(0,2))targets.push({label:String(db).slice(0,20),risk:'db'})
  for(const dr of (profile.drift_suspects||[]).slice(0,3))targets.push({label:String(dr.kind||'drift').slice(0,20),risk:'drift'})
  if(!targets.length)targets.push({label:'no_state_risk',risk:'clean'})

  const rows=Math.max(entries.length,tools.length||1,targets.length)
  const h=Math.max(150,48+rows*46)
  const pos=(arr,x)=>arr.map((item,i)=>({...item,x,y:44+i*((h-64)/Math.max(1,arr.length))}))
  const c1=pos(entries,16), c2=pos(tools.length?tools:[{label:'(no tools)',effect:'read'}],260), c3=pos(targets,504)
  const lines=[]
  for(const a of c1)for(const b of c2)lines.push(`<path d="M ${a.x+168} ${a.y+18} C ${a.x+208} ${a.y+18}, ${b.x-40} ${b.y+18}, ${b.x} ${b.y+18}" fill="none" stroke="#c5d6f0" stroke-width="1.4"/>`)
  for(const b of c2)for(const d of c3)lines.push(`<path d="M ${b.x+168} ${b.y+18} C ${b.x+208} ${b.y+18}, ${d.x-40} ${d.y+18}, ${d.x} ${d.y+18}" fill="none" stroke="${d.risk==='drift'?'#f0a49e':'#c5d6f0'}" stroke-width="${d.risk==='drift'?'1.8':'1.4'}"/>`)

  const toolColor=e=>(e==='external_write'||e==='external_irreversible')?['#fff5f4','#d9483b','#a1261b']:e==='local_write'?['#fffaf0','#d69e2e','#8a5100']:['#f4fcf7','#34a866','#11643c']
  const tgtColor=r=>r==='drift'?['#fff5f4','#d9483b','#a1261b']:r==='db'||r==='state'?['#f3f7ff','#4b7cf3','#143c9e']:['#f4fcf7','#34a866','#11643c']
  const node=(n,fill,stroke,txt,sub='')=>`<g class="tr-topo-node"><rect x="${n.x}" y="${n.y}" width="168" height="36" rx="8" fill="${fill}" stroke="${stroke}" stroke-width="1.2"/><text x="${n.x+10}" y="${n.y+(sub?15:22)}" font-size="11" font-weight="600" fill="${txt}">${esc(n.label)}</text>${sub?`<text x="${n.x+10}" y="${n.y+28}" font-size="9.5" fill="#5e728e">${esc(sub)}</text>`:''}</g>`
  return `<div class="tr-topo-wrap"><svg class="tr-topo-svg" viewBox="0 0 692 ${h}" role="img" aria-label="L1 静态影响拓扑图">
    <text x="16" y="22" font-size="10.5" font-weight="700" fill="#466080">入口 / Agent</text>
    <text x="260" y="22" font-size="10.5" font-weight="700" fill="#466080">工具（按副作用分级）</text>
    <text x="504" y="22" font-size="10.5" font-weight="700" fill="#466080">状态 / 数据库 / 漂移疑点</text>
    ${lines.join('')}
    ${c1.map(n=>node(n,'#f2f7ff','#5b8af5','#143a96',n.sub)).join('')}
    ${c2.map(n=>{const [f,s,t]=toolColor(n.effect);return node(n,f,s,t,n.effect)}).join('')}
    ${c3.map(n=>{const [f,s,t]=tgtColor(n.risk);return node(n,f,s,t,n.risk)}).join('')}
  </svg></div>`
}

const kinds={local:'本地文件夹',sync:'云盘同步目录',git:'远程 Git'}
const change={added:'新增',modified:'修改',deleted:'删除'}
const time=t=>new Date(t*1000).toLocaleString('sv-SE',{hour12:false}).slice(5,16)
const counts=x=>Object.entries(x).map(([k,v])=>change[k]+' '+v).join(' · ')
const head=(branch,hash)=>[branch,hash?.slice(0,9)].filter(Boolean).join(' / ')||'无提交'
export function sourceLink(c){
  if(!c.index.tracking||!c.index.projects[c.p])return ''
  const s=c.project.tracking
  const text=s?(s.errors?s.errors+' 个来源待检查':s.changed?s.changed+' 个来源有变化':'已追踪 '+s.total+' 个来源'):'追踪文件夹或仓库'
  return link({p:c.p,t:'project',view:'tracking'},text,'file',s?.errors||s?.changed?'track-notice':'')
}
export function impact(row,capabilities){
  if(row.error)return {summary:'上次检查失败，当前状态未知。',tip:'先恢复访问并重新检查。最近一次成功检查的差异仍保留。'}
  const changes=row.changes.map(x=>x.path)
  const tests=changes.filter(p=>/(?:^|\/)tests?\/|[_.]test\.|test_/i.test(p)).length
  const inputs=changes.filter(p=>/\.(csv|xlsx|tsv|parquet)$/i.test(p)).length
  const cfg=changes.filter(p=>/\.(yaml|toml|ini|json|yml)$/i.test(p)).length
  const docs=changes.filter(p=>/\.(md|rst|txt)$/i.test(p)).length
  const total=Object.values(row.counts).reduce((a,b)=>a+b,0)
  const summary=[row.headChanged?'分支或提交已变化':'',row.kind==='git'?'仅检查远程分支':counts(row.counts),
    changes.length?`已列出的 ${changes.length} 项中，输入表 ${inputs}，配置类 ${cfg}，测试相关 ${tests}，文档 ${docs}（分类可重叠）`:'',
    row.skipped?'有未覆盖的文件或目录':''].filter(Boolean).join('。')
  if(!row.changed)return {summary,tip:row.kind==='git'?'下一次检查会比较分支和提交号。':'编辑一份可追踪的文件，再点「立即检查」查看差异。'}
  if(!total)return {summary,tip:'提交位置变了。先对比两次提交，再选择相关测试。仅凭提交号无法判断哪些功能受影响。'}
  if(total===docs)return {summary,tip:'只检测到文档变化。先核对接口约定和示例，通常可以暂缓全量回归。'}
  const specific=intent(changes.join(' '),capabilities)
  const plan=specific||(inputs&&capabilities.includes('sdk')?'sdk':!inputs&&capabilities.includes('review')?'review':null)
  const tip=inputs?'有输入表变化。建议先用同一份新输入，对比旧会话和重建会话的结果。':
    cfg?'配置类文件变了。先对照新旧配置，在相同输入下复验受影响的工具。':
    tests?'测试文件有变化。先核对断言和预期，再用相同样例比较两个版本。':
    '先核对变更文件涉及的功能，再用相同输入对比前后结果。'
  return {summary,tip,plan}
}
const collapsedAdvice = new Set()
const elapsed = seconds=>seconds==null?'暂无耗时记录':'约 '+Math.max(1,Math.ceil(seconds))+' 秒'

export function advisorPanel(r){
  const data=r.advisor_summary
  if(!data)return ''
  const {recommended_checks:checks=[],related_incidents:issues=[],stale_rules:rules=[]}=data
  const hidden=collapsedAdvice.has(r.revision)
  const title=data.risk==='incomplete'?'有检查未完成':data.risk==='checked'?'本次改动已通过建议检查':data.risk==='high'?
    (data.reemerged?.length?'曾通过的检查再次失败':'本次检查未通过'):checks.length?'建议复验这次改动':issues.length?'找到相关调查':rules.length?'保护规则需要复核':'还没有覆盖本次改动的测试'
  const reason={path:'文件',module:'模块',symbol:'符号'}
  const selected=checks.slice(0,12)
  const seconds=selected.every(t=>t.estimated_seconds!=null)?selected.reduce((s,t)=>s+t.estimated_seconds,0):null
  const details=checks.length||issues.length||rules.length
  return `<section class="tr-advisor" aria-label="持续调查助手" data-risk="${esc(data.risk)}">
    <div class="tr-a-line">${ic('agent',18)}<strong>持续调查助手</strong>
      <button type="button" data-action="toggle-advice" aria-expanded="${!hidden}">${hidden?'展开建议':'暂时收起'}</button></div>
    <div class="tr-a-body" ${hidden?'hidden':''}>
      <div class="tr-a-line"><div><h3>${title}</h3><span>${esc(data.summary)}</span></div>
        ${checks.length?`<button class="primary" data-action="run-recommended">${ic('play',15)}运行 ${selected.length} 项检查</button>`:''}</div>
      ${checks.length?`<small><span data-duration>${elapsed(seconds)}</span> · 0 次模型调用 · 将在临时副本运行本地代码，仅检查可信项目</small>`:''}
      ${details?`<details><summary>查看影响 · ${issues.length} 份调查 · ${checks.length} 项检查 · ${rules.length} 条待复核规则</summary>
        ${checks.length>12?'<small>每次最多选择 12 项，已按复发记录和文件重合度排序。</small>':''}
        ${checks.map((t,i)=>`<label><input type="checkbox" data-check-id="${esc(t.id)}" ${i<12?'checked':''}><span><b>${esc(t.name)}</b> · ${esc(t.origin)} · ${elapsed(t.estimated_seconds)}
        <small>${esc(t.matched_files.join('、'))} · ${t.current_error?'本次未完成':t.current_passed===true?'本次通过':t.reemerged?'上次复发':t.previous_passed==null?'首次运行':t.previous_passed?'上次通过':'上次失败'}</small></span></label>`).join('')}
        ${issues.map(t=>`<div class="tr-a-ref">${link({p:r.project,t:'debug',inv:t.inv_id},t.question,'branch')}
          <small>${reason[t.match]}关联 · ${esc(t.files.join('、'))} · 指纹 ${esc(t.fingerprint)}${t.occurrences>1?' · 同类调查 '+t.occurrences+' 份':''}</small></div>`).join('')}
        ${rules.map(t=>`<div class="tr-a-ref">${esc(t.rule_id)} · ${t.reason==='expired'?'记忆已过期':(t.reason==='modified_since_verified'?'关联文件有改动，请复核规则':'绑定文件已移除或改名')+' · '+esc(t.files.join('、'))}</div>`).join('')}
      </details>`:''}
      ${data.excluded_count?`<small>有 ${data.excluded_count} 份记录缺少可核验的测试或摘要，未纳入执行。可重新导出持续回归。</small>`:''}
      <div class="tr-a-results" role="status" aria-live="polite"></div>
    </div></section>`
}

export function advisorResults(report){
  return `<strong>通过 ${report.passed}/${report.total} · 失败 ${report.failed} · 未完成 ${report.errors}</strong>
    ${report.tests.map(t=>`<div data-outcome="${t.passed==null?'error':t.passed?'pass':'fail'}"><b>${t.reemerged?'回归复发':t.recovered?'已恢复':t.passed==null?'未完成':t.passed?'通过':'失败'}</b>
      <code>${esc(t.name)}</code> ${esc(t.detail)} · ${(t.elapsed_ms/1000).toFixed(2)} 秒</div>`).join('')}`
}

function selectedAdvice(card,row){
  const ids=new Set(Array.from(card.querySelectorAll('[data-check-id]:checked'),n=>n.dataset.checkId))
  return row.advisor_summary.recommended_checks.filter(t=>ids.has(t.id))
}

function source(c,r){
  const git=r.kind==='git'
  const name=r.target.split(/[\\/]/).pop().replace(/\.git$/,'')
  const n=Object.values(r.counts).reduce((a,b)=>a+b,0)
  const status=r.error?'检查失败':r.changed?'有变化':r.skipped?'部分已检查':'未发现变化'
  const {tip,plan}=impact(r,c.project.capabilities)
  return `<article class="tr-source" data-uid="${r.id}">
    <header><span class="tr-logo">${ic(git?'branch':'file',20)}</span><div><h2>${esc(name)}</h2>
    <small>${kinds[r.kind]} · ${git?(r.ref?'指定分支':'默认分支'):r.files+' 个文件'} · ${r.auto?'每 5 分钟检查':'手动检查'}</small></div>
    <b class="${r.error?'tr-err':r.changed?'tr-blue':''}">${status}</b>
    <button class="border" data-action="scan">${ic('history',15)}立即检查</button></header>
    <div class="tr-path">${esc(r.target)}</div>
    ${r.error?`<p role="alert" class="tr-err">${esc(r.error)} 以下为上次成功检查的结果。</p>`:''}
    ${r.skipped?`<p>有 ${r.skipped} 项过大、仅在线或无法纳入。请确认文件已下载到本机。</p>`:''}
    ${r.commit||r.headChanged?`<code>${r.headChanged?esc(head(r.priorBranch,r.previous))+' → ':''}${esc(head(r.branch,r.commit))}</code>`:''}
    ${advisorPanel(r)}
    ${n?`<details ${r.advisor_summary?"":"open"}><summary>${counts(r.counts)}${n>r.changes.length?' · 显示前 200 项':''}</summary>
    <div class="tr-files">${r.changes.map(x=>`<div><span>${change[x.kind]}</span>${esc(x.path)}</div>`).join('')}</div></details>`:''}
    ${r.impacted_rules?.length?`<div class="tr-rules"><strong>命中历史行为记忆（${r.impacted_rules.length} 条）</strong><ul>${r.impacted_rules.map(rule=>`<li><span class="inv-tag">${esc(rule.status||'active')}</span> <code>${esc(rule.rule_id)}</code> ${esc(rule.summary||'')}</li>`).join('')}</ul></div>`:''}
    <div class="tr-advice">${ic('agent',18)}<div>${tip}
    <div class="wb-flex"><button data-action="ask">讨论检查结果 ${ic('right',14)}</button>
    ${!git?'<button class="border" data-action="intake">静态读仓 (L1)</button>':''}
    ${!git?'<button class="border" data-action="trace">隔离试跑 (L2)</button>':''}
    ${!git?'<button class="border" data-action="chaos">混沌打靶</button>':''}
    ${!git?'<button class="border" data-action="snapshots">快照后悔药</button>':''}
    ${!git?'<button class="border" data-action="cigate">CI 门禁预检</button>':''}
    ${plan?link({p:c.p,t:'project',plan},'查看项目实验方案','branch'):''}</div>
    ${plan?'<small>项目实验使用原有样例，无法验证外部目录里的代码。</small>':''}</div></div>
    <div class="tr-intake"></div>
    <div class="tr-trace"></div>
    <div class="tr-chaos"></div>
    <div class="tr-snaps"></div>
    <div class="tr-cigate"></div>
    <div class="tr-dialog"></div>
    <small>比较基准 ${time(r.baseline)}　最近成功 ${time(r.checked)}</small>
    ${r.history.length?`<details><summary>已确认的变化 · ${r.history.length}</summary>${r.history.slice().reverse().map(h=>`<p>${time(h.time)}　${git?esc(head('',h.before)+' → '+head('',h.after)):counts(h.counts)}</p>`).join('')}</details>`:''}
    <footer>${r.changed&&!r.error?'<button class="border" data-action="accept">确认并更新基准</button>':''}
      <button data-action="auto">${ic(r.auto?'pause':'play',14)}${r.auto?'暂停自动检查':'开启每 5 分钟检查'}</button>
      <button data-action="remove">移除追踪</button></footer>
    <div class="tr-confirm"></div><div role="status" class="tr-state"></div></article>`
}
export async function mountTracking(c){
  const page=c.main, stand=c.project.standalone
  const api=(action,fields={})=>c.post('tracking',{action,project:c.p,...fields})
  page.innerHTML=`<div class="wb-page tr-page"><div class="wb-line"><h1>${stand?esc(c.project.title):'文件与仓库追踪'}</h1>
    ${stand?'':link({p:c.p,t:'project'},'返回项目','back')}</div>
    <p>添加来源时记录当前版本。以后每次检查，都与上次确认的版本比较。</p>
    <details class="tr-add"><summary>${ic('plus',17)}添加追踪来源</summary>
      <form><div class="tr-row"><label>归属项目<select name="scope"><option value="current">${esc(c.project.title)}</option><option value="new">新建独立项目</option></select></label>
      <label hidden>新项目名称<input name="title" maxlength="48" placeholder="例如，数据分析工具"></label></div>
      <div class="tr-types">${Object.entries(kinds).map(([k,l])=>`<label><input type="radio" name="kind" value="${k}" ${k==='local'?'checked':''}>${l}</label>`).join('')}</div>
      <div class="tr-row"><label><span data-label></span><input name="target" required maxlength="1024" autocomplete="off"></label>
      <button type="button" class="border tr-pick" hidden>${ic('file',16)}选择文件夹</button>
      <label hidden>分支（可选）<input name="ref" maxlength="120" placeholder="留空跟随默认分支"></label></div>
      <p data-explain></p><small>工作台输出目录的 tracking.json 仅在本机保存路径、文件指纹、分支提交和最近 10 次确认摘要。默认手动检查，可随时暂停或移除。自动追踪只读取文件。手动运行建议检查会在临时副本执行本地代码。</small>
      <div class="wb-flex"><button type="submit" class="primary">${ic('plus',16)}添加并记录基准</button><span role="status"></span></div>
      </form></details>
    <div class="tr-list">正在读取已保存的来源…</div>
    <p class="tr-note">自动检查仅在工作台服务运行时生效。页面可重新打开查看最新结果。移除追踪会清除本地指纹与确认记录，保留原文件。</p></div>`
  const list=page.querySelector('.tr-list'), add=page.querySelector('.tr-add'), form=add.querySelector('form')
  const field=name=>form.elements.namedItem(name)
  const status=form.querySelector('[role=status]')
  const picker=form.querySelector('.tr-pick')
  picker.onclick=async()=>{
    form.inert=true
    status.textContent='请在系统窗口中选择文件夹，取消可保留原路径。'
    try{
      const {path}=await c.post('folder',{action:'pick'})
      if(path)field('target').value=path
      status.textContent=path?'路径已填入。确认后再记录基准。':'已取消，原路径未变。'
    }catch(ex){status.textContent=ex.message}
    finally{form.inert=false;picker.focus({preventScroll:true})}
  }
  let rows=await api(stand?'preflight':'list')
  if(!page.isConnected)return
  const draw=()=>{list.innerHTML=rows.map(r=>source(c,r)).join('')}
  const sync=()=>{
    const fresh=field('scope').value==='new',type=field('kind').value,git=type==='git'
    field('title').closest('label').hidden=!fresh
    field('title').required=fresh
    field('ref').closest('label').hidden=!git
    picker.hidden=git||!c.index.tracking.picker
    field('target').placeholder=git?'https://github.com/owner/repo.git':'D:\\Projects\\my-agent'
    form.querySelector('[data-label]').textContent=git?'公开仓库 HTTPS 地址':'本机绝对路径'
    form.querySelector('[data-explain]').textContent=git?
      '支持 GitHub、GitLab、Gitee 和 GitCode。添加及每次检查会联网查询分支提交号，不下载代码。私有仓库请追踪本地克隆。':
      (type==='sync'?'选择已同步到本机的云盘目录，请先把文件设为本地可用。':'支持普通目录和本地 Git 工作区。')+
      '按内容比较，忽略隐藏项、常见凭据与构建目录，跳过超过 16 MB 的文件。'
  }
  form.onchange=sync
  form.onsubmit=async e=>{
    e.preventDefault()
    const fresh=field('scope').value==='new',kind=field('kind').value
    const fields={kind,project:fresh?'new':c.p,title:field('title').value.trim(),target:field('target').value.trim(),ref:field('ref').value.trim()}
    form.inert=true
    status.textContent=kind==='git'?'正在查询远程分支…':'正在计算本地文件指纹…'
    try{
      const item=await api('add',fields)
      if(!page.isConnected)return
      c.invalidate()
      if(fresh){location.hash=url({p:item.project,t:'project'});return}
      rows.unshift(item)
      list.insertAdjacentHTML('afterbegin',source(c,item))
      add.open=false
      form.reset();sync()
      status.textContent=''
      c.say('已保存基准，可随时检查变化')
    }catch(ex){status.textContent=ex.message}
    finally{form.inert=false}
  }
  list.onchange=e=>{
    if(!e.target.matches('[data-check-id]'))return
    const card=e.target.closest('[data-uid]')
    const row=rows.find(r=>r.id===card.dataset.uid)
    const selected=selectedAdvice(card,row)
    const run=card.querySelector('[data-action="run-recommended"]')
    run.disabled=!selected.length||selected.length>12
    run.textContent=selected.length>12?'每次最多选 12 项':selected.length?'运行 '+selected.length+' 项检查':'请先选择检查'
    card.querySelector('[data-duration]').textContent=selected.length?elapsed(selected.every(t=>t.estimated_seconds!=null)?selected.reduce((s,t)=>s+t.estimated_seconds,0):null):'未选择'
  }
  list.onclick=async e=>{
    const button=e.target.closest('[data-action]')
    if(!button)return
    const card=button.closest('[data-uid]'),id=card.dataset.uid,i=rows.findIndex(r=>r.id===id),r=rows[i]
    const confirm=card.querySelector('.tr-confirm'),state=card.querySelector('.tr-state')
    const op=button.dataset.action
    if(op==='toggle-advice'){
      const body=card.querySelector('.tr-a-body')
      body.hidden=!body.hidden
      if(body.hidden)collapsedAdvice.add(r.revision)
      else collapsedAdvice.delete(r.revision)
      button.textContent=body.hidden?'展开建议':'暂时收起'
      button.setAttribute('aria-expanded',String(!body.hidden))
      return
    }
    if(op==='run-recommended'){
      const checks=selectedAdvice(card,r).map(t=>t.id)
      const result=card.querySelector('.tr-a-results')
      card.setAttribute('aria-busy','true')
      const buttons=[...card.querySelectorAll('button:not(:disabled),input:not(:disabled)')]
      buttons.forEach(b=>b.disabled=true)
      button.textContent='正在复验…'
      result.textContent='正在临时副本复验 '+checks.length+' 项检查…'
      try{
        const report=await c.post('tracking/run-recommended',{id,project:c.p,revision:r.revision,checks,confirm:true})
        if(!card.isConnected)return
        result.innerHTML=advisorResults(report)
        const old=card.querySelector('.tr-advisor')
        const newest=(await api('list').catch(()=>[])).find(t=>t.id===id)
        if(newest?.revision===r.revision&&newest.advisor_summary?.recommended_checks){
          rows[i]=newest
          const open=old.querySelector('details')?.open
          old.outerHTML=advisorPanel(newest)
          const current=card.querySelector('.tr-advisor')
          if(open&&current.querySelector('details'))current.querySelector('details').open=true
          current.querySelector('.tr-a-results').innerHTML=advisorResults(report)
        }
        const done=card.querySelector('.tr-a-results')
        done.scrollIntoView({block:'nearest'})
        if(!report.failed&&!report.errors)c.say?.('所选检查全部通过')
      }catch(ex){result.textContent=ex.message}
      finally{
        card.removeAttribute('aria-busy')
        buttons.forEach(b=>b.disabled=false)
        button.textContent='运行 '+checks.length+' 项检查'
      }
      return
    }
    if(op==='intake'){
      const box=card.querySelector('.tr-intake')
      if(box.innerHTML){box.innerHTML='';button.textContent='静态读仓 (L1)';return}
      card.inert=true
      state.textContent='正在静态扫描仓库（不执行代码、不读取密钥）…'
      try{
        const {profile,draft_yaml}=await c.post('intake',{id})
        if(!page.isConnected)return
        const cap=profile.capabilities||{}
        const tools=(profile.tools||[]).map(t=>`<li><code>${esc(t.name)}</code> · ${esc(t.effect)}${t.bool_params?.length?' · 布尔开关: '+esc(t.bool_params.join(', ')):''}</li>`).join('')
        const hyps=(profile.static_hypotheses||[]).map(h=>`<li>[${esc(h.severity)}] ${esc(h.summary)} <code>${esc(h.file)}:${esc(h.line)}</code></li>`).join('')
        const drifts=(profile.drift_suspects||[]).map(d=>`<li>[${esc(d.severity||'medium')}] <code>${esc(d.kind)}</code> ${esc(d.summary)} <code>${esc(d.file)}:L${esc(d.line)}</code></li>`).join('')
        const ops=(profile.recommended_operators||[]).map(o=>`<li><code>${esc(o.kind)}</code> · ${esc(o.target)} — ${esc(o.rationale)}</li>`).join('')
        const dbs=Object.entries(profile.sqlite_schemas||{}).map(([f,ts])=>`<li><code>${esc(f)}</code>: ${ts.map(x=>esc(x.table)).join(', ')}</li>`).join('')
        const envs=(profile.env_vars||[]).map(k=>`<code>${esc(k)}</code>`).join(' ')
        box.innerHTML=`<div class="tr-local">
          <p><strong>L1 静态读仓结果</strong> · 分类：<code>${esc(profile.classification)}</code> · 框架：${esc((profile.frameworks||[]).join(', ')||'未识别')} · Python 文件：${esc(profile.python_files?.length||0)}</p>
          ${renderTopologySvg(profile)}
          <p>L2 零改码首跑：${cap.can_l2_zero_edit?'<strong>支持</strong>（入口：'+esc((cap.supported_entries||[]).join(', '))+'）':'<strong>受限</strong>（'+esc(cap.degradation_reason||'需手动适配')+'）'}</p>
          ${tools?`<p>识别工具（${profile.tools.length}）：</p><ul>${tools}</ul>`:'<p>未识别到工具绑定。</p>'}
          ${drifts?`<p>Spec-vs-Code 漂移疑点（${profile.drift_suspects.length}）：</p><ul>${drifts}</ul>`:''}
          ${ops?`<p>推荐反事实算子（${profile.recommended_operators.length}）：</p><ul>${ops}</ul>`:''}
          ${hyps?`<p>静态疑点（${profile.static_hypotheses.length}）：</p><ul>${hyps}</ul>`:''}
          ${dbs?`<p>SQLite 表（只读）：</p><ul>${dbs}</ul>`:''}
          ${envs?`<p>环境变量键名：${envs}</p>`:''}
          <p>提取规则条款：${esc(profile.rules?.length||0)} 条</p>
          <details><summary>agentbisect.yaml 草案（只读，未写入目标目录）</summary><pre>${esc(draft_yaml)}</pre></details>
          <div class="wb-flex tr-intake-cta"><button type="button" class="primary" data-action="intake-to-l3">${ic('branch',15)}带入疑点发起 L3 调查</button><small>将当前静态漂移疑点作为待证假设写入持久化调查单，默认离线模式。</small></div>
        </div>`
        box._intakeProfile=profile
        button.textContent='收起读仓'
        state.textContent=''
      }catch(ex){state.textContent=ex.message}
      finally{card.inert=false}
      return
    }
    if(op==='intake-to-l3'){
      const box=card.querySelector('.tr-intake')
      const profile=box._intakeProfile||{}
      const suspects=profile.drift_suspects||[]
      const ops=profile.recommended_operators||[]
      const initHyps=suspects.length
        ? suspects.slice(0,5).map((s,idx)=>({
            hyp_id:`H${idx+1}`,
            statement:`[${s.kind}] ${s.summary} (${s.file}:L${s.line})`,
            prediction:s.suggested_experiment||`对 ${s.symbol||s.file} 执行 ${s.suggested_operator||'counterfactual'} 对照后输出应暴露差异`,
          }))
        : (profile.static_hypotheses||[]).slice(0,4).map((h,idx)=>({
            hyp_id:`H${idx+1}`,
            statement:`${h.summary} (${h.file}:L${h.line})`,
            prediction:'在隔离副本执行对照实验后复核该静态疑点',
          }))
      const question=suspects.length
        ? `核验 L1 扫出的 ${suspects.length} 条 Spec-vs-Code 漂移疑点（首项：${suspects[0].summary}）`
        : `复核仓库 ${r.target.split(/[\\/]/).pop()} 的静态读仓结果与默认工具参数`
      const entry=(profile.python_files||[]).find(f=>/(?:main|app|agent)\.py$/i.test(f))||profile.python_files?.[0]||''
      card.inert=true
      state.textContent='正在创建带预填假设的 L3 调查单…'
      try{
        const created=await c.post('investigator/start',{
          project:c.p,
          source_id:id,
          question,
          script_rel:entry||undefined,
          mode:'stub',
          run_now:false,
          initial_hypotheses:initHyps,
          intake_brief:{
            classification:profile.classification,
            frameworks:profile.frameworks||[],
            python_files:profile.python_files||[],
            tools:profile.tools||[],
            rules:profile.rules||[],
            drift_suspects:suspects,
            static_hypotheses:profile.static_hypotheses||[],
            recommended_operators:ops,
          },
        })
        const invId=created?.meta?.inv_id
        c.say?.('已带入 L1 疑点并创建 L3 调查单')
        location.hash=url({p:c.p,t:'debug',...(invId?{inv:invId}:{})})
      }catch(ex){state.textContent=ex.message}
      finally{card.inert=false}
      return
    }
    if(op==='trace'){
      const box=card.querySelector('.tr-trace')
      if(box.innerHTML){box.innerHTML='';button.textContent='隔离试跑 (L2)';return}
      const profile=card.querySelector('.tr-intake')?._intakeProfile||{}
      const guessed=(profile.python_files||[]).find(f=>/(?:main|app|agent)\.py$/i.test(f))||profile.python_files?.[0]||'main.py'
      box.innerHTML=`<div class="tr-local">
        <p><strong>L2 零改码隔离试跑（副本执行 · 不修改原目录）</strong></p>
        <form class="tr-trace-form">
          <div class="inv-form-row">
            <label>入口脚本（相对仓库根）<input name="script_rel" value="${esc(guessed)}" required placeholder="例如：main.py 或 app.py"></label>
            <label>脚本参数（可选，空格分隔）<input name="script_args" placeholder="留空直接运行"></label>
          </div>
          <div class="wb-flex">
            <label class="inv-check"><input type="checkbox" name="offline" checked> 默认离线隔离（阻止外部网络）</label>
            ${stubOption()}
            <button type="submit" class="primary">${ic('play',14)}在隔离副本运行</button>
          </div>
        </form>
        <div class="tr-trace-out" role="status"></div>
      </div>`
      button.textContent='收起试跑'
      const tf=box.querySelector('.tr-trace-form')
      const out=box.querySelector('.tr-trace-out')
      tf.onsubmit=async ev=>{
        ev.preventDefault()
        const fd=new FormData(tf)
        const script_rel=String(fd.get('script_rel')||'').trim()
        const rawArgs=String(fd.get('script_args')||'').trim()
        const script_args=rawArgs?rawArgs.split(/\s+/):[]
        const offline=Boolean(tf.elements.offline?.checked)
        tf.inert=true
        out.innerHTML='<p class="inv-note">正在复制隔离工作区并挂载 AgentBisectRail 试跑…</p>'
        try{
          const auto_stub_missing=fd.has('auto_stub_missing')
          const {trace}=await c.post('trace',{source_id:id,script_rel,script_args,offline,auto_stub_missing})
          const fdiff=trace.file_diff||{}
          const sdiff=trace.sqlite_diff||{}
          const changedFiles=[...(fdiff.added||[]).map(x=>'+ '+x),...(fdiff.modified||[]).map(x=>'~ '+x),...(fdiff.removed||[]).map(x=>'- '+x)]
          out.innerHTML=`<p><strong>${trace.returncode===0?'试跑完成':'试跑未通过'}</strong> · <code>run ${esc(String(trace.run_id||'').slice(0,8))}</code> · 退出码 <code>${esc(trace.returncode)}</code> · 耗时 ${esc(trace.elapsed_ms??'-')} ms</p>
            <div class="wb-flex">${environment(trace)}</div>
            <p>文件差分：${changedFiles.length?changedFiles.slice(0,12).map(x=>`<code>${esc(x)}</code>`).join(' '):'无文件变动'} · SQLite 差分：${Object.keys(sdiff).length?Object.keys(sdiff).map(k=>`<code>${esc(k)}</code>`).join(' '):'无'}</p>
            ${trace.stdout_tail?`<details open><summary>标准输出尾部</summary><pre>${esc(trace.stdout_tail)}</pre></details>`:''}
            ${trace.stderr_tail?`<details><summary>标准错误尾部</summary><pre>${esc(trace.stderr_tail)}</pre></details>`:''}
            <button type="button" class="border" data-trace-investigate>用此入口发起离线调查（L3）</button>`
          const investigate=out.querySelector('[data-trace-investigate]')
          if(investigate)investigate.onclick=async()=>{
            investigate.disabled=true
            investigate.textContent='正在离线复跑并生成调查单…'
            try{
              const opened=await c.post('investigator/start',{
                project:c.p,source_id:id,script_rel,script_args,mode:'stub',auto_stub_missing,
                question:`核验 ${script_rel} 的输出与交付结果，检查候选修改能否修复问题。`,
              })
              location.hash=url({p:c.p,t:'debug',inv:opened.meta.inv_id})
            }catch(ex){
              investigate.disabled=false
              investigate.textContent='重新发起离线调查（L3）'
              c.say?.(ex.message)
            }
          }
          c.say?.(trace.returncode===0?'L2 隔离试跑已完成':'试跑未通过，请检查提示与错误输出')
        }catch(ex){out.innerHTML=`<p class="inv-err">${esc(ex.message)}</p>`}
        finally{tf.inert=false}
      }
      return
    }
    if(op==='chaos'){
      const box=card.querySelector('.tr-chaos')
      if(box.innerHTML){box.innerHTML='';button.textContent='混沌打靶';return}
      card.inert=true
      state.textContent='正在隔离副本发射 3 颗混沌故障子弹（原目录零改动）…'
      try{
        const res=await c.post('chaos',{source_id:id})
        if(!page.isConnected)return
        const cards=(res.probes||[]).map(p=>`<div class="chaos-probe is-${esc(p.status)}">
          <div class="wb-flex">${mark(p.status==='resilient'?'pass':p.status==='breached'?'fail':null,p.status==='resilient'?'扛住':p.status==='breached'?'被击穿':'已跳过')}<strong>${esc(p.label)}</strong></div>
          <small>${esc(p.summary)}</small>
        </div>`).join('')
        const breached=(res.probes||[]).filter(p=>p.status==='breached')
        box.innerHTML=`<div class="tr-local">
          <div class="wb-flex"><strong>混沌红队抗压靶牌</strong><span class="chaos-score ${res.breached_count?'is-bad':''}">抗压 ${esc(res.resilient_count)}/${esc(res.total_probes)} · 击穿 ${esc(res.breached_count)}</span><small>真实外发 0 次</small></div>
          <div class="chaos-grid">${cards}</div>
          ${breached.length?`<div class="wb-flex"><button type="button" class="primary" data-chaos-to-l3>${ic('branch',14)}将击穿项带入 L3 调查</button></div>`:''}
        </div>`
        box.querySelector('[data-chaos-to-l3]')?.addEventListener('click',async()=>{
          try{
            const created=await c.post('investigator/start',{
              project:c.p,source_id:id,script_rel:res.script_rel,mode:'stub',run_now:false,
              question:`排查混沌打靶击穿项：${breached.map(b=>b.label).join('、')}`,
              initial_hypotheses:breached.map((b,idx)=>({hyp_id:`C${idx+1}`,statement:`[${b.id}] ${b.summary}`,prediction:'修复后重跑混沌打靶应转为 resilient'})),
            })
            c.say?.('已带入混沌击穿项并创建 L3 调查单')
            location.hash=url({p:c.p,t:'debug',...(created?.meta?.inv_id?{inv:created.meta.inv_id}:{})})
          }catch(ex){state.textContent=ex.message}
        })
        button.textContent='收起打靶'
        state.textContent=''
      }catch(ex){state.textContent=ex.message}
      finally{card.inert=false}
      return
    }
    if(op==='snapshots'){
      const box=card.querySelector('.tr-snaps')
      if(box.innerHTML){box.innerHTML='';button.textContent='快照后悔药';return}
      const paintSnaps=async(msg='')=>{
        const data=await c.get(`tracking/${encodeURIComponent(id)}/snapshots`)
        const snaps=data.snapshots||[]
        box.innerHTML=`<div class="tr-local">
          <div class="wb-flex"><strong>本地文件夹快照与后悔药（保留最近 5 份，自动跳过 .git/.env）</strong>
            <button type="button" class="primary" data-snap-create>${ic('plus',14)}操作前拍快照</button>
          </div>
          ${msg?`<p class="inv-note" role="status">${esc(msg)}</p>`:''}
          ${snaps.length?`<ul class="tr-snap-list">${snaps.map(s=>`<li>
            <div class="tr-snap-meta"><code>${esc(s.snap_id.slice(0,14))}</code><strong>${esc(s.label)}</strong><span>${esc(s.file_count)} 个文件</span></div>
            <div class="wb-flex">
              <button type="button" class="border" data-snap-restore="${esc(s.snap_id)}">还原到此快照</button>
              <button type="button" class="border" data-snap-del="${esc(s.snap_id)}">删除</button>
            </div>
          </li>`).join('')}</ul>`:'<p class="inv-empty">尚未创建快照。让 AI 批量修改目录前先拍一张，改坏随时一键回退。</p>'}
        </div>`
        box.querySelector('[data-snap-create]')?.addEventListener('click',async()=>{
          try{
            await c.post(`tracking/${encodeURIComponent(id)}/snapshots`,{action:'create',label:'操作前手动快照'})
            c.say?.('已拍摄安全快照')
            await paintSnaps('已保存当前目录快照，改坏可随时一键还原。')
          }catch(ex){state.textContent=ex.message}
        })
        box.querySelectorAll('[data-snap-restore]').forEach(rb=>{
          rb.onclick=async()=>{
            const snapId=rb.dataset.snapRestore
            try{
              const {preview}=await c.post(`tracking/${encodeURIComponent(id)}/snapshots`,{action:'preview_restore',snap_id:snapId})
              const ok=await openConfirmModal({
                title:'确认还原本地目录到快照',
                message:`将覆盖恢复 ${(preview.will_restore_modified||[]).length} 个修改文件、补回 ${(preview.will_restore_deleted||[]).length} 个已删文件、清理 ${(preview.will_remove_added||[]).length} 个新增文件。`,
                detail:'安全保证：执行还原前系统会先自动拍一份 auto-pre-restore 备份，可二次反悔；绝不触碰 .git 与 .env。',
                confirmLabel:'确认还原',
                cancelLabel:'取消',
                tone:'warn',
              })
              if(!ok)return
              const out=await c.post(`tracking/${encodeURIComponent(id)}/snapshots`,{action:'restore',snap_id:snapId})
              c.say?.('已还原到所选快照并生成二次备份')
              await paintSnaps(`已还原 ${(out.result?.restored_files||[]).length} 个文件，已备份当前态为 ${String(out.result?.backup_snap_id||'').slice(0,14)}。`)
            }catch(ex){state.textContent=ex.message}
          }
        })
        box.querySelectorAll('[data-snap-del]').forEach(db=>{
          db.onclick=async()=>{
            try{
              await c.post(`tracking/${encodeURIComponent(id)}/snapshots`,{action:'delete',snap_id:db.dataset.snapDel})
              await paintSnaps('已删除快照。')
            }catch(ex){state.textContent=ex.message}
          }
        })
      }
      try{await paintSnaps();button.textContent='收起快照'}
      catch(ex){state.textContent=ex.message}
      return
    }
    if(op==='cigate'){
      const box=card.querySelector('.tr-cigate')
      if(box.innerHTML){box.innerHTML='';button.textContent='CI 门禁预检';return}
      card.inert=true
      state.textContent='正在执行 Fail-Closed CI 门禁预检…'
      try{
        const {report}=await c.post('ci-gate',{id})
        if(!page.isConnected)return
        const v=report.verdict||{}
        const cd=report.contract_diff||null
        const relLabel=v.release==='hold'&&report.checks?.business_regression==='abstained_missing_fact'?'静态检查完成 · 未执行业务回归，暂缓放行':v.release==='allow'?'放行 (allow)':v.release==='block'?'阻断 (block)':'待定 (hold)'
        const cdHtml=cd&&(cd.breaking?.length||cd.behavioral?.length)?`<div class="tr-rules"><strong>契约变更检测：BREAKING ${cd.breaking?.length||0} · BEHAVIORAL ${cd.behavioral?.length||0}</strong><ul>${(cd.breaking||[]).map(x=>`<li>${mark('fail','BREAKING')} ${esc(x.summary)}</li>`).join('')}${(cd.behavioral||[]).map(x=>`<li>${mark(null,'BEHAVIORAL')} ${esc(x.summary)}</li>`).join('')}</ul></div>`:''
        box.innerHTML=`<div class="tr-local">
          <div class="wb-flex"><p><strong>CI 门禁结论：${esc(relLabel)}</strong> · 探针数 <code>${esc(report.executed_probes)}</code> · 漂移疑点 <code>${esc(report.drift_suspects?.length||0)}</code> · 命中规则 <code>${esc(report.impacted_rules?.length||0)}</code></p>
            <button type="button" class="border" data-dl-sarif>${ic('file',14)}下载 SARIF 2.1.0</button>
            <button type="button" class="border" data-dl-md>${ic('copy',14)}下载 PR Markdown</button>
          </div>
          ${cdHtml}
          <div class="wb-flex" style="margin:6px 0">
            <small>一键接入 CI / Git Hook：</small>
            <button type="button" class="border" data-dl-tpl="github">GitHub Actions</button>
            <button type="button" class="border" data-dl-tpl="gitcode">GitCode CI</button>
            <button type="button" class="border" data-dl-tpl="pre-commit">pre-commit 钩子</button>
          </div>
          <details><summary>查看 PR 评论 Markdown</summary><pre>${esc(report.markdown||'')}</pre></details>
        </div>`
        const dlText=(fname,mime,txt)=>{
          const blob=new Blob([txt],{type:mime})
          const href=URL.createObjectURL(blob)
          const a=document.createElement('a')
          a.href=href;a.download=fname;document.body.append(a);a.click();a.remove()
          setTimeout(()=>URL.revokeObjectURL(href),1500)
        }
        box.querySelector('[data-dl-sarif]')?.addEventListener('click',()=>{
          dlText(`${report.repo||'agentbisect'}.sarif.json`,'application/json;charset=utf-8',JSON.stringify(report.sarif||{},null,2))
          c.say?.('已下载 SARIF 2.1.0 报告')
        })
        box.querySelector('[data-dl-md]')?.addEventListener('click',()=>{
          dlText(`${report.repo||'agentbisect'}-pr-gate.md`,'text/markdown;charset=utf-8',report.markdown||'')
          c.say?.('已下载 PR 门禁 Markdown')
        })
        box.querySelectorAll('[data-dl-tpl]').forEach(tb=>{
          tb.onclick=async()=>{
            try{
              const tpl=await c.get(`ci-template?target=${encodeURIComponent(tb.dataset.dlTpl)}`)
              dlText(tpl.filename.split('/').pop(),'text/plain;charset=utf-8',tpl.content||'')
              c.say?.(`已下载 ${tpl.filename}`)
            }catch(ex){state.textContent=ex.message}
          }
        })
        button.textContent='收起门禁'
        state.textContent=''
      }catch(ex){state.textContent=ex.message}
      finally{card.inert=false}
      return
    }
    if(op==='ask'){
      const dialog=card.querySelector('.tr-dialog')
      if(dialog.innerHTML){dialog.innerHTML='';button.textContent='讨论检查结果';return}
      const {summary,tip}=impact(r,c.project.capabilities)
      dialog.innerHTML=`<div class="ag-id"><strong>诊断 Agent</strong><span>本地规则</span></div><div class="tr-local">${esc(summary)}<p>${tip}</p></div>`
      button.textContent='收起讨论'
      conversation(c,dialog,'track/'+id+'/'+r.revision,summary,
        kind=>{location.hash=url({p:c.p,t:'project',plan:kind})},'根据这次检查结果，下一步怎么验证？需要我再提供什么？')
      dialog.scrollIntoView({block:'nearest'})
      return
    }
    if(op==='cancel'){confirm.innerHTML='';return}
    const warnings={remove:'移除后将清除该来源的追踪记录，原文件保留。'+(stand&&rows.length===1?'独立项目也将移除。':''),
      accept:'将这次检查结果设为新基准，当前差异会归零。这不代表已通过验证。',
      auto:'工作台运行时，每 5 分钟'+(r.kind==='git'?'联网查询这个仓库的分支提交。':'在本机重新计算文件指纹。')}
    if(warnings[op]&&!(op==='auto'&&r.auto)&&!button.dataset.confirm){
      confirm.innerHTML=`<p>${warnings[op]}</p><button class="border" data-confirm="yes" data-action="${op}">确认${{accept:'更新',remove:'移除',auto:'开启'}[op]}</button><button data-action="cancel">取消</button>`
      confirm.querySelector('button').focus()
      return
    }
    card.inert=true
    state.textContent=op==='scan'?(r.kind==='git'?'正在查询分支…':'正在比对文件…'):'正在保存…'
    try{
      const result=await api(op,{id,revision:r.revision,enabled:!r.auto})
      if(!page.isConnected)return
      c.invalidate()
      if(op==='remove'){
        rows=rows.filter(x=>x.id!==id)
        card.remove()
        if(!rows.length){
          if(stand){location.hash=url({p:Object.keys(c.index.projects).find(k=>k!==c.p),t:'project'});return}
          add.open=true
        }
      }else{
        rows[rows.indexOf(r)]=result
        card.outerHTML=source(c,result)
      }
      c.say(({scan:result.error?'检查失败，已保留上次结果':result.changed?'发现变化':'检查完成',accept:'基准已更新',auto:result.auto?'已开启自动检查':'已暂停',remove:'追踪已移除'})[op])
    }catch(ex){state.textContent=ex.message}
    finally{card.inert=false}
  }
  add.open=!rows.length
  sync();draw()
  const memPanel=document.createElement('section')
  memPanel.className='tr-mem-panel'
  memPanel.setAttribute('aria-label','跨版本行为记忆')
  page.querySelector('.tr-page')?.append(memPanel)
  async function loadMemoryPanel(){
    try{
      const data=await c.get('memory?include_superseded=1&project='+encodeURIComponent(c.p))
      if(!page.isConnected)return
      const rules=Array.isArray(data?.rules)?data.rules:[]
      const activeCount=rules.filter(x=>(x.status||'active')==='active').length
      const supCount=rules.length-activeCount
      const rowsHtml=rules.length?`<ul class="tr-mem-list">${rules.map(rule=>{
        const isSup=(rule.status||'active')==='superseded'
        return `<li class="${isSup?'is-superseded':''}">
          <div class="wb-flex"><span class="inv-tag ${isSup?'inv-tag-muted':''}">${isSup?'superseded':'active'}</span><code>${esc(rule.rule_id)}</code>${rule.superseded_by?`<small>→ 已被 <code>${esc(rule.superseded_by)}</code> 替代</small>`:''}</div>
          <p class="tr-mem-summary">${esc(rule.summary||'')}</p>
          ${rule.affected_files?.length?`<small>关联文件：${rule.affected_files.map(f=>`<code>${esc(f)}</code>`).join(' ')}</small>`:''}
          <div class="wb-flex">
            ${!isSup?`<button type="button" class="border" data-mem-supersede="${esc(rule.rule_id)}" data-mem-summary="${esc(rule.summary||'')}">用新规矩替代</button>`:''}
            <button type="button" class="border" data-mem-delete="${esc(rule.rule_id)}">删除</button>
          </div>
        </li>`
      }).join('')}</ul>`:'<p class="inv-empty">行为记忆库为空。在「安心模式 · 我的规则本」或「专业模式」新增的规矩会在这里统一生效。</p>'
      memPanel.innerHTML=`<details open><summary>跨版本行为记忆（活跃 ${activeCount} · 已替代 ${supCount}）</summary>
        <p class="tr-mem-hint">与安心模式「我的规则本」共享同一份持久化账本；已修复或替换的旧规矩保留为 <code>superseded</code> 失效边，不再混入新检告警。</p>
        ${rowsHtml}
        <form class="tr-mem-form" hidden>
          <input type="hidden" name="old_rule_id">
          <label>新规矩内容（替代 <code data-old-id></code>）<input name="summary" required maxlength="200" placeholder="输入更新后的规则描述"></label>
          <div class="wb-flex"><button type="submit" class="primary">确认替代并标记失效边</button><button type="button" class="border" data-mem-cancel>取消</button><span role="status" class="tr-mem-status"></span></div>
        </form>
      </details>`
      const formEl=memPanel.querySelector('.tr-mem-form')
      memPanel.querySelectorAll('[data-mem-supersede]').forEach(btn=>{
        btn.onclick=()=>{
          formEl.hidden=false
          formEl.elements.old_rule_id.value=btn.dataset.memSupersede
          formEl.querySelector('[data-old-id]').textContent=btn.dataset.memSupersede
          formEl.elements.summary.value=btn.dataset.memSummary+'（更新版）'
          formEl.elements.summary.focus()
        }
      })
      memPanel.querySelectorAll('[data-mem-delete]').forEach(btn=>{
        btn.onclick=async()=>{
          btn.disabled=true
          try{
            await c.post('memory',{action:'delete',rule_id:btn.dataset.memDelete})
            c.say?.('已删除该条行为记忆')
            await loadMemoryPanel()
          }catch(ex){btn.disabled=false;c.say?.(ex.message)}
        }
      })
      const cancelBtn=memPanel.querySelector('[data-mem-cancel]')
      if(cancelBtn)cancelBtn.onclick=()=>{formEl.hidden=true}
      formEl.onsubmit=async e=>{
        e.preventDefault()
        const st=memPanel.querySelector('.tr-mem-status')
        formEl.inert=true
        st.textContent='正在写入失效边…'
        try{
          await c.post('memory',{
            action:'supersede',
            old_rule_id:formEl.elements.old_rule_id.value,
            summary:formEl.elements.summary.value.trim(),
          })
          c.say?.('已替代旧规矩并记录 superseded 失效边')
          await loadMemoryPanel()
        }catch(ex){st.textContent=ex.message;formEl.inert=false}
      }
    }catch{
      memPanel.innerHTML=''
    }
  }
  loadMemoryPanel()
  // Only read already persisted results. Browsing never initiates a remote scan.
  async function refresh(){
    if(!page.isConnected)return
    try{
      if(!document.hidden&&rows.some(r=>r.auto)){
        const latest=await api('list')
        for(const item of latest){
          const i=rows.findIndex(r=>r.id===item.id)
          const card=list.querySelector('[data-uid="'+item.id+'"]')
          if(!card||i<0||card.inert||card.hasAttribute('aria-busy')||item.attempt<=rows[i].attempt)continue
          if(card.querySelector('.tr-dialog:not(:empty),.tr-confirm:not(:empty)')){
            card.querySelector('.tr-state').textContent='有新的检查结果，结束当前操作后可查看。'
            continue
          }
          rows[i]=item
          card.outerHTML=source(c,item)
        }
      }
    }catch{
      page.querySelector('.tr-note').textContent='暂时无法获取最新检查结果，已保留当前内容。请确认工作台服务仍在运行。'
    }finally{if(page.isConnected)setTimeout(refresh,30000)}
  }
  setTimeout(refresh,30000)
}
