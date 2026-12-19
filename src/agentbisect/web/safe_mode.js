import {ic} from './icons.js'
import {esc,mark,request} from './shared.js'

const LIGHT_META={
  green:['pass','绿灯 · 可以放心发送'],
  yellow:['wait','黄灯 · 建议核对后再发'],
  red:['fail','红灯 · 发现风险，不建议直接发送'],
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
        <button type="button" class="border" data-safe-pro>${ic('branch',15)}切换到专业调试模式</button>
      </div>
    </div>

    <div class="safe-grid">
      <section class="safe-card" aria-label="发前文件体检">
        <div class="safe-card-head">
          <span class="safe-ico">${ic('shield',20)}</span>
          <div>
            <h2>1 · 发前体检</h2>
            <small>检查 PPT / Excel / Word / ZIP / 文本里有没有隐藏批注、隐藏表或误带出的密钥</small>
          </div>
        </div>
        <div class="safe-drop" data-dropzone>
          <input type="file" id="safe-file-input" hidden>
          <p>把要发出去的文件拖到这里，或者 <button type="button" class="border" data-pick-file>选择文件</button></p>
          <small>全程只在本机检查，不会上传到任何云端或模型。</small>
        </div>
        <details class="safe-paste">
          <summary>或者直接粘贴一段要发送的文本 / 邮件内容</summary>
          <form class="safe-text-form">
            <textarea name="content" rows="4" placeholder="粘贴准备发送给客户或同事的文字…"></textarea>
            <button type="submit" class="primary">${ic('check',15)}立即体检这段文字</button>
          </form>
        </details>
        <div class="safe-result" role="status"></div>
      </section>

      <section class="safe-card" aria-label="我的规则本">
        <div class="safe-card-head">
          <span class="safe-ico">${ic('layers',20)}</span>
          <div>
            <h2>2 · 我的规则本</h2>
            <small>用大白话记下你的底线，以后文件或助手一改动相关内容就会自动提醒</small>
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

    <section class="safe-card safe-dryrun">
      <div class="safe-card-head">
        <span class="safe-ico">${ic('branch',20)}</span>
        <div>
          <h2>3 · 先在影子里试跑，再决定要不要真执行</h2>
          <small>遇到要改重要文件、发邮件或跑批量脚本时，专业模式支持在隔离副本里先预演并生成可读证据页。</small>
        </div>
        <button type="button" class="primary" data-safe-pro>${ic('right',15)}打开隔离调试与证据台</button>
      </div>
    </section>
  </div>`

  main.querySelectorAll('[data-safe-pro]').forEach(btn=>{
    btn.onclick=()=>onSwitchPro?.()
  })

  const resultBox=main.querySelector('.safe-result')
  const fileInput=main.querySelector('#safe-file-input')
  const dropzone=main.querySelector('[data-dropzone]')
  const rulesList=main.querySelector('.safe-rules-list')
  const ruleStatus=main.querySelector('.safe-rule-status')

  function renderCheckup(data){
    const [tone,label]=LIGHT_META[data.status]||LIGHT_META.yellow
    const items=(data.findings||[]).map(f=>`<li>${mark(f.severity==='high'?'fail':null,f.label)}<span>${esc(f.detail)}</span></li>`).join('')
    resultBox.innerHTML=`<div class="safe-light safe-light-${esc(data.status)}">
      <div class="wb-flex">${mark(tone==='pass'?'pass':tone==='fail'?'fail':null,label)}<code>${esc(data.filename)}</code></div>
      <p><strong>${esc(data.headline)}</strong></p>
      ${items?`<ul class="safe-findings">${items}</ul>`:'<p>所有检查项均正常，未发现敏感词或隐藏内容。</p>'}
      ${data.sanitized_preview?`<details><summary>查看已打码预览</summary><pre>${esc(data.sanitized_preview)}</pre></details>`:''}
    </div>`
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

  main.querySelector('[data-pick-file]').onclick=()=>fileInput.click()
  fileInput.onchange=()=>{if(fileInput.files?.[0])checkFile(fileInput.files[0])}
  dropzone.ondragover=e=>{e.preventDefault();dropzone.classList.add('drag')}
  dropzone.ondragleave=()=>dropzone.classList.remove('drag')
  dropzone.ondrop=e=>{
    e.preventDefault();dropzone.classList.remove('drag')
    const f=e.dataTransfer?.files?.[0]
    if(f)checkFile(f)
  }

  main.querySelector('.safe-text-form').onsubmit=async e=>{
    e.preventDefault()
    const content=String(new FormData(e.target).get('content')||'')
    if(!content.trim()){resultBox.innerHTML='<p class="inv-err">请先粘贴要检查的文字。</p>';return}
    resultBox.innerHTML='<p class="inv-note">正在本机检查文本…</p>'
    try{
      const data=await request('/api/checkup',{filename:'粘贴文本.txt',content})
      renderCheckup(data)
    }catch(ex){
      resultBox.innerHTML=`<p class="inv-err">${esc(ex.message)}</p>`
    }
  }

  async function loadRules(){
    try{
      const data=await request('/api/memory?include_superseded=1')
      const rows=data.rules||[]
      if(!rows.length){
        rulesList.innerHTML='<p class="inv-empty">规则本还是空的。上面记一条，以后自动帮你盯着。</p>'
        return
      }
      rulesList.innerHTML=`<ul class="inv-hyp-list">${rows.map(r=>`<li>
        <div class="inv-hyp-top">
          ${mark(r.status==='active'?'pass':null,r.status==='active'?'生效中':'已被替代')}
          <code>${esc(r.rule_id)}</code>
          ${r.superseded_by?`<small>→ <code>${esc(r.superseded_by)}</code></small>`:''}
        </div>
        <p>${esc(r.summary)}</p>
        ${r.affected_files?.length?`<small>关注文件：${r.affected_files.map(f=>`<code>${esc(f)}</code>`).join(' ')}</small>`:''}
      </li>`).join('')}</ul>`
    }catch(ex){
      rulesList.innerHTML=`<p class="inv-err">${esc(ex.message)}</p>`
    }
  }

  main.querySelector('.safe-rule-form').onsubmit=async e=>{
    e.preventDefault()
    const form=e.target
    const fd=new FormData(form)
    const summary=String(fd.get('summary')||'').trim()
    const files=String(fd.get('affected_files')||'').split(/[,，]/).map(s=>s.trim()).filter(Boolean)
    if(!summary)return
    form.inert=true
    ruleStatus.textContent='正在保存…'
    try{
      await request('/api/memory',{action:'add',summary,affected_files:files})
      form.reset()
      ruleStatus.textContent='已记住这条规矩'
      await loadRules()
      c.say?.('已保存到规则本')
    }catch(ex){
      ruleStatus.textContent=ex.message
    }finally{form.inert=false}
  }

  await loadRules()
}
