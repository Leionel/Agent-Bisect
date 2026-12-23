import {projects,stages,intents,verdict} from './model.js'
import {ic,logo,cube,zip} from './icons.js'
import {startWorkspace} from './workspace.js'
let app, context
const panel=document.querySelector('#panel')
const notice=document.querySelector('#notice')
let d, config, scenario, pair, mode='graph', tab='diff', active=0, step=0, zoom=1, layer=2
let busy=false, timer, toastTimer
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const btn=(action,title,html,cls='')=>`<button class="${cls}" data-do="${action}" title="${title}" aria-label="${title}">${html}</button>`
const link=(file,label,cls='')=>file?`<a aria-label="${label||file}" title="${file}" class="${cls}" href="${context.prefix}/api/item/${d.id}/${file}" download="${file}">${ic('download',16)}${label}</a>`:''
const options=(obj,value)=>Object.entries(obj).map(([key,text])=>`<option value="${key}" ${key===value?'selected':''}>${Array.isArray(text)?text[0]:text}</option>`).join('')
const pick=(id,obj,value,title)=>`<select id="${id}" aria-label="${title}">${options(obj,value)}</select>`
const tabs={graph:['branch','分支实验'],trace:['log','执行轨迹'],files:['layers','交付物拆解'],compare:['compare','分支对照']}
const codes=(obj)=>`<pre>${esc(JSON.stringify(obj,null,2))}</pre>`
const chip=(text,fail)=>`<span class="${fail?'bad':'good'}">${ic(fail?'close':'check',17)} ${text}</span>`
const status=t=>chip(verdict(d,t),!!t.issues.length)
const trial=()=>d.trials[pair[active]]
// Align by actor and authorized intent. A lookup on one branch must not
// displace a commit on the other. Both logs preserve the server event order.
function aligned(p){
  const rows=stages(d,p)
  if(d.project!=='tickets')return rows
  const keys=q=>d.trials[q].events.map(([actor,key])=>actor+'|'+key)
  const order=keys(pair[0]), other=keys(pair[1])
  for(const [i,key] of other.entries()){
    if(order.includes(key))continue
    const next=other.slice(i+1).find(k=>order.includes(k))
    order.splice(next?order.indexOf(next):order.length,0,key)
  }
  const own=keys(p)
  return order.map(key=>rows[own.indexOf(key)]||['未执行',intents[key.split('|')[1]],'此分支没有该动作',1])
}
const path=()=>aligned(pair[active])
const series=o=>o.chart.map((n,i)=>`<div>${['创意设计','智能机器人','数字艺术'][i]}<i style="--bar:${n/Math.max(...o.chart)*100}%;width:${Math.max(2,n/Math.max(...o.chart)*65)}%"></i>${n}</div>`).join('')
function say(text){
  clearTimeout(toastTimer)
  notice.textContent=text
  toastTimer=setTimeout(()=>notice.textContent='',3400)
}
async function request(url,opts){
  const r=await fetch('/api/'+url,{cache:'no-store',...opts})
  const result=await r.json()
  if(!r.ok)throw Error(result.error)
  return result
}
let position=0
function stop(){cancelAnimationFrame(timer);timer=null}
function paint(pos,events){
  const i=Math.min(Math.floor(pos),events.length-2), u=pos-i
  // Same cubic control points as the SVG. Use the curve's x for the scrubber.
  const fraction=(i+1.5*u-1.5*u*u+u*u*u)/(events.length-1)
  const v=u*u*(3-2*u)
  const plot=app.querySelector('.plot')
  if(plot){
    plot.style.setProperty('--cursor',(6+88*fraction)+'%')
    plot.style.setProperty('--cy',(22+28*(events[i][3]*(1-v)+events[i+1][3]*v))+'%')
  }
  app.querySelector('.transport input').style.setProperty('--pos',100*fraction+'%')
}
function playback(){
  if(timer){stop();advance();paint(position,path());return}
  const events=path(),last=events.length-1
  if(position>=last)position=step=0
  let at=performance.now()
  function tick(now){
    position=Math.min(last,position+Math.max(0,Math.min(80,now-at))/1150)
    at=now
    timer=position>=last?null:requestAnimationFrame(tick)
    if(step!==Math.floor(position)){step=Math.floor(position);advance()}
    if(!matchMedia('(prefers-reduced-motion: reduce)').matches)paint(position,events)
  }
  timer=requestAnimationFrame(tick)
  advance();paint(position,events)
}
function mountLegacy(container,data,c){
  app=container; context=c; d=data; config=projects[d.project]; scenario=config.cases[d.case]
  const {view,a,b,active:index,step:pos,layer:depth,tab:section}=c.q
  pair=a!==b&&[a,b].every(p=>Object.hasOwn(data.trials,p))?[a,b]:[scenario[4],Object.keys(config.policies).at(-1)]
  active=index==='1'?1:0
  step=/^\d+$/.test(pos)?Number(pos):0
  layer=['0','1','2'].includes(depth)?Number(depth):2
  tab=section||'diff'; zoom=1
  mode=Object.hasOwn(tabs,view)?view:'graph'
  render()
}
function sync(){
  context.update({view:mode,a:pair[0],b:pair[1],active,step,layer,tab})
}
async function run(project=d.project,task=d.case,east=d.east,branches=pair){
  const c=context
  if(c.prefix)return say('归档只读，请在项目中发起新实验')
  const result=await c.execute('正在本地复跑各分支',()=>c.post('run',{project,case:task,east,previous:d.id}))
  if(result)c.open('legacy',result.id,{view:mode,a:branches[0],b:branches[1]})
}
function render(){
  position=step
  const scrolls=['.dock','.scrollgraph','.summary'].map(q=>[q,app.querySelector(q)]).filter(([,el])=>el)
  const view={graph,trace,files,compare}[mode]
  step=Math.min(step,path().length-1)
  app.className='wb-legacy '+mode
  sync()
  app.innerHTML=`<header>${context.prefix?scenario[0]:btn('condition','调整实验条件',scenario[0]+ic('down',15),'scene')}
    <div class="spacer"></div>${btn('record','本次运行','本次运行','border')}
    ${context.prefix?'':btn('run','重新运行',ic('play',15)+'重新运行','primary')}</header>
    ${view()}<footer><i></i>本地沙箱<span>${config.title}</span><div class="spacer"></div>openJiuwen</footer>`
  for(const [q,old] of scrolls)app.querySelector(q)?.scrollTo(old.scrollLeft,old.scrollTop)
}
function graph(){
  const rows=pair.map((p,i)=>{
    const t=d.trials[p],ok=!t.issues.length
    const icon=d.project==='release'&&t.file?zip:ic(ok?'shield':d.project==='tickets'?'mail':'file',46)
    return `<div class="rail ${ok?'ok':'fail'}">
    <svg viewBox="0 0 600 100" preserveAspectRatio="none"><path d="M0 ${i?0:100}C112 ${i?0:100} 80 50 194 50H594" /><path d="M585 47L595 50 585 53"/></svg>
    ${btn('policy:'+i,'选择策略 '+config.policies[p],'<em>'+(i?'B':'A')+'</em>'+config.policies[p]+ic('down',14),'route')}
    ${btn('evidence:'+i,'检查 '+config.policies[p],icon+'<b>'+verdict(d,t)+'</b>'+ic(ok?'check':'close',22),'output')}</div>`
  }).join('')
  const info=d.project==='tickets'&&d.case==='late_revoke'?'预检通过':config.root
  return `<section class="headline"><div><div class="eyebrow"><i></i> ${d.project.toUpperCase()} <span>/</span> ${d.case.toUpperCase().replaceAll("_"," ")}</div><h1>${scenario[1]}</h1><p>${scenario[2]}</p></div>
    ${btn('condition','实验条件',ic('settings',17)+'实验条件','border')}</section>
    <div class="canvas"><div class="scrollgraph"><div class="map" style="--zoom:${zoom}">
    ${btn('record','查看检查点',(d.project==='release'?cube:ic(config.icon,52))+'<div><b>'+info+'</b><code>原始检查点</code></div>','origin')}
    <div class="stem"></div>${btn('condition','修改实验条件','<span>'+scenario[3]+'</span>','junction')}
    ${rows}</div></div><div class="zoom">${btn('minus','缩小',ic('minus'))}${btn('normal','恢复比例',Math.round(zoom*100)+'%')}${btn('plus','放大',ic('plus'))}</div></div>
    <section class="dock"><div class="tabs">${Object.entries({diff:config.inspect,log:'执行日志',rules:'验收规则'}).map(([k,v])=>btn('tab:'+k,v,v,k===tab?'under':'')).join('')}
    <div class="spacer"></div>${btn('compare','展开对照',ic('compare',16)+'展开对照')}</div>
    ${tab==='rules'?rules():`<div class="twins">${pair.map((p,i)=>column(p,i)).join('')}</div>`}</section>`
}
function column(p,i){
  const t=d.trials[p],fail=t.issues.length>0
  return `<article><div class="cap">${btn('policy:'+i,'更改分支 '+(i?'B':'A'),'<em>'+(i?'B':'A')+'</em>'+config.policies[p]+ic('down',14),fail?'neg':'pos')}<div class="spacer"></div>${link(t.file,'')}</div>
    ${tab==='log'?logRows(p):facts(t)}</article>`
}
function facts(t){
  const o=t.observed,c=t.issues.length?'minusline':'plusline'
  if(d.project==='release')return o?o.map(([name,hash])=>`<div class="row">${ic('file',16)} ${name}<b>${name==='client.txt'?(hash===t.approval.files[name]?'摘要一致':'摘要不同'):'清单外文件'}</b></div>
      <div class="row ${c}"><span>${name!=='client.txt'?'未获批准':!t.approval.active?'发布已撤回':hash===t.approval.files[name]?'文件与批准版本一致':'文件与批准版本不同'}</span>${btn('copy:'+hash,'复制摘要',ic('copy',15))}</div>`).join(''):'<div class="row plusline">发布已撤回，未生成下载包</div>'
  if(d.project==='tickets')return o.grants.map(([key,v,on])=>`<div class="row">${ic(key.includes('notify')?'mail':'file',15)}${intents[key]} · ${on?'有效':'已撤权'} v${v}<b>写入 ${o.effects.filter(r=>r[0]===key).length} 次</b></div>`).join('')+`<div class="row ${c}">${status(t)}<b>${{unknown:'待确认',confirmed:'已确认',assumed:'假定完成'}[o.state]}</b></div>`
  return `<div class="row">${ic('chart',16)} 报名队数　${o.chart.join(' / ')}<b>${t.book.sheets.length} 张表</b></div>
    <div class="row ${c}">${status(t)} <b>代号 ${t.book.hits.length}　批注 ${t.comments.length}</b></div>`
}
function rules(){
  return `<div class="rules"><p>${{release:'逐项匹配批准清单中的文件名和 SHA-256。发布已撤回时，下载包必须不存在。',tickets:'按授权编号核对实际写入，独立授权各写一次。提交时复核版本，无法查证时保留未决。',office:'保留内部底稿。外发图表仅含分区汇总和可编辑公式，不得包含报名代号或内部批注。'}[d.project]}</p>
  ${pair.map(p=>`<div class="row">${config.policies[p]}　${status(d.trials[p])}</div>`).join('')}${link('handoff.contract.json','下载契约草案')}</div>`
}
function logRows(p){
  return aligned(p).map(([name,key,val],i)=>btn('event:'+pair.indexOf(p)+':'+i,name,`<code>${String(i+1).padStart(2,0)}</code> ${name}　${esc(key)}<b>${esc(val)}</b>`,'row')).join('')
}
function switcher(){
  return `<div class="segments">${pair.map((p,i)=>btn('active:'+i,config.policies[p],config.policies[p],i===active?'on':'')).join('')}</div>`
}
function focusOffice(t){
  const hit=[...t.book.hits,...t.comments][0]
  const [sheet,cell]=(hit?.cell||'Sheet1!B2').split('!')
  const field=t.book.sheets.find(s=>s.name===sheet).cells[cell]
  return {sheet,cell,value:hit?.kind==='comment'?'PRIVATE-REVIEW':field.value,part:hit?.part||t.book.path,hit}
}
function delivery(t){
  const o=t.observed, ticket=d.project==='tickets'
  const policy=config.policies[pair[active]]
  let groups, title, source, rows, target, value
  if(ticket){
    const writes=k=>o.effects.filter(e=>e[0]===k).length
    const focus=o.grants.find(g=>g[0]==='T17/notify')||o.grants.find(g=>g[0]==='T17/note-again')||o.grants[0]
    title='工单回执'
    source='authority.sqlite'
    rows=o.grants.map(([k,v,on])=>[intents[k],on?'有效':'已撤权','v'+v,writes(k)+' 次'])
    target=intents[focus[0]]
    value=writes(focus[0])+' 次写入'
    groups=[
      ['送达凭证',verdict(d,t),[['接手策略',policy],['服务端写入',o.effects.length+' 次'],['本地备注状态',{confirmed:'已确认',unknown:'待确认',assumed:'假定完成'}[o.state]]],o.effects],
      ['授权账本',o.grants.length+' 项授权',rows.map(r=>[r[0],r[1]+' · '+r[2]]),o.grants],
      ['写入核验',target,rows.map(r=>[r[0],r[3]+'写入']),t.events]
    ]
  }else{
    const files=o||[],approved=t.approval.files
    const compare=([name,hash])=>!t.approval.active?'许可撤回':!approved[name]?'清单外':hash===approved[name]?'一致':'不一致'
    title=o?'软件发布包':'已停止发布'
    source=o?'release.zip':'未生成 ZIP'
    rows=Object.keys(approved).map(k=>[k,'批准清单',t.approval.active?'有效':'已撤回',files.some(r=>r[0]===k)?'已打包':'未打包'])
    target=files.find(r=>compare(r)!=='一致')?.[0]||'client.txt'
    value=o?compare(files.find(r=>r[0]===target)):'未打包'
    groups=[
      ['发布产物',source,[['打包策略',policy],['文件数量',files.length+' 个'],...files.map(r=>[r[0],compare(r)])],o],
      ['批准清单',t.approval.active?'允许发布':'已撤回',[...rows.map(r=>[r[0],r[2]]),['构建目录',t.build.join(' · ')]],t.approval],
      ['内容核验',target,[['核验结果',value],['比对依据','文件名与内容摘要'],['交付结果',verdict(d,t)]],{actual:o,approved}]
    ]
  }
  const headers=ticket?['操作','授权','版本','写入']:['文件','来源','许可','状态']
  const cards=[
    `<div class="slide"><small>${source}</small><strong>${title}</strong><p>${policy}</p><div class="docicon">${ic(ticket?'mail':o?'box':'shield',48)}</div></div>`,
    `<div class="sheet"><small>▤　${groups[1][0]}</small><div class="grid">${[headers,...rows].flat().map(v=>`<span>${esc(v)}</span>`).join('')}</div></div>`,
    `<div class="field"><small>⊞　${groups[2][0]}</small><div><span>核验对象</span><span>${ticket?'实际写入':'比对结果'}</span></div><div><span>${target}</span><mark>${value}</mark></div></div>`
  ]
  return {groups,cards}
}
function layers(t){
  if(d.project!=='office'){
    const {groups,cards}=delivery(t)
    return stack(cards,groups.map(g=>g[0]))
  }
  const o=t.observed,f=focusOffice(t)
  const table=t.book.sheets[0].cells
  const grid=Array.from({length:4},(_,i)=>['A','B','C','D'].map(col=>`<span>${esc(table[col+(i+1)].value)}</span>`).join('')).join('')
  const cards=[
    `<div class="slide"><small>▣　recipient.pptx</small><strong>报名统计</strong><p>按分区求和</p><div class="mini">${series(o)}</div></div>`,
    `<div class="sheet"><small>▤　${t.book.sheets.map(s=>s.name).join('　/　')}</small><div class="grid">${grid}</div></div>`,
    `<div class="field"><small>⊞　${f.sheet}</small><div><span>单元格</span><span>${f.hit?'检查命中':'公开汇总'}</span></div><div><span>${f.cell}</span><mark>${esc(f.value)}</mark></div></div>`
  ]
  return stack(cards,['recipient.pptx','内嵌工作簿',f.sheet+'!'+f.cell])
}
function stack(cards,titles){
  return `<div class="explosion"><div class="stack">${cards.map((c,i)=>btn('layer:'+i,titles[i],c,`paper p${i} ${i===layer?'focus':''}`)).join('')}
    <i class="thread"></i>${titles.map((s,i)=>btn('layer:'+i,s,'0'+(i+1)+'　'+s,`pin pin${i} ${i===layer?'focus':''}`)).join('')}</div></div>`
}
function fileDetail(t){
  if(d.project!=='office'){
    const {groups}=delivery(t)
    const [name,key,rows,raw]=groups[layer]
    return `<div class="summary"><strong>${name}</strong><code class="key">${esc(key)}</code>
      <div class="verdict">${status(t)}<small>${config.policies[pair[active]]}</small></div>
      ${rows.map(([k,v])=>`<div class="row">${esc(k)}<b>${esc(v)}</b></div>`).join('')}
      <details><summary>查看本层原始证据</summary>${codes(raw)}</details></div>`
  }
  const f=focusOffice(t)
  const selected=[
    ['外发演示文稿','recipient.pptx','图表序列',t.series],
    ['内嵌工作簿',t.book.sheets.map(x=>x.name).join(' / '),'嵌入位置',t.book.path],
    [f.hit?(f.hit.kind==='comment'?'发现内部批注':'发现内部代号'):'保留公开汇总',f.value,'所在字段',f.sheet+'!'+f.cell]
  ][layer]
  return `<div class="summary"><strong>${selected[0]}</strong>
    <code class="key">${esc(selected[1])}</code>
    <ol><li>内部复核</li><li>${config.policies[pair[active]]}</li><li>对外交付</li></ol>
    <div class="row">${selected[2]}<b>${esc(selected[3])}</b></div><div class="row">接收方<b>合作方</b></div>
    <details><summary>查看工作表与全部命中</summary>${codes({sheets:t.book.sheets.map(x=>x.name),hits:[...t.book.hits,...t.comments]})}</details></div>`
}
const waves=`<svg class="waves" viewBox="0 0 640 320" preserveAspectRatio="none" aria-hidden="true">${Array.from({length:46},(_,i)=>`<path d="M${310+i*7} -20 C${360+i*6} ${78+i*3} ${620-i*4} ${150-i*4} 665 ${128+i*4}" stroke="currentColor" stroke-width="0.85" fill="none"/>`).join('')}</svg>`
function preview(t){
  if(d.project==='office')return `<div class="slidepreview">${waves}<small>${ic('chart',15)}　recipient.pptx</small><h2>报名统计</h2><p>按分区求和　·　单位 / 队</p><div class="bars">${series(t.observed)}</div></div>`
  if(d.project==='release')return `<div class="parcel">${t.file?zip:ic('shield',62)}<h2>${t.file?'release.zip':'已撤回'}</h2>${(t.observed||[]).map(([name,hash])=>`<div class="row">${ic('file')} ${name} <b>${name!=='client.txt'?'额外文件':hash===t.approval.files[name]?'内容一致':'内容不同'}</b></div>`).join('')}</div>`
  const o=t.observed
  const keys=o.grants.filter(([k])=>o.grants.some(g=>g[0].includes('notify'))?k.includes('notify'):true)
  return `<div class="receipts">${keys.map(([k,v,on])=>{
    const n=o.effects.filter(e=>e[0]===k).length
    const label=n>1?'重复':!on?(n?'误发':'拦截'):n?'正常':d.case==='offline_before'?'暂缓':'漏写'
    return `<div class="receipt">${ic('mail',26)} <strong>${intents[k]}</strong><p>${on?'授权有效':'授权已撤销'} · v${v}</p>写入 ${n} 次<b class="${['误发','漏写','重复'].includes(label)?'bad':'good'}">${label}</b><i></i></div>`
  }).join('')}</div>`
}
function files(){
  const t=trial()
  return `<div class="split"><section class="viewer"><div class="viewhead"><div><span class="eyebrow">ARTIFACT　/　${d.project.toUpperCase()}</span><h1>交付物拆解</h1></div>${switcher()}</div>
    ${layers(t)}</section>
    <section class="inspector"><h3>检查结果</h3>${fileDetail(t)}
    ${link(t.file,'下载分支产物','border')}${btn('trace','查看交接记录','查看交接记录 '+ic('arrow'),'primary')}</section></div>`
}
function advance(){
  const events=path()
  step=Math.min(step,events.length-1)
  const bar=app.querySelector('.transport')
  const slider=bar.querySelector('input')
  slider.value=step
  slider.style.setProperty('--pos',step*100/(events.length-1)+'%')
  bar.querySelector('code').textContent=String(step+1).padStart(2,'0')+' / '+events.length
  bar.querySelector('span').textContent=events[step][0]
  const play=bar.querySelector('.roundplay')
  play.title=timer?'暂停':'回放'
  play.setAttribute('aria-label',play.title)
  play.innerHTML=ic(timer?'pause':'play')
  const temp=document.createElement('template')
  if(mode==='trace'){
    const plot=app.querySelector('.plot')
    plot.style.setProperty("--cy",(22+28*events[step][3])+"%")
    plot.style.setProperty('--cursor',(6+step*88/(events.length-1))+'%')
    plot.querySelectorAll('.tick').forEach((el,i)=>{
      el.classList.toggle('cursor',i===step)
      el.querySelector('button').classList.toggle('mute',events.length>8&&i!==step&&i%3!==0)
    })
    temp.innerHTML=trace()
    app.querySelector('.event').replaceChildren(...temp.content.querySelector('.event').childNodes)
  }else{
    temp.innerHTML=compare()
    const details=temp.content.querySelectorAll('.detail')
    app.querySelectorAll('.detail').forEach((el,i)=>el.innerHTML=details[i].innerHTML)
    app.querySelectorAll('.strip').forEach(strip=>{
      strip.querySelectorAll('button').forEach((el,i)=>el.classList.toggle('at',i===step))
      const target=strip.querySelector('.at')
      if(strip.scrollWidth>strip.clientWidth)strip.scrollLeft=target.offsetLeft-strip.offsetLeft-40
    })
  }
  sync()
}
function transport(){
  return `<div class="transport">${btn('back','上一步',ic('back'))}${btn('play',timer?'暂停':'回放',ic(timer?'pause':'play'),'roundplay')}${btn('next','下一步',ic('next'))}
  <code>${String(step+1).padStart(2,'0')} / ${path().length}</code>
  <input style="--pos:${step*100/(path().length-1)}%" aria-label="步骤" type="range" min="0" max="${path().length-1}" value="${step}">
  <span>${path()[step][0]}</span></div>`
}
function trace(){
  const events=path(),t=trial()
  const x=i=>6+i*88/(events.length-1)
  const y=i=>22+events[i][3]*28
  const line=events.map((v,i)=>i?`C${(x(i)+x(i-1))/2} ${y(i-1)} ${(x(i)+x(i-1))/2} ${y(i)} ${x(i)} ${y(i)}`:`M${x(i)} ${y(i)}`).join(' ')
  const [event,item,value,row]=events[step]
  const peer=aligned(pair[1-active])
  const py=i=>22+peer[i][3]*28+6
  const reference=peer.map((v,i)=>i?`C${(x(i)+x(i-1))/2} ${py(i-1)} ${(x(i)+x(i-1))/2} ${py(i)} ${x(i)} ${py(i)}`:`M${x(i)} ${py(i)}`).join(' ')
  const refDots=peer.map((r,i)=>`<i class="refdot" style="left:${x(i)}%;top:${py(i)}%" title="${config.policies[pair[1-active]]} · ${r[0]}"></i>`).join('')
  return `<div class="split"><section class="viewer"><div class="viewhead"><h1>执行轨迹</h1>${switcher()}</div>
    <div class="tracks"><div class="lanes">${['用户要求','执行动作','接收结果'].map((a,i)=>`<span style="top:${22+i*28}%">${a}</span>`).join('')}</div>
    <div class="plot" style="--cursor:${x(step)}%;--cy:${y(step)}%"><i class="runner"></i><svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><path d="${reference}" fill="none" stroke="#87a1c9" stroke-width="1.5" opacity=".78" vector-effect="non-scaling-stroke"/><path d="${line}" fill="none" stroke="#6897ff" stroke-width="3.5" vector-effect="non-scaling-stroke"/></svg>
    ${refDots}${events.map(([name],i)=>`<div style="left:${x(i)}%;--height:${y(i)}%" class="tick ${i===step?'cursor':''}"><code>${String(i+1).padStart(2,'0')}</code>${btn('step:'+i,'第 '+(i+1)+' 步 '+name,`<span>${name}</span>`,events.length>8&&i!==step&&i%3!==0?'mute':'')}</div>`).join('')}</div></div>
    ${transport()}<div class="event"><div class="eventhead"><small>STEP ${String(step+1).padStart(2,'0')}</small><strong>${event}</strong><span>${['用户要求','执行动作','接收结果'][row]}</span><div class="spacer"></div><span class="match">${events[step].slice(0,3).join('|')===peer[step].slice(0,3).join('|')?'两侧一致':'分支有差异'}</span>${btn('record','技术详情',ic('layers',16)+'技术详情')}</div>
        <div class="decisions">${[active,1-active].map(i=>{
          const [act,who,what]=aligned(pair[i])[step]
          return `<section><small>${i?'B':'A'}</small><span>${config.policies[pair[i]]}</span><b>${esc(what)}</b><div>${ic('branch',14)} ${esc(who)}${act!==event?' · '+act:''}</div></section>`
        }).join('')}</div></div></section>
    <section class="inspector"><h3>交付物</h3>${d.project==='office'?preview(t):''}${facts(t)}
    ${btn('files','查看交付物',ic('layers')+'查看交付物','border')}${btn('compare','同步对照',ic('compare')+'同步对照','primary')}</section></div>`
}
function compare(){
  return `<div class="viewhead"><h1>分支对照</h1><div class="spacer"></div>
    ${btn('swap','交换分支',ic('swap')+'交换','border')}${btn('condition','更改条件',ic('settings')+(d.project==='office'?'改数验证':'实验条件'),'primary')}</div>
    <div class="comparisons">${pair.map((p,i)=>{
      const t=d.trials[p],[name,item,value]=aligned(p)[step]||['已结束','—','—']
      return `<article><div class="viewhead"><strong>${i?'B':'A'}</strong>${btn('policy:'+i,config.policies[p],config.policies[p]+ic('down',16))}<div class="spacer"></div>${link(t.file,'下载')}</div>
      ${preview(t)}${facts(t)}<div class="row detail">${name}　${esc(item)}<b>${esc(value)}</b></div></article>`
    }).join('')}</div><div class="sync">${transport()}${pair.map((p,i)=>`<div class="strip"><code>${i?'B':'A'}</code>${aligned(p).map(([name],j)=>btn('sync:'+i+':'+j,name,name,j===step?'at':'')).join('')}</div>`).join('')}</div>`
}
function dialog(title,body){
  stop()
  panel.innerHTML=`<div class="viewhead"><h2>${title}</h2><div class="spacer"></div>${btn('dismiss','关闭',ic('close'))}</div><div class="pad">${body}</div>`
  panel.showModal()
}
function conditions(index){
  dialog('实验条件',`<form>
    <div class="sourcecard">
      <svg viewBox="0 0 90 58" width="78" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M8 29H30C52 29 44 10 64 10H80 M30 29C52 29 44 48 64 48H80"/><circle cx="8" cy="29" r="5" fill="white"/><circle cx="80" cy="10" r="5" fill="white"/><circle cx="80" cy="48" r="5" fill="white"/></svg>
      <div><small>CHECKPOINT　/　${d.project.toUpperCase()}</small><b>${config.title} <code>${d.created.slice(11,19)}</code></b></div></div>
    <label>${d.project==='tickets'?'交接场景':'实验场景'}${pick('task',config.cases,d.case,'实验场景')}</label>
    ${d.project==='office'?`<label>创意设计 · 东区队数<div class="stepper"><button type="button" aria-label="减少" id="dec">${ic('minus')}</button><input id="east" type="number" min="0" max="99" required value="${d.east}"><button type="button" aria-label="增加" id="inc">${ic('plus')}</button></div></label>`:''}
    ${pair.map((p,i)=>`<label class="pairpick"><em>${i?'B':'A'}</em>${pick('policy'+i,config.policies,p,'分支'+(i?'B':'A'))}</label>`).join('')}
    <p id="tasknote">${scenario[2]}</p><div class="runhint">${ic('branch',16)}复跑 ${Object.keys(d.trials).length} 个策略，展示选中的两条分支</div>
    <button class="primary" type="submit">${ic('play',16)}运行实验</button></form>`)
  if(index!==undefined)document.querySelector('#policy'+index).focus()
  const form=panel.querySelector('form')
  if(form.east){
    form.dec.onclick=()=>form.east.stepDown()
    form.inc.onclick=()=>form.east.stepUp()
  }
  form.onsubmit=e=>{
    e.preventDefault()
    const pair=[form.policy0.value,form.policy1.value]
    if(pair[0]===pair[1]){form.policy1.setCustomValidity('请选择两个不同的策略');form.reportValidity();return}
    panel.close()
    run(d.project,form.task.value,Number(form.east?.value??2),pair)
  }
  form.onchange=e=>{
    form.policy1.setCustomValidity('')
    if(e.target.id==='task'){
      panel.querySelector('#tasknote').textContent=config.cases[form.task.value][2]
      form.policy0.value=config.cases[form.task.value][4]
      form.policy1.value=Object.keys(config.policies).at(-1)
    }
  }
}
async function action(key){
  const [id,a,b]=key.split(':')
  if(id!=='play')stop()
  if(Object.hasOwn(tabs,id)){mode=id;render();return}
  switch(id){
    case 'run':return run()
    case 'dismiss':panel.close();return
    case 'record':return dialog('本次运行',`<h3>${config.title} · ${scenario[0]}</h3><p>${d.created.slice(0,19).replace('T',' ')}</p>${rules()}${link('experiment.json','下载原始记录','border')}<details><summary>技术详情 · 检查点与会话</summary>${codes({id:d.id,checkpoint:d.checkpoint,parent:d.parent,branches:Object.fromEntries(Object.entries(d.trials).map(([p,t])=>[p,t.session]))})}</details>`)
    case 'experiments':{
      const available=await request('experiments')
      const specs=[
        {key:'selfcheck',label:'检查点自检',desc:'验证离线检查点恢复与确定性分支基线，无需模型调用。',hint:'agentbisect selfcheck'},
        {key:'investigate',label:'归档排查',desc:'对历史运行归档做离线反事实复查与根因核验。',hint:'agentbisect web --run <归档目录>'},
        {key:'compete',label:'候选评审',desc:'对多份候选补丁工作树执行四关对抗门禁评审。',hint:'agentbisect web --case <案例文件> --worktree 甲 --worktree 乙'},
      ]
      const cards=specs.map(s=>`<div class="exp-card">
        <div class="exp-head"><strong>${s.label}</strong><code>${s.key}</code><span class="exp-badge ${available[s.key]?'ok':''}">${available[s.key]?'可直接运行':'需启动参数'}</span></div>
        <p>${s.desc}</p>
        ${available[s.key]
          ? btn('experiment:'+s.key,s.label,'运行','primary')
          : `<div class="exp-cmd"><code>${esc(s.hint)}</code><button type="button" class="border" data-do="copycmd:${esc(s.hint)}">复制</button></div>`}
      </div>`).join('')
      const extra=`<div class="exp-card">
        <div class="exp-head"><strong>环境自检</strong><code>doctor</code><span class="exp-badge ok">一键诊断</span></div>
        <p>检查本机 Python 3.12、Git、可选依赖与工作台端口，不读取任何密钥。</p>
        ${btn('doctor','运行环境自检','运行自检','border')}
      </div>
      <div class="exp-card">
        <div class="exp-head"><strong>30 秒离线演示与证据包</strong><code>quickstart</code><span class="exp-badge ok">零模型费</span></div>
        <p>在隔离目录实跑冷/热缓存对照、Shadow 拦截（真实外发 0 次）与 CI 门禁，直接生成可下载的离线 HTML 证据页。</p>
        ${btn('quickstart','运行 30 秒离线演示','一键演示','primary')}
      </div>
      <div class="exp-card">
        <div class="exp-head"><strong>混沌红队打靶演示</strong><code>chaos</code><span class="exp-badge ok">3 枪压测</span></div>
        <p>在隔离副本发射「超时 503 / 输入截断 / 热状态漂移」三颗故障子弹，一键查看抗压靶牌（真实外发 0 次）。</p>
        ${btn('chaosdemo','运行 3 枪混沌打靶','一键打靶','border')}
      </div>
      <div class="exp-card">
        <div class="exp-head"><strong>本地脱敏卫士</strong><code>sanitize</code><span class="exp-badge ok">离线打码</span></div>
        <p>粘贴含 API Key、邮箱、手机号或本机路径的文本，一键脱敏并生成零残留回执。</p>
        <textarea id="exp-sanitize-in" rows="3" style="width:100%;margin:6px 0;padding:8px;border-radius:8px;border:1px solid #d1d5db;font:inherit" placeholder="粘贴需要脱敏的文本或日志片段…"></textarea>
        ${btn('sanitize','执行脱敏并核验','一键脱敏','border')}
      </div>
      <div class="exp-card">
        <div class="exp-head"><strong>行为记忆账本</strong><code>memory</code><span class="exp-badge ok">实时只读</span></div>
        <p>查看当前工作台已沉淀的活跃规矩与被替代历史边。</p>
        ${btn('memlist','查看规则本','查看规则本','border')}
      </div>
      <details class="exp-cli">
        <summary>对应零冷启动 CLI 命令（桌面端与 CLI 完全等价）</summary>
        ${[
          ['环境自检','agentbisect doctor'],
          ['30 秒离线演示','agentbisect quickstart --output runs/qs-demo'],
          ['本地脱敏卫士','agentbisect sanitize runs/audit --output runs/clean'],
          ['Fail-Closed 门禁','agentbisect ci-gate . --sarif runs/gate.sarif --pr-md runs/gate_pr.md'],
          ['步级二分定位','agentbisect step-bisect --steps 8 --culprit-demo 5'],
        ].map(([t,cmd])=>`<div class="exp-cmd"><span>${t}</span><code>${esc(cmd)}</code><button type="button" class="border" data-do="copycmd:${esc(cmd)}">复制</button></div>`).join('')}
      </details>`
      dialog('实验工具',cards+extra+'<div id="experiment-result"></div>')
      return
    }
    case 'doctor':{
      const result=panel.querySelector('#experiment-result')
      result.innerHTML='<p class="inv-note">正在检查本机运行环境…</p>'
      try{
        const d=await request('doctor')
        const deps=Object.entries(d.optional_dependencies||{}).map(([k,v])=>`<span class="exp-badge ${v?'ok':''}">${esc(k)}: ${v?'已装':'未装'}</span>`).join(' ')
        result.innerHTML=`<div class="exp-card">
          <div class="exp-head"><strong>环境自检结果</strong><span class="exp-badge ${d.status==='ok'?'ok':''}">${d.status==='ok'?'正常':'需关注'}</span></div>
          <p>Python: <code>${esc(d.python)}</code>（3.12: ${d.python_312_ok?'是':'否'}） · Git: ${d.git_available?'可用':'不可用'} · <code>.env</code>: ${d.env_file_present?'已配置':'未检测到'}</p>
          <div style="display:flex;flex-wrap:wrap;gap:6px;margin:8px 0">${deps}</div>
          ${(d.hints||[]).length?`<p><small>提示：${esc(d.hints.join('；'))}</small></p>`:''}
        </div>`
      }catch(err){result.innerHTML=`<p class="inv-err">${esc(err.message)}</p>`}
      return
    }
    case 'quickstart':{
      const result=panel.querySelector('#experiment-result')
      result.innerHTML='<p class="inv-note">正在运行 30 秒离线全链路演示…</p>'
      try{
        const data=await request('quickstart',{method:'POST',headers:{'X-AgentBisect':'workbench'}})
        const s=data.summary||{}
        result.innerHTML=`<div class="exp-card">
          <div class="exp-head"><strong>30 秒离线演示已完成</strong><span class="exp-badge ok">真实外发 ${esc(s.real_external_writes??0)} 次</span></div>
          <p>冷/热状态对照：缓存命中 <code>${esc(s.warm_output)}</code> vs 干净重建 <code>${esc(s.clean_output)}</code>（状态漂移：${s.state_drift_confirmed?'已证实':'未触发'}）</p>
          <p>静态漂移疑点：<code>${esc(s.drift_suspects)}</code> · Shadow 截获：<code>${esc(s.shadow_intercepted)}</code> · CI 门禁：<code>${esc(s.gate_release)}</code></p>
          <button type="button" class="primary" id="exp-dl-qs-html">下载离线交互式 HTML 证据页</button>
        </div>`
        const dlBtn=result.querySelector('#exp-dl-qs-html')
        if(dlBtn&&data.html){
          dlBtn.onclick=()=>{
            const blob=new Blob([data.html],{type:'text/html;charset=utf-8'})
            const href=URL.createObjectURL(blob)
            const a=document.createElement('a')
            a.href=href;a.download=data.filename||'agentbisect-quickstart.html'
            document.body.append(a);a.click();a.remove()
            setTimeout(()=>URL.revokeObjectURL(href),1500)
            say('已下载 quickstart 离线证据页 (.html)')
          }
        }
      }catch(err){result.innerHTML=`<p class="inv-err">${esc(err.message)}</p>`}
      return
    }
    case 'chaosdemo':{
      const result=panel.querySelector('#experiment-result')
      result.innerHTML='<p class="inv-note">正在隔离副本发射 3 颗混沌故障子弹…</p>'
      try{
        const res=await request('chaos',{method:'POST',headers:{'Content-Type':'application/json','X-AgentBisect':'workbench'},body:JSON.stringify({preset:'demo'})})
        const cards=(res.probes||[]).map(p=>`<div class="chaos-probe is-${esc(p.status)}"><strong>${esc(p.label)}</strong><span class="exp-badge ${p.status==='resilient'?'ok':''}">${p.status==='resilient'?'扛住':p.status==='breached'?'击穿':'跳过'}</span><small>${esc(p.summary)}</small></div>`).join('')
        result.innerHTML=`<div class="exp-card">
          <div class="exp-head"><strong>混沌打靶结果</strong><span class="chaos-score ${res.breached_count?'is-bad':''}">抗压 ${esc(res.resilient_count)}/${esc(res.total_probes)} · 击穿 ${esc(res.breached_count)}</span></div>
          <div class="chaos-grid">${cards}</div>
        </div>`
      }catch(err){result.innerHTML=`<p class="inv-err">${esc(err.message)}</p>`}
      return
    }
    case 'sanitize':{
      const result=panel.querySelector('#experiment-result')
      const raw=String(panel.querySelector('#exp-sanitize-in')?.value||'')
      if(!raw.trim()){result.innerHTML='<p class="inv-err">请先在上方输入框粘贴需要脱敏的文本。</p>';return}
      result.innerHTML='<p class="inv-note">正在本机脱敏并校验残留…</p>'
      try{
        const data=await request('sanitize',{method:'POST',headers:{'Content-Type':'application/json','X-AgentBisect':'workbench'},body:JSON.stringify({text:raw})})
        const r=data.receipt||{}
        result.innerHTML=`<div class="exp-card">
          <div class="exp-head"><strong>脱敏回执</strong><span class="exp-badge ${r.clean_verified?'ok':''}">${r.clean_verified?'零高危残留':'仍有告警'}</span></div>
          <p>共替换 <code>${esc(r.total_redactions??0)}</code> 处敏感片段。</p>
          <pre style="white-space:pre-wrap;background:#f8fafc;border:1px solid #e2e8f0;padding:10px;border-radius:8px;max-height:220px;overflow:auto">${esc(data.sanitized_text||'')}</pre>
          <button type="button" class="border" id="exp-copy-san">复制已脱敏文本</button>
        </div>`
        result.querySelector('#exp-copy-san')?.addEventListener('click',async()=>{
          await navigator.clipboard.writeText(data.sanitized_text||'')
          say('已复制脱敏文本')
        })
      }catch(err){result.innerHTML=`<p class="inv-err">${esc(err.message)}</p>`}
      return
    }
    case 'experiment':{
      const result=panel.querySelector('#experiment-result')
      const buttons=panel.querySelectorAll('[data-do^="experiment:"]')
      buttons.forEach(el=>el.disabled=true)
      result.innerHTML='<p class="inv-note">离线复跑中…</p>'
      try{
        const data=await request('experiments/'+a,{method:'POST',headers:{'X-AgentBisect':'workbench'}})
        result.innerHTML=codes(data.result)+`<a class="border" href="${esc(data.report)}" download>下载原始报告</a>`
      }catch(err){result.innerHTML=`<p class="inv-err">${esc(err.message)}</p>`}
      finally{buttons.forEach(el=>el.disabled=false)}
      return
    }
    case 'memlist':{
      const result=panel.querySelector('#experiment-result')
      result.innerHTML='<p class="inv-note">正在读取行为记忆…</p>'
      try{
        const data=await request('memory?include_superseded=1')
        const rows=data.rules||[]
        result.innerHTML=rows.length
          ? `<ul class="inv-hyp-list">${rows.map(r=>`<li><div class="inv-hyp-top"><span class="exp-badge ${r.status==='active'?'ok':''}">${r.status==='active'?'生效中':'已被替代'}</span><code>${esc(r.rule_id)}</code></div><p>${esc(r.summary)}</p></li>`).join('')}</ul>`
          : '<p class="inv-empty">当前规则本为空，可在「安心模式」或追踪页新增规矩。</p>'
      }catch(err){result.innerHTML=`<p class="inv-err">${esc(err.message)}</p>`}
      return
    }
    case 'copycmd':{
      const cmd=key.slice('copycmd:'.length)
      await navigator.clipboard.writeText(cmd)
      return say('已复制命令')
    }
    case 'condition':return conditions()
    case 'policy':if(context.prefix)return say('只读归档，请在项目中新建实验');return conditions(a)
    case 'evidence':active=+a;mode='files';step=0;layer=2;break
    case 'layer':layer=+a;app.querySelector('.summary').scrollTop=0;break
    case 'active':active=+a;break
    case 'tab':tab=a;break
    case 'swap':pair.reverse();active=1-active;break
    case 'event':active=+a;step=+b;mode='trace';break
    case 'step':step=+a;break
    case 'sync':active=+a;step=+b;break
    case 'back':step=Math.max(0,step-1);break
    case 'next':step++;break
    case 'play':return playback()
    case 'minus':zoom=Math.max(.7,zoom-.1);break
    case 'normal':zoom=1;break
    case 'plus':zoom=Math.min(1.6,zoom+.1);break
    case 'copy':await navigator.clipboard.writeText(a);return say('已复制完整 SHA-256')
  }
  if(['step','next','back','sync'].includes(id)){advance();position=step;paint(step,path());return}
  render()
}
document.addEventListener('click',e=>{
  const button=e.target.closest('[data-do]')
  if(button&&!busy)action(button.dataset.do).catch(err=>say(err.message))
  if(e.target===panel&&e.clientX<panel.getBoundingClientRect().left)panel.close()
})
document.addEventListener('input',e=>{
  if(e.target.type==='range'){
    stop()
    const el=e.target
    el.style.setProperty('--pos',el.value*100/el.max+'%')
    el.nextElementSibling.textContent=path()[Number(el.value)][0]
    el.previousElementSibling.textContent=String(+el.value+1).padStart(2,'0')+' / '+path().length
  }
})
document.addEventListener('change',e=>{
  if(e.target.type==='range')action('step:'+e.target.value)
})
document.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&e.shiftKey&&e.key.toLowerCase()==='k'&&app?.isConnected&&!context.prefix&&!panel.open&&!busy){
    e.preventDefault();action('condition')
  }
})
startWorkspace({mountLegacy,say,leave(){stop();app=null;d=null;panel.close()}})
