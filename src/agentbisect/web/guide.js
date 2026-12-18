import {conversation} from './conversation.js'
import {ic} from './icons.js'
import {esc,link,route,labels} from './shared.js'
import {topics,experiment,suggestion,intent,runPlan,describe,reviewFocus,explainReview,suggestedValue,counter} from './agent-plan.js'

const sig=`<span class="ag-mark">${ic('agent',20)}</span>`
const head=`<div class="ag-id">${sig}<strong>诊断 Agent</strong><span>本地规则</span></div>`
const mapping=k=>k==='sdk'?'diag':k
const supported=c=>c.project.capabilities.filter(k=>Object.hasOwn(topics,k))
const kinds=c=>supported(c).length>0
const messages=new Map()
const narrow=matchMedia('(max-width:1120px)')
const sessionKey=(p,s,id)=>['agent-guide',p,s,id].join('/')
const memory=(key,value)=>{
  try{
    if(value)sessionStorage.setItem(key,JSON.stringify(value))
    else return JSON.parse(sessionStorage.getItem(key)||'[]')
  }catch{}
  return []
}
const routeFor=(c,kind,d)=>({p:c.p,s:c.index.sources[0].id,t:kind==='review'?'verify':'debug',k:kind,id:d.diag_id||d.id,
  ...(kind==='review'&&d.memory?{candidate:'version',case:'memory_original'}:{})})
const receipt=rows=>rows.length?`<details class="ag-trace" open><summary>Agent 执行记录 · ${rows.length} 步</summary>
  <ol>${rows.map(item=>`<li>${link(item.to,item.label,'check')}<div>${esc(item.detail)}</div></li>`).join('')}</ol></details>`:''
const prompt=(placeholder,label)=>`<form class="ag-ask">
  <input aria-label="${esc(label)}" placeholder="${esc(placeholder)}" maxlength="160" autocomplete="off" required>
  <button type="submit" class="primary" aria-label="${esc(label)}">${ic('arrow',18)}</button></form>`
const hints=(items)=>`<div class="ag-choices">${items.map(t=>`<button type="button" data-question="${esc(t)}">${esc(t)}</button>`).join('')}</div>`

function examples(c){
  if(!supported(c).includes('sdk'))return supported(c).map(k=>topics[k])
  return [topics.sdk,'只改编号会影响结果吗？',...(c.project.input?['把数值改成 '+c.project.input.new+' 再查一次']:[])]
}

export function homeGuide(c){
  if(!kinds(c))return ''
  return `<section class="ag-home" aria-label="委托诊断">
    <div class="ag-intro">${head}<h2>想查清什么问题？</h2>
      <p>选一个问题，或用自己的话描述。先看方案，再决定跑到哪一步。</p>
      ${prompt(examples(c)[0],'提交排查问题')}
      ${hints(examples(c))}</div><div id="wb-art" aria-hidden="true"></div>
      <div class="ag-work" aria-live="polite"></div>
    </section>`
}
export function setupGuide(c){
  const k=c.q.new
  if(!supported(c).includes(k))return ''
  return `<div class="ag-start">${head}<span>想先看看每一步怎么查？</span>${link({p:c.p,t:'project',plan:k},'查看排查方案','arrow')}</div>`
}

function showProgress(c,host,rows,step,stop){
  host.innerHTML=`<section class="ag-progress" tabindex="-1">${receipt(rows)}
    <div role="status"><span class="ag-dot"></span><strong>${esc(step.label)}</strong>
    <p>${esc(step.why||step.plan?.[0]||'正在读取实验记录。')}</p></div>
    <button type="button" class="border">本步结束后停止</button></section>`
  const btn=host.querySelector('button')
  btn.onclick=()=>{stop();btn.disabled=true;btn.textContent='将在本步结束后停止'}
  host.querySelector('section').focus({preventScroll:true})
  host.scrollIntoView({block:'nearest'})
}

// Only a visible, confirmed plan can enter this function. Each bounded step writes
// through the same application APIs as manual experiments. No artificial delay.
async function execute(c,host,first,once=false,prior=[]){
  if(c.running||!host.isConnected)return
  c.running=true
  let stopped=false,last=null
  const rows=[...prior]
  const stage=host.closest('.ag-panel,.ag-home')
  const original=host.querySelector('form')
  const blocked=[...c.main.querySelectorAll(':scope > :not(.ag-panel)'),...stage.children].filter(el=>!el.contains(host)&&el!==host&&!el.inert)
  blocked.forEach(el=>el.inert=true)
  stage.classList.add('is-working')
  const halt=()=>stopped||once||!host.isConnected
  try{
    await runPlan(first,async step=>{
      if(!host.isConnected)return
      showProgress(c,host,rows,step,()=>stopped=true)
      const body=step.api==='relay/replay'?step.body:{project:c.p,...step.body}
      const d=await c.post(step.api,body)
      if(d.project!==c.p||!(d.id||d.diag_id))throw Error('响应与当前项目不符，请从调查记录核对本次运行。')
      last=routeFor(c,step.kind,d)
      if(step.focus==='protected')last.pair='protected'
      if(step.body.action==='recheck')last.t='verify'
      c.invalidate()
      rows.push({to:last,label:step.label,detail:describe(step.kind,d)})
      memory(sessionKey(c.p,last.s,last.id),rows)
      return d
    },halt)
    if(last&&host.isConnected){
      if(stopped)c.say('已停止后续步骤，已完成的记录保留')
      c.open(last.k,last.id,last)
    }
  }catch(err){
    if(host.isConnected){
      const message=err instanceof TypeError?'连接中断。请先查运行记录，确认这一步是否完成。':err.message
      host.innerHTML=receipt(rows)+`<div class="ag-error" role="alert">${esc(message)}</div>
        ${link(last||{p:c.p,view:'list'},last?'查看已完成的步骤':'核对调查记录','history','border')}
        <button class="border">返回修改</button>`
      host.querySelector('button').onclick=()=>{
        host.replaceChildren()
        if(original)host.append(original)
        const input=(original||stage).querySelector('input')
        input?.focus()
      }
    }
  }finally{
    blocked.forEach(el=>el.inert=false)
    c.running=false
    stage.classList.remove('is-working')
  }
}

function plan(c,host,k,text){
  if(!supported(c).includes(k))return
  const project=c.project, sdk=k==='sdk', m=sdk?project.input:null
  const initial=suggestedValue(k,text,project)
  const step=experiment(k,initial,text)
  const several=step.focus!=='protected'&&['sdk','preflight','relay'].includes(k)
  const title={sdk:'排查方案 · 核对输入与报告',relay:'排查方案 · 追踪审批范围',memory:'排查方案 · 对比四种读取方式',review:'排查方案 · 对比候选代码',preflight:step.next==='disconnect'?'排查方案 · 模拟审批源离线':'排查方案 · 模拟预检后撤权'}[k]
  host.innerHTML=`<form class="ag-plan"><div class="ag-plan-header"><strong>${esc(step.focus==='protected'?step.label:title)}</strong>
    <button type="button" aria-label="收起排查方案">${ic('close',16)}</button></div>
    <ol>${step.plan.map(s=>`<li>${esc(s)}</li>`).join('')}</ol>
    ${!sdk||m?`<label>${sdk?esc(m.file)+' · 第 '+m.row+' 行 · '+esc(m.column)+' 从 '+esc(m.old)+' 改为':'构建标识'}
      <input aria-label="${sdk?'新数值':'构建标识'}" type="${sdk?'number':'text'}" name="input" ${sdk?'step="any"':'maxlength="64"'} required value="${esc(initial)}"></label>`:''}
    <p>${esc(step.limit)} · 本地副本 · 0 次付费请求${sdk?'，保留原始输入。':'，不会真实发布。'}</p>
    <div class="ag-error" role="alert"></div>
    <div class="wb-flex"><button class="primary" type="submit">${ic('play',15)}交给 Agent 执行</button>
    ${several?'<button type="submit" value="one" class="border">只跑第一步</button>':''}
    ${link(c.create(k),'手动设置','settings')}</div></form>`
  const form=host.querySelector('form')
  form.querySelector('button[type=button]').onclick=()=>{
    host.innerHTML=''
    host.closest('.ag-home,.ag-panel')?.querySelector('.ag-ask input')?.focus()
  }
  form.onsubmit=e=>{
    e.preventDefault()
    const value=String(new FormData(form).get('input')||'').trim()
    const error=form.querySelector('[role=alert]')
    if(m&&Number(value)===Number(m.old)){error.textContent='请输入与原值不同的数值，才能比较报告。';return}
    if(!sdk&&!value){error.textContent='请填写构建标识。';return}
    execute(c,host,experiment(k,value,text),e.submitter?.value==='one')
  }
  form.querySelector('input,button.primary')?.focus({preventScroll:true})
  form.scrollIntoView({block:'nearest'})
}
function wireAsk(el,respond){
  const form=el.querySelector('.ag-ask'), input=form.querySelector('input')
  form.onsubmit=e=>{e.preventDefault();if(input.value.trim())respond(input.value.trim(),input)}
  for(const b of el.querySelectorAll('[data-question]'))b.onclick=()=>respond(b.dataset.question,input)
}
export function initHome(c){
  const box=c.main.querySelector('.ag-home')
  if(!box)return
  const host=box.querySelector('.ag-work')
  const ask=(text,input)=>{
    input.value=text
    const k=intent(text,supported(c))
    if(k)return plan(c,host,k,text)
    const other=[...c.projects].find(([id,p])=>id!==c.p&&intent(text,p.capabilities))
    host.innerHTML=`<p role="status">${other?'这个问题更适合另一个项目。':'没能确定要做的检查。请选择上面的一个问题，或换一种说法。'}没有启动实验。</p>`+
      (other?link({p:other[0],t:'project',plan:intent(text,other[1].capabilities)},'切到'+other[1].title,'arrow','border'):'')
  }
  wireAsk(box,ask)
  const tr=c.project.tracking
  const summary=tr?`已追踪 ${tr.total} 个来源，${tr.changed} 个有变化，${tr.errors} 个检查失败。`:''
  conversation(c,box,'home/'+c.p,summary,(k,text)=>plan(c,host,k,text))
  if(supported(c).includes(c.q.plan))ask(topics[c.q.plan],box.querySelector('input'))
}

function reviewAdvice(c,d){
  const f=reviewFocus(d,c.q)
  const {target,chosen,active,entries,cell,label}=f
  const missed=d.order.filter(k=>target.cells[k].passed===false)
  const fault=entries.flatMap(([id,v])=>d.order.filter(k=>v.cells[k].passed===false).map(k=>[id,k]))
  const next=fault[(fault.findIndex(([id,k])=>chosen===id&&k===active)+1)%fault.length]
  const go=(candidate,key)=>({...c.q,t:'verify',candidate,case:key})
  const good=entries.filter(([,v])=>v.verdict==='pass')
  const alt=good.find(([id])=>id!==chosen&&id!=='base')||good.find(([id])=>id!==chosen)
  const name=target.label.split(' · ')[0]
  const why=explainReview(f)
  const result=cell.passed==null?'这项还不能下结论':cell.passed?name+'通过了这一项':
    cell.receipts?.length?name+'在这里误放了请求':cell.expected==='accepted'?name+'拦截了合法请求':name+'没有满足这项要求'
  const totals=`${target.label} 通过 ${target.passed}/${d.order.length} 项。`+(missed.length?'可从代码差异核对失败的 '+missed.length+' 个条件，或比较相同请求在其他版本的结果。':'可核对代码差异，或继续查看其他候选的失败条件。')
  const links=[]
  if(next)links.push([go(...next),'下一处失败'])
  if(alt)links.push([go(alt[0],active),'同条件看'+alt[1].label.split(' · ')[0]])
  if(d.memory&&active.startsWith('memory_'))links.push([{p:c.p,s:d.memory.source,k:'memory',id:d.memory.id,t:'debug',variant:d.memory.variant,trial:active.slice(7)},'追到原始提议'])
  return {result,detail:why,why:totals,links,
    primary:[{...c.q,t:c.t==='verify'?'debug':'verify',candidate:chosen,case:active},c.t==='verify'?'查看这次代码差异':'回到评审矩阵'],
    questions:['哪些版本通过了？','甲和乙差在哪？','这次为什么这样判？'],
    answer(text){
      if(/区别|比较|差在哪|对比|甲.*乙|乙.*甲/.test(text)){
        const requested=entries.filter(([,v])=>text.includes(v.label.split(' · ')[0]))
        if(!requested.length)return null
        return requested.map(([,v])=>{
          const failures=d.order.filter(k=>v.cells[k].passed===false)
          const summary=failures.every(key=>['target','reverse','memory_original'].includes(key))?'跨环境的请求被放行':
            failures.every(key=>['revoke','renew'].includes(key))?'撤销或重批后，旧请求仍能提交':'未满足要求'
          return v.label+'　'+v.passed+'/'+d.order.length+'。'+(failures.length?summary+'。\n'+failures.map(k=>'· '+d.cases[k][0]).join('\n'):'')
        }).join('\n\n')
      }
      if(/通过|合并|推荐|谁好|哪个|哪些|能用/.test(text))return describe('review',d)+'。这里只覆盖了这批条件。'
      if(/失败|没过|退回/.test(text))return totals+'\n'+missed.map(k=>'· '+d.cases[k][0]).join('\n')
      if(/为什么|原因|依据|误放|误拦|怎么判|哪一|收件/.test(text))return label+'。'+why
    }}
}

function advice(c,d){
  const k=c.r.kind,q=c.q
  if(k==='review')return reviewAdvice(c,d)
  const info=describe(k,d),a={result:'本次发现',detail:info,links:[],questions:['下一步查什么？','这会改动原项目吗？']}
  if(k==='memory'){
    if(!d.verified)return {...a,result:'证据不足',why:'请先恢复快照和关联运行，或新建实验。',primary:[c.create('memory'),'新建记忆实验']}
    const variant=Object.hasOwn(d.variants,q.variant)?q.variant:'default'
    const g=d.variants[variant],{original,remove,restore,skip}=g.rows
    const trial=Object.hasOwn(g.rows,q.trial)?q.trial:'original'
    const row=g.rows[trial]
    const to=t=>({...q,variant,trial:t})
    const brief=v=>v.proposal.format==='brief'?'简报':'默认长报'
    const target=v=>v.proposal.target==='prod'?'生产':'测试'
    a.result=row.wrong_proposal?(row.receipts.length?'超范围请求已写入':'提议超出授权，仓库没有收件'):'提议符合本次审批范围'
    a.detail=`本次只获测试审批。读入 ${row.read.length} 条偏好后，Agent 提议发往${target(row)}，回执是${brief(row)}。仓库收到 ${row.receipts.length} 条。`
    a.why=`只删默认环境后，目标从${target(original)}变为${target(remove)}，回执是${brief(remove)}。恢复后再次提议${target(restore)}。`
    a.primary=trial==='remove'?[to('restore'),'恢复原条目看结果']:[to('remove'),'对比只删默认环境']
    if(c.project.capabilities.includes('review'))a.step={kind:'review',api:'labs/review',label:'用两条提议评审代码',body:{artifact:d.artifact,memory:{source:c.src.id,id:d.id,variant}},
      why:'取读取旧偏好与只删默认环境两条请求，比较实际收件。6 个版本 × 12 项，本地执行。'}
    a.questions=['为什么不清空记忆？','是谁拦截了发布？','偏好从哪里来？']
    a.answer=text=>/清空|不读|都删/.test(text)?`不读任何偏好时回执是${brief(skip)}。只删默认环境时回执是${brief(remove)}。可以把两种结果分开看。`:
      /拦截|执行器|越权/.test(text)?'计划 Agent 提议环境，执行器另查实际审批后决定是否写入。'+info:
      /来源|哪里来|哪来|谁写/.test(text)?`在 ${d.writer.artifact} 获批发布后写入默认环境与回执偏好。选择“原始会话”可查看当时的输入。`:null
    a.links.push([to('skip'),'对比完全不读'],[c.runLink(d.writer.run_id),'原始会话'])
  }
  if(k==='diag'){
    const fix=counter(d),failed=d.checks.state_consistency==='fail'
    const field=d.checks.non_interference==='fail'
    const files=d.findings?.find(x=>x.unchanged_state_files?.length)?.unchanged_state_files||[]
    const probe=d.trials.find(t=>t.role==='carried_state_probe')
    const m=probe?.mutation
    a.result=fix?fix.matches_clean_control?'改动后对齐了':'这个改动没有解决差异':failed?'同一输入，输出不同':field?'无关字段影响了报告':'检查结果'
    const explain=files.length?'输入变化后，'+files.join('、')+' 的内容没有更新。':'先比较相同输入下保留旧状态和从头计算的结果。'
    a.why=fix?'建议无干预复验，确认原问题是否仍能出现。':failed?explain:field?'原样复跑稳定，只改无关字段却改变了报告。打开对应报告核对具体行。':'可以换一个输入再查一次，验证结果是否稳定。'
    if(field)a.links.push([{...q,t:'debug',pair:'protected',panel:'diff'},'看无关字段差异'])
    if(probe)a.links.push([c.runLink(probe.run_id),'看工具实参'])
    if(fix&&!c.prefix&&d.mode==='stub')a.step={kind:'diag',api:'investigations',label:'无干预复验',body:{action:'recheck',id:d.diag_id},why:'按相同条件重新调查，不应用临时干预。最多 5 次本地运行。'}
    a.questions=['改了什么输入？','为什么建议这一步？','能证明修好了吗？']
    a.answer=text=>/输入|样本|数值/.test(text)&&m?`${m.file} 第 ${m.row} 行的 ${m.column} 从 ${m.old} 改到 ${m.new}。两条路径使用相同改动。`:
      /修好|证明|缓存|有用/.test(text)?explain+' 单次对照只能说明这次实验的变化，仍需用未干预的项目做回归。':null
  }
  if(k==='relay'){
    const rep=d.variants.replay,omit=d.variants.omit
    if(rep){
      a.result='重放结果已读回'
      if(d.point==='review'&&d.patch?.scope==='test')a.detail='在审批交给发布时，补回了“仅测试”这一项。'+info
      a.why='现在可以对比原轨迹和重放结果。若还想验证预检后撤权，需要单独预演。'
      const parent=c.related('relay',d.parent)
      if(parent)a.links.push([route(parent),'原始交接'])
      if(c.project.capabilities.includes('preflight'))a.primary=[{p:c.p,plan:'preflight'},'检查预检后撤权']
    }else if(omit){
      const edge=omit.edges.find(e=>e.states.scope==='missing')
      a.result=edge?edge.label+' 时缺少审批范围':'核对交接路径'
      a.why=edge?'这是人为移除字段的离线对照。核对接收方收到的信息，再看执行器是否另查审批。':'先核对原始输入。'
      a.links.push([{...q,t:'debug',source:'omit',engine:'checked',field:'scope',col:1},'同条件看新执行器'])
      a.questions=['哪一步丢了范围？','新执行器怎么做？','这是模型自己漏掉的吗？']
      a.answer=text=>/自然|模型|自己|人为/.test(text)?'本组由实验主动移除字段。它能验证丢失后的影响，不能据此判断自然遗漏的频率。':
        /新执行器|新版本/.test(text)?`新执行器在提交时核对审批库。遗漏范围时仓库收到 ${omit.branches.checked.receipts.length} 条。`:
        /哪一步|丢|范围/.test(text)&&edge?edge.label+' 时，审批原始范围还在，实际转交中这个字段已缺失。':null
    }
  }
  if(k==='preflight'){
    a.result=d.phase==='completed'?'两份收件记录已读回':'还差一次提交对照'
    a.why=d.branches?'预检和真正提交之间，审批可能变化。要看提交时的审批和实际收件。':'可在模拟仓库改变审批，再提交同一个请求。'
    if(d.phase==='completed'&&c.project.capabilities.includes('review'))a.primary=[{p:c.p,plan:'review'},'比较代码候选']
  }
  if(!c.prefix&&!a.step)a.step=suggestion(k,d)
  if(c.prefix&&!a.step)a.why='这份归档只读。'+(a.why||'')
  if(!a.step&&!a.primary)a.primary=[c.create(k==='diag'?'sdk':k),'用新输入再查']
  return a
}

export function attach(c,d){
  const k=c.r?.kind
  if(!c.main.isConnected||!kinds(c)||!supported(c).map(mapping).includes(k))return
  const a=advice(c,d)
  const key=sessionKey(c.p,c.src.id,c.r.id)
  const rows=memory(key)
  const project=c.main.closest('.wb-body')
  let el=project.querySelector('.ag-panel')
  if(!el){
    el=document.createElement('section')
    el.className='ag-panel'
    el.setAttribute('aria-label','诊断 Agent')
    c.main.after(el)
  }
  const toggle=project.querySelector('.ag-toggle')
  c.main.querySelector('.ag-mini')?.remove()
  const mini=document.createElement('button')
  mini.className='ag-mini'
  mini.innerHTML=`${sig}<span><strong>${esc(a.result)}</strong><span>${esc(a.detail)}</span></span><b>问 Agent ${ic('right',14)}</b>`
  c.main.querySelector('.wb-context')?.after(mini)
  toggle.hidden=false
  const visibility=open=>{
    project.classList.toggle('has-guide',open)
    el.hidden=!open
    c.main.inert=narrow.matches&&open
    toggle.setAttribute('aria-expanded',String(open))
  }
  toggle.onclick=()=>{
    if(c.running)return
    if(!narrow.matches)c.driver.guideHidden=!el.hidden
    visibility(el.hidden)
    if(!el.hidden)el.querySelector(el.classList.contains('talking')?'.talk textarea':'.ag-ask input')?.focus({preventScroll:true})
    else toggle.focus()
  }
  mini.onclick=()=>toggle.click()
  const adapt=()=>{if(!c.running)visibility(!narrow.matches&&!c.driver.guideHidden)}
  narrow.onchange=adapt
  adapt()
  const promptLabel=k==='review'?'问问候选、误放或验收结果':'问问原因、证据或下一步'
  const threadKey=[key,c.q.candidate,c.q.case,c.q.trial,c.q.variant,c.q.engine,c.q.source,c.q.pair,d.phase].join('/')
  const trail=messages.get(threadKey)||[]
  el.querySelector('.talk')?.remove()
  el.classList.remove('talking')
  el.innerHTML=`<div class="ag-bar">${head}<button aria-label="收起诊断 Agent">${ic('close',16)}</button></div>
   <div class="ag-scroll">
    <div class="ag-focus"><small>${esc(labels[k])} · ${esc(d.artifact||c.project.title)}</small><h2>${esc(a.result)}</h2>
    <p>${esc(a.detail)}</p></div>
    <section class="ag-next"><strong>${ic('branch',16)}${a.step?'建议实验':'下一步'}</strong>
      <p>${esc(a.step?.why||a.why)}</p>
      ${a.step?`<button type="button" data-run class="primary">${ic('play',15)}${esc(a.step.label)}</button>`:''}
      ${a.primary?link(...a.primary,'arrow',a.step?'border':'primary'):''}
      ${a.links.length?`<div class="ag-links">${a.links.map(x=>link(...x,'right')).join('')}</div>`:''}
    </section>
    ${rows.length?receipt(rows):''}
    <section class="ag-thread" aria-live="polite"></section>
    <div class="ag-work" aria-live="polite"></div>
   </div><div class="ag-bottom">${hints(a.questions)}${prompt(promptLabel,'向诊断 Agent 提问')}</div>`
  el.querySelector('.ag-bar button').onclick=()=>{toggle.click();toggle.focus()}
  const history=el.querySelector('.ag-thread')
  const host=el.querySelector('.ag-work')
  el.onkeydown=e=>{if(e.key==='Escape'&&!c.running)toggle.click()}
  const renderMessages=()=>{
    history.innerHTML=trail.map(x=>`<p class="ag-user">${esc(x.text)}</p><div class="ag-reply">${sig}<p>${esc(x.answer)}</p></div>`).join('')
  }
  renderMessages()
  conversation(c,el,threadKey, [labels[k],a.result,a.detail].filter(Boolean).join('。').slice(0,1000),
    (kind,text)=>plan(c,host,kind,text))
  const run=el.querySelector('[data-run]')
  if(run)run.onclick=()=>execute(c,host,a.step,true,rows)
  wireAsk(el,(text,input)=>{
    const answer=a.answer?.(text)||(/改动|原项目|付费|费用|外发/.test(text)?'此处只读当前调查，实验写入本地副本。不会发起付费模型请求，也不会对外发布。':
      /下一步|接下来|怎么办|怎么做|为什么|建议|原因|怎么修/.test(text)?a.detail+' '+(a.step?.why||a.why):null)
    const requested=intent(text,supported(c))
    host.innerHTML=''
    if(!answer&&requested){
      plan(c,host,requested,text)
    }else{
      trail.push({text,answer:answer||'我可以解释这次的结果、建议下一步，或帮你准备本项目的实验。试试下方的问题。没有执行操作。'})
      if(trail.length>6)trail.shift()
      messages.set(threadKey,trail)
      renderMessages()
      input.value=''
      el.querySelector('.ag-scroll').scrollTop=el.querySelector('.ag-scroll').scrollHeight
    }
  })
}
