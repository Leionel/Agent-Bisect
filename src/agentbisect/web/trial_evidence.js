import {esc,mark} from './shared.js'

export function stubOption(checked=false){
  return `<label class="inv-check" title="仅在隔离副本为未安装的第三方包提供占位对象，不模拟真实服务。">
    <input name="auto_stub_missing" type="checkbox" ${checked?'checked':''}>模拟缺失依赖（仅限第三方包）
  </label>`
}

export function environment(trial){
  const modules=(trial.stubbed_imports||[]).map(x=>x.module).filter(Boolean)
  const simulated=trial.execution_env==='isolated_with_missing_dep_stubs'||modules.length>0
  const label=simulated?'模拟依赖':trial.execution_env==='isolated_clean'?'隔离运行 · 无模拟依赖':'环境未记录'
  return `<span class="inv-tag" title="${esc(trial.execution_env)}">${esc(label)}</span>
    ${simulated?`<small>${esc(modules.join('、'))} · 未验证真实 SDK 行为</small>`:''}
    ${trial.dependency_hint?`<p>${esc(trial.dependency_hint)}</p>`:''}`
}

const reasons={
  trial_budget_exhausted:'剩余试跑次数不足，未开始新一组验真。',
  anti_gaming_blocked:'候选修改触发防作弊检查，未执行代码。',
  baseline_already_passed_assertions:'原版已满足期望，请检查输入或预期输出。',
  missing_dependency:'基线缺少依赖，先检查依赖后再验证。',
  candidate_fix_failed_assertions:'候选修改仍未满足期望。',
  candidate_fix_failed_normal_cases:'候选修改未通过正常输入检查。',
  reverse_withdrawal_did_not_reproduce:'撤销后未能确认同一故障，请检查输入和项目版本。',
  verified_three_state_and_anti_gaming:'候选修改通过，撤销后原始故障复现。',
}

function verification(meta){
  const check=meta.last_verification
  if(!check)return ''
  const phases=[['baseline','原版'],['fixed','候选修改'],['reverse','撤销修改']]
  const steps=phases.map(([key,title])=>{
    const rid=check[key+'_run_id']
    const trial=rid&&meta.trials?.find(r=>r.run_id===rid)
    const outcome=trial?.dependency_hint?'缺少依赖':trial?.passed?'符合期望':'未达期望'
    return `<div class="inv-cell"><small>${title}</small>
      ${trial?`<div class="wb-flex">${mark(trial.passed?'pass':'fail',outcome)}<code title="${esc(rid)}">${esc(rid.slice(0,8))}</code></div>
        <p>${esc(trial.stdout?.trim()||'无标准输出')} · 退出码 ${esc(trial.returncode)}</p>
        ${environment(trial)}`:'<p>未执行</p>'}</div>`
  }).join('')
  const controls=check.normal_cases||[]
  return `<section aria-label="三态撤销验真结果" data-verification>
    <div class="wb-flex"><strong>三态撤销验真</strong>${mark(check.verified?'pass':null,reasons[check.reason]||check.reason)}
      ${controls.length?`<small>正常输入通过 ${controls.filter(x=>x.passed).length}/${controls.length}</small>`:''}</div>
    ${check.baseline_run_id?`<div class="inv-summary">${steps}</div>`:''}
  </section>`
}

export function trialEvidence(meta,readonly){
  const trials=meta.trials||[]
  const latest=trials.at(-1)
  const remain=Math.max(0,(meta.budget?.max_trials||0)-(meta.budget?.trials_used||0))
  const report=meta.disagreement
  const canVerify=!readonly&&meta.repo_root&&meta.script_rel&&!meta.pending_decision
  const trigger=latest?.auto_stub_missing||false
  return `<div class="inv-folds">
    ${report?.step_count?`<details ${report.requires_intervention?'open':''}><summary>交接线索对照 · ${report.step_count} 步</summary>
      <div class="inv-form-row">${report.locators.map(x=>`<div class="inv-cell"><small>${x.locator==='signal'?'错误信号':'输入来源'}</small>
        <p>${x.top_step?`第 ${esc(x.top_step)} 步 · ${esc(x.top_agent)}`:'未定位'}</p></div>`).join('')}</div>
      <p>${esc(report.recommended_experiment?.description||report.rationale)}</p>
      ${report.recommended_experiment?`<small>${esc(report.recommended_experiment.assumption)}</small>`:''}</details>`:''}
    ${latest?`<details ${latest.dependency_hint?'open':''}><summary>隔离试跑记录（${trials.length}） ${environment({...latest,dependency_hint:null})}</summary>
      <ul class="inv-hyp-list">${[...trials].reverse().map(t=>`<li>
        <div class="inv-hyp-top"><code>${esc(t.run_id?.slice(0,8))}</code><strong>${esc(t.label)}</strong>退出码 ${esc(t.returncode)} ${environment(t)}</div>
        ${t.stdout?`<pre>${esc(t.stdout)}</pre>`:''}</li>`).join('')}</ul></details>`:''}
    ${verification(meta)}
    ${canVerify?`<details><summary>验证候选修改 · 原版、修复、撤销</summary>
      ${remain<3?`<p>需要 3 次隔离试跑，当前剩余 ${remain} 次。请新建调查单。</p>`:`<form class="inv-form" data-verify-candidate>
        <p>在副本中运行 ${esc(meta.script_rel)}，原目录保持不变。需要 3 次试跑，当前剩余 ${remain} 次。</p>
        <div class="inv-form-row"><label>要改的文件（相对项目根目录）<input name="file" value="${esc(meta.script_rel)}" required></label>
          <label>正确的完整标准输出<textarea name="expected" rows="2" required placeholder="例如 100"></textarea></label></div>
        <label>候选文件完整内容<textarea name="content" rows="6" spellcheck="false" required maxlength="200000" placeholder="粘贴修改后的完整文件，保留其他代码"></textarea></label>
        <div class="wb-flex">${stubOption(trigger)}<button type="submit" class="primary">在副本验真并撤销</button></div>
        <small role="status"></small></form>`}
    </details>`:''}
  </div>`
}
