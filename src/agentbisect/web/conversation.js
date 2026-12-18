import {esc} from './shared.js'
import {ic} from './icons.js'

const chats=new Map()
const labels={sdk:'对照输入',review:'评审补丁',memory:'检查记忆',relay:'追踪交接',preflight:'复核授权'}
export function conversation(c,box,key,summary='',suggest,initial=''){
  const cfg=c.index.assistant
  if(!cfg)return
  const mode=box.querySelector('.ag-id>span:last-child')
  mode.outerHTML=`<span class="talk-switch"><button type="button" aria-pressed="true">本地规则</button><button type="button" aria-pressed="false">模型对话</button></span>`
  const [local,model]=box.querySelectorAll('.talk-switch button')
  const chat=document.createElement('section')
  chat.className='talk'
  chat.hidden=true
  box.append(chat)
  if(!chats.has(key))chats.set(key,{turns:[],draft:initial})
  const state=chats.get(key)
  if(chats.size>32)chats.delete(chats.keys().next().value)
  const show=active=>{
    box.classList.toggle('talking',active)
    chat.hidden=!active
    local.setAttribute('aria-pressed',String(!active))
    model.setAttribute('aria-pressed',String(active))
    if(active){
      const raw=box.querySelector('.ag-ask input')?.value
      if(!state.draft&&!state.turns.length&&raw)state.draft=raw
      draw()
      chat.querySelector('textarea')?.focus({preventScroll:true})
    }
  }
  local.onclick=()=>show(false)
  model.onclick=()=>show(true)
  function draw(){
    if(!cfg.ready){
      chat.innerHTML='<strong>还没配置模型</strong><p>在服务端 .env 中设置 OPENAI_BASE_URL、OPENAI_API_KEY 和 OPENAI_MODEL 后刷新。也可以切回本地规则，离线查看建议。</p>'
      return
    }
    const {turns,busy,error}=state
    chat.innerHTML=`<div class="talk-meta"><strong>${esc(cfg.model)}</strong><small>${esc(cfg.host)}</small>
        ${turns.length?'<button data-clear>清空对话</button>':''}</div>
      <div class="talk-feed" role="log">${turns.map(({q,a,action},i)=>`<div class="talk-q">${esc(q)}</div>
        <div class="talk-a">${esc(a)}</div>${suggest&&action&&c.project.capabilities.includes(action)?`<button class="border" data-turn="${i}" data-propose="${esc(action)}">${ic('branch',15)}查看方案 · ${labels[action]}</button>`:''}`).join('')}</div>
      <form><label>${turns.length?'继续追问':'想和 Agent 讨论什么？'}
        <textarea maxlength="2000" rows="3" required placeholder="描述你观察到的现象，或问问下一步该验证什么…" ${busy?'readonly':''}>${esc(state.draft)}</textarea></label>
        ${summary?`<details class="talk-preview" open><summary>可选摘要 · 发送前请核对</summary><div>${esc(summary)}</div>
          <label><input type="checkbox" ${state.include?'checked':''}> 附上这段摘要</label></details>`:''}
        <small>发送本次问题${turns.length?'、最近 '+Math.min(4,turns.length)+' 轮问答':''}${summary?'及勾选的摘要':''}。请勿填写密钥或个人信息。单次请求可能计费，不自动执行实验。</small>
        <div role="alert" class="ag-error">${esc(error||'')}</div>
        <button class="primary" type="submit" ${busy?'disabled':''}>${ic('arrow',15)}${busy?'正在等模型回复…':'发送给模型 · 1 次'}</button>
      </form>`
    const form=chat.querySelector('form'),input=form.querySelector('textarea'),check=form.querySelector('input')
    const feed=chat.querySelector('.talk-feed')
    feed.scrollTop=feed.scrollHeight
    if(check)check.onchange=()=>{state.include=check.checked}
    input.oninput=()=>{state.draft=input.value}
    for(const b of chat.querySelectorAll('button:not([type=submit]),input'))b.disabled=!!busy
    const clear=chat.querySelector('[data-clear]')
    if(clear)clear.onclick=()=>{Object.assign(state,{turns:[],draft:'',include:false,error:''});draw()}
    for(const b of chat.querySelectorAll('[data-propose]'))b.onclick=()=>{
      show(false)
      suggest(b.dataset.propose,turns[Number(b.dataset.turn)].q)
    }
    form.onsubmit=async e=>{
      e.preventDefault()
      const question=input.value.trim()
      if(busy||state.busy||!question)return
      if(initial&&summary&&!check?.checked&&question===initial){
        form.querySelector('[role=alert]').textContent='这条问题引用了检查结果。请勾选上方摘要，或改用自己的描述。'
        check?.focus()
        return
      }
      const body={question,consent:true,project:c.p,summary:check?.checked?summary:'',
        history:state.turns.slice(-4).map(t=>[t.q,t.a])}
      Object.assign(state,{busy:true,error:'',draft:input.value})
      draw()
      try{
        const result=await c.post('assistant',body)
        state.turns=[...state.turns,{q:question,a:result.answer,action:result.action}].slice(-8)
        state.draft=''
      }catch(ex){state.error=ex.message}
      finally{
        state.busy=false
        state.refresh?.()
      }
    }
  }
  state.refresh=()=>{if(chat.isConnected&&!chat.hidden)draw()}
  if(initial)show(true)
}
