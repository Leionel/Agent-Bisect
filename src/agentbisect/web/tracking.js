import {ic} from './icons.js'
import {esc,link,url} from './shared.js'
import {conversation} from './conversation.js'
import {intent} from './agent-plan.js'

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
    ${n?`<details open><summary>${counts(r.counts)}${n>r.changes.length?' · 显示前 200 项':''}</summary>
    <div class="tr-files">${r.changes.map(x=>`<div><span>${change[x.kind]}</span>${esc(x.path)}</div>`).join('')}</div></details>`:''}
    ${r.impacted_rules?.length?`<div class="tr-rules"><strong>命中历史行为记忆（${r.impacted_rules.length} 条）</strong><ul>${r.impacted_rules.map(rule=>`<li><span class="inv-tag">${esc(rule.status||'active')}</span> <code>${esc(rule.rule_id)}</code> ${esc(rule.summary||'')}</li>`).join('')}</ul></div>`:''}
    <div class="tr-advice">${ic('agent',18)}<div>${tip}
    <div class="wb-flex"><button data-action="ask">讨论检查结果 ${ic('right',14)}</button>
    ${!git?'<button class="border" data-action="intake">静态读仓 (L1)</button>':''}
    ${!git?'<button class="border" data-action="cigate">CI 门禁预检</button>':''}
    ${plan?link({p:c.p,t:'project',plan},'查看项目实验方案','branch'):''}</div>
    ${plan?'<small>项目实验使用原有样例，无法验证外部目录里的代码。</small>':''}</div></div>
    <div class="tr-intake"></div>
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
      <p data-explain></p><small>工作台输出目录的 tracking.json 仅在本机保存路径、文件指纹、分支提交和最近 10 次确认摘要。默认手动检查，可随时暂停或移除。不会执行仓库代码或自动发送给模型。</small>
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
  let rows=await api('list')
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
  list.onclick=async e=>{
    const button=e.target.closest('[data-action]')
    if(!button)return
    const card=button.closest('[data-uid]'),id=card.dataset.uid,i=rows.findIndex(r=>r.id===id),r=rows[i]
    const confirm=card.querySelector('.tr-confirm'),state=card.querySelector('.tr-state')
    const op=button.dataset.action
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
          <p>L2 零改码首跑：${cap.can_l2_zero_edit?'<strong>支持</strong>（入口：'+esc((cap.supported_entries||[]).join(', '))+'）':'<strong>受限</strong>（'+esc(cap.degradation_reason||'需手动适配')+'）'}</p>
          ${tools?`<p>识别工具（${profile.tools.length}）：</p><ul>${tools}</ul>`:'<p>未识别到工具绑定。</p>'}
          ${drifts?`<p>Spec-vs-Code 漂移疑点（${profile.drift_suspects.length}）：</p><ul>${drifts}</ul>`:''}
          ${ops?`<p>推荐反事实算子（${profile.recommended_operators.length}）：</p><ul>${ops}</ul>`:''}
          ${hyps?`<p>静态疑点（${profile.static_hypotheses.length}）：</p><ul>${hyps}</ul>`:''}
          ${dbs?`<p>SQLite 表（只读）：</p><ul>${dbs}</ul>`:''}
          ${envs?`<p>环境变量键名：${envs}</p>`:''}
          <p>提取规则条款：${esc(profile.rules?.length||0)} 条</p>
          <details><summary>agentbisect.yaml 草案（只读，未写入目标目录）</summary><pre>${esc(draft_yaml)}</pre></details>
        </div>`
        button.textContent='收起读仓'
        state.textContent=''
      }catch(ex){state.textContent=ex.message}
      finally{card.inert=false}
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
        const relLabel=v.release==='allow'?'放行 (allow)':v.release==='block'?'阻断 (block)':'待定 (hold)'
        box.innerHTML=`<div class="tr-local">
          <p><strong>CI 门禁结论：${esc(relLabel)}</strong> · 探针数 <code>${esc(report.executed_probes)}</code> · 漂移疑点 <code>${esc(report.drift_suspects?.length||0)}</code> · 命中规则 <code>${esc(report.impacted_rules?.length||0)}</code></p>
          <details><summary>查看 PR 评论 Markdown</summary><pre>${esc(report.markdown||'')}</pre></details>
        </div>`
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
  // Only read already persisted results. Browsing never initiates a remote scan.
  async function refresh(){
    if(!page.isConnected)return
    try{
      if(!document.hidden&&rows.some(r=>r.auto)){
        const latest=await api('list')
        for(const item of latest){
          const i=rows.findIndex(r=>r.id===item.id)
          const card=list.querySelector('[data-uid="'+item.id+'"]')
          if(!card||i<0||card.inert||item.attempt<=rows[i].attempt)continue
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
