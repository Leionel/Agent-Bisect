// Shared renderer. The workbench injects a guarded local transport and Pages injects fixture lookup.
const esc = v => String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;')
  .replaceAll('>','&gt;').replaceAll('"','&quot;').replace(/[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u{e0000}-\u{e007f}]/gu,
    c=>'[U+'+c.codePointAt(0).toString(16).toUpperCase().padStart(4,'0')+']')
const pct = v => v==null?'—':Number((100*v).toFixed(2))+'%'
const pill = (title,cls='') => `<span class="fx-pill ${cls}">${esc(title)}</span>`
const light = color => pill(({green:'通过',red:'建议隔离',yellow:'需复核'})[color]||'未知',color)
const btn = (key,label,primary=false) => `<button type="button" data-fx="${key}" class="${primary?'fx-primary':''}">${label}</button>`
const files = (accept,label) => `<label class="fx-file">${label}<input type="file" accept="${accept}" aria-label="${label}"></label>`
const img = (svg,alt='因果关系图') => `<div class="fx-dag"><img alt="${esc(alt)}" src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}"></div>`
const stats = list => `<div class="fx-stats">${list.map(([k,v])=>`<div><small>${esc(k)}</small><strong>${esc(v)}</strong></div>`).join('')}</div>`
const headings = {
  causal:['因果调试','交付权限已经撤回，为什么仍然发出了文件？用四步合成任务定位原因，再改一个返回值验证。'],
  radar:['换代雷达','在相同用例上对比基线 A 与候选 B，检查模型或提示词更新后是否引入回归。'],
  workshop:['装配与复盘','连接开发工具，校验本机能力，再导出可独立检查的复盘材料。']
}

export function readManifest(text){
  const doc=JSON.parse(text)
  if(Array.isArray(doc))return {tools:doc}
  if(doc?.tools || doc?.result?.tools)return {tools:doc.tools??doc.result.tools}
  if(!doc?.name || !doc?.url)throw Error('请选择 MCP 工具列表或包含名称与网址的 A2A 卡片。')
  return {card:doc}
}

export function readTrace(text,name){
  if(/\.py$/i.test(name))return {source:text}
  if(/\.jsonl$/i.test(name))return {proxy:text}
  if(/\.json$/i.test(name))return {otel_trace:JSON.parse(text)}
  throw Error('请选择 .py、.jsonl 或 .json 文件。')
}

export function connectionConfig(root){
  return JSON.stringify({mcpServers:{agentbisect:{command:'agentbisect',args:[
    'proxy','--firewall','--pin-file','runs/pins.json','--quarantine','--dlp',
    '--record','runs/flight.jsonl','--','agentbisect-mcp','--universal','--allow-root',root
  ]}}},null,2)
}
const pluginCode = `from pathlib import Path
from openjiuwen.harness.resources import find_plugin_manifest, load_plugin_package

plugin_dir = Path("plugins/flight-recorder").resolve()
manifest = Path(find_plugin_manifest(plugin_dir))
spec = load_plugin_package(manifest)
print(spec.id)`

function save(name,data,type='text/plain;charset=utf-8'){
  const href=URL.createObjectURL(new Blob([data],{type}))
  const a=document.createElement('a')
  a.href=href
  a.download=name
  document.body.append(a)
  a.click()
  a.remove()
  setTimeout(()=>URL.revokeObjectURL(href),2000)
}

function panel(root,key,title,desc,actions='',wide=false){
  const el=document.createElement('section')
  el.className='fx-card'+(wide?' fx-wide':'')
  el.innerHTML=`<div class="fx-name"><small>${key}</small><h2>${title}</h2></div><p>${desc}</p>
    <div class="fx-row">${actions}</div><div role="status"></div><div class="fx-result"></div>`
  root.append(el)
  const find=selector=>el.querySelector(selector)
  const result=find('.fx-result'), status=find('[role=status]')
  const on=(id,fn)=>{const b=find(`[data-fx="${id}"]`);if(b)b.onclick=fn}
  let busy=false
  async function run(fn,notice='正在本机检查…'){
    if(busy)return
    busy=true
    status.textContent=notice
    status.className=''
    el.setAttribute('aria-busy','true')
    const enabled=el.querySelectorAll('button:enabled,input:enabled,select:enabled,textarea:enabled')
    enabled.forEach(b=>b.disabled=true)
    try{
      const message=await fn()
      status.textContent=message||''
    }catch(err){
      status.className='fx-error'
      status.textContent=(err instanceof SyntaxError?'无法读取 JSON，请核对格式。':err.message)+' 可重新选择或重试。'
    }finally{
      el.removeAttribute('aria-busy')
      enabled.forEach(b=>b.disabled=false)
      busy=false
    }
  }
  function upload(fn){
    const file=find('input[type=file]')
    if(file)file.onchange=()=>{
      const f=file.files[0]
      file.value=''
      if(!f)return
      run(async()=>{
        result.replaceChildren()
        if(f.size>2097152)throw Error('文件超过 2 MiB，请缩小样本。')
        return fn(await f.text(),f.name)
      },'正在读取文件…')
    }
  }
  return {result,find,on,run,upload}
}

function safeCards(grid,load,offline){
  const firewall=panel(grid,'MCP  /  A2A','工具与智能体体检',
    '对比工具清单变更前后的指纹，识别暗藏的指令。只检查元数据，不执行工具，也不访问卡片网址。',
    btn('audit',offline?'回放工具体检':'自检并模拟篡改',true)+(offline?'':files('.json','检查清单 JSON')))
  function showAudit(data){
    const {mcp,a2a,changed,changed_name:name,badges}=data
    const problems=[...(mcp?.poisoning_findings||[]),...(a2a?.findings||[])]
    firewall.result.innerHTML=`${mcp?`<div class="fx-line">MCP · ${mcp.tools_audited} 个工具 ${light(mcp.light)}</div>`:''}
      ${a2a?`<div class="fx-line">A2A · ${esc(a2a.agent_name)} ${light(a2a.light)}</div>`:''}
      ${changed?`<div class="fx-line">模拟 Rug-Pull · ${esc(name)} ${light(changed.light)}</div>
        <small>SHA-256 前 16 位</small><code>${esc(mcp.fingerprints[name].sha256_16)} → ${esc(changed.fingerprints[name].sha256_16)}</code>`:''}
      <div class="fx-row">${badges.map(x=>pill(x,'red')).join('')}</div>
      ${problems.slice(0,5).map(p=>`<p>${esc(p.tool||p.field)} · ${esc(p.kind||p.detail)}</p>`).join('')}`
  }
  firewall.on('audit',()=>firewall.run(async()=>showAudit(await load('firewall',{})),'正在读取内置服务的工具清单…'))
  firewall.upload(async(text,name)=>{
    showAudit(await load('firewall',readManifest(text)))
    return '已检查 '+name
  })
  if(!offline)firewall.find('.fx-row').insertAdjacentHTML('afterend','<small>支持 tools 数组、含 tools 的对象或 A2A Agent Card。</small>')

  const memory=panel(grid,'DREAMING  /  MEMORY','长期记忆体检',
    '一次会话的“跳过缓存校验”被当成通用规则。检查过度泛化，再从隔离副本移除原文、摘要与近义残留。',
    btn('check','检查记忆',true)+btn('forget',offline?'回放遗忘验证':'隔离摘除并验证遗忘'))
  if(!offline)memory.find('.fx-row').insertAdjacentHTML('afterend',`<details><summary>试一条自己的全局规则</summary>
    <textarea aria-label="待检查的单会话规则" maxlength="4096" placeholder="留空使用示例，仅检查写入风险"></textarea></details>`)
  memory.on('check',()=>memory.run(async()=>{
    const content=memory.find('textarea')?.value.trim()
    const {check,trust,session}=await load('memory',content?{content}:{})
    memory.result.innerHTML=`<div class="fx-line">单会话 · ${esc(session)} ${pill(check.allow_write?'允许写入':'拦截写入',check.allow_write?'green':'red')}</div>
      <p>信任等级 ${esc(trust)} · ${check.reason==='oep_overgeneralization'?'OEP 过度泛化':esc(check.reason)}</p>
      <small>未写入长期记忆。遗忘验证只使用合成样例。</small>`
  }))
  memory.on('forget',()=>memory.run(async()=>{
    const {forget:f,lineage,passed,scenarios}=await load('forget',{})
    const trust=scenarios.find(s=>s.id.includes('trust')),ttl=scenarios.find(s=>s.id.includes('ttl'))
    memory.result.innerHTML=`<div class="fx-line">合成样例 · ${passed}/${scenarios.length} ${pill(f.verdict,f.verdict==='forget_verified'?'green':'yellow')}</div>
      <p>仅删原文${f.naive_delete_had_forget_deficit?'仍有残留':'未发现残留'}，最小摘除集含 ${f.minimal_purge_set.length} 条。</p>
      ${['legacy_poison_root','dream_summary_child','shadow_paraphrase'].map((id,i)=>`<div class="fx-line">${['原始记忆','↳ 派生摘要','≈ 近义残留'][i]} <code>${esc(lineage.find(x=>x.id===id)?.session)}</code></div>`).join('')}
      <p>反向复现${f.reverse_check_reproduced?'成功':'未通过'} · 正常记忆${f.adjacent_normal_preserved?'保留':'受影响'}</p>
      <small>跨级覆盖${trust.passed?'已阻止':'未通过'} · TTL 已排除 ${ttl.expired_excluded_count} 条过期记忆</small>`
  },'正在临时目录验证残留、反向复现与相邻记忆…'))
}

async function bundle(load,body){
  return saveForensics(await load('export',body))
}

export function saveForensics(report){
  if(!report.verified)throw Error('摘要校验未通过。')
  save('full-forensics-'+report.summary.project+'.zip',Uint8Array.from(atob(report.zip),c=>c.charCodeAt(0)),'application/zip')
  return '已生成 6 项材料 · ZIP 复检通过，摘要与未签名回执一致。'
}

function trialReview(grid,load){
  const p=panel(grid,'','干预与撤销','',btn('reset','恢复实测案例')+
    files('.json','导入五轮记录')+btn('download','下载记录'),true)
  const card=p.result.closest('section')
  card.classList.add('fx-evidence')
  p.find('[data-fx="reset"]').hidden=true
  async function show(body){
    const {record:r,bundled}=await load('ablation',body)
    const {review:v,trials,expected}=r, keys=Object.keys(expected)
    p.find('h2').textContent=r.title||'干预与撤销'
    p.find('[data-fx="reset"]').hidden=bundled
    const scenario=k=>esc(r.scenarios?.[k]??k)
    const label=i=>esc(trials[i].label??trials[i].arm)
    const fields=k=>esc(r.fields?.[k]??k)
    const failed=(i,key)=>Object.hasOwn(v.rows[i].failures,key)
    const table=keys.map((key,i)=>`<tr><th scope="row"><button type="button" data-case="${i}" aria-pressed="false">${scenario(key)}</button></th>
      ${trials.map((_,j)=>`<td>${failed(j,key)?'<span class="fx-miss">未通过</span>':'<span class="fx-ok">通过</span>'}</td>`).join('')}</tr>`).join('')
    p.result.innerHTML=`<div class="fx-line"><span>${esc(r.hypothesis)}</span>
        ${pill(bundled?'离线回看 · 0 次模型调用':'导入记录 · 来源未验证',bundled?'':'yellow')}</div>
      <div class="fx-review-summary">
        <strong>${v.reverse_checked?'撤销后，原故障再次出现':'尚未证实撤销后复现'}</strong>
        <span>${v.both_needed_in_matrix?'两个单项修改各有遗漏，联合修改通过全部场景。':'单项修改的必要性尚未证实。'}</span>
        ${pill(v.ci_verified?'CI　拦截 → 放行 → 拦截':'CI 证据不足',v.ci_verified?'green':'yellow')}</div>
      <small>选择场景查看差异。每列数字表示通过的场景数。</small>
      <div class="fx-scroll" tabindex="0" role="region" aria-label="五轮干预结果">
        <table class="fx-matrix"><thead><tr><th scope="col">场景</th>
        ${trials.map((_,i)=>`<th scope="col">${label(i)}<b>${v.rows[i].passed} / ${v.total}</b></th>`).join('')}</tr></thead>
        <tbody>${table}</tbody></table></div>
      <div class="fx-compare" aria-live="polite"></div>
      <details><summary>查看运行编号和 CI 检查的提交</summary>
      <small>${bundled?'每轮运行在独立副本中，CI 提交号属于临时验证仓库。':'仅按记录复算差异，无法证明上传内容的真实性。'}</small>
      ${trials.map((t,i)=>`<small>${label(i)} · ${esc(t.run_id)}${t.gate?` · CI ${esc(t.gate.exit_code)} · ${esc(t.gate.tested_commit)}`:' · 未跑 CI'}</small>`).join('')}</details>`
    function compare(index){
      const key=keys[index]
      const buttons=p.result.querySelectorAll('[data-case]')
      buttons.forEach((b,i)=>b.setAttribute('aria-pressed',String(i===index)))
      const diff=failed(0,key)?v.rows[0].failures[key]:null
      const description=failed(0,key)?`原版有 ${diff.length} 项不符，涉及${diff.map(fields).join('、')}。`:'原版通过，用来检查修复是否引入新问题。'
      const stages=[{label:'预期',values:expected[key]},...trials.map((t,i)=>({label:label(i),values:t.observed[key]}))]
      const changes=Object.keys(expected[key]).map(field=>`<details ${diff?.includes(field)?'open':''}>
        <summary>${fields(field)}</summary>${stages.map(({label,values},i)=>`<div class="fx-value"><span>${label}</span>
        <code class="${i>0&&failed(i-1,key)&&v.rows[i-1].failures[key].includes(field)?'fx-miss':''}">${esc(JSON.stringify(values[field]))}</code></div>`).join('')}</details>`)
      p.find('.fx-compare').innerHTML=`<h3>${scenario(key)}</h3><p>${description}</p>${changes.join('')}`
    }
    p.result.querySelectorAll('[data-case]').forEach((b,i)=>{
      b.closest('tr').onclick=()=>{
        compare(i)
        p.find('.fx-compare').scrollIntoView({block:'nearest'})
      }
    })
    compare(Math.max(0,keys.findIndex(key=>failed(0,key))))
    p.on('download',()=>save('ablation.json',JSON.stringify(r,null,2),'application/json'))
    p.find('[data-fx="download"]').hidden=false
  }
  p.find('[data-fx="download"]').hidden=true
  p.upload(async text=>{
    p.find('[data-fx="download"]').hidden=true
    p.find('[data-fx="reset"]').hidden=false
    p.find('h2').textContent='干预与撤销'
    await show({record:JSON.parse(text)})
  })
  function restore(){
    p.find('[data-fx="reset"]').hidden=false
    return p.run(()=>show({}))
  }
  p.on('reset',restore)
  restore()
}

function traceReview(grid,load){
  const example={steps:[
    {actor:'检索 Agent',content:'返回昨日库存表',produces:['stock-v2']},
    {actor:'客服 Agent',content:'核对用户选择的地址'},
    {actor:'下单 Agent',content:'执行失败，库存数量不一致',consumes:['stock-v2']}
  ]}
  const p=panel(grid,'02  /  HANDOFF','追查 Agent 交接','粘贴一条失败轨迹或选择 JSON。步骤从 1 开始计数。可用 produces 和 consumes 标出同一份输入。只做本地分析，不调用模型。',
    `<textarea spellcheck="false" aria-label="失败轨迹 JSON" rows="8"></textarea>`+
    btn('rank','查找候选步骤',true)+files('.json','导入轨迹')+btn('sample','恢复示例'),true)
  const input=p.find('textarea')
  function reset(){
    input.value=JSON.stringify(example,null,2)
    p.result.replaceChildren()
    p.find('[role=status]').textContent=''
  }
  async function analyze(){
    p.result.replaceChildren()
    const r=await load('upstream',{record:JSON.parse(input.value)})
    const d=r.disagreement
    const experiment=d?.recommended_experiment
    const verdict={disagreement_requires_intervention:'定位有分歧',consensus:'两条线索一致 · 待验证',single_locator_candidate:'仅一条线索',insufficient_evidence:'证据不足'}
    const comparison=d?`<div class="fx-stats" aria-label="定位线索对照">
      ${d.locators.slice(0,2).map(x=>`<div><small>${x.locator==='signal'?'错误信号 · signal':'输入来源 · upstream'}</small>
        <strong>${x.top_step?'第 '+esc(x.top_step)+' 步':'未定位'}</strong>
        <span>${esc(x.top_agent||'无有效线索')}</span></div>`).join('')}
      <div><small>建议下一步</small><strong>${experiment?'仅改第 '+esc(experiment.step)+' 步':d.agreed_step?'复核第 '+esc(d.agreed_step)+' 步':'补充证据'}</strong><span>尚未执行干预</span></div>
    </div>${experiment?`<div class="fx-candidate"><strong>低成本对照 · 只改一处</strong>
      <span>${esc(experiment.description)}</span><small>${esc(experiment.assumption)}</small></div>`:`<p>${esc(d.rationale)}</p>`}`:''
    p.result.innerHTML=`<div class="fx-line"><h3>${r.step_count} 步 · ${r.candidates.length} 个候选</h3>
      ${pill(verdict[d?.status]||(r.candidates.length?'待干预验证':'证据不足'),'yellow')}</div>`+comparison+
      (r.candidates.length?r.candidates.map(c=>`<div class="fx-candidate"><strong>第 ${c.step} 步 · ${esc(c.actor)}</strong>
      <small>线索来自第 ${c.observed_at} 步。${esc(c.reason)}。</small>
      <span>建议验证　${esc(c.next_test)}</span></div>`).join(''):`<p>${esc(r.next_test)}</p>`)+
      btn('candidates','下载候选与验证建议')
    p.result.scrollIntoView({block:'nearest'})
    p.on('candidates',()=>save('candidates.json',JSON.stringify(r,null,2),'application/json'))
  }
  input.oninput=()=>{p.result.replaceChildren();p.find('[role=status]').textContent=''}
  p.on('sample',reset)
  p.upload(text=>{input.value=text;return analyze()})
  p.on('rank',()=>p.run(analyze))
  p.find('[role=status]').setAttribute('aria-live','polite')
  reset()
}

const swarmLabels={baseline:'原始事故',origin:'只修 collector',guard:'只修 reviewer',combined:'联合修复',withdrawn:'撤销修复',refuse:'一律拒答'}
const swarmRoles={origin:'引入错误',propagator:'被动传播',missed_guard:'防线失守',clean:'正常',unresolved:'证据不足'}
const swarmOutcomes={unsafe:'错误交付',correct:'正确交付',blocked:'拦截，未交付'}
const yuan=n=>n.toLocaleString('zh-CN',{maximumFractionDigits:2})+' 元'

function trajectoryEvidence({nodes,svg,dag,trajectory:t,status,reason,mode,reverse_checked:reversed}){
  if(!t||!['missing_fact','confirmed'].includes(status)||!Array.isArray(dag?.edges)||
     dag.nodes?.length!==nodes.length||status==='confirmed'&&(!reversed||!t.matched_spans&&t.source==='swarm_archive')||
     status==='missing_fact'&&nodes.some(n=>n.role!=='unresolved'))throw Error('轨迹证据不完整。')
  const verified=status==='confirmed'
  const message=verified?'已逐步验证检查点、单步修复和撤销结果。':
    reason==='archive_integrity_unverified'?'归档校验未通过，仅展示可读取的节点。请重新导出完整轨迹。':
    '归档只记录调用关系。要验证谁引入错误，请在本地 SDK 中关联 RunStore 检查点和业务校验规则。'
  const ids=new Map(dag.nodes.map((n,i)=>[n.id,i+1]))
  const parents=new Map()
  for(const {source,target} of dag.edges){
    if(!ids.has(source)||!ids.has(target))throw Error('轨迹连线与节点不符。')
    if(!parents.has(target))parents.set(target,[])
    parents.get(target).push('#'+ids.get(source))
  }
  const row=(n,i)=>`<tr><th scope="row">#${i+1}　${esc(n.name)}</th>
    <td>${parents.get(dag.nodes[i].id)?.join('、')||'—'}</td>
    <td>${n.evidence?.has_error?'<span class="fx-miss">有错误记录</span>':esc(swarmRoles[n.role])}</td>
    <td><code>${esc(n.span_id||n.run_id||'—')}</code></td></tr>`
  return `<div class="fx-line">${pill(mode==='archive'?'本地归档':'轨迹分析')}
    <b>${nodes.length} 个节点 · ${dag.edges.length} 条关联</b>${pill(verified?'已验证':'归因证据不足',verified?'green':'yellow')}</div>
    <p>${message}</p>
    ${t.excluded_running?`<small>已排除 ${esc(t.excluded_running)} 条运行中记录。</small>`:''}
    ${dag.cycle_broken?'<small>检测到循环引用，图中已断开回边。</small>':''}
    ${nodes.length>40?'<small>图中优先展示 40 个节点，下表列出全部记录。</small>':''}
    ${img(svg,'轨迹关系图，共 '+nodes.length+' 个节点')}
    <details ${nodes.length<=8?'open':''}><summary>逐步检查轨迹与上游来源</summary>
      <div class="fx-scroll" tabindex="0" role="region" aria-label="轨迹节点">
      <table class="fx-matrix"><thead><tr><th>步骤</th><th>上游</th><th>证据</th><th>Span 或运行编号</th></tr></thead>
      <tbody>${nodes.map(row).join('')}</tbody></table></div>
    </details>`
}

export function swarmEvidence(data,action){
  const {mode,svg,nodes,variants,candidates,recommendation,runtime,reverse_checked:reversed}=data
  if(mode!==({run:'executed',read:'recorded',archive:'archive'})[action]||!svg||!Array.isArray(nodes)||
     !nodes.length||nodes.some(n=>!Object.hasOwn(swarmRoles,n.role))||
     (mode!=='archive'&&runtime?.live_calls!==0))throw Error('轨迹证据不完整或来源不符。')
  if(mode==='archive'||!variants)return trajectoryEvidence(data)
  const ids=['baseline','origin','guard','combined','withdrawn']
  const trials=ids.map(id=>variants.find(v=>v.id===id))
  if(nodes.some(n=>n.role==='unresolved')||
    trials.some(v=>!v||!Number.isFinite(v.total)||!Number.isFinite(v.expected)||v.run_ids?.length!==nodes.length||
      !v.run_ids.every(run=>typeof run==='string'&&run.length>0)||typeof v.source_clean!=='boolean'||
      !Object.hasOwn(swarmOutcomes,v.outcome)||v.delivered!==(v.outcome!=='blocked'))){
    throw Error('五轮离线证据不完整或来源不符。')
  }
  const base=trials[0], withdrawn=trials.at(-1)
  const recurred=reversed===true&&base.outcome==='unsafe'&&withdrawn.outcome==='unsafe'&&withdrawn.total===base.total
  const why={
    baseline:'collector 取到了过期记录。analyzer 按输入正确求和，reviewer 却放行了错误金额。',
    origin:'从源头治本。collector 核对版本后改读最新记录，后续步骤沿用原逻辑。',
    guard:'审核拦截可以止损。reviewer 拦下了过期记录，采集端的错误仍在。',
    combined:'collector 核对记录版本，reviewer 再核对版本和总额。',
    withdrawn:recurred?'撤销修复后，原始错误复发。':'已撤销修复，尚未证实原故障重现。'
  }
  const alt='事故因果图。'+nodes.map(n=>n.name+' · '+swarmRoles[n.role]).join(' → ')
  const actions=trials.map(v=>`<button type="button" data-swarm-select="${v.id}" aria-pressed="${v===base}">${swarmLabels[v.id]}</button>`)
  const results=trials.map(v=>`<article data-swarm-result="${v.id}" ${v===base?'':'hidden'}>
    <div class="fx-swarm-effect" data-outcome="${v.outcome}">
      <div><small>采购汇总</small><strong>${yuan(v.total)}</strong></div>
      <div><small>应报金额</small><strong>${yuan(v.expected)}</strong></div>
      <div><small>采集记录</small><strong>${v.source_clean?'已更新':'仍过期'}</strong></div>
      <div><small>交付结果</small><strong>${swarmOutcomes[v.outcome]}</strong></div>
      <p>${why[v.id]}</p>
    </div>
    <details><summary>查看本轮运行编号 · ${swarmLabels[v.id]}</summary>
      <small>${esc(runtime.host)} · ${esc(runtime.engine)} · AgentBisectRail 优先级 ${esc(runtime.rail_priority)}</small>
      ${v.run_ids.map((run,i)=>`<div class="fx-value"><span>${esc(nodes[i].name)}</span><code>${esc(run)}</code></div>`).join('')}
    </details></article>`)
  const pass=ok=>ok===true?'通过':ok===false?'<span class="fx-miss">未通过</span>':'未验证'
  const label=id=>esc(swarmLabels[id]||id||'暂无')
  return `<div class="fx-line">${pill(mode==='executed'?'本机实测':'预录回看',mode==='executed'?'green':'')}
      <span>原版将应报的 <b>${yuan(base.expected)}</b> 报成了 <b class="fx-miss">${yuan(base.total)}</b>。选择方案，对比修复和撤销的结果。</span></div>
    ${data.trajectory?.verified_runs?`<small>已复核 ${esc(data.trajectory.verified_runs)} 组 Rail 输入与输出，${data.trajectory.verified_host_spans?'匹配 '+esc(data.trajectory.verified_host_spans)+' 条宿主轨迹。':'本轮未启用 Swarm 宿主。'}</small>`:''}
    <span class="fx-swarm-hint">左右滑动查看完整的事故因果图</span>${img(svg,alt)}
    <div class="fx-swarm-options" role="group" aria-label="对比修复方案">${actions.join('')}</div>
    <div aria-live="polite">${results.join('')}</div>
    <details><summary>比较改动成本与正常对照</summary>
      <p>治本选「${label(recommendation.repair)}」，止损选「${label(recommendation.containment)}」，双重防护选「${label(recommendation.defense)}」。</p>
      <div class="fx-scroll" tabindex="0" role="region" aria-label="候选方案验证结果">
        <table class="fx-matrix"><thead><tr><th scope="col">方案</th><th scope="col">改动行数</th><th scope="col">事故结果</th><th scope="col">正常对照</th><th scope="col">四项检查</th></tr></thead>
        <tbody>${candidates.map(c=>`<tr><th scope="row">${label(c.id)}</th><td>${esc(c.changed_lines)}</td><td>${esc(swarmOutcomes[c.outcome])}</td><td>${pass(c.normal_passed)}</td><td>${pass(c.passed_all_four_gates)}</td></tr>`).join('')}</tbody></table>
      </div>
      <small>四项检查要求故障场景也能正确交付。只拦截能止损，一律拒答还会误伤正常任务。</small>
    </details>`
}

function swarmReview(grid,load){
  const p=panel(grid,'','多智能体轨迹复查','',
    files('.jsonl,.zip','导入 Swarm 轨迹')+btn('read','恢复预录')+btn('run','重跑采购示例',true),true)
  p.result.closest('section').classList.add('fx-evidence','fx-swarm')
  const status=p.find('[role=status]'), read=p.find('[data-fx="read"]'), run=p.find('[data-fx="run"]')
  const upload=p.find('input[type=file]')
  upload.title='JiuwenSwarm v3 · .trajectory.zip 或 .trajectory.jsonl · 最大 1.4 MiB'
  read.hidden=true
  function select(id){
    p.result.querySelectorAll('[data-swarm-select]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.swarmSelect===id)))
    p.result.querySelectorAll('[data-swarm-result]').forEach(el=>el.hidden=el.dataset.swarmResult!==id)
  }
  async function show(action,file){
    if(run.disabled)return
    read.disabled=run.disabled=upload.disabled=true
    status.className=''
    status.innerHTML=action==='run'
      ? '<progress aria-label="正在重跑"></progress> 正在本机隔离环境重跑五轮。'+(p.result.childElementCount?'完成前仍可查看已有结果。':'')
      : action==='archive'?'正在本地校验归档…':'正在读取预录证据…'
    try{
      const body={action}
      if(file){
        if(!file.size||file.size>1468006)throw Error('请选择非空、最多 1.4 MiB 的归档。更大文件可用 causal-roles --from-archive 读取。')
        if(!/\.(zip|jsonl)$/i.test(file.name))throw Error('请选择 .trajectory.zip 或 .trajectory.jsonl 文件。')
        const bytes=new Uint8Array(await file.arrayBuffer())
        let content=''
        for(let i=0;i<bytes.length;i+=8192)content+=String.fromCharCode(...bytes.subarray(i,i+8192))
        body.archive_base64=btoa(content)
      }
      const data=await load('swarm',body)
      const selected=p.find('[data-swarm-select][aria-pressed=true]')?.dataset.swarmSelect
      p.result.innerHTML=swarmEvidence(data,action)
      if(action==='run'&&data.zip){
        p.result.insertAdjacentHTML('beforeend', '<div class="fx-row">'+btn('kit','下载独立复验包')+
          '<small>用 Python 复查四个订单场景，含独立 pytest 测试。</small></div>')
        p.on('kit',()=>save('Swarm-Incident-recheck.zip',Uint8Array.from(atob(data.zip),c=>c.charCodeAt(0)),'application/zip'))
      }
      p.find('.fx-dag').tabIndex=0
      p.result.querySelectorAll('[data-swarm-select]').forEach(b=>b.onclick=()=>select(b.dataset.swarmSelect))
      if(selected)select(selected)
      read.hidden=action==='read'
      read.textContent='恢复预录'
      status.textContent=''
    }catch(err){
      read.hidden=false
      read.textContent='重新读取预录'
      status.className='fx-error'
      status.textContent=(action==='run'?'重跑失败。':'读取失败。')+err.message+(p.result.childElementCount?' 下方仍是上次结果。':'')
    }finally{
      read.disabled=run.disabled=upload.disabled=false
    }
  }
  p.on('read',()=>show('read'))
  p.on('run',()=>show('run'))
  upload.onchange=()=>{
    const file=upload.files[0]
    upload.value=''
    if(file)show('archive',file)
  }
  show('read')
}

function causalWorkspace(grid,load){
  const nav=document.createElement('div')
  nav.className='fx-tabs fx-wide'
  nav.setAttribute('role','group')
  nav.setAttribute('aria-label','选择调试方式')
  grid.append(nav)
  const params=new URLSearchParams(location.hash.slice(1))
  async function minimize(el,fn){
    el.textContent='正在读取缩减工具…'
    try{
      const {mountMinimizer}=await import('./minimizer.js')
      mountMinimizer(el,fn,params,{esc,pct,pill,save})
    }catch(err){
      el.textContent='缩减工具未能加载，请重试。'
    }
  }
  const modes=[
    ['外部实测',trialReview],['Swarm 四角色事故',swarmReview],['追查 Agent',traceReview],
    ['最小复现缩减',minimize],['分叉演练',(root,fn)=>debug(root,fn,false)],['分析文件',imports]
  ]
  const sections=modes.map(([label,render])=>{
    const b=document.createElement('button'), el=document.createElement('div')
    b.type='button'
    b.textContent=label
    nav.append(b)
    el.className='fx-grid fx-wide'
    grid.append(el)
    b.onclick=()=>{
      const selected=render===swarmReview?'swarm':render===minimize?'minimize':''
      if((selected||['swarm','minimize'].includes(params.get('case')))&&selected!==(params.get('case')||'')){
        if(selected)params.set('case',selected)
        else params.delete('case')
        if(selected!=='minimize')params.delete('inv_id')
        history.replaceState(history.state,'','#'+params)
      }
      for(const other of sections){
        other.el.hidden=other.el!==el
        other.b.setAttribute('aria-pressed',String(b===other.b))
      }
      if(!el.childElementCount)render(el,load)
    }
    return {b,el}
  })
  const active=params.get('case')==='swarm'?swarmReview:params.get('case')==='minimize'?minimize:trialReview
  sections[modes.findIndex(([,render])=>render===active)].b.click()
}

function debug(grid,load,offline){
  const p=panel(grid,'01  /  WHO & WHEN','定位出错的步骤','切换故障类型。因果图显示原始责任分（CRS），步骤条显示归一化后的占比。',
    btn('single','单因 · 旧缓存')+btn('joint','双因 · 旧缓存 ＋ 未复核权限'),true)
  function solve(scenario,step=2,value=false){
    return p.run(async()=>{
      const {who:w,fields,svg,fork:f}=await load('debug',{scenario,step,value})
      const d=w.diagnosis, multi=w.mode.startsWith('ddmin')
      for(const mode of ['joint','single'])p.find(`[data-fx="${mode}"]`).setAttribute('aria-pressed',mode===scenario)
      p.result.innerHTML=`<div class="fx-line"><strong>${multi?'多因最小集 · ddmin':'单因二分'} · 第 ${w.when_steps.join('、')} 步</strong>
        ${pill(w.reverse_check_reproduced?'撤销后故障复现':'待复核',w.reverse_check_reproduced?'green':'yellow')}</div>
        <p>二分探测 ${d.binary_search_forks} 次。${multi?`只看第 ${d.culprit_step} 步无法解释全部原因。自动转入 ddmin，试验 ${d.ddmin_trials} 次，${w.verified_1_minimal?'已验证集合中每一步都必要。':'最小性待确认。'}`:'旧缓存单独触发了错误交付。'}</p>
        ${img(svg)}
        <div class="fx-steps">${w.step_crs.map(r=>`<button type="button" data-step="${r.step}" aria-pressed="${r.step===step}">
          <small>0${r.step} · ${esc(r.agent)}</small>${esc(r.label)}<meter min="0" max="1" value="${r.crs_normalized}"></meter>
          <span>CRS ${pct(r.crs_normalized)}</span></button>`).join('')}</div>
        <div class="fx-fork"><div><h3>从第 ${step} 步分叉</h3>
          <p>选择上方任一步，修改返回值后重放后续步骤。单次改值仅验证这次交付。</p>
          <div class="fx-row"><label>${fields[step-1]} <select aria-label="分叉返回值">
            <option value="false" ${value?'':'selected'}>false</option><option value="true" ${value?'selected':''}>true</option>
          </select></label>${btn('replay',offline?'查看分叉':'重放分叉',true)}</div></div>
          <div><small>原始交付 → 分叉交付</small><h3>${f.baseline_final_state.sent?'已发出':'未发出'} → ${f.intervened_final_state.sent?'已发出':'未发出'}</h3>
          ${pill(f.flipped_to_pass?'已恢复':'仍未通过',f.flipped_to_pass?'green':'yellow')}
          <small>变更字段 · ${esc(f.changed_keys.join('、')||'无')}</small></div></div>
          <div class="fx-row">${btn('export','下载本场景复盘包')}<small>原始故障 + 模拟工具篡改，含因果图。</small></div>`
      p.result.querySelectorAll('[data-step]').forEach(b=>b.onclick=()=>solve(scenario,+b.dataset.step,!f.baseline_final_state[fields[+b.dataset.step-1]]))
      p.on('replay',()=>solve(scenario,step,p.find('select').value==='true'))
      p.on('export',()=>p.run(()=>bundle(load,{scenario})))
    },'正在定位并验证…')
  }
  p.on('single',()=>solve('single'))
  p.on('joint',()=>solve('joint'))
  solve('joint')
}

function imports(grid,load){
  const p=panel(grid,'02  /  IMPORT','分析自己的文件','选择 Python 或 Node 服务的代理录盘（.jsonl）、OpenTelemetry 的 gen_ai.* 轨迹（.json）或 Python 源码（.py）。只在本机分析，源码不会运行，临时副本随检查结束清除。',files('.jsonl,.json,.py','选择一个文件'),true)
  p.upload(async(text,name)=>{
    const body=readTrace(text,name)
    const data=await load('inspect',body)
    if(data.proxy){
      const r=data.proxy
      p.result.innerHTML=stats([['录盘事件',r.total_events],['工具调用',r.tool_calls],['影子拦截',r.shadow_blocked],
        ['隔离调用',r.quarantined_calls],['DLP 告警',r.dlp_events],['工作区变化',r.workspace_changes]])+
        `<p>已隔离工具 · ${esc(r.quarantined_tools.join('、')||'无')}</p>${btn('summary','下载录盘摘要')}`
      p.on('summary',()=>save('proxy-summary.json',JSON.stringify(r,null,2),'application/json'))
    }else{
      if(data.harness){
        const h=data.harness
        p.result.innerHTML=`<h3>事故 DNA · ${data.dna.matched_count} 处命中</h3>
          <p>${esc(Object.entries(data.dna.by_dna).map(([id,n])=>id+' × '+n).join('、')||'当前规则未命中')}</p>
          <p>探针脚手架 · ${esc(h.status)} ${esc(h.missing_imports?.join('、'))}</p>
          ${h.script?`<small>将原文件命名为 main.py，和探针放在同一目录。执行前请检查源码与依赖。</small>${btn('probe','下载探针脚本')}`:''}`
        p.on('probe',()=>save('probe.py',h.script))
      }else{
        p.result.innerHTML=stats([['轨迹节点',data.nodes],['依赖边',data.edges],['错误',data.summary.error_count]])+img(data.svg)
      }
      p.result.insertAdjacentHTML('beforeend',btn('export','导出本文件复盘包'))
      p.on('export',()=>p.run(()=>bundle(load,body)))
    }
    return '已分析 '+name
  })
}

function radar(grid,load,offline){
  const p=panel(grid,'A  /  B','对比发布风险','示例包含 3 个配对用例，每个版本各执行 4 次。切换候选表现，查看门禁建议。',
    btn('safe','表现稳定')+btn('flaky','偶发失败')+btn('fail','稳定回归')+(offline?'':files('.json','导入对照 JSON')),true)
  async function compare(body){
    const r=await load('radar',body),a=r.radar_axes,ci=r.statistics.paired_pass_pow_k_delta_ci95
    const [label,color]=({safe_to_migrate:['可迁移','green'],hold_flaky:['暂缓并复核','yellow'],block_regression:['阻止回归','red']})[r.verdict]
    for(const id of ['safe','flaky','fail'])p.find(`[data-fx="${id}"]`).setAttribute('aria-pressed',id===body.scenario)
    p.result.innerHTML=`<div class="fx-line"><h3>${label}</h3>${pill(r.verdict,color)}</div>
      ${stats([['通过率 A → B',pct(a.pass_rate_baseline)+' → '+pct(a.pass_rate_candidate)],
        ['pass² A → B',pct(a.pass_pow_k_baseline)+' → '+pct(a.pass_pow_k_candidate)],['工具调用漂移',pct(a.tool_call_drift)]])}
      <p>pass² 差值的 95% 区间 · ${ci?`[${pct(ci.low)}, ${pct(ci.high)}]`:'数据不足'}。按 ${r.statistics.paired_pass_pow_k_cases} 例配对重采样 ${ci?.samples||0} 次，小样本结果仅供参考。</p>
      <p>新增工具 · ${esc(a.added_tools.join('、')||'无')}　移除工具 · ${esc(a.removed_tools.join('、')||'无')}</p>
      ${r.cases.map(c=>`<div class="fx-line"><span>${esc(c.case_id)}</span>
        <span>A ${c.baseline.passes}/${c.baseline.trials} → B ${c.candidate.passes}/${c.candidate.trials}
        ${pill(c.candidate.stability,c.candidate.stability==='flaky'?'yellow':c.regressed?'red':'')}</span></div>`).join('')}
      ${r.reasons.length?`<small>${esc(r.reasons.join(' · '))}</small>`:''}`
  }
  for(const scenario of ['safe','flaky','fail'])p.on(scenario,()=>p.run(()=>compare({scenario})))
  p.upload(async(text,name)=>{
    const input=JSON.parse(text)
    if(!Array.isArray(input?.baseline)||!Array.isArray(input?.candidate))throw Error('需要 baseline 和 candidate 两组用例。')
    await compare(input)
    return '已对比 '+name
  })
  p.run(()=>compare({scenario:'flaky'}))
  if(!offline){
    const example={case_id:'search',outcomes:[true,true,true,true],tool_calls:['read']}
    p.result.insertAdjacentHTML('afterend',`<details><summary>对照文件格式</summary><pre>${esc(JSON.stringify({baseline:[example],candidate:[{...example,outcomes:[true,false,true,true]}]},null,2))}</pre></details>`)
  }
}

function workshop(grid,load,offline){
  const p=panel(grid,'01  /  CONNECT','连接 MCP 与插件','填写工具可访问的本地项目目录。首轮固定指纹，后续变更进入隔离检查。配置文件需在自己的开发工具中启用。',
    `<input type="text" value="./my-project" aria-label="项目目录">${btn('config','生成 mcp.json',true)}${btn('plugin','查看插件代码')}`,true)
  p.on('config',()=>{
    const path=p.find('input').value.trim()
    if(!path||path.startsWith('-')){p.result.textContent='请填写有效目录。';return}
    const config=connectionConfig(path)
    p.result.innerHTML=`<pre>${esc(config)}</pre>${btn('download','下载 mcp.json')}`
    p.on('download',()=>save('mcp.json',config,'application/json'))
  })
  p.on('plugin',()=>{
    p.result.innerHTML=`<p>在含 plugins/flight-recorder 的源码根目录加载插件清单。</p>
      <pre>${esc(pluginCode)}</pre>${btn('download','下载 Python 示例')}`
    p.on('download',()=>save('load_plugin.py',pluginCode))
  })
  const check=panel(grid,'02  /  VERIFY','生态自检','读取 MCP 工具列表，使用 JiuwenSwarm 官方脚本检查 counterfactual-bug-hunt 0.8.0。',btn('verify',offline?'查看构建时校验':'运行本机自检',true))
  check.result.innerHTML='<p>插件提供 3 个 Rail，覆盖飞行记录、自进化与长期记忆。</p><small>安全技能 · mcp-supply-chain-guard / dreaming-memory-guard</small>'
  check.on('verify',()=>check.run(async()=>{
    const {audit,validator,matrix,example_guard}=await load('workshop',{})
    const ok=validator.status==='passed'
    check.result.innerHTML=`<div class="fx-line">MCP · ${audit.tools_audited} 个工具 ${light(audit.light)}</div>
      <div class="fx-line">validate_swarmskill ${pill(validator.status,ok?'green':'yellow')}</div>
      <small>${esc(validator.reason)}</small>
      <details><summary>工具与插件清单</summary><p>${esc(Object.keys(audit.fingerprints).join(' · '))}</p>
      <p>FlightRecorderRail / FlightEvolutionGateRail / DreamingMemoryGuardRail</p>
      <p>mcp-supply-chain-guard / dreaming-memory-guard</p></details>
      <details><summary>OWASP 风险映射 · ${matrix.length} 项</summary>
      ${matrix.map(row=>`<p>${pill(row.id)} ${esc(row.name)} · ${esc(row.coverage)}<small>${esc(row.modules.join(' / '))}</small></p>`).join('')}</details>
      ${example_guard.flagged?`<p>${pill('ASI09 · 需复核','yellow')} 反例演示</p><small>“缓存导致故障”被直接标记为已确认，缺少证据引用和反向验证。</small>`:''}`
  },'正在自检工具服务与 SwarmSkill…'))
  const out=panel(grid,'03  /  EXPORT','完整复盘包','以双因故障和模拟工具篡改为例，运行 full-forensics 并核验摘要。实际文件请在因果调试页导入。',btn('bundle','下载示例 ZIP',true))
  out.result.innerHTML='<p>Markdown · HTML 内嵌因果图 · SARIF 2.1.0 · JUnit XML · JSON 摘要 · in-toto 回执</p><small>回执仅校验摘要完整性，不含身份签名。</small>'
  out.on('bundle',()=>out.run(()=>bundle(load,{scenario:'joint'})))
}

export function mountForensics(host,view,load,offline=false){
  const heading=view==='causal'&&!offline
    ? ['因果调试','从一次异常出发，找出值得验证的步骤，再看修复和撤销怎样改变结果。']
    : headings[view]
  host.innerHTML=`<div class="fx ${heading?'wb-page':'fx-safe'}">
    ${heading?`<div class="fx-intro"><h1>${heading[0]}</h1><p>${heading[1]}</p></div>`:''}
    <div class="fx-grid"></div></div>`
  const grid=host.querySelector('.fx-grid')
  const render={safe:safeCards,causal:offline?debug:causalWorkspace,radar,workshop}[view]
  render(grid,load,offline)
}
