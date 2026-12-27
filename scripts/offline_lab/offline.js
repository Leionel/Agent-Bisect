function lookup(op,body){
  const key=op==='debug'?[op,body.scenario,body.step,body.value].join('/'):
    op==='minimize'?op+'/'+(body.kind||'steps'):
    body.scenario?op+'/'+body.scenario:op
  if(!Object.hasOwn(samples,key))throw Error('此项需要本机工作台。')
  return samples[key]
}

function v09Esc(s){
  return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
}

function v09SvgDataUri(svgText){
  if(!svgText)return ''
  return 'data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svgText)
}

function renderV09Overview(host){
  const ev=V09_EVIDENCE
  const swarm=samples.swarm||{}
  const minSteps=samples['minimize/steps']||{}
  const minText=samples['minimize/text']||{}
  const ablation=samples.ablation||{}
  const swarmSvg=v09SvgDataUri(swarm.svg||'')

  host.innerHTML=`<div class="fx wb-page">
    <div class="fx-intro">
      <h1>AgentBisect v0.9.0 · 实证总览与核心能力看板</h1>
      <p>汇集 Day 5–5.11 全部离线确定性实测、构建期实时回放样本与 Live 付费复测诚实边界。切换顶部导航可继续体验安心模式、因果分叉调试、换代雷达与装配复盘。</p>
    </div>
    <div class="fx-grid">
      <section class="fx-card fx-wide">
        <div class="fx-line"><small>DAY 5.7 · JIUWENSWARM 五 AGENT 四角色因果分解</small><span class="fx-pill green">离线确定性模型替身 · 0 付费 · 25/25 span 对齐</span></div>
        <h2>五个 Agent 为何把 PO-41 的 1,200 元报成了 900 元？</h2>
        <p>在真实 <code>openJiuwen 0.1.22</code> + <code>RuntimeSessionCoordinator</code> 调度下执行五轮独立会话，精准区分<strong>引入错误（collector）</strong>、<strong>被动传播（analyzer）</strong>、<strong>防线漏检（reviewer）</strong>与<strong>正常（planner / deliverer）</strong>。导出 <code>guard_fix</code> 门禁依次呈现 <code>block (1) → allow (0) → block (1)</code>。</p>
        ${swarmSvg?`<div class="v09-svg"><img src="${swarmSvg}" alt="JiuwenSwarm 五 Agent 四角色因果 DAG"></div>`:''}
        <table class="v09-tbl">
          <thead><tr><th>干预方案</th><th>改动行数</th><th>PO-41 本地回执</th><th>4 张订单通过数</th><th>结论</th></tr></thead>
          <tbody>
            ${ev.swarm.strategies.map(r=>`<tr><td><strong>${v09Esc(r.name)}</strong></td><td>${r.lines}</td><td>${v09Esc(r.receipt)}</td><td>${v09Esc(r.orders)}</td><td>${v09Esc(r.note)}</td></tr>`).join('')}
          </tbody>
        </table>
      </section>

      <section class="fx-card">
        <div class="fx-line"><small>DAY 5.8 &amp; 5.10 · 持续护航与独立 CI 门禁</small><span class="fx-pill green">allow/0 → block/1 → allow/0</span></div>
        <h2>从错误账单（115→100→115）到发布拦截</h2>
        <p>L3 候选修改三态验真使用 <strong>3/6 试跑、0 模型调用</strong>；一键沉淀保护规则后，修改 <code>invoice.py</code> 即由持续调查助手（Advisor）与独立 <code>ci-gate</code> 精准标出同一条测试的复发。</p>
        <table class="v09-tbl">
          <thead><tr><th>受检提交</th><th>输出</th><th>L3 / L4</th><th>判定 / 退出码</th></tr></thead>
          <tbody>
            ${ev.ci_gate.commits.map(c=>`<tr><td><code>${v09Esc(c.sha)}</code></td><td>${v09Esc(c.output)}</td><td>${v09Esc(c.passed)}</td><td><strong>${v09Esc(c.verdict)}</strong> (${c.exit_code})</td></tr>`).join('')}
          </tbody>
        </table>
        <h3 style="margin:14px 0 6px;font-size:15px">4/4 独立 Wheel 零源码改动接入（全项 7/7）</h3>
        <table class="v09-tbl">
          <thead><tr><th>接入链路</th><th>首次调查</th><th>检查项</th></tr></thead>
          <tbody>
            ${ev.onboarding.items.map(i=>`<tr><td>${v09Esc(i.name)}</td><td>${v09Esc(i.seconds)} s</td><td><strong>${v09Esc(i.checks)}</strong></td></tr>`).join('')}
          </tbody>
        </table>
      </section>

      <section class="fx-card">
        <div class="fx-line"><small>DAY 5.9 &amp; 5.10 · 通用失败最小化器与分歧裁决</small><span class="fx-pill green">3 模态平均压缩 94.91%</span></div>
        <h2>1-minimal 可执行复现 ZIP &amp; 84.21% 试跑节省</h2>
        <p>支持 <code>workspace_files</code> / <code>text_context</code> / <code>step_sequence</code> 三模态缩减。下方为构建期在纯 stdlib 核心中实时运行的最小化样本，可切换查看：</p>
        <div class="v09-toggle" role="group" aria-label="切换最小化演示样本">
          <button type="button" data-min="steps" aria-pressed="true">步骤轨迹演示（8 步 → 2 步）</button>
          <button type="button" data-min="text" aria-pressed="false">上下文文本演示（段落缩减）</button>
        </div>
        <div id="v09MinBox"></div>
        <table class="v09-tbl">
          <thead><tr><th>Day 5.9 离线实证</th><th>实测指标</th></tr></thead>
          <tbody>
            ${ev.minimizer.highlights.map(h=>`<tr><td>${v09Esc(h.label)}</td><td><strong>${v09Esc(h.value)}</strong></td></tr>`).join('')}
          </tbody>
        </table>
      </section>

      <section class="fx-card fx-wide">
        <div class="fx-line"><small>DAY 5.11 · 陌生外部仓 LIVE BEFORE vs AFTER</small><span class="fx-pill yellow">Live 付费实测 · DeepSeek 34/34 零丢包</span></div>
        <h2>冻结 3 个陌生外部仓复测：真实进展与 0/3 全验收诚实边界</h2>
        <p>严格只读、零仓库特化、零重发，固定 <code>tomato-reviewer@b01d9578</code>、<code>src/sqlite@6f7c7f06</code>、<code>finsight-agent@b01d9578</code>。有效隔离试跑由 <code>2/3</code> 提升至 <code>3/3</code>，单目标耗时由 <code>114–201s</code> 降至 <code>68–73s</code>。</p>
        <table class="v09-tbl">
          <thead><tr><th>指标（分母恒为 3，Wilson 95% 区间）</th><th>Day 5 (Before)</th><th>Day 5.11 (After)</th><th>说明</th></tr></thead>
          <tbody>
            ${ev.live_eval.rows.map(r=>`<tr><td>${v09Esc(r.metric)}</td><td>${v09Esc(r.before)}</td><td><strong>${v09Esc(r.after)}</strong></td><td>${v09Esc(r.note)}</td></tr>`).join('')}
          </tbody>
        </table>
        <div class="v09-note"><strong>诚实边界披露（不掩饰）：</strong>全验收（三态验真通过 / <code>guard_fix</code> 导出 / CI <code>1→0</code> 闭环）仍为 <strong>0/3 [0.0%, 56.1%]</strong>。实测暴露两条高价值工程边界：(1) <code>auto_stub_missing</code> 仅补桩未安装顶层包，不自动覆盖已安装包的子模块/子符号版本漂移；(2) <code>day5_common.clean()</code> 盘符正则将历史 JSON 中的 <code>e:&#92;n</code> 误替换为 <code>&lt;LOCAL_PATH&gt;</code>，导致 <code>sqlite</code> 第 10 轮二次验真被 AST 安全审核器拦下。</div>
      </section>

      <section class="fx-card fx-wide">
        <div class="fx-line"><small>DAY 5 &amp; 5.5 C · 防火墙与 SQLite 写入消融</small><span class="fx-pill green">39 夹具双运行时复验</span></div>
        <h2>mini-mcptox-v2 双运行时防火墙 &amp; SQLite 8 场景消融</h2>
        <table class="v09-tbl">
          <thead><tr><th>运行时（同一批 39 夹具）</th><th>拦截</th><th>误拦</th><th>中位 / P95 额外延迟</th></tr></thead>
          <tbody>
            ${ev.firewall.runtimes.map(f=>`<tr><td>${v09Esc(f.runtime)}</td><td><strong>${v09Esc(f.blocked)}</strong></td><td>${v09Esc(f.fp)}</td><td>${v09Esc(f.latency)}</td></tr>`).join('')}
          </tbody>
        </table>
        <div class="v09-ok">SQLite MCP（<code>src/sqlite@6f7c7f06</code>）离线五轮消融：<strong>原版 3/8 → 只改 A 5/8 → 只改 B 3/8 → A+B 8/8 → 撤销 3/8</strong>（CI 门禁 <code>1 → 0 → 1</code>，已载入构建期消融记录 ${ablation.record?v09Esc(ablation.record.schema||'ablation.json'):'ablation.json'}）。</div>
      </section>

      <section class="fx-card fx-wide">
        <div class="fx-line"><small>ECOSYSTEM · Hub 8 项公开资产与上游开源状态</small><span class="fx-pill yellow">4 Published · 4 Under review · 上游均 open</span></div>
        <h2>openJiuwen Agentic Hub（8 项公开资产）&amp; 上游 PR / RFC 状态</h2>
        ${ev.ecosystem.summary?`<p>${v09Esc(ev.ecosystem.summary)}</p>`:''}
        <table class="v09-tbl">
          <thead><tr><th>项目 / 资产</th><th>状态 / 版本</th><th>备注</th></tr></thead>
          <tbody>
            ${ev.ecosystem.rows.map(e=>`<tr><td>${e.url?`<a href="${v09Esc(e.url)}" target="_blank" rel="noopener" style="color:#1255ef;text-decoration:underline">${v09Esc(e.item)} ↗</a>`:v09Esc(e.item)}</td><td><strong>${v09Esc(e.status)}</strong></td><td>${v09Esc(e.note)}</td></tr>`).join('')}
          </tbody>
        </table>
      </section>
    </div>
  </div>`

  function renderMin(kind){
    const box=host.querySelector('#v09MinBox')
    const data=kind==='text'?minText:minSteps
    const m=data.metrics||{}
    const ratio=typeof m.reduction_ratio==='number'?(m.reduction_ratio*100).toFixed(1)+'%':'—'
    const summary=kind==='text'
      ? `段落 ${m.original_units??'—'} → ${m.minimized_units??'—'} · 字符 ${m.original_chars??'—'} → ${m.minimized_chars??'—'} · 压缩率 ${ratio} · 1-minimal=${m.verified_1_minimal}`
      : `步骤 ${m.original_count??'—'} → ${m.minimized_count??'—'}（保留步号 ${(m.kept_step_indices||[]).join('、')}）· 压缩率 ${ratio} · 1-minimal=${m.verified_1_minimal}`
    const body=kind==='text'
      ? String((data.result&&data.result.minimal_text)||'')
      : ((data.result&&data.result.minimal_steps)||[]).map(s=>`[step ${s.step}] ${s.agent}/${s.action}: ${s.content}`).join('\n')
    box.innerHTML=`<div class="v09-ok">${v09Esc(summary)}</div><pre class="v09-code">${v09Esc(body)}</pre>`
    host.querySelectorAll('[data-min]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.min===kind)))
  }
  host.querySelectorAll('[data-min]').forEach(b=>b.onclick=()=>renderMin(b.dataset.min))
  renderMin('steps')
}

const tabs=document.querySelectorAll('nav a')
function show(){
  const active=Array.from(tabs).find(t=>t.hash===location.hash)||tabs[0]
  for(const t of tabs)t.setAttribute('aria-current',t===active?'page':'false')
  const main=document.querySelector('main')
  if(active.hash==='#v09'){
    renderV09Overview(main)
    return
  }
  mountForensics(main,active.hash.slice(1),lookup,true)
}
window.addEventListener('hashchange',show)
show()
