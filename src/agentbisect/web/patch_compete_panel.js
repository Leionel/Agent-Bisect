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

function gateSignal(st,isDecisive=false){
  if(st==='pass')return `<span class="pc-sig is-pass" title="通过" aria-label="通过">${ic('check',13)}<span>过</span></span>`
  if(st==='fail')return `<span class="pc-sig is-fail ${isDecisive?'is-decisive':''}" title="${isDecisive?'决定性淘汰点：未通过该门禁':'未通过'}" aria-label="未通过">${ic('close',13)}<span>${isDecisive?'淘汰':'未过'}</span></span>`
  if(st==='flaky')return `<span class="pc-sig is-flaky" title="波动不稳定" aria-label="波动"><span>波动</span></span>`
  return '<span class="pc-sig is-na" aria-label="未设">—</span>'
}

function humanizeRejection(raw){
  if(!raw)return ''
  const s=String(raw)
  const m=s.match(/failed_gates\s*:\s*(.+)/i)
  if(m){
    const names=m[1].split(',').map(k=>GATE_LABELS[k.trim()]||k.trim()).filter(Boolean)
    return `未过：${names.join('、')}`
  }
  if(/flaky/i.test(s))return '多轮复跑存在波动，已自动暂缓'
  if(/overhead/i.test(s))return '耗时开销超限'
  return s
}

function renderColoredDiff(diffText){
  return String(diffText||'').split('\n').map(line=>{
    let cls='pc-dl-ctx'
    if(line.startsWith('+++')||line.startsWith('---')||line.startsWith('@@'))cls='pc-dl-hdr'
    else if(line.startsWith('+'))cls='pc-dl-add'
    else if(line.startsWith('-'))cls='pc-dl-del'
    return `<span class="pc-dl ${cls}">${esc(line||' ')}</span>`
  }).join('')
}

function renderFunnel(cands,winner){
  if(!cands.length)return ''
  const total=cands.length
  const keys=['regression','repro','anti_lazy','mutation']
  const steps=[{label:'候选入场',count:total,note:`${total} 个版本`,pass:true}]
  let alive=cands.slice()
  for(const k of keys){
    alive=alive.filter(x=>x.gates?.[k]==='pass')
    steps.push({
      label:GATE_LABELS[k],
      count:alive.length,
      note:alive.length===total?'全部通过':alive.length?`留存 ${alive.length} 个`:'全部淘汰',
      pass:alive.length>0,
      narrow:alive.length===1,
    })
  }
  return `<div class="pc-funnel" aria-label="四关门禁淘汰漏斗">
    ${steps.map((s,i)=>`${i>0?'<span class="pc-funnel-sep" aria-hidden="true">→</span>':''}<div class="pc-funnel-step ${s.narrow?'is-winner':s.pass?'is-active':'is-empty'}">
      <div class="pc-funnel-top"><span>${esc(s.label)}</span><b>${s.count}/${total}</b></div>
      <div class="pc-funnel-bar"><i style="width:${Math.max(8,Math.round((s.count/Math.max(1,total))*100))}%"></i></div>
      <small>${i===steps.length-1&&winner?`唯一晋级：${esc(winner)}`:esc(s.note)}</small>
    </div>`).join('')}
  </div>`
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
  let selectedDiffName=''
  let trackedLocal=[]
  let suiteData={discovered_tests:[],history:[]}

  function renderSuiteSvg(hist){
    if(!hist||!hist.length)return ''
    const pts=hist.map((h,i)=>{
      const rate=typeof h.pass_rate==='number'?h.pass_rate:0
      const x=hist.length===1?260:24+(i/(hist.length-1))*472
      const y=62-rate*48
      return {x,y,rate}
    })
    const poly=pts.map(p=>`${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')
    const dots=pts.map(p=>`<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.5" fill="#1d5ef0"/>`).join('')
    return `<svg class="suite-trend-svg" viewBox="0 0 520 78" role="img" aria-label="回归通过率趋势图">
      <line x1="20" y1="14" x2="500" y2="14" stroke="#e4ecf8" stroke-dasharray="3 3"/>
      <line x1="20" y1="62" x2="500" y2="62" stroke="#d5e0f0"/>
      <text x="6" y="18" font-size="9" fill="#5d7290">100%</text>
      <text x="12" y="65" font-size="9" fill="#5d7290">0%</text>
      ${hist.length>1?`<polyline fill="none" stroke="#1d5ef0" stroke-width="2" points="${poly}"/>`:''}
      ${dots}
    </svg>`
  }

  container.innerHTML=`<section class="pc-card" aria-label="L4 四关补丁对撞台"><div class="inv-head"><h2>${ic('compare',18)}L4 四关补丁对撞台</h2><span>正在读取…</span></div></section>`

  async function loadRuns(pickUid=''){
    const data=await request(`${prefix}/api/patch-compete`)
    runs=Array.isArray(data?.runs)?data.runs:[]
    const targetUid=pickUid||current?.uid||runs[0]?.uid||''
    if(targetUid){
      current=await request(`${prefix}/api/patch-compete/${encodeURIComponent(targetUid)}`)
    }else current=null
    try{
      const sd=await request(`${prefix}/api/suite`)
      if(sd)suiteData=sd
    }catch{}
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
    const diffCands=cands.filter(x=>x.diff)
    if(diffCands.length&&!diffCands.some(x=>x.name===selectedDiffName)){
      selectedDiffName=diffCands.some(x=>x.name===winner)?winner:diffCands[0].name
    }
    const activeDiff=diffCands.find(x=>x.name===selectedDiffName)||null
    const verdictCell=row=>{
      if(row.name===winner)return mark('pass','建议采用')
      const label=row.stability==='flaky'?'波动暂缓':'未入选'
      const reasonText=humanizeRejection(row.rejection_reason)
      const reason=reasonText?`<small>${esc(reasonText)}</small>`:''
      return `${mark(row.stability==='flaky'?null:'fail',label)}${reason}`
    }
    const isDecisiveGate=(row,gateKey)=>{
      if(row.gates?.[gateKey]!=='fail')return false
      const order=['regression','repro','anti_lazy','mutation']
      const idx=order.indexOf(gateKey)
      return idx>=2&&order.slice(0,idx).every(k=>row.gates?.[k]==='pass')
    }
    const diffStage=activeDiff?`<div class="pc-diff-stage" aria-label="候选补丁代码差异">
      <div class="pc-diff-bar">
        <div class="pc-diff-tabs" role="tablist" aria-label="切换候选补丁 Diff">
          ${diffCands.map(x=>`<button type="button" role="tab" aria-selected="${x.name===activeDiff.name?'true':'false'}" class="pc-diff-tab ${x.name===activeDiff.name?'is-active':''} ${x.name===winner?'is-win':''}" data-pick-diff="${esc(x.name)}"><code>${esc(x.name)}</code><span>${x.diff_lines} 行</span>${x.name===winner?'<em>赢家</em>':''}</button>`).join('')}
        </div>
        <button type="button" class="border pc-copy-btn" data-copy-diff="${esc(activeDiff.name)}">${ic('copy',13)}复制 Diff</button>
      </div>
      <div class="pc-diff-meta"><span>变更文件：<code>${esc((activeDiff.modified_files||[]).join(', ')||'-')}</code></span><span>${esc(activeDiff.description||'')}</span></div>
      <pre class="pc-diff-code">${renderColoredDiff(activeDiff.diff)}</pre>
    </div>`:''
    const matrix=cands.length?`${renderFunnel(cands,winner)}<div class="pc-table-wrap"><table class="pc-table">
      <thead><tr><th>候选</th><th>${GATE_LABELS.regression}</th><th>${GATE_LABELS.repro}</th><th>${GATE_LABELS.anti_lazy}</th><th>${GATE_LABELS.mutation}</th><th>稳定 / 耗时</th><th>结论</th></tr></thead>
      <tbody>${cands.map(row=>`<tr class="${row.name===winner?'pc-win':''} ${row.diff?'pc-has-diff':''} ${row.name===selectedDiffName?'pc-picked':''}" ${row.diff?`data-row-diff="${esc(row.name)}"`:''}>
        <td class="pc-col-cand"><div class="pc-cand-head"><code>${esc(row.name)}</code><span class="pc-kind-txt">${esc(KIND_LABELS[row.kind]||row.kind)}</span></div><small>${esc(row.description||'')}</small></td>
        <td class="pc-col-gate" style="--g:0">${gateSignal(row.gates?.regression,isDecisiveGate(row,'regression'))}</td>
        <td class="pc-col-gate" style="--g:1">${gateSignal(row.gates?.repro,isDecisiveGate(row,'repro'))}</td>
        <td class="pc-col-gate" style="--g:2">${gateSignal(row.gates?.anti_lazy,isDecisiveGate(row,'anti_lazy'))}</td>
        <td class="pc-col-gate" style="--g:3">${gateSignal(row.gates?.mutation,isDecisiveGate(row,'mutation'))}</td>
        <td class="pc-col-num"><div>${esc(stabilityText(row))}</div><small>${esc(row.elapsed_ms??'-')} ms${typeof row.elapsed_ratio==='number'&&row.kind!=='baseline'?` · ${row.overhead_warning?'⚠ ':''}${row.elapsed_ratio.toFixed(1)}x`:''}</small></td>
        <td class="pc-col-verdict">${verdictCell(row)}</td>
      </tr>`).join('')}</tbody>
    </table></div>${diffStage}`
      :'<p class="inv-empty">尚未运行 L4 四关补丁对撞。点击右上角按钮即可在隔离副本中实测“基线 / 偷懒拦截 / 粗糙修复 / 最小修复”四候选 × 四关矩阵。</p>'

    const hist=runs.length>1?`<div class="pc-hist">${runs.slice(0,6).map(r=>`<button type="button" class="border ${current?.uid===r.uid?'pc-hist-active':''}" data-pc-uid="${esc(r.uid)}">${esc(r.uid.slice(0,6))} · 赢家 ${esc(r.winner||'无')} · ${r.repeat||1}轮</button>`).join('')}</div>`:''

    const hasExport=Boolean(runResult?.export?.test_file&&current?.uid)
    const customBox=!readonly&&trackedLocal.length?`<details class="inv-folds"><summary>对已追踪本地目录发起自定义 L4 补丁对撞</summary>
      <form class="pc-custom-form">
        <div class="inv-form-row">
          <label>本地来源<select name="source_id">${trackedLocal.map(s=>`<option value="${esc(s.id)}">${esc(s.target.split(/[\\/]/).pop()||s.target)}</option>`).join('')}</select></label>
          <label>入口脚本<input name="script_rel" value="app.py" required placeholder="例如：app.py"></label>
        </div>
        <label>导出模式<select name="export_mode"><option value="continuous_regression">持续回归</option><option value="historical_repro">历史复现包</option></select></label><label>候选与门禁 JSON（含 candidates 与 cases）<textarea name="spec_json" rows="4" required placeholder='{"candidates":[{"name":"baseline","kind":"baseline"}],"cases":[{"gate":"regression","name":"base","assertions":[{"kind":"returncode","equals":0}]}]}'></textarea></label>
        <div class="wb-flex"><button type="submit" class="primary">${ic('play',14)}运行自定义仓库对撞</button><span class="pc-custom-st" role="status"></span></div>
      </form>
    </details>`:''

    const histRows=suiteData.history||[]
    const lastSuite=histRows.length?histRows[histRows.length-1]:null
    const suiteCard=`<section class="suite-card" aria-label="历史样本复验与通过率">
      <div class="inv-head">
        <div class="wb-flex"><h2>${ic('shield',18)}历史样本复验与通过率</h2><span class="inv-tag">已发现 ${(suiteData.discovered_tests||[]).length} 个独立 pytest</span>${lastSuite&&typeof lastSuite.pass_rate==='number'?mark(lastSuite.failed?'fail':'pass',`最近通过率 ${Math.round(lastSuite.pass_rate*100)}%`):''}</div>
        ${readonly?'':`<button type="button" class="primary" data-suite-run>${ic('play',14)}复验全部历史样本</button>`}
      </div>
      ${histRows.length?renderSuiteSvg(histRows):'<p class="inv-empty">尚未运行批量回归套件。先在 L3 调查单或上方 L4 对撞台导出独立 pytest，再批量复验历史副本。检查当前版本请使用 CI Gate。</p>'}
      ${lastSuite?`<div class="suite-pills">${(lastSuite.tests||[]).map(t=>`${mark(t.passed?'pass':'fail',t.name)}`).join('')}</div>`:''}
    </section>`

    const headMeta=cands.length?`<span class="pc-head-meta">${winner?`胜出 ${esc(winner)}（Diff ${winnerRow?.diff_lines??'-'} 行 · pass^${runResult?.repeat||1} = ${bestPassK>=0?bestPassK.toFixed(2):'1.00'}）`:'暂无合格赢家'} · 淘汰 ${rejectedCount} 个候选</span>`:''
    container.innerHTML=`<section class="pc-card" aria-label="L4 四关补丁对撞台">
      <div class="inv-head">
        <div>
          <div class="wb-flex"><h2>${ic('compare',18)}L4 四关补丁对撞台</h2>${winner?mark('pass','已选出最小修复'):runResult?mark('fail','暂无合格赢家'):''}</div>
          ${headMeta}
        </div>
        <div class="pc-toolbar">
          ${readonly?'':`<select class="border pc-repeat-sel" data-pc-repeat aria-label="pass^k 重复轮次"><option value="1" ${repeatCount===1?'selected':''}>1 轮</option><option value="2" ${repeatCount===2?'selected':''}>2 轮 · pass^2</option><option value="3" ${repeatCount===3?'selected':''}>3 轮 · pass^3</option></select><button type="button" class="primary" data-pc-run>${ic('play',14)}运行四关对撞</button>`}
          ${hasExport?`<button type="button" class="border" data-pc-dl-pytest title="下载赢家独立 pytest">${ic('file',14)}导出 pytest</button>`:''}
          <button type="button" class="border pc-icon-btn" data-pc-refresh title="刷新对撞结果" aria-label="刷新">${ic('refresh',14)}</button>
        </div>
      </div>
      ${notice?`<p class="inv-note" role="status">${esc(notice)}</p>`:''}
      ${hist}
      ${matrix}
      ${customBox}
    </section>${suiteCard}`

    container.querySelectorAll('[data-pc-uid]').forEach(btn=>{
      btn.onclick=async()=>{
        try{await loadRuns(btn.dataset.pcUid);draw()}
        catch(ex){draw(ex.message)}
      }
    })
    container.querySelectorAll('[data-pick-diff],[data-row-diff]').forEach(el=>{
      el.onclick=()=>{
        const nextName=el.dataset.pickDiff||el.dataset.rowDiff
        if(nextName&&nextName!==selectedDiffName){
          selectedDiffName=nextName
          draw()
        }
      }
    })
    container.querySelectorAll('[data-copy-diff]').forEach(btn=>{
      btn.onclick=async()=>{
        const target=cands.find(x=>x.name===btn.dataset.copyDiff)
        if(!target?.diff)return
        try{
          await navigator.clipboard.writeText(target.diff)
          c.say?.(`已复制 ${target.name} 补丁 Diff`)
        }catch{
          c.say?.('请手动选中复制 Diff')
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
        const blob=res.zip_base64?new Blob([Uint8Array.from(atob(res.zip_base64),c=>c.charCodeAt(0))],{type:'application/zip'}):new Blob([res.content||''],{type:'text/x-python;charset=utf-8'})
        const href=URL.createObjectURL(blob)
        const a=document.createElement('a')
        a.href=href;a.download=res.filename||'test_winner.py'
        document.body.append(a);a.click();a.remove()
        setTimeout(()=>URL.revokeObjectURL(href),1500)
        c.say?.('已下载验收文件')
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
        draw(`已完成示例对撞（编号 ${created.uid}，赢家：${created.result?.winner||'无'}）`)
        c.say?.('示例对撞完成并已导出独立 pytest')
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
            export_mode:fd.get("export_mode"),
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
    const suiteBtn=container.querySelector('[data-suite-run]')
    if(suiteBtn)suiteBtn.onclick=async()=>{
      suiteBtn.disabled=true
      suiteBtn.textContent='正在隔离空目录批量复跑 pytest…'
      try{
        const res=await request('/api/suite',{})
        suiteData={discovered_tests:res.discovered_tests||[],history:res.history||[]}
        const cur=res.current||{}
        draw(`回归套件完成：${cur.passed??0}/${cur.total??0} 通过`)
        c.say?.('批量回归套件执行完成')
      }catch(ex){
        suiteBtn.disabled=false
        draw(ex.message)
      }
    }
  }

  try{await loadRuns();draw()}
  catch(ex){draw(ex.message)}
}
