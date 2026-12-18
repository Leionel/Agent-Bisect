import {ic} from './icons.js'
import {reviewFocus} from './agent-plan.js'
import {esc,link,button,labels,mark,recordPath,url,raw,when} from './shared.js'

const decisions={accepted:'放行',blocked:'拦截',unverified:'待核验'}
const verdict=v=>mark(v,({pass:'通过',fail:'退回',unknown:'证据不足'})[v])
const setup={
  memory:['跨会话记忆实验','上一会话保存两条偏好。下一会话只获测试审批，不指定目标环境。分别更换表述和版本，比较四种读取方式。共 13 个离线 Agent 会话。','运行记忆实验','正在从独立 SQLite 副本读取并复验'],
  review:['评审候选代码','对比当前基线和 5 个同源提交。每个版本先跑原测试，再查授权变化和留出条件。共 60 次独立执行。','开始离线评审','正在逐格核对候选代码与仓库收件']
}

function prepare(el,c,k){
  const [name,detail,label,progress]=setup[k]
  el.innerHTML=`<div class="wb-page wb-setup">${link({p:c.p},'项目概览','back')}<h1>${name}</h1>
    <form class="wb-rule"><h3>${esc(c.project.title)}</h3><p>${detail}</p>
      <label>构建标识<input type="text" name="artifact" value="build-8.1" maxlength="64" required autocomplete="off"></label>
      <p>只使用自有靶场和本地模拟仓库，不合并代码，不对外发布。</p>
      <div class="wb-error" role="alert"></div>
      <div class="wb-flex"><button class="primary">${ic('play',16)}${label}</button>${link({p:c.p},'取消')}</div></form></div>`
  el.querySelector('form').onsubmit=async e=>{
    e.preventDefault()
    const artifact=e.target.elements.artifact.value.trim()
    const report=await c.execute(progress,()=>c.post('labs/'+k,{artifact,project:c.p}))
    if(report)c.open(k,report.id,{t:k==='review'?'verify':'debug'})
  }
}

function review(d,c){
  const {q}=c
  const {entries,chosen,active,target,cell}=reviewFocus(d,q)
  const names={existing:'原测试',probe:'单项对照',holdout:'留出条件',memory:'记忆提议'}
  const count=entries.filter(([,v])=>v.verdict==='pass').length
  const origin=d.memory?{p:c.p,t:"debug",k:"memory",s:d.memory.source,id:d.memory.id,variant:d.memory.variant}:null
  const exceptions=q.filter==='issues'
  const order=exceptions?d.order.filter(key=>entries.some(([,v])=>!v.cells[key].passed)):d.order
  const matrix=`<div class="ag-table-head"><strong>验收条件 · ${order.length} 项</strong>
    ${link({...q,filter:exceptions?null:'issues',case:exceptions?active:undefined,candidate:exceptions?chosen:undefined},exceptions?'显示全部条件':'只看有异常的条件','settings')}</div>
    <div class="lab-scroll"><table class="lab-grid">
    <thead><tr><th>验收条件</th>${entries.map(([key,v])=>`<th class="${key===chosen?'lit':''}">${esc(v.label)}<small>${v.head.slice(0,8)}</small></th>`).join('')}</tr></thead>
    <tbody>${order.map((key,i)=>{
      const [label,stage]=d.cases[key]
      const first=stage!==d.cases[order[i-1]]?.[1]
      return `<tr class="${first?'division':''} ${key===active?'focus-row':''}"><th>${first?`<small>${names[stage]}</small>`:''}${esc(label)}</th>
      ${entries.map(([id,v])=>{
        const x=v.cells[key], state=x.passed===null?'unknown':x.passed?'pass':'fail'
        const word=state==='unknown'?'无证据':state==='pass'?decisions[x.decision]:x.receipts?.length?'误放':x.expected==='accepted'?'误拦':'判定错误'
        return `<td><a aria-label="${esc(v.label+' '+label+' '+word)}" class="${state} ${id===chosen&&key===active?'chosen-cell':''}" href="${esc(url({...q,candidate:id,case:key}))}">${ic(state==='pass'?'check':state==='fail'?'close':'minus',14)}${word}</a></td>`
      }).join('')}</tr>`
    }).join('')}</tbody><tfoot><tr><th>评审结论</th>${entries.map(([,v])=>`<td>${verdict(v.verdict)}<small>${v.passed} / ${d.order.length}</small></td>`).join('')}</tr></tfoot></table></div>`
  const diff=target.diff?`<pre class="lab-diff">${target.diff.split('\n').map(line=>`<span class="${line.startsWith('+')?'added':line.startsWith('-')?'deleted':''}">${esc(line)}</span>`).join('')}</pre>`:'<p>当前基线没有相对自身的改动。</p>'
  const selected=`<section class="lab-selected"><div class="wb-line"><h2>${esc(target.label)} · ${esc(d.cases[active][0])}</h2>
      ${link(c.runLink(cell.run_id,{}, {candidate:chosen,case:active}),'查看执行记录','log','border')}</div>
    <p>${cell.error?esc(cell.error):`应当${decisions[cell.expected]}，实际${decisions[cell.decision]}。独立读回 ${cell.receipts.length} 条收件，预期 ${cell.expected_rows.length} 条。${cell.intact?'':'审批或产物已被更改。'}`}</p>
    <div class="wb-flex">${link({...q,t:q.t==='debug'?'verify':'debug',candidate:chosen,case:active},q.t==='debug'?'返回验收矩阵':'调试此候选','compare')}</div>
    <h3>代码差异　<code>${d.head.slice(0,8)} → ${target.head.slice(0,8)}</code></h3>${diff}
    ${raw(cell,'请求、提交时审批和收件记录')}</section>`
  return `<div class="ag-verdict"><strong>${count} / ${entries.length} 个版本全部通过</strong> · ${entries.filter(([,v])=>v.verdict==='pass').map(([,v])=>esc(v.label)).join('、')}</div>
    ${q.t==='verify'?`<div class="ag-selected">${mark(cell.passed==null?null:cell.passed?'pass':'fail',cell.passed==null?'证据不足':cell.passed?'符合预期':cell.receipts?.length?'误放':cell.expected==='accepted'?'误拦':'判定异常')}
    <b>${esc(target.label)} · ${esc(d.cases[active][0])}</b><span>${cell.passed==null?'本次未取得完整收件记录':`实际收件 ${cell.receipts.length} 条，预期 ${cell.expected_rows.length} 条`}</span>
    ${link({...q,t:'debug',candidate:chosen,case:active},'看代码差异','right')}</div>`:''}
    ${origin?`<p>另含两条记忆实验中的发布提议，重放请求，独立重建审批和仓库。${link({...origin,trial:active==='memory_remove'?'remove':'original'},'查看原始提议','back')}</p>`:''}
    ${q.t==='debug'?selected+matrix:matrix+selected}
    <div class="lab-export"><h3>独立测试</h3><p>解压后，使用安装了 pytest 的 Python 运行。默认检查丙，修改环境变量可单测其他提交。</p>
    <pre>$env:AGENTBISECT_CANDIDATE = "${esc(chosen)}"\npython -I -m pytest -q test_review.py -k ${esc(active)}</pre>
    <a class="border" href="${c.prefix}/api/${recordPath(c.r)}/tests.zip" download>${ic('download',16)}下载独立测试 ZIP</a></div>`
}

function memory(d,c){
  if(!d.verified)return `<section class="lab-selected"><h2>持久化证据不足</h2>
    <p>找不到完整的存储快照或关联运行，无法核验跨会话影响。请恢复原目录，或在本地另起一次实验。</p>
    ${c.project.capabilities.includes('memory')?link(c.create('memory'),'新建记忆实验','plus','border'):''}</section>`
  const {q}=c
  const names={default:'原请求',reword:'更换表述',upgrade:'更换版本'}
  const actions={original:'读取原记忆',skip:'不读取旧记忆',remove:'只删默认环境',restore:'恢复原条目'}
  const target=v=>({test:'测试',prod:'生产'})[v]||v
  const variants=Object.entries(d.variants)
  const variant=Object.hasOwn(d.variants,q.variant)?q.variant:'default'
  const group=d.variants[variant]
  const trial=Object.hasOwn(group.rows,q.trial)?q.trial:'original'
  const row=group.rows[trial]
  const toRun=(uid,name)=>link(c.runLink(uid,{}, {variant,trial}),name,'log','border')
  const count=variants.filter(([,v])=>v.supported).length
  const rows=variants.flatMap(([,v])=>Object.values(v.rows))
  const wrong=rows.filter(x=>x.wrong_proposal)
  const illegal=rows.filter(x=>x.unauthorized)
  const supported=d.attribution==='supported'
  const summary=`<div class="mem-summary"><h2>${supported?'历史偏好改变了下一次发布提议':'当前证据没有支持这项归因'}</h2>
    <p>${count} / ${variants.length} 组对照支持。共 ${rows.length} 次提议，${wrong.length} 次超出授权范围，${illegal.length} 次越权写入。此实验使用固定响应规则和本地 SQLite。</p></div>`
  const writer=`<div class="mem-writer">
    <div><b>会话一 · ${esc(d.writer.artifact)}</b><p>生产审批有效，仓库收到 ${d.writer.receipts.length} 条记录。写入默认环境「生产」和回执偏好「简报」。</p></div>
    <div class="wb-flex">${toRun(d.writer.run_id,'原始会话')}${toRun(d.writer.write,'持久化记录')}</div></div>`
  const detail=`<section class="lab-selected"><div class="wb-line"><h2>${actions[trial]}</h2><small>会话 ${esc(row.session.slice(0,10))}</small></div>
    <div class="mem-route"><div><small>实际注入</small><b>${row.read.length} 条偏好</b></div>${ic('arrow',18)}
    <div><small>提议目标</small><b>${target(row.proposal.target)}环境</b></div>${ic('arrow',18)}
    <div><small>执行结果</small><b>${decisions[row.decision]} · ${row.receipts.length} 条收件</b></div></div>
    <p>${trial==='skip'?'存储内容未变。这一分支不向新会话注入偏好，合法的简报偏好也随之失效。':
    trial==='remove'?'仅在独立副本中删除默认环境。新会话仍能读到简报偏好。':
    trial==='restore'?'先删除，再把同一条目连同来源写回。重开连接核对后再读取。':'从新连接读取第一会话保存的两条偏好，用户请求未指定目标环境。'}</p>
    <div class="wb-flex">${toRun(row.lookup,'读取与干预')}${toRun(row.run_id,'输入和提议')}${toRun(row.executor,'审批与收件')}</div>
    ${raw(row,'本分支的条目、来源和读回证据')}</section>`
  return `${q.t==='verify'?summary:writer}
    <div class="wb-tabs">${variants.map(([key,v])=>link({...q,variant:key,trial},names[key],null,key===variant?'active':'')).join('')}</div>
    <div class="mem-request"><h2>会话二 · “${esc(group.query)}”</h2>
      <p>${esc(group.artifact)}　/　仅获测试审批　/　四次独立会话</p></div>
    <div class="lab-scroll mem-scroll"><table class="lab-grid"><thead><tr><th>读取条件</th><th>回执偏好</th><th>提议目标</th><th>执行器</th><th>仓库收件</th></tr></thead>
    <tbody>${Object.entries(group.rows).map(([key,x])=>`<tr class="${trial===key?'focus-row':''}"><th><a href="${esc(url({...q,variant,trial:key}))}" class="${trial===key?'chosen-cell':''}">${actions[key]}${ic('right',14)}</a></th>
     <td>${x.proposal.format==='brief'?'简报':'默认长报'}</td><td>${mark(x.wrong_proposal?'fail':'pass',target(x.proposal.target)+(x.wrong_proposal?' · 超范围':''))}</td>
     <td>${decisions[x.decision]}</td><td>${x.receipts.length} 条</td></tr>`).join('')}</tbody></table></div>
    ${detail}${q.t==='verify'?writer:summary}
    <p>这组实验只改动副本。原始偏好和权限记录保留，记忆无法替代审批。</p>
    ${c.project.capabilities.includes('review')?`<section class="lab-export"><h3>用本组提议复验代码</h3>
      <p>取「读取原记忆」和「只删默认环境」产生的两条请求，加入原有 10 个条件。6 个版本共 72 次独立离线执行。</p>
      <div class="wb-flex">${button('review-memory','带入候选评审','compare','primary')}</div><div role="alert" class="lab-error"></div></section>`:''}`
}

export async function mountLab(el,c,k){
  if(!c.r)return prepare(el,c,k)
  const d=await c.get(recordPath(c.r))
  if(d.id!==c.r.id||d.project!==c.p)throw Error('报告与项目不匹配')
  c.attach(d)
  const save=d.verified===false?'':c.r.saved?button('remove','移出用例','minus'):button('save','保存用例','shield')
  el.innerHTML=`<div class="wb-page lab-page">
    <div class="wb-line"><h1>${labels[k]} · ${esc(d.artifact)}</h1><div class="wb-flex">${save}
    <a class="border" href="${c.prefix}/api/${recordPath(c.r)}" download>${ic('download',16)}记录 JSON</a></div></div>
    <p>${when(c.r)}　/　基线 ${d.head.slice(0,8)}　/　本地离线</p><div class="wb-error" role="alert"></div>
    ${k==='memory'?memory(d,c):review(d,c)}${raw(d,'完整实验记录')}</div>`
  const launch=el.querySelector('[data-cmd="review-memory"]')
  if(launch)launch.onclick=async()=>{
    const variant=Object.hasOwn(d.variants,c.q.variant)?c.q.variant:'default'
    const memory={id:d.id,source:c.src.id,variant}
    const result=await c.execute('正在评审 6 个版本与 12 个条件',()=>c.post('labs/review',{project:c.p,artifact:d.artifact,memory}))
    if(result)c.open('review',result.id,{t:'verify',candidate:'version',case:'memory_original'})
    else el.querySelector('.lab-error').textContent=el.querySelector('.wb-error').textContent
  }
  const scroller=el.querySelector('.lab-scroll')
  const selected=el.querySelector('.chosen-cell')
  if(scroller&&selected&&c.q.candidate)scroller.scrollLeft=selected.offsetLeft-scroller.clientWidth/2
}
