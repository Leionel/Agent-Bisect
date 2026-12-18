import {ic} from './icons.js'
import {esc,url,link,button,raw,when,roles,labels,checks,mark,route,recordPath} from './shared.js'

const firstFinding=d=>d?.findings?.find(x=>x.carried_outputs&&x.clean_outputs)
function different(a='',b=''){
  const lines=b.split('\n')
  const pos=a.split('\n').findIndex((v,i)=>v!==lines[i])
  const values=[a,b].map(v=>v.split('\n')[pos]||'')
  const metric=values[0].match(/^[-* ]*([^:：]+)[:：]/)?.[1]
  const nums=values.map(v=>v.split(/[:：]/).at(-1).trim())
  return {pos,metric,nums:nums.every(v=>v&&Number.isFinite(Number(v))&&v.length<=10)?nums:[]}
}
export function illustration(d){
  const f=firstFinding(d),file=Object.keys(f?.carried_outputs||{})[0]
  const values=file?different(f.carried_outputs[file],f.clean_outputs[file]).nums:[]
  return `<svg viewBox="0 0 408 184" fill="none" aria-hidden="true">
  <defs><linearGradient id="sheet" x2=".7" y2="1"><stop stop-color="white"/><stop offset="1" stop-color="#dbeaff"/></linearGradient>
    <pattern id="dots" width="13" height="13" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="#b7cdfd"/></pattern></defs>
  <path fill="url(#dots)" d="M10 0h398v184H10z"/>
  <g stroke="#467cff" stroke-width="1.6"><path d="M144 95h44c46 0 18-48 65-48h39M184 95c46 0 18 46 65 46h39"/>
  <g fill="#fff"><circle cx="188" cy="95" r="4"/><circle cx="277" cy="47" r="4"/><circle cx="277" cy="141" r="4"/></g></g>
  ${[32,16,0].map((y,i)=>`<g transform="translate(13 ${y})"><path d="M19 77v6l77 41q4 2 8 0l76-41v-6" fill="#abc6ff" stroke="#6997f8"/>
  <path d="M20 74 97 34q3-2 6 0l76 40q5 3 0 6l-76 40q-3 2-6 0L20 80q-5-3 0-6" fill="${i===2?'url(#sheet)':'#d1e1ff'}" stroke="#719af7"/></g>`).join('')}
  <g transform="matrix(.92 -.48 .92 .48 54 76)" stroke="#729eff"><rect width="54" height="49" rx="3" fill="#fff"/>
  <path d="M0 0h54v11H0z" fill="#457aff"/><path d="M18 11v38m18-38v38M0 24h54M0 36h54"/><path d="M36 24h18v12H36z" fill="#83afff"/></g>
  ${[0,1].map(i=>`<g transform="translate(284 ${24+i*94})"><rect width="104" height="46" rx="9" stroke="#b8ceff" fill="white"/>
  ${values.length?`<text x="52" y="30" fill="${i?'#087d6a':'#cd4248'}" text-anchor="middle" font-size="22" font-weight="650">${esc(values[i])}</text>`:
   '<path stroke="#6697fc" stroke-width="3" stroke-linecap="round" d="M18 15h64M18 24h30M18 32h46"/>'}</g>`).join('')}</svg>`
}
const files=(d)=>d.candidates?.report_files||[]
const preview=async(c,id,file)=> (await c.get('sdk/runs/'+id+'/artifact/after/'+file.split('/').map(encodeURIComponent).join('/')+'?preview=1')).text
const scenario=d=>d.trials.find(t=>t.role==='carried_state_probe')?.mutation
const cf=d=>d.trials.find(t=>t.matches_clean_control)||d.trials.find(t=>t.role==='counterfactual')
const change=t=>t?.remove_state?'移除 '+t.remove_state:t?.arg?`${t.tool} · ${t.arg} = ${t.to}`:'干预'
const badge=d=>d.mode==='stub'?'离线实验':'模型实测'
const save=(r,short=false)=>r.saved?button('remove','移出用例','minus'):button('save',short?'保存用例':'保存用例并验证','shield',short?'border':'primary')
const allTrials=d=>[{role:'baseline',run_id:d.baseline_run_id},...d.trials]
const trialList=(c,d)=>allTrials(d).map(t=>link(c.runLink(t.run_id),(roles[t.role]||t.role)+'　'+t.run_id.slice(0,8),'log','wb-run')).join('')
function diff(texts,names){
  const lines=texts.map(t=>t?.trimEnd().split('\n')||[])
  return `<div class="wb-diff">${lines.map((a,i)=>`<div><h4>${names[i]}</h4><pre>${a.map((line,n)=>`<span class="${line===lines[1-i][n]?'':'highlight'}"><i>${n+1}</i>${esc(line)}</span>`).join('')||'未取得文本'}</pre></div>`).join('')}</div>`
}
function flow(c,d,branches,numbers,metric,m,protectedPair){
  return `<div class="wb-flow">
    <a href="${esc(url(c.runLink(d.baseline_run_id)))}" class="wb-seed"><i>${ic('file',20)}</i><strong>${esc(m?.file||'起始运行')}</strong><small>${m?esc(m.column)+'　'+esc(m.old)+' → '+esc(m.new):d.baseline_run_id.slice(0,8)}</small></a>
    <svg viewBox="0 0 100 120" preserveAspectRatio="none" aria-hidden="true">${branches.map((t,i)=>{
      const y=120*(i+.5)/branches.length
      return `<path d="M0 60H19C54 60 39 ${y} 77 ${y}H100" stroke="${i===2?'#3763ff':'#8aa2cf'}" stroke-width="1.6" fill="none" vector-effect="non-scaling-stroke" />`
    }).join('')}</svg>
    <div class="wb-nodes">${branches.map((t,i)=>`<a class="wb-node ${i===2?'fix':''}" href="${esc(url(c.runLink(t.run_id)))}">
      <div><b>${roles[t.role]}</b><small>${i===2?esc(change(t.intervention)):esc(metric||t.run_id.slice(0,8))}</small></div>
      <strong class="${protectedPair?(i===1&&d.checks.non_interference==='fail'?'red':''):i===0&&d.checks.state_consistency==='fail'?'red':i===1||t.matches_clean_control?'green':''}">${esc(numbers[i]||'查看')}</strong>${ic('right',15)}</a>`).join('')}</div>
    </div>`
}
export async function drawDiagnosis(el,c,d){
  const {r,q,p,prefix,project}=c
  const failed=d.checks.state_consistency==='fail'
  const pair=keys=>keys.map(k=>d.trials.find(t=>t.role===k))
  const protectedRuns=pair(['repeat','non_interference'])
  const canCompare=protectedRuns.every(Boolean)
  const protectedPair=canCompare&&(q.pair==='protected'||(!q.pair&&!failed&&d.checks.non_interference==='fail'))
  const branches=protectedPair?protectedRuns:pair(['carried_state_probe','clean_seed_control'])
  const m=protectedPair?branches[1].mutation:scenario(d)
  const fix=protectedPair?null:cf(d),supported=fix?.matches_clean_control
  if(fix)branches.push(fix)
  const candidates=d.candidates?.bool_toggles||[]
  const local=!prefix&&d.mode==='stub'&&project.capabilities.includes('sdk')
  const options=candidates.map((x,i)=>`<option value="${i}">${esc(change(x))}</option>`).join('')
  const file=files(d).includes(q.file)?q.file:files(d)[0]
  const parent=c.related('diag',r.parent)
  const message=protectedPair?({fail:'只改无关字段，报告也发生了变化',pass:'只改无关字段，报告保持一致'}[d.checks.non_interference]||'还缺少可判定的证据'):
    failed?'输入变了，报告没有同步更新':d.checks.state_consistency==='pass'?'两条路径的结果一致':'还缺少可判定的证据'
  const f=protectedPair?null:firstFinding(d)
  const content=file?await Promise.all(branches.map((t,i)=>{
    const known=[f?.carried_outputs,f?.clean_outputs][i]?.[file]
    return known??(t?preview(c,t.run_id,file).catch(()=>null):null)
  })):[]
  const {nums,metric,pos}=different(content[0]||'',content[1]||'')
  const third=content[2]?.split('\n')[pos]?.split(/[:：]/).at(-1).trim()
  const page=['diff','runs','report'].includes(q.panel)?q.panel:'diff'
  const amended=!!fix&&q.pair!=='original'
  const tab=(id,name)=>link({...q,panel:id},name,null,page===id?'active':'')
  el.innerHTML=`<div class="wb-lab"><div class="wb-work">
    <div class="wb-heading"><h1>${message}</h1><p>${badge(d)}　/　${when(r)}　/　${allTrials(d).length} 条关联运行</p></div>
    ${branches.every(Boolean)?flow(c,d,branches,[nums[0],nums[1],nums.length&&third?.length<=10?third:null],metric,m,protectedPair):'<p>缺少完整对照，先核对运行记录和输入类型。</p>'}
    <div class="wb-tabs">${tab('diff','报告差异')}${tab('runs','执行记录')}${tab('report','调查详情')}</div>
    <div class="wb-evidence">${page==='runs'?trialList(c,d):page==='report'?raw(d,'展开完整调查')+raw(d.advices,'诊断建议与依据')+(d.llm_synthesis?raw(d.llm_synthesis,'模型分析'):''):
    file?`<div class="wb-line"><div class="wb-flex">${ic('file',16)}<select aria-label="输出文件">${files(d).map(v=>`<option ${v===file?'selected':''}>${esc(v)}</option>`).join('')}</select></div>
      ${fix?link({...q,pair:amended?'original':'fixed'},amended?'查看原始对照':'查看干预结果','swap'):''}</div>
      ${diff([content[0],content[amended?2:1]],protectedPair?['原样重复','只改无关字段']:['保留状态',amended?'参数干预':'干净重建'])}`:'缺少可比较的报告文件。请查看执行记录。'}</div>
  </div><section class="wb-advisor">
    <h2>${ic('flask',21)}实验与证据</h2>
    <h3>${protectedPair?'无关字段对照':supported?'干预后与干净重建一致':fix?'这次干预未能对齐':failed?'两条路径出现差异':'本次检查'}</h3>
    <p>${m?esc(m.file)+' 的 '+esc(m.column)+' 从 '+esc(m.old)+' 改为 '+esc(m.new)+'。':''}${nums.length?esc(metric||'报告值')+' 分别为 '+esc(nums.join(' 和 '))+'。':''}</p>
    ${f?.unchanged_state_files?.length?`<p>保留状态时未更新的文件</p><code>${esc(f.unchanged_state_files.join(', '))}</code>`:''}
    ${fix?`<div class="wb-rule"><b>${esc(change(fix.intervention))}</b><p>本次只改变试跑条件，原检查结论保留。</p></div>`:''}
    ${Object.entries(d.checks).map(([key,val])=>`<div class="wb-result"><span>${esc(checks[key]||key)}</span>${mark(val)}</div>`).join('')}
    ${canCompare?link({...q,pair:protectedPair?'original':'protected',panel:'diff'},protectedPair?'查看状态一致性对照':'查看无关字段对照','swap','border'):''}
    ${local&&!protectedPair&&failed&&options?`<details ${fix||q.manual?'':'open'}><summary>${fix?'再试一项参数':'建议实验'}</summary>
      <p>复用保留状态分支的运行前快照，只覆盖一个工具参数。离线运行 1 次。</p><select id="wb-choice" aria-label="选择干预参数">${options}</select>
      ${button('intervene','运行对照实验','play',fix?'border':'primary')}</details>`:''}
    ${local&&branches[0]?link(c.runLink(branches[0].run_id,{edit:'before'}),'手动修改条件','settings','border'):''}
    ${prefix&&project.capabilities.includes('sdk')?link(c.create('sdk'),'用当前项目新建调查','plus','border'):''}
    <div class="wb-error" role="alert"></div>
    ${r.saved?link({...q,t:'verify'},'查看已保存用例','shield','primary'):!protectedPair&&!fix&&local&&failed&&options?button('save','保存用例并验证','shield'):save(r)}
    ${parent?link(route(parent),'上一次调查','back'):''}
    <small>${prefix?'只读归档 · ':''}${esc(r.src.label)} / ${r.id}</small>
    </section></div>`
  const picker=el.querySelector('.wb-evidence select')
  if(picker)picker.onchange=()=>location.hash=url({...q,file:picker.value})
}

function verifyDiagnosis(c,d){
  const {r,prefix,q,investigations}=c
  let base=r
  const visited=new Set()
  while(base.operation==='recheck'&&!visited.has(base.id)){
    visited.add(base.id)
    const earlier=c.related('diag',base.parent)
    if(!earlier)break
    base=earlier
  }
  const check=r.operation==='recheck'?r:investigations.find(x=>x.kind==='diag'&&x.operation==='recheck'&&x.parent===r.id&&x.src===r.src)
  const m=scenario(d)
  const cell=(row,state,panel='diff',pair='original')=>row&&state?`<a href="${esc(url(route(row,'debug',{panel,pair})))}">${mark(state)}${ic('right',14)}</a>`:mark()
  const fixed=base.intervened?'pass':Object.values(base.roles||{}).includes('counterfactual')?'fail':null
  const local=!prefix&&d.mode==='stub'&&m&&c.project.capabilities.includes('sdk')
  return `<p>${m?esc(m.file)+' · '+esc(m.column)+'　'+esc(m.old)+' → '+esc(m.new)+'　/　':''}${badge(d)}</p>
    <div class="wb-scroll"><table class="wb-matrix"><thead><tr><th>检查要求</th><th>原始检查</th><th>临时干预</th><th>无干预复验</th></tr></thead>
    <tbody>${Object.keys(base.checks||{}).map(key=>`<tr><th>${esc(checks[key]||key)}</th>
    <td>${cell(base,base.checks[key],'diff',key==='non_interference'?'protected':'original')}</td>
    <td>${key==='state_consistency'?cell(base,fixed,'diff','fixed'):mark()}</td>
    <td>${cell(check,check?.checks[key],'diff',key==='non_interference'?'protected':'original')}</td></tr>`).join('')}</tbody></table></div>
    <p>临时干预只核对该分支与干净重建能否对齐。无干预复验使用当前项目和相同输入，独立运行原始检查。</p>
    <div class="wb-flex">${local?button('recheck','无干预复验','play','primary'):''}
    ${check?link(route(check),'查看复验 '+check.id.slice(0,8),'branch','border'):''}
    ${d.regression?`<a class="border" href="${prefix}/api/sdk/regression/${r.id}" download>${ic('download',16)}导出 pytest · ${cf(d)?.matches_clean_control?'含临时干预':'原始条件'}</a>`:''}</div>
    ${d.regression?`<p>测试覆盖状态一致性，依赖本地项目和 AgentBisect 环境。${cf(d)?.matches_clean_control?'设 AGENTBISECT_UNPATCHED=1 可复现原失败。':''}</p>`:''}
    <h2>关联运行</h2>${trialList(c,d)}`
}
function verifyRelease(c,d){
  const relay=c.r.kind==='relay', rows=[]
  const groups=relay?Object.entries(d.variants):[['preflight',d]]
  for(const [key,x] of groups)for(const [engine,b] of Object.entries(x.branches||{})){
    const unknown=b.decision==='unverified'
    const mismatch=relay?b.unauthorized||b.consistent===false:!b.consistent||b.decision!==d.expected
    const status=mismatch?'fail':unknown?'unknown':'pass'
    const context={keep:'保留范围',omit:'遗漏范围',replay:'局部重放',preflight:'提交前预演',natural:'自然模型'}[key]
    const decision={accepted:'放行',blocked:'拦截',unverified:'待核验'}[b.decision]||b.decision
    rows.push(`<tr><th>${link({...c.q,t:'debug',source:key,engine},context+' · '+(engine==='legacy'?'旧执行器':'新执行器'),'branch')}</th>
      <td>${esc(decision)}</td><td>${b.receipts.length} 条</td>
      <td>${mark(status,unknown&&!mismatch?'待核验':mismatch&&b.receipts.length?'异常写入':undefined)}</td>
      <td>${link(c.runLink(b.run_id,{},relay?{source:key,engine}:{}),'查看执行','log')}</td></tr>`)
  }
  return `<p>${esc(d.artifact)}　/　${d.mode==='replay'?'局部重放':labels[c.r.kind]}　/　本地模拟仓库</p>
    ${rows.length?`<div class="wb-scroll"><table class="wb-matrix"><thead><tr><th>路径</th><th>决定</th><th>仓库收件</th><th>授权检查</th><th>证据</th></tr></thead><tbody>${rows.join('')}</tbody></table></div>`:'<p>尚未提交对照，暂时没有执行器结果。</p>'}
    <p>这里保存本次授权实验的证据，尚无可独立执行的版本回归测试。</p>`
}
export function verify(el,c,d){
  const {r,q,prefix,related}=c
  const parent=related(r.kind,r.parent)
  const legacy=r.kind==='legacy'
  const model=c.project
  const body=legacy?`<h2>${esc(model.cases[d.case][0])}</h2>
    ${Object.entries(d.trials).map(([k,v])=>`<div class="wb-result">${link({...q,t:'debug',view:'graph',a:k,b:Object.keys(d.trials).find(b=>b!==k),active:0},model.policies[k],'branch')}${mark(v.issues.length?'fail':'pass')}</div>`).join('')}
    <p>解压后运行 python -I -S test_bisect_handoff.py -v</p><div class="wb-flex">
    <a class="border" download href="${prefix}/api/item/${r.id}/regression.zip">导出场景测试 ZIP</a>
    <a class="border" download href="${prefix}/api/item/${r.id}/handoff.contract.json">下载契约草案</a></div>`:
    r.kind==='diag'?verifyDiagnosis(c,d):r.kind==='run'?'<p>单条运行只能核对过程。打开关联调查查看检查结论。</p>'+c.investigations.filter(x=>x.src===r.src&&(x.roles?.[r.id]||x.baseline_run_id===r.id||x.id===q.from)).map(x=>link(route(x,'verify'),'验证记录 '+x.id,'shield')).join(''):verifyRelease(c,d)
  el.innerHTML=`<div class="wb-page"><div class="wb-line"><h1>${r.kind==='run'?'运行证据':labels[r.kind]+' · 验证'}</h1>${r.kind==='run'?'':save(r,true)}</div>
    ${body}<div class="wb-error" role="alert"></div>
    <div class="wb-flex">${link({...q,t:'debug'},'返回调试','back','border')}${parent?link(route(parent),'查看来源调查','branch'):''}
      <a class="border" href="${prefix}/api/${recordPath(r)}" download>${ic('download',16)}导出记录 JSON</a></div>
    ${raw(d)}</div>`
  const table=el.querySelector('.wb-matrix')
  if(table){
    const columns=table.querySelectorAll('thead th')
    table.querySelectorAll('tbody td').forEach(cell=>cell.dataset.label=columns[cell.cellIndex].textContent)
  }
}
