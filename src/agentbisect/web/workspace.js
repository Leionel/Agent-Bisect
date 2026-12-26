import {mountTracking,sourceLink} from './tracking.js'
import {homeGuide,initHome,setupGuide,attach} from './guide.js'
import {mountLab} from './labs.js'
import {ic,logo} from './icons.js'
import {projects as samples} from './model.js'
import {mountRelay} from './relay.js'
import {mountPreflight} from './preflight.js'
import {mountSdkView} from './sdk_view.js'
import {mountInvestigatorPanel} from './investigator_panel.js'
import {mountPatchCompetePanel} from './patch_compete_panel.js'
import {mountEvolutionGatePanel} from './evolution_gate_panel.js'
import {mountForensics} from './forensics.js'
import {mountSafeMode} from './safe_mode.js'
import {installCommandPalette,openCommandPalette,openConfirmModal} from './command_palette.js'
import {drawDiagnosis,verify,illustration} from './investigation.js'
import {esc,url,link,button,when,roles,labels,checks,operations,mark,route,recordPath,request} from './shared.js'

const PROMISE='当你的 Agent 做错了一件事，AgentBisect 能找到它为什么做错，验证怎样修好，并让它以后不再犯同样的错。'
const isLabView=view=>['causal','radar','workshop'].includes(view)
const UI_MODE_KEY='ab_ui_mode'
const getUiMode=()=>{try{return localStorage.getItem(UI_MODE_KEY)==='safe'?'safe':'pro'}catch{return 'pro'}}
const setUiMode=m=>{try{localStorage.setItem(UI_MODE_KEY,m)}catch{}}
const root=document.querySelector('#app')
const spaces={project:['layers','项目'],debug:['branch','调试'],verify:['shield','验证']}
const views={graph:['branch','分支实验'],trace:['log','执行轨迹'],files:['layers','交付物拆解'],compare:['compare','分支对照']}
const post=(path,data)=>request('/api/'+path,data)
const projectKey=r=>(r.kind==='legacy'?'sample:':'')+r.project
const phase={approved:'预演通过',revoked:'已撤权',offline:'审批源离线',completed:'已对照'}
const actionName=k=>({memory:'记忆实验',review:'代码评审',sdk:'对照调查',legacy:'分支实验',relay:'交接实验',preflight:'提交前预演'})[k]
const title=r=>{
  if(r.kind==='legacy')return samples[r.project]?.cases[r.case]?.[0]||r.case
  if(r.kind==='run')return roles[r.role]||r.agent_id||'独立运行'
  if(r.kind==='diag')return (operations[r.operation]||'自动调查')+' · '+(r.checks?.state_consistency==='fail'?'报告未同步更新':r.checks?.non_interference==='fail'?'无关字段影响了报告':'检查结果')
  return (r.kind==='relay'&&r.mode==='replay'?'局部重放':labels[r.kind])+' · '+r.artifact
}
function outcome(r){
  if(r.kind==='memory')return mark(null,'查看存取记录')
  if(r.kind==='review')return mark(null,'查看评审')
  if(r.kind==='run')return r.status==='completed'&&!r.error_count?mark('pass','执行完成'):mark(r.status==='failed'||r.error_count?'fail':null,r.status)
  if(r.kind==='diag')return r.intervened?mark('pass','干预后对齐'):Object.values(r.checks||{}).includes('fail')?mark('fail','发现差异'):mark(null,'查看检查')
  if(r.kind==='preflight')return mark(null,phase[r.phase])
  return mark(null,r.mode==='replay'?'已重放':'已对照')
}
function table(c,items){
  return `<div class="wb-table">${items.map(r=>`<a href="${esc(url(route(r,c.t==='verify'?'verify':'debug')))}">
    <i>${ic(({memory:'layers',review:'compare',run:'log',diag:'branch',preflight:'shield',relay:'swap',legacy:'box'})[r.kind])}</i>
    <div><strong>${esc(title(r))}</strong><small>${esc(r.src.label)} · ${r.id.slice(0,8)}</small></div>
    ${outcome(r)}<time>${when(r)}</time>${ic('right',15)}</a>`).join('')}</div>`
}
function oldLink(hash,all){
  const [key,view,a,b,active,step,layer]=hash.split('/')
  const match=all.filter(r=>r.kind==='legacy'&&r.id===key)
  const k={sdk:'diag',preflight:'preflight',relay:'relay'}[view]
  if(k){
    const found=all.filter(r=>r.kind===k&&(!match.length||match.some(x=>x.src===r.src)))
    const projects=new Set(found.map(r=>r.p))
    if(projects.size===1)return {p:found[0].p,t:'project',view:'list',q:match.length===1?match[0].src.label:'',old:k}
    throw Error('旧链接没有保存目标记录。请切换项目并从调查记录中选择。')
  }
  if(match.length!==1)throw Error('这条旧记录不存在或来源不唯一。请从项目中选择。')
  return route(match[0],'debug',{view,a,b,active,step,layer})
}
function context(index){
  const projects=new Map(Object.entries(index.projects))
  for(const [id,s] of Object.entries(samples))projects.set('sample:'+id,{...s,sample:id,capabilities:['legacy']})
  const all=index.sources.flatMap(src=>src.records.map(r=>({...r,p:projectKey(r),src}))).sort((a,b)=>b.time-a.time)
  for(const r of all)if(!projects.has(r.p))projects.set(r.p,{title:r.project,capabilities:[]})
  const hash=location.hash.slice(1)
  const q=hash&&!hash.includes('=')?oldLink(hash,all):Object.fromEntries(new URLSearchParams(hash))
  const p=q.p??projects.keys().next().value, project=projects.get(p)
  if(!project)throw Error('找不到链接中的项目，请确认已挂载对应的目录。')
  const list=all.filter(r=>r.p===p)
  const investigations=list.filter(r=>r.kind!=='run')
  for(const r of list)if(r.kind==='run'){
    const found=investigations.find(x=>x.src===r.src&&(x.roles?.[r.id]||x.baseline_run_id===r.id))
    if(found)r.role=found.roles[r.id]||'baseline'
  }
  const r=list.find(x=>x.src.id===q.s&&x.kind===q.k&&x.id===q.id)
  const t=q.t||'project'
  if(!Object.hasOwn(spaces,t)||((q.s||q.id||q.k)&&!r))throw Error('该记录与项目或来源不匹配，请检查链接及归档目录。')
  const src=r?.src||index.sources[0], prefix=src.prefix
  const get=path=>request(prefix+'/api/'+path)
  const related=(kind,id)=>list.find(x=>x.src===src&&x.kind===kind&&x.id===id)
  // Keep only fields belonging to the selected evidence. A return link can never switch project or source.
  const restoreKeys=['source','engine','col','field','panel','file','pair','candidate','case','variant','trial']
  const previous=Object.fromEntries(restoreKeys.map(key=>[key,q['back_'+key]]))
  const runLink=(id,more={},focus={})=>{
    const owner=r?.kind==='run'?related(q.fk,q.from):r
    const context=r?.kind==='run'?previous:{...q,...focus}
    const back=Object.fromEntries(restoreKeys.map(key=>['back_'+key,context[key]]))
    return {p,t:'debug',s:src.id,k:'run',id,from:owner?.id,fk:owner?.kind,...back,...more}
  }
  const origin=owner=>route(owner,'debug',previous)
  const create=k=>({p,t:'debug',new:k})
  Object.assign(q,{p,t})
  const latest=investigations[0]||list[0]
  return {index,projects,p,project,list,investigations,q,t,r,src,prefix,get,post,related,runLink,origin,create,latest}
}
const projectIcon=(id,obj)=>obj.icon||({'research-analyst':'flask','trip-helper':'map','release-lab':'branch'})[id]||'box'
function projectPicker({p,project,projects}){
  const items=[...projects]
  if(!('showPopover' in HTMLElement.prototype)){
    return `<label class="wb-picker"><select aria-label="切换项目">${items.map(([id,obj])=>`<option value="${esc(id)}" ${id===p?'selected':''}>${esc(obj.title)}</option>`).join('')}</select></label>`
  }
  const group=(title,rows)=>rows.length?`<div role="group" aria-label="${title}">
    <div class="wb-picker-heading" aria-hidden="true">${title}</div>
    ${rows.map(([id,obj])=>`<a role="menuitemradio" tabindex="-1" aria-checked="${id===p}"
      href="${esc(url({p:id,t:'project'}))}" title="${esc(obj.title)}">
      ${ic(projectIcon(id,obj),17)}<span>${esc(obj.title)}</span>${id===p?ic('check',17):''}
    </a>`).join('')}
  </div>`:''
  return `<div class="wb-picker">
    <button type="button" class="wb-picker-trigger" aria-label="切换项目，当前为${esc(project.title)}"
      aria-haspopup="menu" aria-expanded="false" aria-controls="wb-projects" popovertarget="wb-projects">
      ${ic(projectIcon(p,project),19)}<span>${esc(project.title)}</span>${ic('down',16)}
    </button>
    <div id="wb-projects" class="wb-picker-menu" role="menu" aria-label="切换项目" popover="auto">
      ${group('工作区项目',items.filter(([,obj])=>!obj.sample))}
      ${group('示例项目',items.filter(([,obj])=>obj.sample))}
    </div>
  </div>`
}

function bindProjectPicker(picker){
  const fallback=picker.querySelector('select')
  if(fallback){
    fallback.onchange=()=>location.hash=url({p:fallback.value,t:'project'})
    return
  }
  const trigger=picker.querySelector('button')
  const menu=picker.querySelector('[role=menu]')
  const options=[...menu.querySelectorAll('[role=menuitemradio]')]
  const selected=menu.querySelector('[aria-checked=true]')||options[0]
  const position=()=>{
    const box=trigger.getBoundingClientRect()
    const top=box.bottom+8
    menu.style.top=top+'px'
    menu.style.left=Math.max(10,Math.min(box.left,document.documentElement.clientWidth-menu.offsetWidth-10))+'px'
    menu.style.maxHeight=Math.max(0,window.innerHeight-top-12)+'px'
  }
  const close=()=>{
    if(menu.matches(':popover-open'))menu.hidePopover()
  }
  menu.addEventListener('beforetoggle',event=>{
    trigger.setAttribute('aria-expanded',String(event.newState==='open'))
  })
  const observer=new ResizeObserver(position)
  menu.ontoggle=event=>{
    observer.disconnect()
    if(event.newState!=='open')return
    observer.observe(picker.closest('.wb-top'))
    position()
    selected.focus({preventScroll:true})
    selected.scrollIntoView({block:'nearest'})
  }
  trigger.onkeydown=e=>{
    if(['ArrowDown','ArrowUp'].includes(e.key)){
      e.preventDefault()
      menu.showPopover()
    }
  }
  menu.onkeydown=e=>{
    const i=options.indexOf(document.activeElement)
    const n=options.length
    const target={ArrowDown:(i+1)%n,ArrowUp:(i+n-1)%n,Home:0,End:n-1}[e.key]
    if(Number.isInteger(target)){
      e.preventDefault()
      options[target].focus()
    }else if(e.key==='Escape'||e.key==='Tab'){
      if(e.key==='Escape')e.preventDefault()
      close()
      trigger.focus()
    }else if(e.key===' '){
      e.preventDefault()
      options[i]?.click()
    }
  }
  menu.onclick=e=>{
    if(e.target.closest('[role=menuitemradio]'))close()
  }
  picker.onfocusout=e=>{
    if(e.relatedTarget&&!picker.contains(e.relatedTarget))close()
  }
}

function nav(c){
  const {q,p,t,r,project,latest,create,investigations,projects}=c
  const home={p,t:'project'}
  const links={
    project:{...home,...(r?{s:q.s,id:q.id,k:q.k}:{})},
    debug:r?{...q,t:'debug'}:latest?route(latest):{p,t:'debug'},
    verify:r?{...q,t:'verify'}:{p,t:'verify'}}
  if(!r&&q.inv){
    links.debug={p,t:'debug',inv:q.inv}
    links.verify={p,t:'verify',inv:q.inv}
  }
  if(!r&&q.new)links.debug=q
  if(r&&t==='project'){
    links.debug=route(r)
    links.verify=route(r,'verify')
  }
  const item=(params,icon,title,active)=>link(params,title,icon,active&&getUiMode()!=='safe'?'selected':'')
  const titleGroup=t==='verify'?'已保存的用例':'最近调查'
  const group=(t==='verify'?investigations.filter(x=>x.saved):investigations).slice(0,7)
  const tracking=c.index.tracking&&c.index.projects[p]
  const ordinary=(params,icon,title,active)=>item(params,icon,title,active&&!isLabView(q.view))
  const navItems=project.standalone?
    (t==='project'?ordinary(home,'file','文件与仓库',q.view!=='about')+ordinary({...home,view:'about'},'settings','项目与数据源',q.view==='about'):
      t==='debug'?ordinary({p,t:'debug',inv:q.inv},'branch','调查单 (L3)',true)+ordinary(home,'file','返回文件与仓库',false):
      ordinary({p,t:'verify',inv:q.inv},'shield','补丁对撞 (L4)',true)+ordinary(home,'file','返回文件与仓库',false)):
    t==='project'?
    [['','layers','项目概览'],['runs','log','运行记录'],['list','branch','调查记录'],['watches','shield','关注的要求'],...(tracking?[['tracking','file','文件与仓库']]:[])].map(([v,i,l])=>ordinary({...home,view:v},i,l,(q.view||'')===v)).join(''):
    t==='debug'&&r?.kind==='legacy'?Object.entries(views).map(([v,[i,l]])=>ordinary({...q,view:v},i,l,(q.view||'graph')===v)).join(''):
    t==='debug'?ordinary({...home,view:'list'},'branch','全部调查',false)+ordinary({...home,view:'runs'},'log','运行记录',false):
    ordinary({p,t},'shield','验证记录',!r)+ordinary({...home,view:'watches'},'log','关注的要求',false)
  return `<aside class="wb-side"><div class="brand">${logo}<span>Agent<span>Bisect</span></span></div>
    <nav>${navItems}</nav>
    <h4>诊断工具</h4><nav data-lab-nav>
      ${item({p,t:'debug',view:'causal'},'branch','因果调试',q.view==='causal')}
      ${item({p,t:'verify',view:'radar'},'shield','换代雷达',q.view==='radar')}
      ${item({...home,view:'workshop'},'flask','装配与复盘',q.view==='workshop')}
    </nav>
    ${t==='project'&&project.watches?.length?`<h4>关注的要求</h4><nav>${project.watches.map((w,i)=>item({...home,view:'watches',watch:w.id},'shield',checks[w.target_checks[0]]||w.id,q.watch===w.id)).join('')}</nav>`:
      group.length?`<h4>${titleGroup}</h4><nav>${group.map(x=>`<a class="wb-entry ${r===x?'selected':''}" href="${esc(url(route(x,t==='verify'?t:'debug')))}"><span>${esc(title(x))}<small>${esc(x.src.label)} · ${x.id.slice(0,6)}</small></span></a>`).join('')}</nav>`:''}
    <div class="spacer"></div><nav>${project.capabilities.map(k=>item(create(k),'plus','新建'+actionName(k),q.new===k)).join('')}</nav>
    <div class="wb-bottom"><button data-do="experiments">${ic('flask',17)}实验工具</button>${link({...home,view:'about'},'项目与数据源','settings')}</div></aside>
    <button id="wb-shade" aria-label="关闭侧栏"></button>
    <div class="wb-body"><div class="wb-top">
      <div class="wb-flex"><button class="hamburger" aria-label="展开侧栏">${ic('menu')}</button>
      ${projectPicker(c)}</div>
      <div class="wb-spaces">${Object.entries(spaces).map(([key,[i,l]])=>item(links[key],i,l,t===key)).join('')}</div>
      <div class="wb-tools"><button type="button" class="wb-kbd-btn" data-cmd-palette title="快捷命令 (Ctrl+K)" aria-label="打开快捷命令面板">${ic('search',14)}<span>快捷跳转</span><kbd>Ctrl K</kbd></button><div class="wb-mode-switch" role="group" aria-label="界面模式"><button type="button" data-ui-mode="safe" aria-pressed="${getUiMode()==='safe'}">安心模式</button><button type="button" data-ui-mode="pro" aria-pressed="${getUiMode()==='pro'}">专业模式</button></div><span class="wb-local"><i></i>本地工作台</span><button class="ag-toggle" hidden>${ic("agent",17)}诊断 Agent</button></div></div><main id="wb-main" tabindex="-1"></main></div>`
}
function newActions(c){
  return c.project.capabilities.map((k,i)=>link(c.create(k),c.project.capabilities.length===1?'新建调查':'新建'+actionName(k),'plus',i?'border':'primary')).join('')
}
function section(c){
  const {p,t,r,q,list,project,latest,investigations}=c
  const view=q.view, verifying=t==='verify'
  const home={p,t:'project'}
  const close=link(home,'项目概览','back')
  if(view==='about'){
    const caps=(project.capabilities||[]).map(k=>`<span class="inv-tag">${esc(actionName(k))}</span>`).join('')
    const watchesCount=(project.watches||[]).length
    const cliRows=[
      ['接入本地归档与清单','agentbisect web --output ./work --evidence ./prior --manifests-root ./manifests'],
      ['环境自检（零密钥输出）','agentbisect doctor'],
      ['30 秒离线演示与证据包','agentbisect quickstart --output runs/qs-demo'],
      ['Fail-Closed CI 发布门禁','agentbisect ci-gate . --sarif runs/gate.sarif --pr-md runs/gate_pr.md'],
    ]
    return `<div class="wb-line"><h1>项目与数据源</h1><div class="wb-flex">${sourceLink(c)}${close}</div></div>
    <section class="about-card">
      <div class="about-head"><div><h2>${esc(project.title)}</h2><p>${esc(project.description||project.sample||p)}</p></div><div class="about-stats"><span><b>${list.length}</b>条记录</span><span><b>${watchesCount}</b>项关注要求</span><span><b>${c.index.sources.length}</b>个数据源</span></div></div>
      ${caps?`<div class="wb-flex">${caps}</div>`:''}
      <p class="about-note">安全边界：浏览只读取本地记录；所有反事实实验都在隔离副本中执行，归档目录只读，不会主动外传本地文件或密钥。</p>
    </section>
    <div class="about-live-grid">
      <div class="about-mini" id="about-tracking-stat"><strong>文件与仓库追踪</strong><p>正在读取追踪来源…</p>${sourceLink(c)}</div>
      <div class="about-mini" id="about-memory-stat"><strong>行为记忆规则本</strong><p>正在读取已沉淀规矩…</p><button type="button" class="border" data-about-safe>打开安心模式规则本</button></div>
      <div class="about-mini"><strong>openJiuwen 生态资产（6/6 已上架审核）</strong><p>内置 9 工具通用 MCP（<code>agentbisect-mcp</code>）、原生 <code>flight-recorder</code> 插件（2 Rail / 3 Tool / 3 Skill，含 <code>priority=88</code> 进化门禁）与 5 文件原生 <code>SwarmSkill</code>。</p></div>
    </div>
    <section class="about-section"><h2>当前接入的数据源</h2>
      ${c.index.sources.map(src=>`<div class="about-source"><div><b>${esc(src.label)}</b><span class="exp-badge ${src.prefix?'':'ok'}">${src.prefix?'只读归档':'可写工作区'}</span></div><div class="about-source-meta"><span>${src.records.filter(x=>projectKey(x)===p).length} 条相关记录</span><code>${esc(src.id)}</code>${src.skipped?`<span>跳过 ${src.skipped} 条损坏记录</span>`:''}</div></div>`).join('')}
    </section>
    <section class="about-section"><h2>常用本地 CLI 命令</h2>
      <div class="about-cli-list">${cliRows.map(([label,cmd])=>`<div class="about-cli-row"><span>${label}</span><code>${esc(cmd)}</code><button type="button" class="border" data-copy-cli="${esc(cmd)}">复制</button></div>`).join('')}</div>
    </section>`
  }
  if(view==='watches'){
    const watches=project.watches||[]
    return `<h1>关注的要求</h1>${watches.map(w=>`<div class="wb-rule ${q.watch===w.id?'focus':''}"><h3>${esc(w.requirement)}</h3>
      ${investigations.flatMap(x=>(x.watch_results||[]).filter(v=>v.watch_id===w.id&&x.operation!=='intervene').map(v=>`<div class="wb-line">${link(route(x),when(x)+' · '+x.src.label+' · '+x.id.slice(0,6),'branch')}${mark(v.last_verdict)}</div>`)).join('')||'<p>还没有检查结果</p>'}</div>`).join('')||'<p>项目尚未声明持续关注的要求。可在调查记录中查看单次判定。</p>'}${close}`
  }
  if(view==='list'||view==='runs'||verifying||t==='debug'){
    const runs=view==='runs'
    const heading=verifying?'验证记录':runs?'运行记录':'调查记录'
    const compactEmpty=!!q.inv||view==='export'||!view&&!q.q&&!q.old&&!investigations.length&&(verifying||t==='debug')
    const pipeline=`<nav class="wb-pipe" aria-label="排查与验证闭环">
      <a class="${t==='project'?'is-now':''}" href="${esc(url({...home,t:'project',view:'tracking'}))}"><b>1</b><span>读仓与轨迹</span></a>
      <i aria-hidden="true">→</i>
      <a class="${t==='debug'?'is-now':''}" href="${esc(url({...home,t:'debug',inv:q.inv}))}"><b>2</b><span>反事实定位</span></a>
      <i aria-hidden="true">→</i>
      <a class="${verifying&&view!=='export'?'is-now':''}" href="${esc(url({...home,t:'verify',inv:q.inv}))}"><b>3</b><span>四关补丁对撞</span></a>
      <i aria-hidden="true">→</i>
      <a class="${view==='export'?'is-now':''}" href="${esc(url({...home,t:'verify',view:'export',inv:q.inv}))}"><b>4</b><span>导出回归 &amp; RSI</span></a>
    </nav>`
    if(view==='export'||q.inv)return `${pipeline}<div id="wb-results" hidden></div>`
    if(compactEmpty){
      return `${pipeline}<div class="wb-compact-bar"><span>${verifying?'暂无历史验证记录，可直接在下方运行四关补丁对撞与套件复验。':'暂无旧版样例记录，可直接在下方使用持久化调查单（L3）或导入 Swarm 轨迹。'}</span><div class="wb-flex">${newActions(c)}</div></div><div id="wb-results" hidden></div>`
    }
    return `${pipeline}<div class="wb-line"><h1>${heading}</h1><div class="wb-flex">${newActions(c)}</div></div>
      ${q.old?'<p>旧链接没有保存所选调查，请按来源和编号选择记录。</p>':''}
      ${verifying?'<p>已保存的用例排在前面。打开一条调查，核对当时的条件与证据。</p>':''}
      <div class="wb-search">${ic('search')}<input type="search" aria-label="筛选记录" placeholder="搜索编号、项目来源、分支或文件" value="${esc(q.q)}">${link({...home,t,view},'清除')}</div>
      <div id="wb-results"></div>`
  }
  const recent=r||latest
  const guide=homeGuide(c)
  if(guide)return `<div class="wb-line"><h1>${esc(project.title)}</h1><div class="wb-flex">${sourceLink(c)}${link({...home,view:"about"},"项目与数据源","settings")}</div></div>
    ${guide}
    ${recent?`<section class="ag-resume"><div><small>继续上次调查</small>${link(route(recent),title(recent),"history")}</div>
      <div class="wb-flex">${link(route(recent),"继续调试","branch","border")}${recent.kind!=="run"?link(route(recent,"verify"),"查看验证","shield","border"):""}</div></section>`:""}
    <div class="ag-manual"><b>手动开始</b>${project.capabilities.map(k=>link(c.create(k),actionName(k),"plus")).join("")}</div>
    ${investigations.length?`<div class="wb-line"><h2>最近调查</h2>${link({...home,view:"list"},"查看全部 "+investigations.length,"right")}</div>${table(c,investigations.slice(0,5))}`:"<p>这里还没有调查，完成一次实验后可以从这里继续。</p>"}`
  return `<div class="wb-line"><h1>${esc(project.title)}</h1><div class="wb-flex">${newActions(c)}</div></div>
    <section class="wb-cover"><div><div class="wb-kicker">${ic('branch',17)}${recent?'继续调查':'第一次调查'}</div>
      <h2>${recent?esc(title(recent)):project.input?'改动一项输入，报告会跟着更新吗？':'从一条本地记录开始'}</h2>
      <p>${recent?esc(recent.src.label)+'　/　'+recent.id.slice(0,8)+'　/　'+when(recent):'目前没有记录。选择实验条件后再运行。'}</p>
      <div class="wb-flex">${recent?link(route(recent),'进入调试','arrow','primary')+(recent.kind!=='run'?link(route(recent,'verify'),'查看验证','shield','border'):''):link({...home,view:'about'},'接入已有记录','settings','border')}</div>
      </div><div id="wb-art" aria-hidden="true">${illustration()}</div></section>
    ${[['最近调查',investigations,'list'],['最近运行',list.filter(x=>x.kind==='run'),'runs']].map(([heading,items,v])=>items.length?`<div class="wb-line"><h2>${heading}</h2>${link({...home,view:v},'查看全部 '+items.length,'right')}</div>${table(c,items.slice(0,4))}`:'').join('')}
    ${!list.length?'<p>浏览项目不会触发实验，也不会调用模型接口。</p>':''}`
}
function browse(c){
  const {main,q,p,project,t,list,investigations,r,latest}=c
  const extra=t==='debug'?'<div class="inv-dock"></div>':t==='verify'?'<div class="pc-dock"></div><div class="evo-dock"></div>':''
  const showTour=t==='project'&&!q.view
  const tourSlot=showTour?'<div class="wb-tour-slot"></div>':''
  main.innerHTML=`<div class="wb-page">${tourSlot}${section(c)}${extra}</div>`
  initHome(c)
  if(showTour){
    const slot=main.querySelector('.wb-tour-slot')
    const TOUR_KEY='agentbisect.tour_collapsed'
    let collapsed=false
    try{collapsed=localStorage.getItem(TOUR_KEY)==='1'}catch{}
    const renderTour=async()=>{
      let hasMem=false,hasInv=false,hasPc=false,hasSuite=false,hasTrack=Boolean(project.tracking?.total)
      try{
        const [m,iv,pc,su]=await Promise.all([
          request('/api/memory').catch(()=>({})),
          request('/api/investigator').catch(()=>({})),
          request('/api/patch-compete').catch(()=>({})),
          request('/api/suite').catch(()=>({})),
        ])
        hasMem=Boolean((m?.rules||[]).length)
        hasInv=Boolean((iv?.investigations||[]).length)
        hasPc=Boolean((pc?.runs||[]).length)
        hasSuite=Boolean((su?.history||[]).length)
      }catch{}
      if(!slot?.isConnected)return
      const steps=[
        {id:'safe',title:'1 · 双向安检 & 洗净',desc:'防泄密/防投毒 · 一键洗净',done:hasMem,href:'#safe'},
        {id:'track',title:'2 · L1 拓扑 & L2 试跑',desc:'读仓 SVG · 快照后悔药',done:hasTrack,href:url({p,t:'project',view:'tracking'})},
        {id:'chaos',title:'3 · 混沌打靶 & 时间旅行',desc:'3 枪压测 · 0 费分叉',done:hasInv,href:url({p,t:'debug'})},
        {id:'debug',title:'4 · L3 调查 & 双层二分',desc:'假设账本 · 复盘单 .md',done:hasInv,href:url({p,t:'debug'})},
        {id:'verify',title:'5 · L4 对撞 & 回归趋势',desc:'pass^k 门禁 · 批量 pytest',done:hasPc||hasSuite,href:url({p,t:'verify'})},
      ]
      const doneCnt=steps.filter(s=>s.done).length
      slot.innerHTML=`<section class="wb-tour" aria-label="5 步全链路交互快车道">
        <div class="wb-tour-head">
          <strong>${ic('shield',15)}3 分钟全链路体验快车道 <span class="inv-tag">已点亮 ${doneCnt}/5</span></strong>
          <button type="button" class="border" data-tour-toggle>${collapsed?'展开快车道':'收起'}</button>
        </div>
        <p class="inv-note">${PROMISE}</p>
        ${collapsed?'':`<div class="wb-tour-steps">${steps.map(s=>`<a class="wb-tour-step ${s.done?'is-done':''}" href="${esc(s.href)}" data-tour-step="${esc(s.id)}"><b>${s.done?ic('check',13):''}${esc(s.title)}</b><small>${esc(s.desc)}</small></a>`).join('')}</div>`}
        <details class="ab-real-fork"><summary>运行七步工具链 · 比较完整重跑与检查点恢复</summary>
          <p>本地报价实验会读取金额、校验、求和、读取旧缓存、计价、审批并写出文件。缓存比正确金额多 15 元。</p>
          <form class="wb-flex">
            <label>金额 <input name="items" value="70,32,59" required></label>
            <label>恢复位置 <select name="checkpoint"><option value="1">读取后</option><option value="2">校验后</option><option value="3">求和后</option><option value="4" selected>读取缓存后</option></select></label>
            <label>干预 <select name="action"><option value="fresh">关闭缓存重算</option><option value="deny">拦截全部交付</option></select></label>
            <button class="primary">运行对照</button>
          </form>
          <div role="status" class="ab-fork-result"></div>
        </details>
      </section>`
      const fork=slot.querySelector('.ab-real-fork form')
      fork.oninput=()=>{slot.querySelector('.ab-fork-result').textContent='参数已更改，请重新运行对照。'}
      fork.onsubmit=async ev=>{
        ev.preventDefault()
        const data=new FormData(fork), out=slot.querySelector('.ab-fork-result')
        const values=String(data.get('items')).split(/[,，]/).map(s=>s.trim())
        if(values.some(s=>!/^\d+$/.test(s))){out.textContent='请填写以逗号分隔的非负整数';return}
        fork.inert=true
        out.textContent='正在执行三条路径并读取交付文件…'
        try{
          const deny=data.get('action')==='deny'
          const result=await request('/api/replay/fork',{mode:'local_tools',checkpoint:Number(data.get('checkpoint')),items:values.map(Number),block_all:deny,use_cache:deny})
          const rows=Object.entries({original:'原始运行',full:'完整重跑',fork:'恢复分叉'}).map(([key,label])=>{
            const row=result.runs[key]
            return `<tr><th>${label}</th><td>${row.planner_calls}</td><td>${row.executed.length}</td><td>${row.elapsed_ms} ms</td><td>¥0</td><td>${esc(row.artifact)} · ${esc(row.content)}</td></tr>`
          }).join('')
          out.innerHTML=`<table><thead><tr><th>路径</th><th>本地规划调用</th><th>工具执行</th><th>耗时中位数</th><th>费用</th><th>交付物</th></tr></thead><tbody>${rows}</tbody></table>
            <p>与完整重跑一致。少调用本地规划器 ${result.saved_planner_calls} 次，耗时${result.saved_ms>=0?'减少':'增加'} ${Math.abs(result.saved_ms)} ms。每条路径预热 1 次、计时 3 次，未调用付费模型。</p>
            <pre>${esc(result.diff.join('\n')||'交付物无变化')}</pre>`
        }catch(err){out.textContent=err.message}finally{fork.inert=false}
      }
      slot.querySelector('[data-tour-toggle]')?.addEventListener('click',()=>{
        collapsed=!collapsed
        try{localStorage.setItem(TOUR_KEY,collapsed?'1':'0')}catch{}
        renderTour()
      })
      slot.querySelector('[data-tour-step="safe"]')?.addEventListener('click',ev=>{
        ev.preventDefault()
        setUiMode('safe')
        c.reload()
      })
    }
    renderTour()
  }
  const dock=main.querySelector('.inv-dock')
  if(dock)mountInvestigatorPanel(dock,c)
  const pcDock=main.querySelector('.pc-dock')
  if(pcDock)mountPatchCompetePanel(pcDock,c)
  const evoDock=main.querySelector('.evo-dock')
  if(evoDock)mountEvolutionGatePanel(evoDock,c)
  const input=main.querySelector('input[type=search]')
  if(input){
    const rows=(q.view==='runs'?list.filter(x=>['run','legacy'].includes(x.kind)):investigations).filter(x=>!q.old||x.kind===q.old)
    if(t==='verify')rows.sort((a,b)=>Number(b.saved)-Number(a.saved))
    input.oninput=()=>{
      const key=input.value.trim().toLowerCase()
      c.update({q:input.value})
      const result=rows.filter(x=>[title(x),x.src.label,x.id,x.kind,x.agent_id].join(' ').toLowerCase().includes(key))
      main.querySelector('#wb-results').innerHTML=result.length?table(c,result):rows.length?'没有匹配的记录，请清除筛选。':'<p>暂无相关记录，完成一次本地实验后可在此查看。</p>'
    }
    input.oninput()
  }
  const art=main.querySelector('#wb-art'), target=r||latest
  if(art)art.innerHTML=illustration()
  if(art&&target?.kind==='diag')request(target.src.prefix+'/api/'+recordPath(target)).then(data=>art.innerHTML=illustration(data)).catch(()=>{})
  if(q.view==='about'){
    main.querySelectorAll('[data-copy-cli]').forEach(btn=>{
      btn.onclick=async()=>{await navigator.clipboard.writeText(btn.dataset.copyCli||'');c.say('已复制命令')}
    })
    main.querySelector('[data-about-safe]')?.addEventListener('click',()=>{setUiMode('safe');c.reload()})
    request('/api/tracking',{action:'list',project:p}).then(d=>{
      const el=main.querySelector('#about-tracking-stat p')
      if(!el)return
      const rows=Array.isArray(d)?d:(d?.sources||[])
      const n=rows.length
      el.textContent=n?`已接入 ${n} 个本地目录或仓库来源，支持 L1 读仓、L2 试跑、漂移扫描与规则召回。`:'尚未添加追踪目录，可点击下方按钮添加本地文件夹或 Git 仓库。'
    }).catch(()=>{})
    request('/api/memory?include_superseded=1').then(d=>{
      const el=main.querySelector('#about-memory-stat p')
      if(!el)return
      const rows=d.rules||[], active=rows.filter(x=>x.status==='active').length, sup=rows.length-active
      el.textContent=rows.length?`当前生效 ${active} 条规矩${sup?`，另有 ${sup} 条历史替代记录`:''}。`:'规则本还是空的，可在安心模式里用模板快速添加。'
    }).catch(()=>{})
  }
}
function form(c){
  const {project,q,main,p}=c
  const m=project.input, legacy=q.new==='legacy'
  main.innerHTML=`<div class="wb-page wb-setup">${link({p},'项目概览','back')}<h1>新建${actionName(q.new)}</h1>
    <form class="wb-rule">
      ${legacy?`<label>实验场景<select name="case">${Object.entries(project.cases).map(([k,v])=>`<option value="${esc(k)}" ${k===project.start?'selected':''}>${esc(v[0])}</option>`).join('')}</select></label>
        <p id="wb-description"></p>${project.sample==='office'?'<label>东区队数<input type="number" name="east" min="0" max="99" required value="2"></label>':''}`:
      `<h3>${m?'修改一个样本值':'从项目初始状态运行'}</h3>${m?`<p>${esc(m.file)} · 第 ${esc(m.row)} 行 · ${esc(m.column)}</p>
      <label>原值 ${esc(m.old)}　→　新值<input name="value" required type="number" step="any" value="${esc(m.new)}"></label>`:''}
      <p>从种子副本开始，比较保留旧状态和干净重建的结果。按项目声明检查原样重复和无关字段，最多 5 次本地运行。</p>
      <p>停在检查结果，等你决定是否尝试参数干预。</p>`}
      <div class="wb-error" role="alert"></div>
      <div class="wb-flex"><button class="primary">${ic('play',16)}开始离线实验</button>${link({p},'取消')}</div>
    </form>${legacy?'':`<details><summary>高级 · 自动完成调查</summary><p>自动使用项目默认输入，最多执行 6 次，保留每次执行记录。</p>${button('auto','离线自动调查','branch')}${project.modes?.includes('live')?button('live','使用真实模型…','flask'):''}</details>`}</div>`
  const f=main.querySelector('form')
  if(legacy){
    f.onchange=()=>main.querySelector('#wb-description').textContent=project.cases[f.elements.case.value][2]
    f.onchange()
  }
  f.onsubmit=async e=>{
    e.preventDefault()
    const args=Object.fromEntries(new FormData(f))
    if(legacy){
      const result=await c.execute('正在执行本地分支实验',()=>post('run',{project:project.sample,case:args.case,east:Number(args.east??2)}))
      if(result)c.open('legacy',result.id)
    }else c.experiment('probe',args)
  }
}
function bar(c){
  const {r,q,p,prefix,t,related}=c
  const owner=related(q.fk,q.from)
  const back=owner?c.origin(owner):{p,t:'project',view:r.kind==='run'?'runs':'list'}
  return `<div class="wb-context">${link(back,owner?'返回调查':r.kind==='run'?'运行记录':'调查记录','back')}
    <span>${esc(r.src.label)}${prefix?' · 只读':''}</span><code title="${r.id}">${r.id.slice(0,8)}</code>
    <div class="spacer"></div>${button('copy','复制链接','copy','')}
    ${r.kind!=='run'?link({...q,t:t==='verify'?'debug':'verify'},t==='verify'?'返回调试':'查看验证',t==='verify'?'branch':'shield','border'):''}</div>`
}
function scope(c){
  const {main,r,q,p,src,prefix}=c
  c.update=change=>{
    if(!main.isConnected)return
    Object.assign(q,change)
    history.replaceState(null,'',url(q))
    if(r?.kind==='legacy'&&c.t==='debug'){
      for(const a of root.querySelectorAll('.wb-side nav:first-of-type a')){
        const view=new URLSearchParams(a.hash.slice(1)).get('view')
        a.classList.toggle('selected',view===(q.view||'graph'))
        a.hash=url({...q,view})
      }
    }
    for(const el of root.querySelectorAll('.wb-spaces a,.wb-context a.border')){
      const to=new URLSearchParams(el.hash.slice(1)).get('t')
      if(r&&to!=='project')el.hash=url({...q,t:to})
    }
  }
  c.open=(k,id,extra={},source=c.index.sources[0])=>{
    if(!main.isConnected)return
    c.invalidate()
    const hash=url({p,t:'debug',k,s:source.id,id,...extra})
    if(hash===location.hash)c.reload()
    else location.hash=hash
  }
  c.jump=(id,more={})=>{
    if(!main.isConnected)return
    const k=r?.kind||q.new
    if(!id)location.hash=url(c.create(k))
    else if(r?.id!==id)c.open(k,id,more,src)
    else c.update(more)
  }
  c.patchLinks=el=>{
    for(const a of el.querySelectorAll('a[href^="/api/"]')){
      const path=a.getAttribute('href')
      if(path.startsWith('/api/sdk/runs/')){
        a.removeAttribute('target')
        a.href=url(c.runLink(path.split('/').at(-1)))
      }else a.href=prefix+path
    }
  }
  c.execute=async(message,fn)=>{
    if(c.running||!main.isConnected)return
    c.running=true
    const alert=main.querySelector('.wb-error')
    if(alert)alert.textContent=''
    const wait=document.createElement('div')
    wait.className='wb-progress';wait.role='status'
    wait.innerHTML=`<i class="wb-spin" aria-hidden="true"></i><span>${esc(message)}…</span>`
    root.after(wait)
    root.inert=true
    try{const result=await fn();c.invalidate();return result}
    catch(e){
      const msg=e instanceof TypeError?'连接中断，请先查看运行记录，确认本次是否已执行。':e.message
      if(alert)alert.textContent=msg
      else c.say(msg)
    }finally{wait.remove();root.inert=false;c.running=false}
  }
  c.experiment=async(action,args={})=>{
    const result=await c.execute(action==='intervene'?'从冻结输入运行 1 次参数干预':'正在运行离线对照',()=>action==='auto'?
      post('sdk/investigate',{project:p,mode:'stub'}):post('investigations',{action,project:p,...args}))
    if(result)c.open('diag',result.diag_id,action==='recheck'?{t:'verify'}:{})
  }
  main.addEventListener('click',async e=>{
    const cmd=e.target.closest('[data-cmd]')?.dataset.cmd
    if(cmd==='copy'){
      try{await navigator.clipboard.writeText(location.href);c.say('已复制当前记录链接')}catch{c.say('可从地址栏复制本页链接')}
    }
    if(cmd==='auto')c.experiment('auto')
    if(cmd==='live'){
      const ok=await openConfirmModal({
        title:'确认调用真实模型调查',
        message:'自动调查会将当前项目输入和工具结果发送至已配置的模型供应商，可能产生 API 费用。',
        detail:'执行上限：最多 6 次运行（每次可能调用模型多次）。若只想零费用验证流程，请使用离线 stub 模式。',
        confirmLabel:'确认并开始',
        cancelLabel:'暂不调用',
        tone:'warn',
      })
      if(ok){
        const result=await c.execute('正在使用真实模型调查',()=>post('sdk/investigate',{project:p,mode:'live'}))
        if(result)c.open('diag',result.diag_id)
      }
    }
    if(cmd==='intervene')c.experiment(cmd,{id:r.id,index:Number(main.querySelector('#wb-choice').value)})
    if(cmd==='recheck')c.experiment(cmd,{id:r.id})
    if(cmd==='save'||cmd==='remove'){
      const saved=cmd==='save'
      const ok=await c.execute('正在更新本地用例',()=>post('cases',{project:r.project,source:src.id,kind:r.kind,id:r.id,saved}))
      if(ok&&main.isConnected){
        c.say(saved?'已保存到当前项目':'已从用例中移除，保留原始记录')
        if(c.t!=='verify')location.hash=url({...q,t:'verify'})
        else c.reload()
      }
    }
  })
}
async function render(c,driver){
  const {q,t,main,r,project,p}=c
  if(getUiMode()==='safe')return mountSafeMode(c,(target)=>{
    setUiMode('pro')
    if(target==='tracking')location.hash=url({p,t:'project',view:'tracking'})
    else if(target==='debug')location.hash=url({p,t:'debug'})
    else c.reload()
  })
  if(isLabView(q.view)){
    return mountForensics(main,q.view,(op,body)=>request('/api/forensics/'+op,body))
  }
  if(c.index.tracking&&c.index.projects[p]&&(project.standalone&&t==='project'&&q.view!=='about'||t==='project'&&q.view==='tracking'))return mountTracking(c)
  if(t==='project'||(!r&&!q.new))return browse(c)
  if(!r&&!project.capabilities.includes(q.new))throw Error('当前项目不支持这项操作')
  if(!r&&['sdk','legacy'].includes(q.new))return form(c)
  main.innerHTML=(r?bar(c):'')+'<div id="wb-content"></div>'
  const el=main.querySelector('#wb-content')
  el.textContent='正在读取 '+(r?title(r):project.title)+'…'
  const k=r?.kind||q.new
  if(k==='review'||k==='memory')return mountLab(el,c,k)
  if(t==='debug'){
    const dock=document.createElement('div')
    dock.className='inv-dock'
    main.append(dock)
    mountInvestigatorPanel(dock,c)
  }
  if(t==='verify'){
    const pcDock=document.createElement('div')
    pcDock.className='pc-dock'
    main.append(pcDock)
    mountPatchCompetePanel(pcDock,c)
    const evoDock=document.createElement('div')
    evoDock.className='evo-dock'
    main.append(evoDock)
    mountEvolutionGatePanel(evoDock,c)
  }
  if(t==='debug'&&k==='relay')return mountRelay(el,c)
  if(t==='debug'&&k==='preflight')return mountPreflight(el,c.say,c)
  const data=await c.get(recordPath(r))
  if(!main.isConnected)return
  if((k==='run'?data.meta:data).project!==r.project)throw Error('项目不匹配，已停止读取。')
  if(['diag','relay','preflight'].includes(k))c.attach(data)
  if(t==='verify')return verify(el,c,data)
  if(k==='diag')return drawDiagnosis(el,c,data)
  if(k==='run')return mountSdkView(el,c,data)
  if(k==='legacy')return driver.mountLegacy(el,data,c)
}
export function startWorkspace(driver){
  let version=0, cache, previous
  async function launch(){
    const current=++version
    const source=new URLSearchParams(location.hash.slice(1))
    const same=previous?.r&&['s','p','k','id'].every(k=>previous.q[k]===source.get(k))&&previous.t===source.get('t')
    const retain=same&&['memory','review','diag'].includes(previous.r.kind)
    const y=retain?previous.main.scrollTop:0
    root.setAttribute('aria-busy','true')
    let c
    try{
      const index=cache&&same?cache:await request('/api/workspace')
      if(current!==version)return
      cache=index
      c=context(index)
      driver.leave()
      root.className=''
      previous=c
      c.driver=driver
      c.invalidate=()=>{cache=null}
      c.attach=d=>attach(c,d)
      root.querySelector('.wb-picker-menu')?.hidePopover()
      root.innerHTML=nav(c)
      root.querySelector('.wb-body')?.classList.toggle('is-safe-mode',getUiMode()==='safe')
      c.main=root.querySelector('main')
      c.say=driver.say
      c.reload=()=>{cache=null;launch()}
      document.title=spaces[c.t][1]+' · '+c.project.title+' | AgentBisect'
      bindProjectPicker(root.querySelector('.wb-picker'))
      root.querySelectorAll('[data-ui-mode]').forEach(btn=>{btn.onclick=()=>{const m=btn.dataset.uiMode;if(m!==getUiMode()){setUiMode(m);launch()}}})
      const setMode=(m,extra={})=>{
        setUiMode(m)
        if(extra.view)location.hash=url({p:c.p,t:'project',view:extra.view})
        else launch()
      }
      installCommandPalette(()=>previous,{setMode})
      const palBtn=root.querySelector('[data-cmd-palette]')
      if(palBtn)palBtn.onclick=()=>openCommandPalette(c,{setMode})
      // Safe mode has one screen. Following a workbench link should open its real destination.
      root.querySelectorAll('.wb-side,.wb-spaces').forEach(nav=>nav.addEventListener('click',e=>{
        const a=e.target.closest('a[href^="#"]')
        if(!a||getUiMode()!=='safe'||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return
        setUiMode('pro')
        if(a.hash===location.hash)launch()
      }))
      root.querySelector('.hamburger').onclick=()=>root.classList.toggle('menu')
      root.querySelector('#wb-shade').onclick=()=>root.classList.remove('menu')
      scope(c);c.update({})
      await render(c,driver)
      if(current!==version)return
      if(!c.r&&c.q.new){
        const intro=setupGuide(c)
        if(intro)c.main.querySelector('h1')?.closest('.wb-page,.pf-wrap')?.insertAdjacentHTML('afterbegin',intro)
      }
      if(y)c.main.scrollTop=y
    }catch(err){
      if(current!==version)return
      const el=c?.main||root
      el.innerHTML=`<div class="wb-problem"><h2>无法打开这份记录</h2><p>${esc(err.message)}</p><a class="primary" href="${esc(url({p:c?.p,t:'project'}))}">返回项目</a><button>重新读取</button></div>`
      el.querySelector('button').onclick=()=>{cache=null;launch()}
    }finally{if(current===version)root.removeAttribute('aria-busy')}
  }
  document.addEventListener('keydown',e=>{if(e.key==='Escape')root.classList.remove('menu')})
  window.addEventListener('hashchange',launch)
  launch()
}
