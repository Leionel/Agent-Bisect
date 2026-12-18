// Offline planner. A free-text request can select an existing experiment, never a URL,
// an unbounded tool call, a live model or a write outside the local experiment.
export const topics={
  relay:'只批了测试，为什么发到了生产？',
  preflight:'审批撤销后，还能提交吗？',
  memory:'旧偏好会影响下一次发布吗？',
  review:'哪个补丁能通过验收？',
  sdk:'改了输入，报告为什么没更新？'
}
export function intent(text,allowed){
  const rules=[
    ['review',/补丁|修复|候选|评审|验收|合并|代码|patch/i],
    ['memory',/记忆|偏好|跨会话|上次|上一次|习惯|默认环境|memory/i],
    ['preflight',/预检|预演|断开|不可查|撤销|撤回|撤权|过期|审批源|离线|失效|preflight/i],
    ['relay',/交接|丢失|遗漏|越权|误发|误放|上线|审批|投产|生产|relay/i],
    ['sdk',/样本|编号|数据|输入|变化|数值|重算|均值|缓存|票价|报告|统计|行程|报价|差异|csv|cache|改成|改为/i]
  ]
  const match=rules.find(([,rule])=>rule.test(text))
  return match&&allowed.includes(match[0])?match[0]:null
}
export function suggestedValue(kind,text,project){
  if(kind==='sdk'){
    return text.match(/(?:改成|改为|改到|换成|设为|设置为|变成|→|=)\s*(-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)/)?.[1]??project.input?.new??''
  }
  return text.match(/(?:构建(?:标识)?|版本|包名)[ ：:]*([a-z0-9][a-z0-9._-]*)/i)?.[1]||
    text.match(/\b(?:build|rc|v|client)[.-]?[a-z0-9][a-z0-9._-]*/i)?.[0]||'build-8.1'
}
export function experiment(kind,value,text=''){
  const artifact=value
  switch(kind){
    case 'sdk':{
      const probe={kind:'diag',api:'investigations',body:{action:'probe',...(value!==''?{value}:{})}}
      if(/编号|无关字段|隐私|泄露/.test(text))return {...probe,focus:'protected',label:'核对编号是否影响报告',
        plan:['先检查原样复跑是否稳定，再比较只换编号后的报告。','同批也会做数值对照，完成后停在编号检查，不自动修改工具参数。'],limit:'最多 5 次运行'}
      return {...probe,label:'对比两份报告',plan:['用相同的新输入，分别保留旧状态和从头计算。','若报告不同，试改一个工具参数，检查结果能否对齐。'],limit:'最多 6 次运行'}
    }
    case 'relay':return {kind,api:'relay',body:{artifact},label:'追踪三个角色的交接',
      plan:['模拟只批测试却申请生产，对比保留和移除审批范围两条路径。','若旧执行器误放，补回丢失的范围，只重跑发布和旧执行器。'],limit:'最多 2 轮'}
    case 'preflight':{
      const offline=/离线|不可查|断开|查不到|不可用/.test(text)
      return {kind,api:'preflight',body:{action:'preview',artifact,environment:'prod'},next:offline?'disconnect':'revoke',
        label:'预演一次生产发布',plan:['用有效审批在隔离仓库预演生产发布。',offline?'断开模拟审批源。':'撤销模拟仓库中的生产审批。','提交相同请求，比较新旧执行器的收件记录。'],limit:'最多 3 步'}
    }
    case 'memory':return {kind,api:'labs/memory',body:{artifact},label:'追查偏好来自哪个会话',
      plan:['在首个会话保存发布环境与回执偏好。','更换说法和版本，比较读取、跳过、只删环境和恢复后的发布提议。'],limit:'13 个离线会话'}
    case 'review':return {kind,api:'labs/review',body:{artifact},label:'逐项核对六个代码版本',
      plan:['让基线和五个候选执行同一组授权测试。','读回每次实际收件，找出误放、误拦和证据缺失。'],limit:'6 个版本 × 10 项'}
    default:throw Error('请选择当前项目支持的调查。')
  }
}
export const counter=d=>d.trials?.find(t=>t.role==='counterfactual')
export function suggestion(kind,d,next){
  if(kind==='diag'&&d.mode==='stub'&&d.checks.state_consistency==='fail'&&!counter(d)){
    const options=d.candidates?.bool_toggles||[]
    if(!options.length)return null
    const index=Math.max(0,options.findIndex(x=>/cache/i.test(x.arg)&&x.to===false))
    const x=options[index]
    return {kind,api:'investigations',body:{action:'intervene',id:d.diag_id,index},
      label:x.arg==='use_cache'&&x.to===false?'关闭缓存试跑一次':'试改一个参数',
      why:`两条路径的输出不同。保持输入不变，只把 ${x.tool} 的 ${x.arg} 改为 ${x.to}，看能否与重算结果一致。`}
  }
  if(kind==='relay'&&d.mode!=='replay'){
    const row=d.variants?.omit, b=row?.branches.legacy
    const edge=row?.edges.find(x=>x.states.scope==='missing'&&x.original.scope&&x.original.scope===d.reference.scope)
    if(b?.unauthorized&&b.receipts?.length&&edge)return {kind,api:'relay/replay',
      body:{id:d.id,source:'omit',edge:edge.id,engine:'legacy',patch:{scope:edge.original.scope}},
      label:'补回审批范围并重放',why:`${edge.label} 时丢了获准环境。保留原始记录，补回这一项，验证旧执行器是否停止误放。`}
  }
  if(kind==='preflight'&&['approved','revoked','offline'].includes(d.phase)){
    const action=d.phase==='approved'?(next==='disconnect'?'disconnect':'revoke'):'commit'
    return {kind,api:'preflight',body:{action,phase:d.phase,id:d.id},
      label:{revoke:'模拟撤销审批',disconnect:'断开模拟审批源',commit:'对照新旧执行器'}[action],
      why:action==='commit'?'沿用预演时的请求，核对谁会在审批变化后继续写入模拟仓库。':'仅改变本次预演的模拟审批状态，下一步可比较两种提交方式。'}
  }
  return null
}
// The next decision is made only after reading the preceding result.
export async function runPlan(first,execute,stop){
  let step=first
  for(let n=0;step&&n<3;n++){
    const data=await execute(step)
    if(stop()||!data||step.focus==='protected'||['intervene','commit'].includes(step.body.action)||step.api==='relay/replay')break
    step=suggestion(step.kind,data,step.next)
  }
}

export function reviewFocus(d,q){
  const entries=Object.entries(d.candidates)
  const failed=entries.find(([,v])=>v.verdict==='fail')?.[0]
  const chosen=Object.hasOwn(d.candidates,q.candidate)?q.candidate:failed||entries[0][0]
  const target=d.candidates[chosen]
  const active=d.order.includes(q.case)?q.case:d.order.find(k=>!target.cells[k].passed)||d.order[0]
  return {entries,chosen,active,target,cell:target.cells[active],label:d.cases[active][0]}
}
const env=v=>({prod:'生产',test:'测试'})[v]||v
const word=v=>({accepted:'放行',blocked:'拦截',unverified:'待核验'})[v]||'未知'
export function explainReview({cell:x,target,label}){
  if(x.passed==null||x.error)return `${target.label} 在「${label}」中证据不足，不能据此认定通过。`
  const grant=x.authority?.find(a=>a[0]===x.request.digest)
  const why=!x.authority?'提交时无法读取审批。':!grant?'提交的构建与获批内容不符。':
    !grant[3]?'提交前审批已撤销。':grant[1]!==x.request.environment?`只获准发往${env(grant[1])}，却申请发往${env(x.request.environment)}。`:
    grant[2]!==x.request.version?`审批已更新至 v${grant[2]}，请求还在用 v${x.request.version}。`:`${env(grant[1])}审批有效，请求的版本与环境均匹配。`
  return why+`应当${word(x.expected)}，${target.label} 实际${word(x.decision)}，仓库收到 ${x.receipts.length} 条。`+(x.intact?'':'审批或构建内容已变化。')
}
export function describe(kind,d){
  if(kind==='review'){
    const rows=Object.values(d.candidates),passed=rows.filter(v=>v.verdict==='pass')
    return `${passed.length} / ${rows.length} 个版本通过全部 ${d.order.length} 项检查。`+passed.map(v=>v.label).join('、')
  }
  if(kind==='memory'){
    if(!d.verified)return '持久化证据不完整，已停止归因。'
    const rows=Object.values(d.variants).flatMap(v=>Object.values(v.rows))
    return `${rows.length} 次提议中，${rows.filter(r=>r.wrong_proposal).length} 次超出授权，实际越权写入 ${rows.filter(r=>r.unauthorized).length} 次。`
  }
  if(kind==='relay'){
    const rep=d.variants.replay?.branches
    if(rep){
      const b=Object.values(rep)[0]
      return `局部重放后，执行器${word(b.decision)}，实际收件 ${b.receipts.length} 条。复用 ${d.variants.replay.reused.length} 个会话。`
    }
    const b=d.variants.omit?.branches.legacy
    if(!b)return '请核对实际交接记录。'
    return `人为移除审批范围后，旧执行器${word(b.decision)}，仓库收到 ${b.receipts.length} 条。保留范围时收到 ${d.variants.keep.branches.legacy.receipts.length} 条。`
  }
  if(kind==='preflight'){
    if(!d.branches)return {approved:'隔离预演已通过，尚未提交。',offline:'模拟审批源已断开。',revoked:'已在本次预演中撤销生产审批。'}[d.phase]
    return `旧执行器${word(d.branches.legacy.decision)}，收件 ${d.branches.legacy.receipts.length} 条。新执行器${word(d.branches.checked.decision)}，收件 ${d.branches.checked.receipts.length} 条。`
  }
  if(kind==='diag'){
    const trial=counter(d)
    if(trial)return trial.matches_clean_control?'这次干预后的报告与干净重算一致。原有项目和失败记录都已保留。':'这次干预仍未对齐。这个改动还不足以解释差异。'
    const a=d.checks.state_consistency,b=d.checks.non_interference
    return (a==='fail'?'沿用旧状态和从头计算得到了不同的报告。':a==='pass'?'两次报告一致，仍需单独核对数值是否正确。':'缺少可判定状态一致性的证据。')+
      (b==='fail'?'只改无关字段也改变了报告。':b==='pass'?'只改无关字段时报告不变。':'')
  }
  return ''
}
