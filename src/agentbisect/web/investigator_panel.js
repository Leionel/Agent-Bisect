import {saveForensics} from './forensics.js'
import {ic} from './icons.js'
import {esc,mark,request,url} from './shared.js'
import {protectionButton,bindProtection} from './protection.js'
import {stubOption,trialEvidence} from './trial_evidence.js'

const STATUS_META={
  open:['wait','调查中'],
  awaiting_rule:['wait','待裁决规则'],
  awaiting_approval:['wait','待人工批准'],
  budget_exhausted:['err','预算耗尽'],
  completed:['pass','已完成'],
  failed:['err','执行失败'],
}

const HYP_META={
  pending:['wait','待证'],
  confirmed:['pass','有试跑记录'],
  refuted:['fail','已证伪'],
  missing_fact:['wait','缺事实'],
  needs_rule:['wait','缺规则'],
  missing_tool:['wait','缺工具'],
}

function statusPill(status){
  const [tone,label]=STATUS_META[status]||['wait',status||'未知']
  const mapped=tone==='pass'?'pass':tone==='err'?'fail':null
  return mark(mapped,label)
}

function hypPill(status){
  const [tone,label]=HYP_META[status]||['wait',status||'未知']
  const mapped=tone==='pass'?'pass':tone==='fail'?'fail':null
  return mark(mapped,label)
}

function pickPrimary(meta){
  const hyps=meta.hypotheses||[]
  const priority=['confirmed','needs_rule','missing_fact','missing_tool','pending','refuted']
  let chosen=null
  for(const st of priority){
    chosen=hyps.find(h=>h.status===st)
    if(chosen)break
  }
  const verdict=meta.verdict||null
  const delivery=verdict?.delivery||null
  const explanation=verdict?.explanation||null
  const issue=delivery?.summary||chosen?.statement||meta.question||'尚无异常结论'
  const evidence=explanation?.summary
    ||(chosen?.evidence_ref?`关联运行 ${chosen.evidence_ref.slice(0,8)}${chosen.reverse_checked?' · 已反向撤销核验':''}`:null)
    ||(meta.trials?.length?`已记录 ${meta.trials.length} 次隔离实验，待补齐反向核验`:'还没试跑。先运行一次基线，记录原始输出。')
  const evidenceRef=chosen?.evidence_ref||meta.trials?.at(-1)?.run_id||''
  const reverseChecked=Boolean(chosen?.reverse_checked||explanation?.reverse_checked)
  return {issue,evidence,evidenceRef,reverseChecked,chosen,verdict}
}

function renderBudget(b={}){
  const fmt=(u,m)=>`${u??0}/${m??'-'}`
  return `<span class="inv-budget" title="步数 / 实验 / 模型调用">步 ${esc(fmt(b.steps_used,b.max_steps))} · 实验 ${esc(fmt(b.trials_used,b.max_trials))} · 模型 ${esc(fmt(b.llm_calls_used,b.max_llm_calls))}</span>`
}

function renderDecision(meta,readonly){
  const pd=meta.pending_decision
  if(!pd)return ''
  if(readonly)return `<div class="inv-action"><strong>待人工决策</strong><p>${esc(pd.prompt||pd.reason||'需人工确认后继续。')}</p><small>只读归档不支持提交决策。</small></div>`
  const needsRule=meta.status==='awaiting_rule'||pd.kind==='rule'||pd.kind==='needs_rule'
  return `<form class="inv-action inv-decide" data-inv-id="${esc(meta.inv_id)}">
    <div class="inv-action-head"><strong>需要你决定</strong>${pd.kind?`<code>${esc(pd.kind)}</code>`:''}</div>
    <p>${esc(pd.prompt||pd.summary||'请核对当前证据后选择下一步。')}</p>
    ${needsRule?'<label>补充规则条款（写入 RuleRef）<input name="rule_text" maxlength="400" placeholder="例如：允许在授权后追加明确列示的服务费"></label>':''}
    <div class="wb-flex">
      <button type="submit" class="primary" name="decision" value="${needsRule?'provide_rule':'approve'}">${ic('check',15)}${needsRule?'提交规则裁决':'批准并继续'}</button>
      <button type="submit" class="border" name="decision" value="reject">${ic('close',15)}驳回 / 暂停</button>
    </div>
  </form>`
}

function renderSwarmCompareCard(meta,readonly){
  const sc=meta.swarm_context
  const escInfo=meta.review_escalation
  const hyps=meta.hypotheses||[]
  const refuted=hyps.filter(h=>h.status==='refuted')
  const confirmed=hyps.filter(h=>h.status==='confirmed')
  const pending=hyps.filter(h=>h.status==='pending'||h.status==='needs_rule'||h.status==='missing_fact')
  const modeLabel=escInfo?'复核计划已生成 · 尚未执行':'单 Agent 顺序排查'
  const shouldSuggestEscalate=!escInfo&&(hyps.length>=2||refuted.length>0||Boolean(sc?.diagnosis))

  const parts=[]
  if(sc){
    const diag=sc.diagnosis||null
    const hostClaims=(diag?.reward_failure_causes||[]).map(c=>`[${c.dimension}] ${c.summary}`).concat(
      (diag?.evolution_judge||[]).map(e=>`[进化·${e.category}] ${e.summary}`)
    )
    const warnings=sc.integrity?.warnings||[]
    const metaLine=`会话 ${sc.session_id||'-'} · 归档 v${sc.archive_version??'?'} · ${sc.replay_mode==='rerun_from_scratch'?'无本地世界快照，需从头重跑':'支持快照分叉'}`
    parts.push(`<div class="inv-swarm-card" aria-label="JiuwenSwarm 官方诊断与实验复核对比">
      <div class="inv-swarm-head">
        <div class="wb-flex"><strong>JiuwenSwarm 官方初诊与实验复核</strong>${mark(sc.causal_evidence_eligible?'pass':null,sc.causal_evidence_eligible?'归档校验通过':'存在完整性告警')}</div>
        <span class="inv-swarm-meta">${esc(metaLine)}</span>
      </div>
      <div class="inv-swarm-grid">
        <div class="inv-swarm-col ${refuted.length?'is-refuted':''}">
          <small>宿主判断（待证输入）${refuted.length?' · 已有推翻':''}</small>
          <p>${hostClaims.length?esc(hostClaims.join('；')):esc(diag?.trajectory_summary||'仅导入官方轨迹归档，宿主未附带诊断归因。')}</p>
        </div>
        <div class="inv-swarm-col ${confirmed.length?'is-confirmed':''}">
          <small>AgentBisect 实验复核${confirmed.length?' · 已记录':''}</small>
          <p>${confirmed.length?`隔离试跑记录 · ${esc(confirmed[0].statement)}`:(meta.trials?.length?`已执行 ${meta.trials.length} 次隔离试跑，等待最终裁决。`:'已将宿主判断转为待证假设，待隔离实验核验。')}</p>
        </div>
        <div class="inv-swarm-col">
          <small>推翻项与剩余不确定性</small>
          <p>${refuted.length?`已推翻 ${refuted.length} 条解释：${esc(refuted[0].statement)}`:'尚无被推翻假设。'}${warnings.length?` 归档告警 ${warnings.length} 条（${esc(warnings[0])}）。`:''}${pending.length?` 仍有 ${pending.length} 项待决。`:''}</p>
        </div>
      </div>
    </div>`)
  }

  const dec=escInfo?.decisive_counterexample
  parts.push(`<div class="inv-mode-bar" aria-label="运行模式与独立复核">
    <div class="inv-mode-info">
      ${mark(meta.execution_mode==='swarm_3role'?'pass':null,modeLabel)}
      <span>${escInfo?`沿用 ${escInfo.reused_evidence_count??0} 条已有证据与剩余预算（步 ${escInfo.remaining_budget?.steps??'-'} · 试跑 ${escInfo.remaining_budget?.trials??'-'}）`:'存在多个解释或担心修复误伤正常输入时，可先生成复核分工。'}</span>
    </div>
    ${!readonly?`<div class="wb-flex">${!escInfo?`<button type="button" class="${shouldSuggestEscalate?'primary':'border'}" data-inv-op="escalate-review">${ic('branch',14)}生成复核计划</button>`:''}<button type="button" class="border" data-inv-op="export-rsi">${ic('file',14)}导出 RSI 评测题</button></div>`:''}
  </div>`)

  if(escInfo){
    const roleMeta=[
      {num:'01',title:'调查者 · Investigator',tone:'is-inv'},
      {num:'02',title:'质疑者 · Skeptic',tone:'is-skep'},
      {num:'03',title:'验证者 · Verifier',tone:'is-ver'},
    ]
    const rolesHtml=(escInfo.roles_plan||[]).map((r,idx)=>{
      const rm=roleMeta[idx]||{num:`0${idx+1}`,title:r.role||'角色',tone:'is-inv'}
      const sep=idx>0?'<span class="inv-relay-arrow" aria-hidden="true">→</span>':''
      return `${sep}<div class="inv-role-card ${rm.tone}">
        <div class="inv-role-top"><span class="inv-role-num">${rm.num}</span><strong>${esc(r.role||rm.title)}</strong></div>
        <p>${esc(r.task||'')}</p>
      </div>`
    }).join('')
    parts.push(`<div class="inv-escalation-box">
      <div class="inv-esc-head"><strong>独立复核分工计划</strong><span class="inv-swarm-meta">建议模式 · ${esc(escInfo.execution_mode)}</span>${escInfo.prerequisites_warning?mark('fail',escInfo.prerequisites_warning):''}</div>
      ${dec?`<div class="inv-decisive-banner" role="note"><span class="inv-decisive-tag">改变结论的关键反例</span><div><strong><code>${esc(dec.case_id||'counterexample')}</code></strong>：${esc(dec.impact||dec.summary||'')}</div></div>`:''}
      <div class="inv-role-relay" aria-label="三角色分工接力">${rolesHtml}</div>
      <small>${esc(escInfo.withdrawal_policy||'')}</small>
    </div>`)
  }
  return parts.join('')
}

function renderSwarmImportBox(readonly){
  if(readonly)return ''
  return `<div class="inv-swarm-hub">
    <div class="inv-swarm-hub-bar">
      <div>
        <strong>JiuwenSwarm 双向闭环复核</strong>
        <p>导入官方 v3 轨迹归档，查看初诊、复核计划与 RSI 评测题。</p>
      </div>
      <button type="button" class="primary" data-inv-op="demo-tomato">${ic('branch',15)}一键体验 tomato-reviewer 闭环</button>
    </div>
    <details class="inv-swarm-import"><summary>或上传自定义官方轨迹归档（.trajectory.zip / .jsonl + 可选诊断 JSON）</summary>
      <form class="inv-swarm-form">
        <div class="inv-form-row">
          <label>轨迹归档文件（.zip / .jsonl）<input type="file" name="archive_file" accept=".zip,.jsonl,.json" required></label>
          <label>官方诊断记录 JSON（可选，须同 session_id）<input type="file" name="diagnosis_file" accept=".json"></label>
        </div>
        <div class="wb-flex">
          <button type="submit" class="border">${ic('file',14)}只读导入并发起复核</button>
          <small>只读解析、限解压量、默认脱敏，不执行归档指令、不改写原库。</small>
        </div>
        <span class="inv-swarm-status" role="status"></span>
      </form>
    </details>
  </div>`
}

function renderStartForm(project,readonly){
  if(readonly)return ''
  return `<form class="inv-form" data-start-investigation>
    <label>调查问题<input name="question" required maxlength="400" placeholder="例如：为什么修改输入后报告没有同步变化？"></label>
    <div class="inv-form-row">
      <label>模式<select name="mode"><option value="stub" selected>离线 stub（零费用）</option><option value="live">真实模型 live（需确认预算）</option></select></label>
      <label>脚本（可选，相对项目根）<input name="script_rel" maxlength="200" placeholder="例如：app.py"></label>
    </div>
    ${stubOption()}
    <div class="inv-live-guard" hidden>
      <div class="inv-form-row">
        <label>最大模型调用次数<input name="max_llm_calls" type="number" min="1" max="20" value="10"></label>
        <label class="inv-check"><input type="checkbox" name="confirm_live"> 我确认将当前问题与隔离摘要发往已配置的模型接口（可能产生费用）</label>
      </div>
    </div>
    <div class="wb-flex">
      <button type="submit" class="primary">${ic('branch',15)}发起调查</button>
      <small>只读与隔离副本内执行；默认离线 stub 不调用付费模型接口。</small>
    </div>
  </form>`
}

function exportStatus(ex){
  if(ex.intent==='guard_fix'&&ex.guard_fix_verification?.passed&&ex.guard_fix_verification.buggy_passed===false){
    if(ex.self_check?.passed)return mark('fail','结果不一致，请复核断言')
    return mark('pass','原版已拦截 · 待修复后重跑')
  }
  return mark(ex.self_check?.passed?'pass':ex.self_check?.ran?'fail':null,
    ex.self_check?.passed?'空目录自检通过':ex.self_check?.ran?'自检未通过':'未自检')
}

function renderDetails(detail,list,readonly=false){
  const meta=detail.meta
  const hyps=meta.hypotheses||[]
  const exportsList=meta.exports||[]
  const tl=detail.timeline||[]
  const hypRows=hyps.length?`<ul class="inv-hyp-list">${hyps.map(h=>`<li>
    <div class="inv-hyp-top">${hypPill(h.status)}<code>${esc(h.hyp_id)}</code>${h.claim_minimal?'<span class="inv-tag">最小根因</span>':''}${h.reverse_checked?'<span class="inv-tag">已反向核验</span>':''}</div>
    <p>${esc(h.statement||'')}</p>
    ${h.prediction?`<small>预测：${esc(h.prediction)}</small>`:''}
    ${h.evidence_ref?`<small>证据：<code>${esc(h.evidence_ref)}</code></small>`:''}
  </li>`).join('')}</ul>`:'<p class="inv-empty">暂无假设记录。</p>'

  const expRows=exportsList.length?`<ul class="inv-hyp-list">${exportsList.map(ex=>`<li>
    <div class="inv-hyp-top">${exportStatus(ex)}<code>${esc(ex.name)}</code><span class="inv-tag">${ex.mode==='historical_repro'?'历史复现包':ex.intent==='reproduce_bug'?'当前仓库复现 · 不用于放行':ex.intent==='guard_fix'?'修复回归 · 需指定目标仓库':'用途未标注'}</span></div>
    <small>假设：<code>${esc(ex.hyp_id)}</code> · 证据：<code>${esc(String(ex.evidence_ref||'').slice(0,8))}</code></small>
    <small>文件：<code>${esc(ex.test_file)}</code></small>
    ${ex.stubbed_imports?.length?`<small>仅在依赖缺失时模拟 ${esc(ex.stubbed_imports.map(x=>x.module).join('、'))}</small>`:''}
    ${readonly?'':protectionButton({meta,ex})}
  </li>`).join('')}</ul>`:''

  const tlRows=tl.length?`<ol class="inv-tl">${tl.map(ev=>`<li>
    <div class="inv-tl-head"><code>#${esc(ev.seq)}</code><strong>${esc(ev.kind)}</strong><span>${esc(ev.actor||'')}</span><time>${esc(String(ev.utc||'').slice(11,19))}</time></div>
    ${ev.payload?`<pre>${esc(typeof ev.payload==='string'?ev.payload:JSON.stringify(ev.payload,null,2))}</pre>`:''}
  </li>`).join('')}</ol>`:'<p class="inv-empty">暂无事件记录。</p>'

  const histRows=list.length>1?`<ul class="inv-hist">${list.map(row=>`<li>
    <button type="button" class="inv-hist-btn ${row.inv_id===meta.inv_id?'active':''}" data-pick-inv="${esc(row.inv_id)}">
      <code>${esc(row.inv_id.slice(0,8))}</code>
      <span>${esc(row.question)}</span>
      ${statusPill(row.status)}
    </button>
  </li>`).join('')}</ul>`:''

  const suspects=meta.intake_brief?.drift_suspects||[]
  const driftRows=suspects.length?`<ul class="inv-hyp-list">${suspects.map(s=>`<li>
    <div class="inv-hyp-top">${mark(s.severity==='high'?'fail':null,s.severity||'medium')}<code>${esc(s.kind)}</code><span class="inv-tag">${esc(s.suggested_operator||'')}</span></div>
    <p>${esc(s.summary||'')}</p>
    <small>位置：<code>${esc(s.file)}:L${esc(s.line)}</code> · 符号：<code>${esc(s.symbol||'')}</code></small>
    ${s.suggested_experiment?`<small>建议实验：${esc(s.suggested_experiment)}</small>`:''}
  </li>`).join('')}</ul>`:''

  const shadowEvents=meta.shadow_events||[]
  const shadowCard=shadowEvents.length?`<div class="inv-shadow-card">
    <div class="wb-flex">${mark('pass','外部副作用护栏已生效')}<strong>真实外发 0 次 · Shadow 截获 ${shadowEvents.length} 条载荷</strong></div>
  </div>`:''
  const shadowRows=shadowEvents.length?`<ul class="inv-hyp-list">${shadowEvents.map(ev=>`<li>
    <div class="inv-hyp-top">${mark(ev.blocked?'fail':'pass',ev.blocked?'已拦截高风险副作用':'影子放行')}<code>${esc(ev.tool_name||ev.tool||'tool')}</code></div>
    <small>${esc(ev.reason||ev.summary||'')}</small>
  </li>`).join('')}</ul>`:''
  const bisectRes=meta.bisect_result||null
  const firstBad=bisectRes?.first_bad_commit||bisectRes?.first_bad||''
  const bisectCount=bisectRes?.probes?.length??bisectRes?.steps?.length??0
  const bisectProbes=(bisectRes?.probes||[]).map((p,idx)=>{
    const st=p.passed?'good':p.status==='flaky'?'flaky':'bad'
    const label=p.passed?'正常':'flaky'===p.status?'波动':'失败'
    const isCulprit=Boolean(firstBad&&p.commit&&String(p.commit).startsWith(String(firstBad).slice(0,8)))
    const arrow=idx>0?'<span class="inv-probe-arrow" aria-hidden="true">→</span>':''
    return `${arrow}<span class="inv-probe inv-probe-${st} ${isCulprit?'inv-probe-culprit':''}" title="${esc((p.commit||'').slice(0,8)+' · '+(p.phase||'')+' · '+(p.detail||''))}"><i>#${idx+1}</i><b>${label}</b><code>${esc((p.commit||'').slice(0,6))}</code>${isCulprit?'<em>锁定回归</em>':''}</span>`
  }).join('')
  const bisectBox=bisectRes?`<div class="tr-local inv-bisect-card">
    <div class="inv-bisect-meta">
      <span>状态：<code>${esc(bisectRes.status)}</code></span>
      <span>首个回归提交：<code>${esc(bisectRes.first_bad_commit||bisectRes.first_bad||'-')}</code></span>
      <span class="inv-bisect-save">O(log N) 仅探查 ${esc(bisectCount)} 次</span>
    </div>
    ${bisectProbes?`<div class="inv-bisect-strip" aria-label="O(log N) 二分进度轨">${bisectProbes}</div>`:''}
  </div>`:''
  const bisectForm=!readonly&&meta.repo_root?`<form class="inv-bisect-form" data-inv-id="${esc(meta.inv_id)}">
    <div class="inv-form-row">
      <label>已知正常提交 (good_ref)<input name="good_ref" required placeholder="例如：HEAD~4 或提交号"></label>
      <label>已知回归提交 (bad_ref)<input name="bad_ref" value="HEAD" placeholder="HEAD"></label>
    </div>
    <div class="inv-form-row">
      <label>验证脚本（相对仓根）<input name="script_rel" value="${esc(meta.script_rel||'main.py')}" required></label>
      <label>断言：输出包含（可选）<input name="stdout_contains" placeholder="留空仅校验退出码 0"></label>
    </div>
    <div class="wb-flex"><button type="submit" class="border">${ic('branch',14)}运行 O(log N) Git 二分</button><span class="inv-bisect-status" role="status"></span></div>
  </form>`:''

  const sbRes=meta.step_bisect_result||null
  const sbForks=sbRes?.binary_search_forks??0
  const sbTotal=sbRes?.total_steps??0
  const sbProbes=(sbRes?.probes||[]).map((p,idx)=>{
    const st=p.passed?'good':'bad'
    const label=p.passed?'干净':'污染'
    const isCulprit=Boolean(sbRes?.culprit_step&&p.diverge_after_step===sbRes.culprit_step)
    const arrow=idx>0?'<span class="inv-probe-arrow" aria-hidden="true">→</span>':''
    return `${arrow}<span class="inv-probe inv-probe-${st} ${isCulprit?'inv-probe-culprit':''}" title="${esc(p.phase||'')}: ${esc(p.detail||'')}"><i>#${idx+1}</i><b>${label}</b><code>S${esc(p.diverge_after_step)}</code>${isCulprit?'<em>锁定污染点</em>':''}</span>`
  }).join('')
  const sbBox=sbRes?`<div class="tr-local inv-bisect-card">
    <div class="inv-bisect-meta">
      <span>状态：<code>${esc(sbRes.status)}</code></span>
      <span>污染起点：<code>${esc(sbRes.culprit_step?`第 ${sbRes.culprit_step} 步 (${sbRes.culprit_label||''})`:'-')}</code></span>
      <span class="inv-bisect-save">O(log K) 分叉 ${esc(sbForks)} 次（线性需 ${esc(sbTotal||'-')} 次）</span>
    </div>
    ${sbProbes?`<div class="inv-bisect-strip" aria-label="O(log K) 步级二分进度轨">${sbProbes}</div>`:''}
  </div>`:''
  const sbForm=!readonly?`<form class="inv-step-bisect-form" data-inv-id="${esc(meta.inv_id)}">
    <div class="inv-form-row">
      <label>总轨迹步数 (K)<input name="total_steps" type="number" min="2" max="64" value="8" required></label>
      <label>污染注入步（演示/校验）<input name="culprit_step" type="number" min="1" max="64" value="5" required></label>
    </div>
    <div class="wb-flex"><button type="submit" class="border">${ic('branch',14)}运行 O(log K) 步级二分</button><span class="inv-sb-status" role="status"></span></div>
  </form>`:''

  // Context Window Watermark bar from timeline payload sizes
  const ctxItems=tl.map(ev=>({
    seq:ev.seq,
    label:`#${ev.seq} ${ev.kind}`,
    bytes:JSON.stringify(ev.payload||'').length,
  })).filter(x=>x.bytes>0)
  const totalCtxBytes=ctxItems.reduce((s,x)=>s+x.bytes,0)
  const heavySet=new Set([...ctxItems].sort((a,b)=>b.bytes-a.bytes).slice(0,2).map(x=>x.seq))
  const ctxBar=ctxItems.length?`<div class="inv-ctx-wrap" aria-label="上下文窗口负载条">
    <div class="inv-ctx-head"><strong>上下文窗口负载水印（累计 ${(totalCtxBytes/1024).toFixed(1)} KB）</strong><span>红色段为体积最大的前 2 步</span></div>
    <div class="inv-ctx-bar">${ctxItems.map(x=>`<div class="inv-ctx-seg ${heavySet.has(x.seq)?'is-heavy':''}" style="flex:${Math.max(1,x.bytes)}" title="${esc(x.label)} · ${x.bytes} chars"></div>`).join('')}</div>
  </div>`:''

  const ttSection=!readonly?`<details><summary>模拟演示（ReplayLLMProxy 协议演练）</summary>
    <form class="inv-tt-form" data-inv-id="${esc(meta.inv_id)}">
      <div class="inv-form-row">
        <label>分叉起点步号 (diverge_at)<input name="diverge_at" type="number" min="1" max="10" value="3" required></label>
        <label>分叉干预说明<input name="override_note" maxlength="160" value="禁用历史过期缓存并改用干净状态" placeholder="说明从该步起的改动"></label>
      </div>
      <div class="wb-flex"><button type="submit" class="primary">${ic('branch',14)}模拟从第 N 步分叉</button><span class="inv-tt-status" role="status"></span></div>
    </form>
    <div class="inv-tt-out"></div>
  </details>`:''

  const rsiList=meta.rsi_exports||[]
  const rsiRows=rsiList.length?`<ul class="inv-hyp-list">${rsiList.map(r=>`<li>
    <div class="inv-hyp-top">${mark('pass',`${r.case_count||0} 道 RSI 评测题`)}<code>${esc((r.case_ids||[]).join(', '))}</code></div>
    <small>SHA-256：<code>${esc(String(r.sha256||'').slice(0,16))}</code> · 输入与参考答案已严格分离（格式兼容，非模型能力提升声明）</small>
  </li>`).join('')}</ul>`:''

  return `${shadowCard}${ctxBar}<div class="inv-folds">
    ${driftRows?`<details><summary>L1 静态漂移疑点（${suspects.length}）</summary>${driftRows}</details>`:''}
    ${shadowRows?`<details><summary>Shadow 影子预演记录（${shadowEvents.length}）</summary>${shadowRows}</details>`:''}
    ${ttSection}
    ${bisectBox||bisectForm?`<details ${bisectBox?'open':''}><summary>O(log N) Git 提交二分${bisectBox?'（已完成）':''}</summary>${bisectBox}${bisectForm}</details>`:''}
    ${sbBox||sbForm?`<details ${sbBox?'open':''}><summary>O(log K) 轨迹步级二分${sbBox?'（已完成）':''}</summary>${sbBox}${sbForm}</details>`:''}
    <details><summary>假设账本（${hyps.length}）</summary>${hypRows}</details>
    ${expRows?`<details open data-inv-exports><summary>已导出测试（${exportsList.length}）</summary>${expRows}</details>`:''}
    ${rsiRows?`<details open><summary>已导出 JiuwenSwarm RSI 评测集（${rsiList.length}）</summary>${rsiRows}</details>`:''}
    <details><summary>事件时间线（${tl.length}）</summary>${tlRows}</details>
    ${histRows?`<details><summary>历史调查单（${list.length}）</summary>${histRows}</details>`:''}
  </div>`
}

export async function mountInvestigatorPanel(container,c){
  const readonly=Boolean(c.prefix)
  const project=c.project?.sample?c.project.sample:c.p
  const prefix=c.prefix||''
  let activeId=c.q?.inv||''
  let showNew=false
  let list=[]
  let detail=null

  container.innerHTML=`<section class="inv-card" aria-label="持久化调查单 (L3)"><div class="inv-head"><h2>${ic('agent',18)}调查单（L3）</h2><span class="inv-status">正在读取…</span></div></section>`

  const setNotice=msg=>{
    const el=container.querySelector('.inv-note')
    if(el)el.textContent=msg||''
  }

  async function loadList(){
    const data=await request(`${prefix}/api/investigator?project=${encodeURIComponent(project)}`)
    list=Array.isArray(data?.investigations)?data.investigations:[]
    if(!activeId&&list.length)activeId=list[0].inv_id
    if(activeId&&!list.some(x=>x.inv_id===activeId))throw Error('当前项目中找不到这份调查，请重新选择。')
    if(activeId){
      detail=await request(`${prefix}/api/investigator/${encodeURIComponent(activeId)}`)
    }else detail=null
  }

  function draw(error=''){
    if(!container.isConnected)return
    if(!detail){
      container.innerHTML=`<section class="inv-card" aria-label="持久化调查单 (L3)">
        <div class="inv-head">
          <div class="wb-flex"><h2>${ic('agent',18)}调查单（L3）</h2></div>
          <div class="wb-flex"><button type="button" class="border" data-inv-op="refresh">${ic('refresh',14)}刷新</button></div>
        </div>
        ${error?`<p class="inv-err" role="alert">${esc(error)}</p>`:''}
        <p class="inv-empty">当前项目还没有持久化调查单。发起后，假设账本、隔离运行证据与人工裁决都会保存在本地 JSONL。</p>
        ${renderStartForm(project,readonly)}
        ${renderSwarmImportBox(readonly)}
        <p class="inv-note" role="status"></p>
      </section>`
      bind()
      return
    }

    const meta=detail.meta
    const {issue,evidence,evidenceRef,reverseChecked}=pickPrimary(meta)
    const hasConfirmed=(meta.hypotheses||[]).some(h=>h.status==='confirmed')
    const verified=meta.last_verification
    const expected=verified?.verified&&verified?.ready_for_guard_fix?
      verified.fixed_assertions?.find(x=>x.passed&&x.assertion?.kind==='stdout_equals')?.assertion?.text:''
    const next=expected?(meta.exports?.some(e=>e.intent==='guard_fix'&&e.evidence_ref===verified.baseline_run_id)?
      '保护测试已导出。在当前仓库应用补丁后，请重新运行测试。':
      '修改通过且撤销后复现。可导出修复保护测试，或继续用四关对照检查误伤。'):''
    const trial=meta.trials?.findLast(t=>t.source_digest&&t.returncode===0&&!t.seed_from_run_id&&!t.interventions&&(!t.verification_phase||t.verification_phase==='baseline'))
    const canRetry=meta.trials?.at(-1)?.dependency_hint&&meta.status==='completed'&&meta.budget?.trials_used<meta.budget?.max_trials
    const toPatch=meta.source_id&&trial?`<a class="primary" href="#p=${encodeURIComponent(c.p)}&t=verify&inv=${encodeURIComponent(meta.inv_id)}">${ic('compare',14)}验证这个项目的补丁</a>`:''
    const decisionBlock=renderDecision(meta,readonly)
    const exportMenu=!readonly?`<details class="ab-export-menu">
      <summary class="border">${ic('file',14)}导出交付物</summary>
      <div class="ab-export-pop">
        ${hasConfirmed?`<div class="ab-export-row">
          <label>导出用途<select aria-label="导出模式" data-export-mode>
            <option value="continuous_regression">当前仓库复现</option>
            <option value="guard_fix" ${expected?'selected':''}>修复保护测试</option>
            <option value="historical_repro">历史复现包</option>
          </select></label>
          <div data-guard-input ${expected?'':'hidden'}><label>修复后的完整标准输出<textarea rows="2" data-guard-expected placeholder="请填写正确值，不能使用错误输出">${esc(expected||'')}</textarea></label>
            <small>先检查原版会失败。修复后须在目标仓库重跑。</small></div>
          <button type="button" class="primary" data-inv-op="export-repro">${ic('check',14)}导出 pytest</button>
          <small role="status" data-export-notice></small>
        </div>`:''}
        <a class="border" href="${esc(url({p:meta.project,t:'debug',view:'causal',case:'minimize',inv_id:meta.inv_id}))}">${ic('file',14)}最小化轨迹并导出 ZIP</a>
        <button type="button" data-inv-op="export-rsi">${ic('file',14)}导出 JiuwenSwarm RSI 评测题 (.json)</button>
        <button type="button" data-inv-op="export-postmortem">${ic('clip',14)}复盘单 · Markdown</button>
        <button type="button" data-inv-op="export-postmortem-html">${ic('clip',14)}复盘单 · HTML</button>
        <button type="button" data-inv-op="export-forensics">${ic('file',14)}调查取证包 · ZIP</button>
        <button type="button" data-inv-op="export-bundle">${ic('file',14)}导出脱敏离线证据页 (.html)</button>
      </div>
    </details>`:''
    const actionArea=decisionBlock||(showNew?renderStartForm(project,readonly):
      `<div class="inv-action inv-action-idle">
        <strong>下一步</strong>
        <p>${readonly?'当前为只读归档视图。':next?next:toPatch?'已记录本地试跑。请提供正确结果和候选补丁，在隔离副本验证。':hasConfirmed?'可导出缺陷复现测试与 RSI 评测题。验证补丁需要已追踪的本地来源和可用的原版试跑。':meta.status==='open'?'调查单已就绪，可继续运行下一轮离线探索，或导出当前证据。':'可导出离线证据留档，或补充新的反事实调查。'}</p>
        ${readonly?'':`<div class="wb-flex">${meta.status==='open'||canRetry?`<label>运行方式<select data-inv-mode><option value="stub">离线演练 · 本地基线</option><option value="live">真实模型 · 可能计费</option></select></label>
          ${stubOption(Boolean(meta.trials?.at(-1)?.auto_stub_missing))}
          <button type="button" class="primary" data-inv-op="continue">${ic('play',14)}继续本轮调查</button>`:''}${toPatch}${exportMenu}</div>`}
      </div>`)

    container.innerHTML=`<section class="inv-card" aria-label="持久化调查单 (L3)">
      <div class="inv-head">
        <div class="wb-flex">
          <h2>${ic('agent',18)}调查单（L3）</h2>
          ${statusPill(meta.status)}
          ${detail.asi09_guard?.flagged?mark('wait','ASI09 · 结论证据不足，请复核'):''}
          <code title="${esc(meta.inv_id)}">${esc(meta.inv_id.slice(0,8))}</code>
        </div>
        <div class="wb-flex">
          ${renderBudget(meta.budget)}
          <button type="button" class="border" data-inv-op="refresh">${ic('refresh',14)}刷新</button>
          ${readonly?'':`<button type="button" class="border" data-inv-op="toggle-new">${ic(showNew?'close':'plus',14)}${showNew?'收起表单':'新调查'}</button>`}
        </div>
      </div>
      ${error?`<p class="inv-err" role="alert">${esc(error)}</p>`:''}
      <div class="inv-summary">
        <div class="inv-cell">
          <small>当前焦点</small>
          <p>${esc(issue)}</p>
        </div>
        <div class="inv-cell">
          <small>实证依据</small>
          <p>${esc(evidence)}</p>
          ${evidenceRef||reverseChecked?`<div class="inv-meta">${evidenceRef?`<code>run ${esc(evidenceRef.slice(0,8))}</code>`:''}${reverseChecked?'<span class="inv-tag">已反向撤销核验</span>':''}</div>`:''}
        </div>
        <div class="inv-cell inv-cell-action">
          <small>决策与交付</small>
          ${actionArea}
        </div>
      </div>
      ${showNew&&decisionBlock?renderStartForm(project,readonly):''}
      ${trialEvidence(meta,readonly)}
      ${renderSwarmCompareCard(meta,readonly)}
      ${renderSwarmImportBox(readonly)}
      ${renderDetails(detail,list,readonly)}
      <p class="inv-note" role="status"></p>
    </section>`
    bind()
    if(!readonly)bindProtection(container,c)
  }

  function bind(){
    const menu=container.querySelector('.ab-export-menu')
    if(menu)menu.ontoggle=()=>{
      if(menu.open)menu.querySelector('.ab-export-pop')?.scrollIntoView({block:'nearest'})
    }
    const modeSelect=container.querySelector('[data-export-mode]')
    if(modeSelect)modeSelect.onchange=()=>{
      container.querySelector('[data-guard-input]').hidden=modeSelect.value!=='guard_fix'
      container.querySelector('[data-export-notice]').textContent=''
    }
    const verify=container.querySelector('[data-verify-candidate]')
    if(verify)verify.onsubmit=async ev=>{
      ev.preventDefault()
      const fields=new FormData(verify)
      const notice=verify.querySelector('[role=status]')
      const file=String(fields.get('file')||'').trim()
      const expected=String(fields.get('expected')||'').trim()
      if(!file||!expected){notice.textContent='请填相对文件路径和正确输出。';return}
      notice.textContent='正在隔离副本验证原版、候选修改与撤销结果…'
      const submit=verify.querySelector('button[type=submit]')
      submit.disabled=true
      submit.textContent='验证中…'
      verify.setAttribute('aria-busy','true')
      try{
        const data=await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/verify-fix`,{
          candidate_overrides:{[file]:String(fields.get('content'))},
          assertions:[{kind:'returncode',equals:0},{kind:'stdout_equals',text:expected}],
          auto_stub_missing:fields.has('auto_stub_missing'),
        })
        await loadList()
        draw()
        container.querySelector('[data-verification]')?.scrollIntoView({block:'nearest'})
        c.say?.(data.verification?.verified?'已验证修改和撤销结果，可导出修复保护测试':'验真未通过，请检查各次试跑记录')
      }catch(ex){notice.textContent=ex.message}
      finally{
        verify.removeAttribute('aria-busy')
        submit.disabled=false
        submit.textContent='在副本验真并撤销'
      }
    }
    container.querySelectorAll('[data-inv-op]').forEach(btn=>{
      btn.onclick=async()=>{
        const op=btn.dataset.invOp
        if(op==='toggle-new'){showNew=!showNew;draw();return}
        if(op==='refresh'){
          btn.disabled=true
          setNotice('正在刷新调查单…')
          try{await loadList();draw()}
          catch(ex){draw(ex.message)}
        }
        if(op==='continue'&&detail?.meta?.inv_id){
          const mode=container.querySelector('[data-inv-mode]')?.value||'stub'
          const budget=detail.meta.budget||{}
          const left=Math.max(0,budget.max_llm_calls-budget.llm_calls_used)
          if(mode==='live'&&!window.confirm(`将发送调查问题、项目片段和试跑摘要给已配置的模型，最多剩余 ${left} 次模型调用，可能计费。确认继续？`))return
          btn.disabled=true
          setNotice(mode==='live'?'正在执行真实模型调查…':'正在执行下一轮离线调查…')
          try{
            const auto_stub_missing=Boolean(btn.closest('.inv-action')?.querySelector('[name=auto_stub_missing]')?.checked)
            await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/continue`,{mode,auto_stub_missing})
            await loadList()
            draw()
            c.say?.('已保存本轮调查结果')
          }catch(ex){btn.disabled=false;setNotice(ex.message)}
        }
        if(op==='export-repro'&&detail?.meta?.inv_id){
          const modeEl=container.querySelector('[data-export-mode]')
          const guard=modeEl?.value==='guard_fix'
          const mode=modeEl?.value==='historical_repro'?'historical_repro':'continuous_regression'
          const expected=container.querySelector('[data-guard-expected]')?.value.trim()
          const notice=container.querySelector('[data-export-notice]')
          if(guard&&!expected){notice.textContent='请填写正确输出，避免把错误结果作为保护条件。';return}
          const body=guard?{mode,intent:'guard_fix',verify_buggy_fails:true,
            assertions:[{kind:'returncode',equals:0},{kind:'stdout_equals',text:expected}]}:{mode,intent:'reproduce_bug'}
          btn.disabled=true
          notice.textContent=guard?'正在检查原版是否能被拦截…':'正在导出并自检…'
          try{
            const res=await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/export-repro`,body)
            const blob=res.zip_base64?new Blob([Uint8Array.from(atob(res.zip_base64),c=>c.charCodeAt(0))],{type:'application/zip'}):new Blob([res.content],{type:'text/x-python;charset=utf-8'})
            const href=URL.createObjectURL(blob)
            const link=document.createElement('a')
            link.href=href;link.download=res.filename
            document.body.append(link);link.click();link.remove()
            setTimeout(()=>URL.revokeObjectURL(href),1500)
            await loadList()
            draw()
            if(guard){
              const exports=container.querySelector('[data-inv-exports]')
              if(exports){exports.open=true;exports.scrollIntoView({block:'nearest'})}
            }
            c.say?.(guard?'已导出修复保护测试，原版已被拦截':mode==='historical_repro'?'已导出历史复现包':'已导出当前仓库复现测试，仅复现缺陷，不用于放行')
          }catch(ex){btn.disabled=false;notice.textContent=ex.message.includes('semantic_inversion_detected')?'原版也满足这个断言，请填写修复后的正确结果。':ex.message}
        }
        if(op==='export-forensics'&&detail?.meta?.inv_id){
          btn.disabled=true
          setNotice('正在整理本次调查的已有证据…')
          try{
            const report=await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/forensics`,{})
            setNotice(saveForensics(report)+' 仅汇总已有证据，未重新执行项目。')
          }catch(ex){setNotice(ex.message)}
          finally{btn.disabled=false}
        }
        if(['export-postmortem','export-postmortem-html'].includes(op)&&detail?.meta?.inv_id){
          const html=op.endsWith('-html')
          btn.disabled=true
          setNotice('正在生成带复发指纹的复盘单…')
          try{
            const res=await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/postmortem`,{})
            const name=(res.filename||'postmortem.md').replace(/\.md$/,html?'.html':'.md')
            const blob=new Blob([html?res.html:res.markdown],{type:html?'text/html;charset=utf-8':'text/markdown;charset=utf-8'})
            const href=URL.createObjectURL(blob)
            const a=document.createElement('a')
            a.href=href;a.download=name
            document.body.append(a);a.click();a.remove()
            setTimeout(()=>URL.revokeObjectURL(href),1500)
            setNotice(`已导出 ${name}（指纹 ${res.fingerprint}，历史复发 ${res.recurrence_count} 次）${res.asi09_guard?.flagged?' · ASI09 证据不足，需复核':''}`)
            c.say?.('已下载复盘单')
          }catch(ex){setNotice(ex.message)}
          finally{btn.disabled=false}
        }
        if(op==='export-bundle'&&detail?.meta?.inv_id){
          btn.disabled=true
          setNotice('正在生成脱敏离线证据页 (.html)…')
          try{
            const res=await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/bundle`,{redact:true})
            const blob=new Blob([res.html||''],{type:'text/html;charset=utf-8'})
            const href=URL.createObjectURL(blob)
            const a=document.createElement('a')
            a.href=href;a.download=res.filename||'agentbisect-bundle.html'
            document.body.append(a);a.click();a.remove()
            setTimeout(()=>URL.revokeObjectURL(href),1500)
            const redCount=res.redaction_receipt?.total_redactions??0
            setNotice(`已导出 ${res.filename}（自动脱敏 ${redCount} 处敏感片段）`)
            c.say?.('已下载离线 HTML 证据页')
          }catch(ex){setNotice(ex.message)}
          finally{btn.disabled=false}
        }
        if(op==='demo-tomato'){
          btn.disabled=true
          setNotice('正在生成并只读导入 tomato-reviewer 官方 v3 轨迹归档与反事实对照回执…')
          try{
            const res=await request('/api/swarm/demo-tomato',{project})
            activeId=res.meta?.inv_id||activeId
            showNew=false
            await loadList()
            draw()
            setNotice('已载入 tomato-reviewer 官方 v3 归档并证伪宿主「下载器故障」初诊，可点击「请独立复核」查看三角色接力与关键反例。')
            c.say?.('已载入 tomato-reviewer 双向闭环示例')
          }catch(ex){btn.disabled=false;setNotice(ex.message)}
        }
        if(op==='escalate-review'&&detail?.meta?.inv_id){
          btn.disabled=true
          setNotice('正在整理证据和复核分工…')
          try{
            const suggested=detail.meta.swarm_context?.suggested_decisive_counterexample||null
            await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/escalate`,{
              reason:'存在竞争解释或需核对正常场景反例，请求三角色独立复核',
              ...(suggested?{decisive_counterexample:suggested}:{}),
            })
            await loadList()
            draw()
            c.say?.('已生成复核计划，尚未执行独立试跑')
          }catch(ex){btn.disabled=false;setNotice(ex.message)}
        }
        if(op==='export-rsi'&&detail?.meta?.inv_id){
          btn.disabled=true
          setNotice('正在导出 JiuwenSwarm RSI 评测集 (cases.json)…')
          try{
            const res=await request(`/api/investigator/${encodeURIComponent(detail.meta.inv_id)}/export-rsi`,{})
            const blob=new Blob([res.content||'{}'],{type:'application/json;charset=utf-8'})
            const href=URL.createObjectURL(blob)
            const a=document.createElement('a')
            a.href=href;a.download=res.filename||'cases.json'
            document.body.append(a);a.click();a.remove()
            setTimeout(()=>URL.revokeObjectURL(href),1500)
            await loadList()
            draw()
            setNotice(`已导出 ${res.case_count} 道 RSI 评测题（${(res.case_ids||[]).join(', ')}），输入与参考答案已分离`)
            c.say?.('已下载 JiuwenSwarm RSI 评测集 cases.json')
          }catch(ex){setNotice(ex.message)}
          finally{btn.disabled=false}
        }
      }
    })
    container.querySelectorAll('[data-pick-inv]').forEach(btn=>{
      btn.onclick=async()=>{
        activeId=btn.dataset.pickInv
        showNew=false
        c.update?.({inv:activeId})
        try{
          detail=await request(`${prefix}/api/investigator/${encodeURIComponent(activeId)}`)
          draw()
        }catch(ex){draw(ex.message)}
      }
    })
    const startForm=container.querySelector('[data-start-investigation]')
    if(startForm){
      const modeSel=startForm.elements.mode
      const guardBox=startForm.querySelector('.inv-live-guard')
      if(modeSel&&guardBox){
        modeSel.onchange=()=>{guardBox.hidden=modeSel.value!=='live'}
      }
      startForm.onsubmit=async e=>{
        e.preventDefault()
        const fd=new FormData(startForm)
        const question=String(fd.get('question')||'').trim()
        const scriptRel=String(fd.get('script_rel')||'').trim()
        const mode=String(fd.get('mode')||'stub')
        if(!question){setNotice('请输入调查问题。');return}
        if(mode==='live'&&!startForm.elements.confirm_live?.checked){
          setNotice('使用真实模型 live 模式前，请先勾选预算与外发确认框。')
          return
        }
        const maxLlm=Number(fd.get('max_llm_calls')||10)
        startForm.inert=true
        setNotice(mode==='live'?'正在使用真实模型执行隔离调查…':'正在创建并执行离线调查（stub）…')
        try{
          const created=await request('/api/investigator/start',{
            project,
            question,
            mode,
            auto_stub_missing:fd.has('auto_stub_missing'),
            ...(mode==='live'?{budget:{max_llm_calls:Math.max(1,Math.min(20,maxLlm))}}:{}),
            ...(scriptRel?{script_rel:scriptRel}:{}),
          })
          activeId=created?.meta?.inv_id||activeId
          c.update?.({inv:activeId})
          showNew=false
          await loadList()
          draw()
          c.say?.(mode==='live'?'真实模型调查单已保存':'离线调查单已持久化保存')
        }catch(ex){
          startForm.inert=false
          setNotice(ex.message)
        }
      }
    }
    const decideForm=container.querySelector('.inv-decide')
    if(decideForm){
      decideForm.onsubmit=async e=>{
        e.preventDefault()
        const decision=e.submitter?.value||'approve'
        const ruleText=String(decideForm.elements.rule_text?.value||'').trim()
        const invId=decideForm.dataset.invId
        decideForm.inert=true
        setNotice('正在提交裁决…')
        try{
          const res=await request(`/api/investigator/${encodeURIComponent(invId)}/decide`,{decision,rule_text:ruleText})
          await loadList()
          draw()
          c.say?.(res?.synced_rule?'已记录人工裁决并同步写入规则本':'已记录人工裁决')
        }catch(ex){
          decideForm.inert=false
          setNotice(ex.message)
        }
      }
    }
    const bisectForm=container.querySelector('.inv-bisect-form')
    if(bisectForm){
      bisectForm.onsubmit=async e=>{
        e.preventDefault()
        const st=bisectForm.querySelector('.inv-bisect-status')
        const fd=new FormData(bisectForm)
        const invId=bisectForm.dataset.invId
        const stdoutContains=String(fd.get('stdout_contains')||'').trim()
        const assertions=stdoutContains
          ? [{kind:'returncode',equals:0},{kind:'stdout_contains',text:stdoutContains}]
          : [{kind:'returncode',equals:0}]
        bisectForm.inert=true
        st.textContent='正在隔离副本执行 Git 二分…'
        try{
          await request(`/api/investigator/${encodeURIComponent(invId)}/bisect`,{
            good_ref:String(fd.get('good_ref')||'').trim(),
            bad_ref:String(fd.get('bad_ref')||'HEAD').trim(),
            script_rel:String(fd.get('script_rel')||'').trim(),
            assertions,
          })
          await loadList()
          draw()
          c.say?.('Git 二分定位完成并已落盘')
        }catch(ex){
          bisectForm.inert=false
          st.textContent=ex.message
        }
      }
    }
    const sbFormEl=container.querySelector('.inv-step-bisect-form')
    if(sbFormEl){
      sbFormEl.onsubmit=async e=>{
        e.preventDefault()
        const st=sbFormEl.querySelector('.inv-sb-status')
        const fd=new FormData(sbFormEl)
        const invId=sbFormEl.dataset.invId
        sbFormEl.inert=true
        st.textContent='正在执行 O(log K) 轨迹步级二分…'
        try{
          await request(`/api/investigator/${encodeURIComponent(invId)}/step-bisect`,{
            total_steps:Number(fd.get('total_steps')||8),
            culprit_step:Number(fd.get('culprit_step')||5),
          })
          await loadList()
          draw()
          c.say?.('步级二分定位完成并已落盘')
        }catch(ex){
          sbFormEl.inert=false
          st.textContent=ex.message
        }
      }
    }
    const ttForm=container.querySelector('.inv-tt-form')
    if(ttForm){
      ttForm.onsubmit=async e=>{
        e.preventDefault()
        const st=ttForm.querySelector('.inv-tt-status')
        const outBox=ttForm.parentElement?.querySelector('.inv-tt-out')
        const fd=new FormData(ttForm)
        const invId=ttForm.dataset.invId
        ttForm.inert=true
        st.textContent='正在模拟分叉…'
        try{
          const res=await request('/api/replay/fork',{
            inv_id:invId,
            diverge_at:Number(fd.get('diverge_at')||3),
            override_note:String(fd.get('override_note')||'').trim(),
          })
          const leftHtml=(res.left_steps||[]).map(s=>`<div class="tt-step ${s.is_first_divergence?'is-first':''}">
            <div><strong>#${esc(s.iteration)} ${esc(s.tool)}</strong><div>${esc(s.summary)}</div></div>
            <span class="tt-badge">${s.is_first_divergence?'分叉点':'原轨'}</span>
          </div>`).join('')
          const rightHtml=(res.right_steps||[]).map(s=>`<div class="tt-step ${s.is_first_divergence?'is-first':s.mode==='replay_hit'?'is-replay':'is-diverged'}">
            <div><strong>#${esc(s.iteration)} ${esc(s.tool)}</strong><div>${esc(s.summary)}</div></div>
            <span class="tt-badge">${s.mode==='replay_hit'?'复用':s.is_first_divergence?'首次分叉':'模拟'}</span>
          </div>`).join('')
          if(outBox)outBox.innerHTML=`<p class="inv-note"><strong>分叉模拟完成</strong> · 第 ${esc(res.first_divergence_step)} 步切入新分支 · <strong>复用 ${esc(res.replayed_steps)} 步，模拟 ${esc(res.simulated_steps)} 步</strong>（未调用模型）</p>
            <div class="tt-grid"><div class="tt-col"><h4>原始时间线（共 ${esc(res.total_steps)} 步）</h4>${leftHtml}</div><div class="tt-col"><h4>分叉新时间线（ReplayLLMProxy）</h4>${rightHtml}</div></div>`
          st.textContent=''
          c.say?.(`模拟完成，复用 ${res.replayed_steps} 步`)
        }catch(ex){st.textContent=ex.message}
        finally{ttForm.inert=false}
      }
    }
    const swarmForm=container.querySelector('.inv-swarm-form')
    if(swarmForm){
      swarmForm.onsubmit=async e=>{
        e.preventDefault()
        const st=swarmForm.querySelector('.inv-swarm-status')
        const archFile=swarmForm.elements.archive_file?.files?.[0]
        const diagFile=swarmForm.elements.diagnosis_file?.files?.[0]
        if(!archFile){if(st)st.textContent='请先选择 .trajectory.zip 或 .jsonl 文件';return}
        swarmForm.inert=true
        if(st)st.textContent='正在只读校验并导入官方轨迹归档…'
        try{
          const bytes=new Uint8Array(await archFile.arrayBuffer())
          let bin='';for(let i=0;i<bytes.length;i++)bin+=String.fromCharCode(bytes[i])
          const payload={project,filename:archFile.name,archive_b64:btoa(bin)}
          if(diagFile)payload.diagnosis_json=await diagFile.text()
          const res=await request('/api/swarm/import',payload)
          activeId=res.meta?.inv_id||activeId
          await loadList()
          draw()
          c.say?.('已只读导入 JiuwenSwarm 轨迹归档并生成待证调查单')
        }catch(ex){
          swarmForm.inert=false
          if(st)st.textContent=ex.message
        }
      }
    }
  }

  try{await loadList();draw()}
  catch(ex){draw(ex.message)}
}
