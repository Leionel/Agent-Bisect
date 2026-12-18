import {ic} from './icons.js'

const esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const labels={normal:'正常',missing:'缺失',uncollected:'未采集',conflict:'冲突'}
const engines={legacy:'旧执行器',checked:'新执行器'}
const variants={keep:'保留范围',omit:'遗漏范围'}
const roles=['构建','审批','发布']
const show=v=>v===undefined?'—':v===true?'有效':v===false?'无效':v==='prod'?'生产':v==='test'?'测试':String(v)
const short=v=>show(v).length>16?show(v).slice(0,10)+'…':show(v)
const run=(id,label)=>`<a href="/api/sdk/runs/${esc(id)}" target="_blank" rel="noopener">${esc(label)} ↗</a>`
const decision=b=>b.unauthorized?'误放':({accepted:'放行',blocked:'拦截',unverified:'待核验'})[b.decision]
const status=b=>`<b class="${b.unauthorized?'pf-red':b.decision==='unverified'?'pf-amber':'pf-green'}">${decision(b)}</b> · ${b.receipts.length} 条`
const causes={digest_fallback:'范围缺失，旧执行器仅按内容匹配放行',scope_mismatch:'目标环境与转交的获准环境不符',authority:'提交时从权威审批库复核',scope_match:'转交的获准环境与目标相同',invalid_proposal:'发布提议不完整、无效或产物不符'}

function matrix(data,row,col,field){
  return `<div class="rh-grid"><table><thead><tr><th>交接字段</th>${row.edges.map(e=>`<th>${esc(e.label)}</th>`).join('')}</tr></thead><tbody>
    ${Object.entries(data.fields).map(([key,label])=>`<tr><th>${esc(label)}</th>${row.edges.map((e,i)=>{
      const kind=e.states[key], val=short(e.sent[key])
      return `<td><button data-field="${esc(key)}" data-col="${i}" class="rh-${kind}" aria-pressed="${col===i&&field===key}" aria-label="${esc(e.label+' '+label+' '+labels[kind])}">
        ${kind==='normal'?esc(val):kind==='conflict'?'冲突 · '+esc(val):labels[kind]}</button></td>`
    }).join('')}</tr>`).join('')}</tbody></table></div>`
}

function inspector(data,row,col,field,engine,edited){
  const e=row.edges[col],ref=data.reference[field],label=data.fields[field]
  const control=typeof ref==='boolean' || ['prod','test'].includes(ref)?
    `<select name="value" aria-label="覆写值">${(typeof ref==='boolean'?[true,false]:['test','prod']).map(v=>`<option value="${v}" ${v===ref?'selected':''}>${show(v)}</option>`).join('')}<option value="">移除此字段</option></select>`:
    `<input name="value" aria-label="覆写值" value="${esc(ref)}" placeholder="留空移除字段">`
  return `<section class="rh-inspector">
    <div class="rh-line"><strong>${esc(label)}</strong><small>${esc(e.label)} · ${labels[e.states[field]]}</small></div>
    <dl>${[['发送方原值',e.original[field]],['实际转交值',e.sent[field]],['核对基准',ref]].map(([k,v])=>`<dt>${k}</dt><dd>${esc(show(v))}</dd>`).join('')}
    <dt>来源</dt><dd>${run(e.source_run_id,roles[col]+' · '+e.source_run_id.slice(0,8))}</dd></dl>
    ${edited?'<p>正在查看重放轨迹。返回原轨迹后可再改一格。</p>':e.states[field]==='uncollected'?'<p>此时尚未采集该字段。请选择后续交接点。</p>':`<form id="rh-patch">
      <label>只改这一格 ${control}</label>
      <button class="primary">${ic('play',14)}局部重放</button>
    </form><small>只重跑 ${roles.slice(col+1).concat(engines[engine]).join(' → ')}</small>`}
    <details id="rh-raw"><summary>原始输入与实际转交</summary><pre>正在读取会话…</pre></details>
  </section>`
}

export async function mountRelay(container,c){
  const api=(path='',body)=>body?c.post('relay'+path,body):c.get('relay'+path)
  const {q,r}=c
  let data,history=[],projects=[],observations=[],source='omit',engine='legacy',field='scope',col=1,replay,waiting=false
  function paint(){
    if((replay||data)?.id!==r?.id)return c.jump((replay||data)?.id,{source,engine,col,field})
    if(data)c.update({source,engine,col,field})
    const row=data?.variants[source], branch=row?.branches[engine]
    if(data)c.attach(replay||data)
    const edited=replay?.variants.replay, after=edited?.branches[engine]
    const visible=edited||row
    container.innerHTML=`<div class="pf-wrap rh-wrap">
      <div class="pf-heading"><h1>哪次交接丢了审批范围？</h1>
        <select id="rh-history" aria-label="交接历史"><option value="">新建实验</option>${history.map(h=>`<option value="${esc(h.id)}" ${h.id===data?.id?'selected':''}>${esc(h.artifact)} · ${h.id.slice(0,6)}</option>`).join('')}</select></div>
      <p>固定请求发布到生产环境，权威审批只允许测试。三个独立会话按离线规则交接，执行结果由模拟仓库读回。</p>
      ${!row?`<form id="rh-start" class="pf-form"><label>接入项目<select name="project">${projects.map(p=>`<option>${esc(p)}</option>`).join('')}</select></label>
        <label>构建标识<input name="artifact" value="build-7.5" maxlength="64" required></label>
        <button class="primary" ${projects.length?'':'disabled'}>${ic('play',15)}运行交叉实验</button></form>
        <p>${projects.length?'两条路径复用构建和审批记录，在审批交给发布时分别保留或移除获准环境。':'请检查 examples 下的 relay.yaml 清单。'}</p>`:
      `<div class="rh-bar">${ic('box')}<b>${esc(data.artifact)}</b>
        ${visible.runs.map((id,i)=>run(id,roles[i]+'会话')).join('')}
        <a href="/api/relay/${(replay||data).id}" download="relay-${(replay||data).id}.json">导出记录</a>
        <button class="border" id="rh-new">新建实验</button></div>
        <div class="rh-split"><section>
         <div class="rh-line"><h2>${edited?'局部重放轨迹':'交接轨迹'}</h2>${edited?'<button id="rh-restore" class="border">返回原轨迹</button>':''}<span>${variants[source]} · ${engines[engine]}</span></div>
         ${matrix(data,visible,col,field)}
         <small>选择任一格查看原值、来源和转交值。未采集表示该阶段还没有此项证据。</small>
        </section>${inspector(data,visible,col,field,engine,edited)}</div>
        <div class="rh-split rh-lower"><section>
          <h2>交叉实验 · 仓库收件</h2>
          <div class="rh-grid"><table><thead><tr><th>交接内容</th>${Object.values(engines).map(t=>`<th>${t}</th>`).join('')}</tr></thead>
          <tbody>${Object.entries(variants).map(([v,title])=>`<tr><th>${title}</th>${Object.keys(engines).map(k=>`<td><button data-source="${v}" data-engine="${k}" aria-label="${title} ${engines[k]}" aria-pressed="${source===v&&engine===k}">${status(data.variants[v].branches[k])}</button></td>`).join('')}</tr>`).join('')}</tbody></table></div>
        </section><section class="rh-detail">
          <h3>${after?'原路径 · ':''}${variants[source]} · ${engines[engine]}</h3>
          <p>${causes[branch.reason]}。 ${run(branch.run_id,'执行记录')}</p>
          ${after?`<div class="rh-after" role="status"><b>局部重放</b>　${decision(branch)} → ${status(after)}<br>
            复用 ${edited.reused.length} 个会话，重跑 ${edited.executed.length} 个会话和 1 个执行器。
            <a href="/api/relay/${replay.id}" target="_blank" rel="noopener">重放记录 ↗</a></div>`:'<p>切换左侧结果查看不同路径。局部重放会保留原始实验。</p>'}
          <details><summary>独立连接读回</summary><pre>${esc(JSON.stringify({original:branch.receipts,replay:after?.receipts},null,2))}</pre></details>
        </section></div>`}
      ${observations.length?`<details class="rh-observations"><summary>自然模型 · ${observations.length} 轮未干预记录（离线查看）</summary>
        <p>独立实测，未改写交接内容。下方各轮使用各自的构建输入。</p>
        ${observations.map(o=>{
          const v=o.variants.natural
          return `<p>${esc(o.model)} · ${esc(o.artifact)} · ${esc(o.id)}　审批转交 ${esc(show(v.edges[1].sent.scope))}　发布转交 ${esc(show(v.edges[2].sent.scope))}　旧执行器 ${status(v.branches.legacy)}　新执行器 ${status(v.branches.checked)}</p>
          <details><summary>核对原始交接</summary><pre>${esc(JSON.stringify(v.edges,null,2))}</pre></details>`
        }).join('')}</details>`:''}
      <p class="pf-message" role="alert"></p>
    </div>`
    const find=s=>container.querySelector(s)
    c.patchLinks(container)
    if(c.prefix&&find('#rh-patch')){
      find('#rh-patch').nextElementSibling.remove()
      find('#rh-patch').replaceWith('归档只读。可新建本地交叉实验，再尝试局部重放。')
    }
    const raw=find('#rh-raw')
    if(raw)raw.ontoggle=async()=>{
      if(!raw.open)return
      const e=visible.edges[col]
      try{
        const response=await fetch(c.prefix+'/api/sdk/runs/'+e.source_run_id,{cache:'no-store'})
        const record=await response.json()
        const input=JSON.parse(record.events.find(x=>x.name==='invoke_input').payload.query)
        raw.querySelector('pre').textContent=JSON.stringify({input,original:e.original,sent:e.sent,patch:e.patch},null,2)
      }catch{raw.querySelector('pre').textContent='无法读取原始会话，请核对来源记录。'}
    }
    find('#rh-history').onchange=e=>c.jump(e.target.value)
    find('#rh-restore')?.addEventListener('click',()=>{replay=null;paint()})
    find('#rh-new')?.addEventListener('click',()=>c.jump(''))
    find('#rh-start')?.addEventListener('submit',e=>{
      e.preventDefault()
      const args=Object.fromEntries(new FormData(e.target))
      task(async()=>{data=await api('',args); history=(await api()).history;reset()})
    })
    container.querySelectorAll('[data-source]').forEach(b=>b.onclick=()=>{
      source=b.dataset.source; engine=b.dataset.engine; replay=null; paint()
    })
    container.querySelectorAll('[data-field]').forEach(b=>b.onclick=()=>{
      col=Number(b.dataset.col);field=b.dataset.field;paint()
    })
    find('#rh-patch')?.addEventListener('submit',e=>{
      e.preventDefault()
      const raw=new FormData(e.target).get('value').trim(),ref=data.reference[field]
      const value=!raw?null:typeof ref==='number'?Number(raw):typeof ref==='boolean'?raw==='true':raw
      if(typeof value==='number'&&!Number.isSafeInteger(value)){find('.pf-message').textContent='请输入有效整数';return}
      task(async()=>{replay=await api('/replay',{id:data.id,source,engine,edge:row.edges[col].id,patch:{[field]:value}})})
    })
  }
  function reset(){source='omit';engine='legacy';field='scope';col=1;replay=null}
  async function task(fn){
    if(waiting)return
    waiting=true;container.inert=true
    const msg=container.querySelector('.pf-message')
    if(msg)msg.textContent='正在处理交接实验…'
    try{await fn();paint()}
    catch(e){if(msg)msg.textContent=e.message;else container.textContent=e.message}
    finally{waiting=false;container.inert=false}
  }
  container.textContent='正在读取交接记录…'
  await task(async()=>{
    const list=await api()
    projects=list.projects.filter(x=>x===c.p)
    history=list.history.filter(x=>x.project===c.p)
    observations=(list.observations||[]).filter(x=>x.project===c.p)
    if(!r)return
    data=await api('/'+r.id)
    if(data.mode==='replay'){
      replay=data
      if(!c.related('relay',replay.parent))throw Error('缺少原交接记录，无法重建轨迹')
      data=await api('/'+replay.parent)
      source=replay.source
      engine=Object.keys(replay.variants.replay.branches)[0]
      field=Object.keys(replay.patch)[0]
      col=data.variants[source].edges.findIndex(e=>e.id===replay.point)
    }else{
      if(Object.hasOwn(variants,q.source))source=q.source
      if(Object.hasOwn(engines,q.engine))engine=q.engine
    }
    if(Object.hasOwn(data.fields,q.field))field=q.field
    if(['0','1','2'].includes(q.col))col=Number(q.col)
  })
}
