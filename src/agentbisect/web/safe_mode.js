import {ic} from './icons.js'
import {esc,mark,request} from './shared.js'

const GUIDE_SEEN_KEY='agentbisect.safe_guide_seen'

const LIGHT_META={
  green:['pass','绿灯 · 可以放心发送'],
  yellow:['wait','黄灯 · 建议核对后再发'],
  red:['fail','红灯 · 发现风险，建议先处理再发'],
}

const DEMO_SAMPLES={
  risky:{
    filename:'客户报价邮件草稿.txt',
    content:'张总您好，附件是 Q4 最终报价方案。\n内部测试接口临时凭证（发前记得删）：sk-live-9f8e7d6c5b4a3210fedcba9876543210\n如对条款有疑问可直接回复本邮件。',
  },
  clean:{
    filename:'会议纪要外发版.txt',
    content:'各位好，今天评审已确认三项结论：\n1. 下周三前完成方案终稿；\n2. 对外材料仅保留公开指标；\n3. 客户演示前做一次离线复核。',
  },
}

const RULE_TEMPLATES=[
  {
    label:'报价不含内部批注与底价',
    summary:'发给客户的报价表和演示文稿中不能保留内部批注、隐藏工作表或成本底价',
    files:'quote.xlsx, offer.pptx',
  },
  {
    label:'外发内容不带密钥与凭证',
    summary:'外发邮件、文档和代码片段中严禁携带 API Key、密码或内部测试凭证',
    files:'email.txt, draft.md',
  },
  {
    label:'改表后必须核对合计行',
    summary:'AI 修改财务或统计表格后，必须核对关键合计行与原始口径一致再发送',
    files:'summary.xlsx, report.xlsx',
  },
]

const GUIDE_STEPS=[
  {
    icon:'shield',
    tag:'第 1 步 · 发前体检',
    title:'外发前，先在本机扫一遍再点发送',
    desc:'刚让 AI 改完报价表、汇报 PPT 或客户邮件？把文件拖进来或粘贴文本，1 秒查出隐藏工作表、内部批注和误带出的密钥。',
    bullets:[
      '全程只在你的电脑本地检查，不会上传任何文件到云端或大模型',
      '红 / 黄 / 绿灯直接给结论，敏感内容自动打码预览',
    ],
    actionLabel:'先试试含风险的邮件示例',
    actionKey:'demo_risky',
  },
  {
    icon:'layers',
    tag:'第 2 步 · 我的规则本',
    title:'把踩过的坑写成一句大白话规矩',
    desc:'不用懂代码或正则，只要写一句「不能做什么 / 必须做什么」，以后追踪目录或运行 AI 助手时会自动帮你盯着。',
    bullets:[
      '体检发现风险后，可一键把这次教训转成长期规矩',
      '不知道怎么写？可以直接点常用模板一键填入再微调',
    ],
    actionLabel:'去选一条常用规矩模板',
    actionKey:'focus_rules',
  },
  {
    icon:'branch',
    tag:'第 3 步 · 长期守护',
    title:'重要文件夹长期盯着，高风险操作先试跑',
    desc:'单次体检只是第一步。平时常用目录可以交给工具持续对比改动；遇到批量修改或不确定 AI 改对了没有，先在隔离副本里预演再真执行。',
    bullets:[
      '盯住本地文件夹：每次变动自动对照规则本告警',
      '隔离试跑与证据台：先看清改了什么，再决定要不要放行',
    ],
    actionLabel:'',
    actionKey:'',
  },
]

function suggestRuleFromCheckup(data){
  const findings=data.findings||[]
  const labels=[...new Set(findings.map(f=>f.label).filter(Boolean))]
  const fname=String(data.filename||'').trim()
  if(labels.length){
    return {
      summary:`外发前必须先清除「${labels.slice(0,2).join('、')}」，确认无敏感或隐藏内容再发送`,
      files:fname&&fname!=='粘贴文本.txt'?fname:'',
    }
  }
  return {
    summary:'重要文档外发前必须经过本机体检，确认绿灯后再发送给外部人员',
    files:fname&&fname!=='粘贴文本.txt'?fname:'',
  }
}

function hasSeenGuide(){
  try{return localStorage.getItem(GUIDE_SEEN_KEY)==='1'}catch{return false}
}
function markGuideSeen(){
  try{localStorage.setItem(GUIDE_SEEN_KEY,'1')}catch{}
}

export async function mountSafeMode(c,onSwitchPro){
  const main=c.main
  main.innerHTML=`<div class="wb-page safe-page">
    <div class="wb-line">
      <div>
        <h1>安心模式</h1>
        <p class="safe-sub">不用懂代码或命令行。外发前先体检、把踩过的坑记成规矩，让 AI 助手干活更稳妥。</p>
      </div>
      <div class="wb-flex">
        <button type="button" class="border" data-open-guide>${ic('clip',15)}新手引导</button>
        <button type="button" class="border" data-safe-pro="">${ic('branch',15)}切换到专业调试模式</button>
      </div>
    </div>

    <div class="safe-grid">
      <section class="safe-card" id="safe-step-1" aria-label="发前文件体检">
        <div class="safe-card-head">
          <span class="safe-ico">${ic('shield',20)}</span>
          <div>
            <h2>1 · 发前体检</h2>
            <small>自动排查 PPT / Excel / Word / ZIP / 文本里的隐藏批注、隐藏表和误带出的密钥</small>
          </div>
        </div>
        <div class="safe-drop" data-dropzone>
          <input type="file" id="safe-file-input" hidden>
          <p>把要发出去的文件拖到这里，或者 <button type="button" class="border" data-pick-file>选择文件</button></p>
          <small>全程只在本机检查，不会上传到任何云端或大模型。</small>
        </div>
        <div class="safe-demo-bar">
          <span>手里没文件？点一下看效果：</span>
          <button type="button" class="safe-chip" data-demo="risky">试试：含风险的邮件草稿</button>
          <button type="button" class="safe-chip" data-demo="clean">试试：正常可外发文本</button>
        </div>
        <details class="safe-paste">
          <summary>或者直接粘贴一段要发送的文字 / 邮件内容</summary>
          <form class="safe-text-form">
            <textarea name="content" rows="4" placeholder="粘贴准备发送给客户或同事的文字…"></textarea>
            <button type="submit" class="primary">${ic('check',15)}立即体检这段文字</button>
          </form>
        </details>
        <div class="safe-result" role="status"></div>
      </section>

      <section class="safe-card" id="safe-step-2" aria-label="我的规则本">
        <div class="safe-card-head">
          <span class="safe-ico">${ic('layers',20)}</span>
          <div>
            <h2>2 · 我的规则本</h2>
            <small>用大白话写下你的底线，以后追踪目录或运行助手都会自动核对提醒</small>
          </div>
        </div>
        <div class="safe-templates">
          <span>常用模板（点选即填入）：</span>
          <div class="safe-chip-row">
            ${RULE_TEMPLATES.map((t,i)=>`<button type="button" class="safe-chip" data-rule-tpl="${i}">${esc(t.label)}</button>`).join('')}
          </div>
        </div>
        <form class="safe-rule-form">
          <label>新规矩（一句话说明不能做什么，或必须做什么）
            <input name="summary" required maxlength="200" placeholder="例如：发给客户的报价表里不能出现内部批注和成本底价">
          </label>
          <label>涉及的文件或场景（可选，逗号分隔）
            <input name="affected_files" maxlength="200" placeholder="例如：quote.xlsx, report.pptx">
          </label>
          <div class="wb-flex">
            <button type="submit" class="primary">${ic('plus',15)}记进规则本</button>
            <span class="safe-rule-status" role="status"></span>
          </div>
        </form>
        <div class="safe-rules-list"><p class="inv-empty">正在读取规则本…</p></div>
      </section>
    </div>

    <section class="safe-card safe-dryrun" id="safe-step-3" aria-label="长期守护与隔离试跑">
      <div class="safe-card-head">
        <span class="safe-ico">${ic('branch',20)}</span>
        <div>
          <h2>3 · 交给工具长期盯着，或在影子里先试跑</h2>
          <small>按你的使用场景挑一个入口继续：</small>
        </div>
      </div>
      <div class="safe-exit-grid">
        <div class="safe-exit-item">
          <strong>盯住我的常用文件夹</strong>
          <p>把放文档或 AI 项目的目录加进来。以后每次文件变动，自动对比改了什么，并检查有没有撞上你的规则本。</p>
          <button type="button" class="border" data-safe-pro="tracking">${ic('file',15)}去添加要追踪的文件夹</button>
        </div>
        <div class="safe-exit-item">
          <strong>重要操作先在副本里预演</strong>
          <p>遇到要批量改文件、跑脚本或不确定 AI 改对了没有，先在隔离影子里试跑一遍，看懂证据页再决定要不要真执行。</p>
          <button type="button" class="primary" data-safe-pro="debug">${ic('right',15)}打开隔离试跑与证据台</button>
        </div>
      </div>
    </section>
  </div>`

  main.querySelectorAll('[data-safe-pro]').forEach(btn=>{
    btn.onclick=()=>onSwitchPro?.(btn.dataset.safePro||'')
  })

  const resultBox=main.querySelector('.safe-result')
  const fileInput=main.querySelector('#safe-file-input')
  const dropzone=main.querySelector('[data-dropzone]')
  const rulesList=main.querySelector('.safe-rules-list')
  const ruleStatus=main.querySelector('.safe-rule-status')
  const ruleForm=main.querySelector('.safe-rule-form')
  const summaryInput=ruleForm.querySelector('[name=summary]')
  const filesInput=ruleForm.querySelector('[name=affected_files]')

  function pulseCard(id){
    const card=main.querySelector('#'+id)
    if(!card)return
    card.scrollIntoView({behavior:'smooth',block:'center'})
    card.classList.remove('safe-pulse')
    void card.offsetWidth
    card.classList.add('safe-pulse')
  }

  function fillRuleForm(summary,files){
    summaryInput.value=summary
    filesInput.value=files||''
    pulseCard('safe-step-2')
    summaryInput.focus()
    ruleStatus.textContent='已帮你填好，直接点「记进规则本」即可生效'
  }

  main.querySelectorAll('[data-rule-tpl]').forEach(btn=>{
    btn.onclick=()=>{
      const tpl=RULE_TEMPLATES[Number(btn.dataset.ruleTpl)]
      if(tpl)fillRuleForm(tpl.summary,tpl.files)
    }
  })

  function renderCheckup(data){
    const [tone,label]=LIGHT_META[data.status]||LIGHT_META.yellow
    const items=(data.findings||[]).map(f=>`<li>${mark(f.severity==='high'?'fail':null,f.label)}<span>${esc(f.detail)}</span></li>`).join('')
    const isRisk=data.status==='red'||data.status==='yellow'
    const nextHint=isRisk
      ? `<div class="safe-next-bar">
          <span>建议下一步：先清理上方风险项，再把这次踩坑记成长期规矩。</span>
          <button type="button" class="border" data-save-as-rule>${ic('plus',14)}把这次风险记进规则本</button>
        </div>`
      : `<div class="safe-next-bar safe-next-ok">
          <span>下一步：内容已通过本机基础体检，可以放心发送；若此类文件以后常发，可在右侧记一条固定规矩。</span>
        </div>`
    resultBox.innerHTML=`<div class="safe-light safe-light-${esc(data.status)}">
      <div class="wb-flex">${mark(tone==='pass'?'pass':tone==='fail'?'fail':null,label)}<code>${esc(data.filename)}</code></div>
      <p><strong>${esc(data.headline)}</strong></p>
      ${items?`<ul class="safe-findings">${items}</ul>`:'<p>所有检查项均正常，未发现敏感词或隐藏内容。</p>'}
      ${data.sanitized_preview?`<details><summary>查看已打码预览</summary><pre>${esc(data.sanitized_preview)}</pre></details>`:''}
      ${nextHint}
    </div>`
    const saveBtn=resultBox.querySelector('[data-save-as-rule]')
    if(saveBtn){
      saveBtn.onclick=()=>{
        const s=suggestRuleFromCheckup(data)
        fillRuleForm(s.summary,s.files)
      }
    }
  }

  async function checkFile(file){
    if(!file)return
    resultBox.innerHTML='<p class="inv-note">正在本机体检文件，请稍候…</p>'
    try{
      const fd=new FormData()
      fd.append('file',file)
      const res=await fetch('/api/checkup',{method:'POST',headers:{'X-AgentBisect':'workbench'},body:fd})
      const data=await res.json()
      if(!res.ok)throw Error(data.error||'体检失败')
      renderCheckup(data)
    }catch(ex){
      resultBox.innerHTML=`<p class="inv-err">${esc(ex.message)}</p>`
    }
  }

  async function checkText(filename,content){
    resultBox.innerHTML='<p class="inv-note">正在本机检查文本…</p>'
    try{
      const data=await request('/api/checkup',{filename,content})
      renderCheckup(data)
    }catch(ex){
      resultBox.innerHTML=`<p class="inv-err">${esc(ex.message)}</p>`
    }
  }

  main.querySelector('[data-pick-file]').onclick=()=>fileInput.click()
  fileInput.onchange=()=>{if(fileInput.files?.[0])checkFile(fileInput.files[0])}
  dropzone.ondragover=e=>{e.preventDefault();dropzone.classList.add('drag')}
  dropzone.ondragleave=()=>dropzone.classList.remove('drag')
  dropzone.ondrop=e=>{
    e.preventDefault();dropzone.classList.remove('drag')
    const f=e.dataTransfer?.files?.[0]
    if(f)checkFile(f)
  }

  main.querySelectorAll('[data-demo]').forEach(btn=>{
    btn.onclick=()=>{
      const sample=DEMO_SAMPLES[btn.dataset.demo]
      if(sample)checkText(sample.filename,sample.content)
    }
  })

  main.querySelector('.safe-text-form').onsubmit=async e=>{
    e.preventDefault()
    const content=String(new FormData(e.target).get('content')||'')
    if(!content.trim()){resultBox.innerHTML='<p class="inv-err">请先粘贴要检查的文字。</p>';return}
    await checkText('粘贴文本.txt',content)
  }

  function openGuideModal(startIdx=0){
    main.querySelector('.safe-modal-backdrop')?.remove()
    let idx=Math.max(0,Math.min(GUIDE_STEPS.length-1,startIdx))
    const backdrop=document.createElement('div')
    backdrop.className='safe-modal-backdrop'
    backdrop.setAttribute('role','presentation')

    const onKey=e=>{if(e.key==='Escape')close(true)}
    function close(remember=true){
      if(remember)markGuideSeen()
      document.removeEventListener('keydown',onKey)
      backdrop.remove()
    }

    function paint(){
      const step=GUIDE_STEPS[idx]
      const isFirst=idx===0
      const isLast=idx===GUIDE_STEPS.length-1
      backdrop.innerHTML=`<div class="safe-modal" role="dialog" aria-modal="true" aria-labelledby="safe-modal-title">
        <div class="safe-modal-top">
          <span class="safe-modal-tag">${esc(step.tag)}</span>
          <button type="button" class="safe-modal-close" data-modal-close aria-label="关闭引导">${ic('close',16)}</button>
        </div>
        <div class="safe-modal-body">
          <div class="safe-modal-ico">${ic(step.icon,24)}</div>
          <h2 id="safe-modal-title">${esc(step.title)}</h2>
          <p class="safe-modal-desc">${esc(step.desc)}</p>
          <ul class="safe-modal-list">${step.bullets.map(b=>`<li>${esc(b)}</li>`).join('')}</ul>
          ${step.actionLabel?`<button type="button" class="border safe-modal-try" data-modal-action="${esc(step.actionKey)}">${esc(step.actionLabel)}</button>`:''}
        </div>
        <div class="safe-modal-foot">
          <div class="safe-modal-dots" aria-label="步骤进度">
            ${GUIDE_STEPS.map((_,i)=>`<button type="button" class="safe-dot${i===idx?' active':''}" data-dot="${i}" aria-label="第 ${i+1} 步"></button>`).join('')}
          </div>
          <div class="wb-flex">
            ${isFirst
              ? '<button type="button" class="border" data-modal-skip>跳过</button>'
              : '<button type="button" class="border" data-modal-prev>上一步</button>'}
            ${isLast
              ? '<button type="button" class="primary" data-modal-done>开始使用</button>'
              : '<button type="button" class="primary" data-modal-next>下一步</button>'}
          </div>
        </div>
      </div>`

      backdrop.querySelector('[data-modal-close]').onclick=()=>close(true)
      backdrop.querySelector('[data-modal-skip]')?.addEventListener('click',()=>close(true))
      backdrop.querySelector('[data-modal-done]')?.addEventListener('click',()=>close(true))
      backdrop.querySelector('[data-modal-prev]')?.addEventListener('click',()=>{idx--;paint()})
      backdrop.querySelector('[data-modal-next]')?.addEventListener('click',()=>{idx++;paint()})
      backdrop.querySelectorAll('[data-dot]').forEach(d=>{
        d.onclick=()=>{idx=Number(d.dataset.dot);paint()}
      })
      backdrop.querySelector('[data-modal-action]')?.addEventListener('click',e=>{
        const act=e.currentTarget.dataset.modalAction
        close(true)
        if(act==='demo_risky'){
          pulseCard('safe-step-1')
          checkText(DEMO_SAMPLES.risky.filename,DEMO_SAMPLES.risky.content)
        }else if(act==='focus_rules'){
          pulseCard('safe-step-2')
          summaryInput.focus()
        }
      })
    }

    backdrop.onclick=e=>{if(e.target===backdrop)close(true)}
    document.addEventListener('keydown',onKey)
    main.append(backdrop)
    paint()
  }

  main.querySelector('[data-open-guide]').onclick=()=>openGuideModal(0)

  async function loadRules(){
    try{
      const data=await request('/api/memory?include_superseded=1')
      const rows=data.rules||[]
      if(!rows.length){
        rulesList.innerHTML='<p class="inv-empty">规则本还是空的。可以点上面的常用模板一键填入，或写一条自己的底线。</p>'
        return
      }
      rulesList.innerHTML=`<ul class="inv-hyp-list">${rows.map(r=>`<li>
        <div class="inv-hyp-top">
          ${mark(r.status==='active'?'pass':null,r.status==='active'?'生效中':'已被替代')}
          <span class="safe-rule-id">${esc(r.rule_id)}</span>
          ${r.superseded_by?`<small>→ <code>${esc(r.superseded_by)}</code></small>`:''}
        </div>
        <p>${esc(r.summary)}</p>
        ${r.affected_files?.length?`<small>关注文件：${r.affected_files.map(f=>`<code>${esc(f)}</code>`).join(' ')}</small>`:''}
      </li>`).join('')}</ul>`
    }catch(ex){
      rulesList.innerHTML=`<p class="inv-err">${esc(ex.message)}</p>`
    }
  }

  ruleForm.onsubmit=async e=>{
    e.preventDefault()
    const fd=new FormData(ruleForm)
    const summary=String(fd.get('summary')||'').trim()
    const files=String(fd.get('affected_files')||'').split(/[,，]/).map(s=>s.trim()).filter(Boolean)
    if(!summary)return
    ruleForm.inert=true
    ruleStatus.textContent='正在保存…'
    try{
      await request('/api/memory',{action:'add',summary,affected_files:files})
      ruleForm.reset()
      ruleStatus.textContent='已记住这条规矩，后续会自动对照检查'
      await loadRules()
      c.say?.('已保存到规则本')
    }catch(ex){
      ruleStatus.textContent=ex.message
    }finally{ruleForm.inert=false}
  }

  await loadRules()
  if(!hasSeenGuide())openGuideModal(0)
}
