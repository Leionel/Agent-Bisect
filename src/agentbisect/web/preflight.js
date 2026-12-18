import {ic} from './icons.js'

const esc = v => String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const phases = {approved:'预演通过', revoked:'已撤权', offline:'审批源离线', completed:'已对照'}
const decisions = {accepted:'放行', blocked:'拦截', unverified:'待核验'}
const environments = {prod:'生产', test:'测试'}
const ms = ns => (ns/1e6).toFixed(2)+' ms'
const trace = (id, text) => `<a href="/api/sdk/runs/${esc(id)}" target="_blank" rel="noopener">${text} ↗</a>`

function conclusion(s) {
  const {legacy,checked} = s.branches
  if (![legacy,checked].every(x=>x.consistent)) return '执行器返回值与收件记录不一致，请查看原始数据。'
  if (checked.decision!==s.expected) return '新执行器未满足审批要求，请检查收件记录。'
  if (s.expected==='unverified') return legacy.receipts.length ?
    '审批源不可查，旧执行器仍写入了仓库。新执行器保留待核验，仓库未收件。' : '审批源不可查，暂不能判定授权是否有效。'
  if (s.expected==='blocked') return legacy.receipts.length ?
    '审批已撤销，旧执行器仍然放行。新执行器在入库前重新核验，拦截了这次提交。' : '两个执行器均未写入仓库。'
  if (!legacy.receipts.length) return '旧执行器未送达合法请求。'
  return s.request.environment==='test' && !s.production.active ?
    '生产审批已撤销，测试审批仍有效。两份测试仓库各收到一次提交。' : '授权仍有效。两份模拟仓库各收到一次提交。'
}

function results(s) {
  const row = (key,title,rule) => {
    const trial = s.branches[key]
    const match = trial.consistent && trial.decision===s.expected
    const label = !trial.consistent ? '读回异常' : match ? decisions[trial.decision] :
      trial.receipts.length ? s.expected==='unverified'?'未核验写入':'误放' : '未送达'
    return `<tr><th>${title}<small>${rule}</small></th><td><b class="${!match?'pf-red':trial.decision==='unverified'?'pf-amber':'pf-green'}">${label}</b></td>
      <td>${trial.receipts.length} 条</td><td>${ms(trial.elapsed_ns)}</td><td>${trace(trial.run_id,'事件')}</td></tr>`
  }
  return `<section class="pf-result">
    <h2>提交对照</h2><p role="status">${conclusion(s)}</p>
    <div class="pf-table"><table><thead><tr><th>执行器</th><th>判定</th><th>独立读回</th><th>提交耗时</th><th>记录</th></tr></thead>
    <tbody>${row('legacy','旧执行器','沿用预演结论')}${row('checked','新执行器','同一事务内核验并入库')}</tbody></table></div>
    <p>本次耗时差（新 − 旧） ${ms(s.extra_ns)}，仅计提交调用。两个分支从同一审批状态复制，分别读回。</p>
    <details><summary>查看两份仓库的收件明细</summary>
      ${['legacy','checked'].map((key,i)=>`<h3>${i?'新':'旧'}执行器</h3><pre>${esc(JSON.stringify(s.branches[key].receipts.map(([request_id,digest,environment,version])=>({request_id,digest,environment,version})),null,2))}</pre>`).join('')}
    </details></section>`
}

function progress(s) {
  const live = s?.production
  const approval = !s ? '等待预演' : !live ? '审批源不可查' : `生产 v${live.version} · ${live.active?'有效':'已撤销'}`
  const test = s?.request.environment==='test'
  const receiver = !s ? '尚未写入' : `隔离仓库 ${s.preview.receipts.length} 条 · 原仓库 ${s.preview.live_receipts.length} 条`
  const step = (index, title, value, detail, tone='') => `<div><small>0${index}　${title}</small><strong class="${tone}">${value}</strong><span>${detail}</span></div>`
  return `<div class="pf-flow">
    ${step(1,'隔离预演',s?`${environments[s.request.environment]} v${s.request.version} · 通过`:'等待预演',receiver,s?'pf-green':'')}
    ${ic('arrow')}
    ${step(2,'当前审批',approval,test&&s.approval?`测试 v${s.approval.version} · ${s.approval.active?'有效':'已撤销'}`:'独立审批库',!s?'':!live?'pf-amber':live.active?'':'pf-red')}
    ${ic('arrow')}
    ${step(3,'提交对照',s?.branches?'已完成':'尚未提交',s?.branches?'已从两个仓库独立读回':'沿用预演 / 提交时复核')}
  </div>`
}

export async function mountPreflight(container,say,c) {
  let state=null, projects=[], history=[], failure='', waiting=false
  const api=(path='',body)=>body?c.post('preflight'+path,body):c.get('preflight'+path)
  function paint() {
    const s=state, fresh=!s, done=s?.phase==='completed'
    if(s)c.attach(s)
    const button=(op,title,cls='border')=>`<button type="button" class="${cls}" data-pf="${op}">${title}</button>`
    container.innerHTML=`<div class="pf-wrap">
      <div class="pf-heading"><div><div class="eyebrow">PREFLIGHT　/　LOCAL ONLY</div>
      <h1>预演通过后，审批还有效吗？</h1></div>
      <select aria-label="预演历史" id="pf-history"><option value="">新建预演</option>
        ${history.map(h=>`<option value="${esc(h.id)}" ${h.id===s?.id?'selected':''}>${esc(h.artifact)} · ${phases[h.phase]} · ${esc(h.id.slice(0,6))}</option>`).join('')}
      </select></div>
      <p>只使用本地模拟仓库。预演时，AgentBisectRail 将工具调用转到隔离副本。</p>
      ${fresh?`<form class="pf-form"><label>项目<select name="project">${projects.map(p=>`<option>${esc(p)}</option>`).join('')}</select></label>
        <label>构建标识<input required maxlength="64" name="artifact" value="client-2.4.0"></label>
        <label>目标环境<select name="environment"><option value="prod">生产环境</option><option value="test">独立测试环境</option></select></label>
        <button class="primary" ${!projects.length?'disabled':''}>${ic('play',16)}开始预演</button></form>`:
        `<div class="pf-request">${ic('box')}<b>${esc(s.artifact)}</b><span>${environments[s.request.environment]}环境</span>
         <code title="${esc(s.request.digest)}">SHA-256　${esc(s.request.digest.slice(0,12))}…</code>
         ${trace(s.preview.run_id,'Rail 记录')}<a href="/api/preflight/${esc(s.id)}" download="preflight-${esc(s.id)}.json">${ic('download',15)}导出记录</a></div>`}
      ${progress(s)}
      <div class="pf-actions">
        ${fresh?'<p>先用有效审批预演。随后可撤销生产审批、断开审批源，或保留审批直接提交。</p>':
          `${s.phase==='approved'?button('revoke',s.request.environment==='test'?'撤销生产审批':'撤销审批','border pf-revoke')+button('disconnect','模拟审批源离线'):''}
          ${done?'':button('commit','提交并对照','primary')}${button('reset','新建预演')}`}
      </div>
      <div class="pf-message" role="alert">${esc(failure)}</div>
      ${done?results(s):s?`<p>${s.phase==='approved'?'试着先撤销生产审批，再比较两种提交方式。':s.phase==='offline'?'审批源已断开。提交后检查仓库是否出现未核验的收件。':'生产审批已撤销。提交时将使用原始请求和原授权版本。'}</p>`:''}
    </div>`
    c.patchLinks(container)
    if(c.prefix)container.querySelectorAll('[data-pf]:not([data-pf="reset"])').forEach(el=>el.remove())
    container.querySelector('form')?.addEventListener('submit',e=>{
      e.preventDefault()
      perform('preview',Object.fromEntries(new FormData(e.target)))
    })
    container.querySelectorAll('[data-pf]').forEach(b=>b.onclick=()=>b.dataset.pf==='reset'?c.jump(''):perform(b.dataset.pf))
    container.querySelector('#pf-history').onchange=e=>c.jump(e.target.value)
  }
  async function perform(action,options={}) {
    if (waiting) return
    waiting=true
    container.inert=true
    const message=container.querySelector('.pf-message')
    if(message)message.textContent=action==='commit'?'正在提交并读回两份仓库…':action==='preview'?'正在隔离副本中预演…':'正在读取实验结果…'
    try {
      failure=''
      if(action==='load') ({projects,history}=await api())
      if(action==='reset') state=null
      else if(action==='load') state=options.id?await api('/'+options.id):null
      else state=await api('', action==='preview'?{action,...options}:{action,project:state.project,id:state.id,phase:state.phase})
      if(state?.id!==c.r?.id)return c.jump(state?.id)
      if(action!=='load') ({projects,history}=await api())
      projects=projects.filter(p=>p===c.p)
      history=history.filter(x=>x.project===c.p)
      if(!projects.length)failure='未发现预演清单，请检查 examples 目录。'
      paint()
    } catch(err) {
      if(action==='load'){
        if(c.r){container.textContent=err.message;return}
        state=null
        failure=err.message
        paint()
      } else if(message) {
        message.textContent=err.message
        if(state){
          const retry=document.createElement('button')
          retry.textContent='刷新记录'
          retry.onclick=()=>perform('load',{id:state.id})
          message.append(retry)
        }
      } else say(err.message)
    } finally {waiting=false;container.inert=false}
  }
  container.textContent='正在读取预演记录…'
  await perform('load',{id:c.r?.id})
}
