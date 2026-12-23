import {ic} from './icons.js'
import {esc,url} from './shared.js'

let paletteInstalled=false
let activeClose=null

export function openConfirmModal({
  title='确认操作',
  message='',
  detail='',
  confirmLabel='确认继续',
  cancelLabel='取消',
  tone='primary',
}={}){
  return new Promise(resolve=>{
    const prev=document.activeElement
    const backdrop=document.createElement('div')
    backdrop.className='ab-modal-backdrop'
    backdrop.innerHTML=`<div class="ab-modal" role="dialog" aria-modal="true" aria-labelledby="ab-confirm-title">
      <div class="ab-modal-head">
        <span class="ab-modal-ico ${tone==='warn'?'is-warn':''}">${ic(tone==='warn'?'shield':'check',18)}</span>
        <h2 id="ab-confirm-title">${esc(title)}</h2>
        <button type="button" class="ab-modal-close" aria-label="关闭弹窗">${ic('close',16)}</button>
      </div>
      <div class="ab-modal-body">
        <p>${esc(message)}</p>
        ${detail?`<div class="ab-modal-detail">${esc(detail)}</div>`:''}
      </div>
      <div class="ab-modal-foot">
        <button type="button" class="border" data-ab-cancel>${esc(cancelLabel)}</button>
        <button type="button" class="primary" data-ab-ok>${esc(confirmLabel)}</button>
      </div>
    </div>`

    let settled=false
    const close=ok=>{
      if(settled)return
      settled=true
      document.removeEventListener('keydown',onKey,true)
      backdrop.classList.add('is-closing')
      setTimeout(()=>{
        backdrop.remove()
        if(prev&&typeof prev.focus==='function')prev.focus()
        resolve(ok)
      },130)
    }
    const onKey=e=>{
      if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close(false)}
      else if(e.key==='Enter'&&e.target===backdrop.querySelector('[data-ab-ok]')){e.preventDefault();close(true)}
    }
    backdrop.addEventListener('click',e=>{if(e.target===backdrop)close(false)})
    backdrop.querySelector('.ab-modal-close').onclick=()=>close(false)
    backdrop.querySelector('[data-ab-cancel]').onclick=()=>close(false)
    backdrop.querySelector('[data-ab-ok]').onclick=()=>close(true)
    document.addEventListener('keydown',onKey,true)
    document.body.append(backdrop)
    backdrop.querySelector('[data-ab-cancel]').focus()
  })
}

function buildCommands(c,actions){
  const p=c?.p
  const cmds=[
    {
      id:'mode-safe',
      group:'模式切换',
      icon:'shield',
      title:'切换到安心模式',
      desc:'发前体检、大白话规则本、安全演习确认单',
      keys:'anxin safe 安心 模式 体检 演习',
      run:()=>actions.setMode?.('safe'),
    },
    {
      id:'mode-pro',
      group:'模式切换',
      icon:'branch',
      title:'切换到专业模式',
      desc:'L1 静态读仓、L3 调查单、Git 二分与 L4 四关对撞',
      keys:'zhuanye pro 专业 模式 调试',
      run:()=>actions.setMode?.('pro'),
    },
    {
      id:'nav-tracking',
      group:'快捷跳转',
      icon:'file',
      title:'文件与仓库追踪（L1 读仓 · L2 试跑 · 行为记忆）',
      desc:'查看本地目录指纹、静态漂移疑点、隔离试跑与规则账本',
      keys:'tracking zhuizong 追踪 读仓 l1 l2 trace 试跑 记忆 memory cigate sarif',
      run:()=>{actions.setMode?.('pro',{view:'tracking'})},
    },
    {
      id:'nav-debug',
      group:'快捷跳转',
      icon:'branch',
      title:'调试（L3 持久化调查单 · Git/步级二分）',
      desc:'管理假设账本、Shadow 护栏记录、提交二分与步级二分',
      keys:'debug tiaoshi 调试 l3 调查 bisect step 二分',
      run:()=>{actions.setMode?.('pro');location.hash=url({p,t:'debug'})},
    },
    {
      id:'nav-verify',
      group:'快捷跳转',
      icon:'compare',
      title:'验证（L4 四关补丁对撞台）',
      desc:'比较候选补丁四关门禁、pass^k 稳定性、Diff 与独立 pytest',
      keys:'verify yanzheng 验证 l4 对撞 patch 补丁 pytest',
      run:()=>{actions.setMode?.('pro');location.hash=url({p,t:'verify'})},
    },
    {
      id:'nav-about',
      group:'快捷跳转',
      icon:'settings',
      title:'项目与数据源',
      desc:'查看已挂载目录、CLI 常用命令与生态插件说明',
      keys:'about source shujuyuan 数据源 项目 cli',
      run:()=>{actions.setMode?.('pro',{view:'about'})},
    },
    {
      id:'open-tools',
      group:'工具',
      icon:'flask',
      title:'打开实验工具抽屉（环境自检 / 30 秒演示 / 脱敏卫士）',
      desc:'在桌面端一键运行 doctor、quickstart、sanitize 与检查点自检',
      keys:'tools flask shiyan 实验 工具 doctor quickstart sanitize 脱敏 自检 演示',
      run:()=>document.querySelector('[data-do="experiments"]')?.click(),
    },
  ]
  if(c?.projects){
    for(const [id,obj] of c.projects){
      cmds.push({
        id:'proj-'+id,
        group:'切换项目',
        icon:obj.icon||'box',
        title:`切换项目：${obj.title}`,
        desc:id,
        keys:`project qiehuan 项目 ${obj.title} ${id}`,
        run:()=>{actions.setMode?.('pro');location.hash=url({p:id,t:'project'})},
      })
    }
  }
  return cmds
}

export function openCommandPalette(c,actions={}){
  if(activeClose){activeClose();return}
  if(document.querySelector('.ab-modal-backdrop,.safe-modal-backdrop,dialog[open]'))return
  const all=buildCommands(c,actions)
  const prev=document.activeElement
  const backdrop=document.createElement('div')
  backdrop.className='ab-modal-backdrop ab-cmd-backdrop'
  backdrop.innerHTML=`<div class="ab-cmd-dialog" role="dialog" aria-modal="true" aria-label="快捷命令面板">
    <div class="ab-cmd-input-row">
      ${ic('search',17)}
      <input type="text" role="combobox" aria-autocomplete="list" aria-expanded="true" aria-controls="ab-cmd-listbox" placeholder="搜索页面、模式、工具或项目…" aria-label="筛选命令" autocomplete="off">
      <kbd>Esc</kbd>
    </div>
    <ul id="ab-cmd-listbox" class="ab-cmd-list" role="listbox" aria-label="可用命令列表"></ul>
    <div class="ab-cmd-foot">
      <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
      <span><kbd>Enter</kbd> 执行</span>
      <span><kbd>Esc</kbd> 关闭</span>
    </div>
  </div>`

  const input=backdrop.querySelector('input')
  const listEl=backdrop.querySelector('.ab-cmd-list')
  let filtered=all
  let activeIdx=0

  function render(){
    if(!filtered.length){
      input.removeAttribute('aria-activedescendant')
      listEl.innerHTML='<li class="ab-cmd-empty" role="presentation">未找到匹配指令，试试输入「验证」「追踪」或「安心」</li>'
      return
    }
    let lastGroup=''
    listEl.innerHTML=filtered.map((item,idx)=>{
      const g=item.group!==lastGroup?`<li class="ab-cmd-group" role="presentation">${esc(item.group)}</li>`:''
      lastGroup=item.group
      const optId=`ab-cmd-opt-${idx}`
      return `${g}<li id="${optId}" role="option" aria-selected="${idx===activeIdx}" class="ab-cmd-item ${idx===activeIdx?'is-active':''}" data-cmd-idx="${idx}">
        <span class="ab-cmd-ico" aria-hidden="true">${ic(item.icon,16)}</span>
        <span class="ab-cmd-text"><strong>${esc(item.title)}</strong><small>${esc(item.desc)}</small></span>
        <span aria-hidden="true">${ic('right',14)}</span>
      </li>`
    }).join('')
    input.setAttribute('aria-activedescendant',`ab-cmd-opt-${activeIdx}`)
    listEl.querySelector('.is-active')?.scrollIntoView({block:'nearest'})
  }

  function close(){
    if(!activeClose)return
    activeClose=null
    document.removeEventListener('keydown',onKey,true)
    backdrop.classList.add('is-closing')
    setTimeout(()=>{
      backdrop.remove()
      if(prev&&typeof prev.focus==='function')prev.focus()
    },120)
  }
  activeClose=close

  function exec(idx){
    const item=filtered[idx]
    if(!item)return
    close()
    setTimeout(()=>item.run(),20)
  }

  function onKey(e){
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close();return}
    if(e.key==='ArrowDown'){e.preventDefault();if(filtered.length){activeIdx=(activeIdx+1)%filtered.length;render()}}
    else if(e.key==='ArrowUp'){e.preventDefault();if(filtered.length){activeIdx=(activeIdx-1+filtered.length)%filtered.length;render()}}
    else if(e.key==='Enter'){e.preventDefault();exec(activeIdx)}
  }

  input.oninput=()=>{
    const q=input.value.trim().toLowerCase()
    filtered=q?all.filter(it=>`${it.title} ${it.desc} ${it.keys} ${it.group}`.toLowerCase().includes(q)):all
    activeIdx=0
    render()
  }
  listEl.onclick=e=>{
    const btn=e.target.closest('[data-cmd-idx]')
    if(btn)exec(Number(btn.dataset.cmdIdx))
  }
  backdrop.addEventListener('click',e=>{if(e.target===backdrop)close()})
  document.addEventListener('keydown',onKey,true)
  document.body.append(backdrop)
  render()
  input.focus()
}

export function installCommandPalette(getCtx,actions={}){
  if(paletteInstalled)return
  paletteInstalled=true
  document.addEventListener('keydown',e=>{
    if(e.defaultPrevented)return
    if((e.ctrlKey||e.metaKey)&&!e.shiftKey&&String(e.key).toLowerCase()==='k'){
      e.preventDefault()
      e.stopImmediatePropagation()
      openCommandPalette(getCtx(),actions)
    }
  },true)
}
