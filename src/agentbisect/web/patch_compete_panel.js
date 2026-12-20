import {ic} from './icons.js'
import {esc,mark,request} from './shared.js'

const GATE_LABELS={
  regression:'原测试',
  repro:'反例转绿',
  anti_lazy:'合法对照',
  mutation:'边界变异',
}

const KIND_LABELS={
  baseline:'基线',
  lazy_control:'偷懒对照',
  prompt_patch:'Prompt 补丁',
  code_patch:'代码补丁',
}

function gatePill(st){
  if(st==='pass')return mark('pass','通过')
  if(st==='fail')return mark('fail','未过')
  if(st==='flaky')return mark(null,'波动')
  return mark(null,'未设')
}

function stabilityText(c){
  if(c.stability==='single_run'||!c.stability)return '单次'
  const pk=typeof c.pass_pow_k==='number'?` (${c.pass_pow_k.toFixed(2)})`:''
  if(c.stability==='stable_pass')return `稳定通过${pk}`
  if(c.stability==='deterministic_mixed')return `确定性部分通过${pk}`
  if(c.stability==='flaky')return `波动 hold${pk}`
  if(c.stability==='stable_fail')return `稳定失败${pk}`
  return c.stability
}

export async function mountPatchCompetePanel(container,c){
  const readonly=Boolean(c.prefix)
  const prefix=c.prefix||''
  let runs=[]
  let current=null
  let repeatCount=2
  let trackedLocal=[]

  container.innerHTML=`<section class="pc-card" aria-label="L4 四关补丁对撞台"><div class="inv-head"><h2>${ic('compare',18)}L4 四关补丁对撞台</h2><span>正在读取…</span></div></section>`

  async function loadRuns(pickUid=''){
    const data=await request(`${prefix}/api/patch-compete`)
    runs=Array.isArray(data?.runs)?data.runs:[]
    const targetUid=pickUid||current?.uid||runs[0]?.uid||''
    if(targetUid){
      current=await request(`${prefix}/api/patch-compete/${encodeURIComponent(targetUid)}`)
    }else current=null
    if(!readonly&&!trackedLocal.length){
      try{
        const tr=await request('/api/tracking',{action:'list',project:c.p})
        if(Array.isArray(tr))trackedLocal=tr.filter(x=>x.kind==='local'||x.kind==='sync')
      }catch{}
    }
  }

  function draw(notice=''){
    if(!container.isConnected)return
    const runResult=current?.result||null
    const winner=runResult?.winner||''
    const cands=runResult?.candidates||[]
    const rejectedCount=cands.filter(x=>x.name!==winner&&x.kind!=='baseline').length
    const bestPassK=cands.reduce((mx,x)=>typeof x.pass_pow_k==='number'&&x.pass_pow_k>mx?x.pass_pow_k:mx,-1)
    const winnerRow=cands.find(x=>x.name===winner)
    const kpiStrip=cands.length?`<div class="pc-kpi-strip" aria-label="对撞结果概览">
      <span>候选版本 <b>${cands.length}</b></span>
      <span>已淘汰 <b>${rejectedCount}</b></span>
      <span>最高 pass^k <b>${bestPassK>=0?bestPassK.toFixed(2):'单轮'}</b></span>
      <span class="${winnerRow?'is-ok':''}">赢家 Diff <b>${winnerRow?winnerRow.diff_lines+' 行':'—'}</b></span>
    </div>`:''
    const matrix=cands.length?`${kpiStrip}<div class="pc-table-wrap"><table class="pc-table">
      <thead><tr><th>候选</th><th>类型</th><th>${GATE_LABELS.regression}</th><th>${GATE_LABELS.repro}</th><th>${GATE_LABELS.anti_lazy}</th><th>${GATE_LABELS.mutation}</th><th>稳定性 pass^k</th><th>耗时</th><th>结论</th></tr></thead>
      <tbody>${cands.map(row=>`<tr class="${row.name===winner?'pc-win':''}">
        <td class="pc-col-cand"><code>${esc(row.name)}</code><small>${esc(row.description||'')}</small></td>
        <td class="pc-col-kind"><span class="inv-tag">${esc(KIND_LABELS[row.kind]||row.kind)}</span></td>
        <td class="pc-col-gate">${gatePill(row.gates?.regression)}</td>
        <td class="pc-col-gate">${gatePill(row.gates?.repro)}</td>
        <td class="pc-col-gate">${gatePill(row.gates?.anti_lazy)}</td>
        <td class="pc-col-gate">${gatePill(row.gates?.mutation)}</td>
        <td class="pc-col-num">${esc(stabilityText(row))}</td>
        <td class="pc-col-num"><code>${esc(row.elapsed_ms??'-')} ms</code></td>
        <td class="pc-col-verdict">${row.name===winner?mark('pass','建议采用'):mark(row.stability==='flaky'?null:'fail',row.rejection_reason||'未入选')}</td>
      </tr>`).join('')}</tbody>
    </table></div>
    <div class="inv-folds">${cands.filter(x=>x.diff).map((x,idx)=>`<details><summary>查看 <code>${esc(x.name)}</code> 补丁 Diff（${esc(x.diff_lines)} 行）</summary><div class="pc-diff-head"><span>${esc(x.modified_files?.join(', ')||'')}</span><button type="button" class="border pc-copy-btn" data-copy-diff="${idx}">${ic('copy',13)}复制补丁 Diff</button></div><pre class="pc-diff">${esc(x.diff)}</pre></details>`).join('')}</div>`
      :'<p class="inv-empty">尚未运行 L4 四关补丁对撞。点击右上角按钮即可在隔离副本中实测“基线 / 偷懒拦截 / 粗糙修复 / 最小修复”四候选 × 四关矩阵。</p>'

    const hist=runs.length>1?`<div class="pc-hist">${runs.slice(0,6).map(r=>`<button type="button" class="border ${current?.uid===r.uid?'pc-hist-active':''}" data-pc-uid="${esc(r.uid)}">${esc(r.uid.slice(0,6))} · 赢家 ${esc(r.winner||'无')} · ${r.repeat||1}轮</button>`).join('')}</div>`:''

    const hasExport=Boolean(runResult?.export?.test_file&&current?.uid)
    const customBox=!readonly&&trackedLocal.length?`<details class="inv-folds"><summary>对已追踪本地目录发起自定义 L4 补丁对撞</summary>
      <form class="pc-custom-form">
        <div class="inv-form-row">
          <label>本地来源<select name="source_id">${trackedLocal.map(s=>`<option value="${esc(s.id)}">${esc(s.target.split(/[\\/]/).pop()||s.target)}</option>`).join('')}</select></label>
          <label>入口脚本<input name="script_rel" value="app.py" required placeholder="例如：app.py"></label>
        </div>
        <label>候选与门禁 JSON（含 candidates 与 cases）<textarea name="spec_json" rows="4" required placeholder='{"candidates":[{"name":"baseline","kind":"baseline"}],"cases":[{"gate":"regression","name":"base","assertions":[{"kind":"returncode","equals":0}]}]}'></textarea></label>
        <div class="wb-flex"><button type="submit" class="primary">${ic('play',14)}运行自定义仓库对撞</button><span class="pc-custom-st" role="status"></span></div>
      </form>
    </details>`:''

    container.innerHTML=`<section class="pc-card" aria-label="L4 四关补丁对撞台">
      <div class="inv-head">
        <div class="wb-flex"><h2>${ic('compare',18)}L4 四关补丁对撞台</h2>${winner?mark('pass','赢家: '+winner):runResult?mark('fail','暂无合格赢家'):''}${runResult?.repeat>1?`<span class="inv-tag">repeat=${esc(runResult.repeat)} · pass^k</span>`:''}</div>
        <div class="wb-flex">
          ${readonly?'':`<select class="border" data-pc-repeat aria-label="pass^k 重复轮次"><option value="1" ${repeatCount===1?'selected':''}>1 轮（快速）</option><option value="2" ${repeatCount===2?'selected':''}>2 轮（pass^2）</option><option value="3" ${repeatCount===3?'selected':''}>3 轮（pass^3）</option></select><button type="button" class="primary" data-pc-run>${ic('play',14)}运行四关对撞并导出 pytest</button>`}
          ${hasExport?`<button type="button" class="border" data-pc-dl-pytest>${ic('file',14)}下载赢家独立 pytest</button>`:''}
          <button type="button" class="border" data-pc-refresh>${ic('refresh',14)}刷新</button>
        </div>
      </div>
      ${notice?`<p class="inv-note" role="status">${esc(notice)}</p>`:''}
      ${hist}
      ${matrix}
      ${customBox}
    </section>`

    container.querySelectorAll('[data-pc-uid]').forEach(btn=>{
      btn.onclick=async()=>{
        try{await loadRuns(btn.dataset.pcUid);draw()}
        catch(ex){draw(ex.message)}
      }
    })
    container.querySelectorAll('[data-copy-diff]').forEach(btn=>{
      btn.onclick=async()=>{
        const diffs=cands.filter(x=>x.diff)
        const target=diffs[Number(btn.dataset.copyDiff)]
        if(!target?.diff)return
        try{
          await navigator.clipboard.writeText(target.diff)
          c.say?.('已复制补丁 Diff')
        }catch{
          c.say?.('请手动展开并选中复制 Diff')
        }
      }
    })
    const rf=container.querySelector('[data-pc-refresh]')
    if(rf)rf.onclick=async()=>{
      rf.disabled=true
      try{await loadRuns();draw()}
      catch(ex){draw(ex.message)}
    }
    const repSel=container.querySelector('[data-pc-repeat]')
    if(repSel)repSel.onchange=()=>{repeatCount=Number(repSel.value)||2}
    const dlPy=container.querySelector('[data-pc-dl-pytest]')
    if(dlPy&&current?.uid)dlPy.onclick=async()=>{
      dlPy.disabled=true
      try{
        const res=await request(`${prefix}/api/patch-compete/${encodeURIComponent(current.uid)}/pytest`)
        const blob=new Blob([res.content||''],{type:'text/x-python;charset=utf-8'})
        const href=URL.createObjectURL(blob)
        const a=document.createElement('a')
        a.href=href;a.download=res.filename||'test_winner.py'
        document.body.append(a);a.click();a.remove()
        setTimeout(()=>URL.revokeObjectURL(href),1500)
        c.say?.('已下载赢家独立回归 pytest')
      }catch(ex){draw(ex.message)}
      finally{dlPy.disabled=false}
    }
    const runBtn=container.querySelector('[data-pc-run]')
    if(runBtn)runBtn.onclick=async()=>{
      runBtn.disabled=true
      const old=runBtn.textContent
      runBtn.textContent=`正在隔离副本运行 4×4 对撞（${repeatCount} 轮）…`
      try{
        const created=await request('/api/patch-compete',{project:c.p,preset:'demo_l4',repeat:repeatCount,export_pytest:true})
        await loadRuns(created.uid)
        draw(`已完成对撞（编号 ${created.uid}，赢家：${created.result?.winner||'无'}）`)
        c.say?.('L4 四关补丁对撞完成并已导出独立 pytest')
      }catch(ex){
        runBtn.disabled=false
        runBtn.textContent=old
        draw(ex.message)
      }
    }
    const customForm=container.querySelector('.pc-custom-form')
    if(customForm){
      customForm.onsubmit=async e=>{
        e.preventDefault()
        const st=customForm.querySelector('.pc-custom-st')
        const fd=new FormData(customForm)
        let parsed
        try{parsed=JSON.parse(String(fd.get('spec_json')||'{}'))}
        catch{st.textContent='JSON 格式有误，请检查 candidates 与 cases';return}
        customForm.inert=true
        st.textContent='正在隔离副本运行自定义仓库对撞…'
        try{
          const created=await request('/api/patch-compete',{
            project:c.p,
            source_id:String(fd.get('source_id')||''),
            script_rel:String(fd.get('script_rel')||'').trim(),
            candidates:parsed.candidates||[],
            cases:parsed.cases||[],
            repeat:repeatCount,
            export_pytest:true,
          })
          await loadRuns(created.uid)
          draw(`已完成自定义仓库对撞（编号 ${created.uid}，赢家：${created.result?.winner||'无'}）`)
          c.say?.('自定义仓库 L4 补丁对撞完成')
        }catch(ex){
          customForm.inert=false
          st.textContent=ex.message
        }
      }
    }
  }

  try{await loadRuns();draw()}
  catch(ex){draw(ex.message)}
}
