import {ic} from './icons.js'
import {esc,url,link,button,raw,code,when,roles,mark,route,labels} from './shared.js'

function argsOf(event){
  const value=event.payload?.args
  if(typeof value!=='string')return value
  try{return JSON.parse(value)}catch{return value}
}
export async function mountSdkView(el,c,d){
  const {r,q,project,list,src,prefix,related,p}=c
  const m=d.meta, events=d.events||[]
  const tools=events.filter(e=>e.payload?.args)
  const runs=list.filter(x=>x.src===src&&x.kind==='run'&&x!==r)
  const base=related('run',q.base||m.parent_run_id)
  const owners=c.investigations.filter(x=>x.src===src&&(x.roles?.[r.id]||x.baseline_run_id===r.id))
  const owner=related(q.fk,q.from)||owners[0]
  const editable=!prefix&&project.capabilities.includes('sdk')
  const stage=q.edit==='before'?'before':'after'
  const files=Object.keys(m['files_'+stage]||{})
  const name=files.includes(q.file)?q.file:files[0]
  const path=name?'sdk/runs/'+r.id+'/artifact/'+stage+'/'+name.split('/').map(encodeURIComponent).join('/'):''
  const preview=path?await c.get(path+'?preview=1').catch(()=>null):null
  const changes=base?await c.get('sdk/runs/'+base.id+'/diff/'+r.id).catch(()=>null):null
  const toggle=tools.flatMap(e=>Object.entries(argsOf(e)||{}).filter(([,v])=>typeof v==='boolean').map(([k,v])=>({[e.name]:{[k]:!v}})))[0]
  el.innerHTML=`<div class="wb-page wb-runpage">
    <div class="wb-line"><h1>${esc(roles[r.role]||m.agent_id||r.project)}</h1>${mark(m.status==='completed'&&!m.error_count?'pass':m.error_count?'fail':null,m.status==='completed'&&!m.error_count?'执行完成':m.status)}</div>
    <p>${esc(m.run_id)}　·　${when(r)}　·　${events.length} 条事件</p>
    <div class="wb-flex">${owner?link(c.origin(owner),'关联调查','branch','border'):''}${base?link(c.runLink(base.id),'基准运行','back','border'):''}
    <a class="border" download href="${prefix}/api/sdk/runs/${r.id}">${ic('download',15)}下载记录</a></div>
    ${owners.length>1?`<details><summary>查看引用此运行的 ${owners.length} 份调查</summary>${owners.map(x=>link(route(x),labels[x.kind]+' · '+x.id.slice(0,8),'branch','wb-run')).join('')}</details>`:''}
    <div class="wb-cols"><section>
    <h2>执行轨迹</h2>${events.map((e,i)=>`<details ${e.payload?.args?'open':''}><summary>${String(i+1).padStart(2,'0')}　${esc(e.name)}</summary>${e.payload?.args?code(argsOf(e))+raw(e,'返回值与原始事件'):code(e)}</details>`).join('')||'<p>此记录没有采集事件。</p>'}
    ${raw(m,'运行环境与产物指纹')}${raw(d.audit,'运行检查')}
    </section><section><h2>工作区快照</h2>
    <div class="wb-tabs">${['before','after'].map((s,i)=>link({...q,edit:s},i?'运行后':'运行前',null,stage===s?'active':'')).join('')}</div>
    ${path?`<div class="wb-line"><select id="wb-file" aria-label="选择文件">${files.map(f=>`<option ${f===name?'selected':''}>${esc(f)}</option>`).join('')}</select>
      <a download href="${prefix}/api/${esc(path)}" aria-label="下载文件">${ic('download')}</a></div>
      ${preview?.text!=null?`<pre>${esc(preview.text)}</pre>`:preview?'无法预览二进制或大文件':'快照缺失，请检查来源或新建调查'}`:'<p>此运行未采集工作区文件，只能查看已有事件。</p>'}
    ${editable?`<details ${q.edit?'open':''}><summary>手动修改条件</summary><p>复制此分支${stage==='before'?'运行前':'运行后'}的快照，使用当前项目从头执行 1 次，默认离线。原文件保留。</p>
      <form class="wb-fork"><label>覆盖工具参数 · JSON<textarea name="args" rows="4" placeholder="{}">{}</textarea></label>
      ${toggle?button('toggle','填入反向布尔参数','swap'):''}
      ${preview?.text!=null?`<label><input type="checkbox" name="editFile"> 同时替换 ${esc(name)}</label><textarea aria-label="文件内容" name="content" rows="5" disabled>${esc(preview.text)}</textarea>`:''}
      ${project.modes?.includes('live')?'<label><input type="checkbox" name="live"> 使用真实模型，可能产生费用</label>':''}<div role="alert" class="wb-error"></div><button class="primary">${ic('play',15)}运行新分支</button></form></details>`:''}
    <h2>运行差分</h2>${runs.length?`<select id="wb-base" aria-label="选择同来源基准"><option value="">请选择基准运行</option>${runs.map(x=>`<option value="${x.id}" ${base===x?'selected':''}>${esc(roles[x.role]||x.agent_id)} · ${x.id.slice(0,8)}</option>`).join('')}</select>`:'<p>同一来源还没有可比较的运行。</p>'}
    ${changes?code(changes):base?'<p>无法读取本次差分。</p>':''}
    </section></div></div>`
  const find=s=>el.querySelector(s)
  if(find('#wb-file'))find('#wb-file').onchange=e=>location.hash=url({...q,file:e.target.value})
  if(find('#wb-base'))find('#wb-base').onchange=e=>location.hash=url({...q,base:e.target.value||'none'})
  const form=find('form')
  if(!form)return
  const f=form.elements
  if(f.editFile)f.editFile.onchange=()=>f.content.disabled=!f.editFile.checked
  if(toggle)find('[data-cmd="toggle"]').onclick=()=>f.args.value=JSON.stringify(toggle,null,2)
  form.onsubmit=async e=>{
    e.preventDefault()
    if(f.live?.checked&&!window.confirm('将项目输入和工具结果发送至已配置的模型供应商，可能产生费用。确认运行一次新分支？'))return
    const res=await c.execute('正在复制快照并运行新分支',async()=>{
      let overrides
      try{overrides=JSON.parse(f.args.value||'{}')}catch{throw Error('工具参数不是有效的 JSON，请检查括号与引号。')}
      const args={project:p,source_run_id:r.id,mode:f.live?.checked?'live':'stub',stage,tool_arg_overrides:overrides}
      if(f.editFile?.checked)args.file_override={path:name,content:f.content.value}
      return c.post('sdk/fork',args)
    })
    if(res&&el.isConnected)location.hash=url(c.runLink(res.run.meta.run_id,{base:r.id,from:owner?.id,fk:owner?.kind}))
  }
}
