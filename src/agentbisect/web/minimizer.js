// The API resolves investigation and source IDs. The page never supplies a host path or command.
export function mountMinimizer(el,load,params,{esc,pct,pill,save}){
  const project=params.get('p'), linked=params.get('inv_id')
  const modes=[['demo','示例'],['investigation','调查单'],['workspace_files','追踪文件'],['custom','粘贴数据']]
  el.innerHTML=`<section class="fx-card fx-wide fx-mini">
    <form>
      <fieldset>
        <legend>缩减失败样本</legend>
        <div class="fx-mini-modes" role="group" aria-label="选择缩减来源">
          ${modes.map(([v,k])=>`<button type="button" data-mode="${v}">${k}</button>`).join('')}
        </div>
        <div data-input></div>
        <button class="fx-primary" type="submit">缩减并验证</button>
      </fieldset>
      <div role="status"></div>
    </form>
    <div class="fx-mini-result" aria-live="polite"></div>
  </section>`
  const find=s=>el.querySelector(s), field=name=>find(`[name="${name}"]`)
  const input=find('[data-input]'), form=find('form'), status=find('[role=status]')
  const submit=find('[type=submit]'), result=find('.fx-mini-result')
  const list=(rows,id)=>rows.map(r=>`<option value="${esc(r.id)}" ${r.id===id?'selected':''}>${esc(r.label)} · ${esc(r.id.slice(0,8))}</option>`).join('')
  const picker=(label,values,id)=>`<label>${label}<select name="selection">${list(values,id)}</select></label><div data-detail></div>`
  const triggers=value=>`<label>同时保留的内容<small>每行一个片段，所有片段都必须出现。</small>
      <textarea name="needles" rows="2" required placeholder="例如 cache_miss">${esc(value)}</textarea></label>`
  const tracking=`<a href="#${esc(new URLSearchParams({p:project,t:'project',view:'tracking'}))}">打开文件与仓库</a>`
  let mode, revision
  function clear(){
    status.textContent=''
    status.className=''
    result.innerHTML=`<h3>复验结果</h3>
      <p>缩减后会逐项删除再试一次，确认保留的每一项都不可少。</p>
      <ol><li><b>原始样本</b>　确认判据会被触发</li>
      <li><b>空白对照</b>　移除所有候选，判据应消失</li>
      <li><b>反向删除</b>　每次少一项，判据都应消失</li></ol>
      <small>${mode==='workspace_files'?'检查脚本和固定输入始终保留，缩减比例只统计候选文件。':'这里只验证指定片段仍然存在。不会重跑 Agent 或判断业务根因。'}</small>`
  }
  function message(text,error=false){
    status.className=error?'fx-error':''
    status.textContent=text
  }
  async function busy(fn,notice){
    const box=find('fieldset')
    if(box.disabled)return
    box.disabled=true
    form.setAttribute('aria-busy','true')
    message(notice)
    try{await fn();message('')}
    catch(err){message(err instanceof SyntaxError?'无法解析 JSON，请检查引号和数组格式。':err.message,true)}
    finally{box.disabled=false;form.removeAttribute('aria-busy')}
  }

  async function detail(){
    clear()
    submit.hidden=true
    const target=find('[data-detail]'), id=field('selection').value
    target.replaceChildren()
    if(mode==='investigation'){
      const {steps}=await load('minimize-sources',{project,inv_id:id})
      const kinds=[...new Set(steps.map(s=>s.kind))]
      target.innerHTML=`<small>读取 ${steps.length} 个事件，只提取事件类型、角色和证据引用。</small>
        <details><summary>查看事件时间线</summary><pre>${steps.map(s=>esc([s.seq,s.actor,s.kind,s.tool,s.run_id,s.status].filter(Boolean).join(' · '))).join('\n')}</pre></details>
        ${triggers(kinds.slice(-2).join('\n'))}
        <small><a href="#${esc(new URLSearchParams({p:project,t:'debug',inv:id}))}">返回这张调查单</a></small>`
    }else{
      const source=await load('minimize-sources',{project,source_id:id})
      const entries=source.files.filter(n=>n.endsWith('.py'))
      revision=source.revision
      if(!entries.length||source.files.length<2){
        target.innerHTML=`<p>需要一个 Python 检查脚本和至少一个 UTF-8 候选文件。请添加后重新扫描。</p>${tracking}`
        return
      }
      const options=entries.map(n=>`<option ${n==='runner.py'?'selected':''}>${esc(n)}</option>`).join('')
      target.innerHTML=`<div class="fx-mini-pair">
          <label>只读 Python 入口<select name="entry">${options}</select></label>
          <label>预期退出码<input name="code" type="number" required value="1" min="1" max="125"></label>
        </div>
        <details><summary>检查脚本要求与示例</summary>
          <small>仅限相对路径 Path 读取、JSON、条件与退出。触发时应返回预期退出码，否则正常退出 0。</small>
          <pre>from pathlib import Path
bad = Path("stale.txt").is_file()
raise SystemExit(1 if bad else 0)</pre>
          <label>断言消息（可选）<input type="text" name="assertion" placeholder="仅用于 assert 失败，退出码为 1"></label>
        </details>
        <label>输入文件<small>最多选 64 个文件共 2 MiB，固定文件不会被删除。</small></label>
        <div class="fx-mini-files" data-files></div>
        <label class="fx-mini-confirm"><input type="checkbox" name="confirm" required>我已核对所选文件，同意在临时副本运行检查并打包保留项。</label>`
      const redraw=()=>{
        const inputs=source.files.filter(n=>n!==field('entry').value)
        find('[data-files]').innerHTML=inputs.map(n=>`<label><span>${esc(n)}</span>
          <select name="file" data-file="${esc(n)}" aria-label="${esc(n)} 的用途">
            <option value="">忽略</option><option value="candidate">候选</option><option value="keep">固定</option>
          </select></label>`).join('')
        field('confirm').checked=false
      }
      field('entry').onchange=redraw
      redraw()
    }
    submit.hidden=false
  }

  async function select(value){
    mode=value
    clear()
    submit.hidden=true
    for(const btn of el.querySelectorAll('[data-mode]'))btn.setAttribute('aria-pressed',String(btn.dataset.mode===mode))
    if(mode==='demo'){
      input.innerHTML=`<h3>旧缓存与授权绕过</h3>
        <p>从 8 步合成轨迹中，找出同时保留这两条标记的必要步骤。</p>
        <pre>STALE_CACHE_SNAPSHOT\nUNCHECKED_POLICY_OVERRIDE</pre>
        <small>只在本机匹配文本。示例不需要模型或 API 密钥。</small>`
    }else if(mode==='custom'){
      input.innerHTML=`<label>数据格式<select name="kind"><option value="text">文本 · 按行</option><option value="steps">JSON · 步骤对象数组</option></select></label>
        <label>原始样本<textarea name="data" rows="5" required maxlength="200000" placeholder="粘贴错误日志或轨迹"></textarea></label>
        ${triggers('')}`
    }else{
      input.replaceChildren()
      const {sources,investigations}=await load('minimize-sources',{project})
      const inv=mode==='investigation', rows=inv?investigations:sources
      if(!rows.length){
        input.innerHTML=`<p>${inv?'当前项目还没有调查单，先从一条失败记录发起调查。':'当前项目还没有可用的本地目录或已同步云盘。请添加来源并扫描。'}</p>${tracking}`
        return
      }
      input.innerHTML=picker(inv?'当前项目的调查单':'本地或同步目录',rows,inv?linked:null)
      field('selection').onchange=()=>busy(detail,'正在读取来源…')
      if(inv&&linked&&!rows.some(r=>r.id===linked)){
        field('selection').insertAdjacentHTML('afterbegin','<option selected disabled>请选择调查单</option>')
        throw Error('链接中的调查单不可用，请重新选择。')
      }
      return detail()
    }
    submit.hidden=false
  }

  function payload(){
    const body={export_bundle:true}
    if(mode==='demo')return {...body,mode:'demo'}
    if(mode==='workspace_files'){
      const names=kind=>[...el.querySelectorAll('[data-file]')].filter(s=>s.value===kind).map(s=>s.dataset.file)
      if(!names('candidate').length)throw Error('请先将至少一个文件设为候选。')
      return {...body,project,kind:mode,source_id:field('selection').value,revision,entry:field('entry').value,
        expected_exit:field('code').valueAsNumber,assertion:field('assertion').value,
        candidate_files:names('candidate'),keep_files:names('keep'),confirm:field('confirm').checked}
    }
    body.needles=field('needles').value.split('\n').filter(Boolean)
    if(mode==='investigation')return {...body,kind:'steps',inv_id:field('selection').value,project}
    const kind=field('kind').value, raw=field('data').value
    return {...body,kind,granularity:'line',[kind]:kind==='text'?raw:JSON.parse(raw)}
  }

  function show(data){
    const r=data.result, verify=data.verification
    const text=data.kind==='text', file=data.kind==='workspace_files'
    const from=text?r.original_chars:r.original_count, to=text?r.minimized_chars:r.minimized_count
    const unit=text?'字符':file?'个候选文件':'步'
    const badge=(k,v)=>pill(k+(v?' ✓':' · 待确认'),v?'green':'yellow')
    const preview=text?r.minimized_text:file?[...r.keep_files.map(n=>'固定   '+n),...r.minimal_files.map(n=>'保留   '+n)].join('\n'):
      r.minimal_steps.map((s,i)=>`#${r.kept_step_indices[i]}  ${JSON.stringify(s)}`).join('\n')
    result.innerHTML=`<h3>复验结果</h3>
      <div class="fx-mini-gain"><strong>${pct(r.reduction_ratio)}</strong> 已缩减</div>
      <div class="fx-mini-bar"><i style="width:${Math.max(0,Math.min(100,to/from*100))}%"></i></div>
      <p>${from} → ${to} ${unit} · ${r.trials} 次搜索试验</p>
      <div class="fx-row">${badge('1-minimal',r.verified_1_minimal)}${badge('反向删除',r.reverse_drop_verified)}</div>
      <p>${file?`保留项触发退出码 ${esc(verify.expected_exit)}，空白对照和逐项删除均退出 0。`:'保留项满足所有片段。空白对照和逐项删除均不满足。这里只复验文本判据。'}</p>
      <details open><summary>保留的${text?'文本':file?'文件':'步骤'}</summary><pre>${esc(preview)}</pre></details>
      <button type="button" data-download class="fx-primary">下载最小复现 ZIP</button>
      <small>解压并审阅脚本后，在解压目录运行</small><code>python -I -B repro_verify.py</code>
      <details><summary>查看验证摘要</summary><small>已验证 ${esc(verify.reverse_drop_count)} 个反向删除样本。ZIP SHA-256</small><code>${esc(data.zip_sha256)}</code></details>`
    find('[data-download]').onclick=()=>save(data.filename,Uint8Array.from(atob(data.zip_b64),c=>c.charCodeAt(0)),'application/zip')
  }
  for(const btn of el.querySelectorAll('[data-mode]'))btn.onclick=()=>busy(()=>select(btn.dataset.mode),'正在读取来源…')
  form.oninput=e=>{
    if(mode==='workspace_files'&&field('confirm')&&e.target!==field('confirm'))field('confirm').checked=false
    clear()
  }
  form.onsubmit=e=>{
    e.preventDefault()
    clear()
    busy(async()=>show(await load('minimize',payload())),'正在本机缩减、逐项删除并复验 ZIP 输入…')
  }
  busy(()=>select(linked?'investigation':'demo'),'正在读取来源…')
}
