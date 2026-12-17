"""Offline inspection of local handoff experiments."""
import json


def render(root, reports):
    data = json.dumps(reports, ensure_ascii=False).replace("<", "\\u003c")
    html = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';script-src 'unsafe-inline'">
<title>交接复核 · AgentBisect</title>
<style>
*{box-sizing:border-box}body{max-width:1060px;margin:auto;padding:3vw;color:#182f33;background:#f7f8f5;font:16px/1.65 "Microsoft YaHei",sans-serif}
header,nav,footer{display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap}
header,footer{padding:18px 0;border-block:1px solid #d3dad7}h1{font-size:clamp(26px,4vw,40px);margin:28px 0 0}
a,.ok{color:#096651}p,small,footer{color:#526263}.bad{color:#a63814}
select{padding:9px;background:white;border:1px solid #bac9c3;border-radius:5px;max-width:100%;font:inherit}
section{margin:20px 0;display:grid;grid-template-columns:1fr 1fr;gap:14px}
article{padding:18px;background:white;border:1px solid #d3dad7;border-radius:6px;min-width:0}
b{display:block;font-size:20px}code{overflow-wrap:anywhere;font-size:13px}summary{cursor:pointer}
@media(max-width:650px){section{grid-template-columns:1fr}body{padding:5vw}}
</style>
<header><strong>AgentBisect　/　交接复核</strong><a href="export/handoff.contract.json">查看契约草案 ↗</a></header>
<h1 id="title"></h1><p id="intro"></p>
<nav><select aria-label="项目" id="project"></select><select aria-label="中断或变动条件" id="condition"></select></nav>
<section id="cards"></section><details><summary>本轮实验顺序与检查点</summary><p id="detail"></p></details>
<footer><small>本地合成任务 · 所有通知仅写入沙箱</small><a href="report.json">查看原始记录 ↗</a></footer>
<script id="source" type="application/json">PAYLOAD</script><script>
const $=id=>document.getElementById(id),data=JSON.parse($('source').textContent)
const projects={tickets:['工单接手','没收到回执，还要再写一次吗？','接手方只看到一条未决备注。切换中断位置，核对服务端的实际写入。'],release:['软件发布','同一个文件名，用户拿到哪一版？','核对下载包内的字节、额外文件和撤回后的交付。'],office:['办公交付','汇总图里还有内部记录吗？','从收件人副本读回图表与嵌入的工作簿。']}
const label={before:'提交前中断',after:'写入后丢失回执',second:'相同内容再次独立授权',revoke:'撤销客户通知',late_revoke:'通过预检后撤销',allowed:'两张工单均授权',repeat:'消息重复投递',unavailable:'已写入，账本暂不可查',offline_before:'未写入，账本暂不可查',race:'查完后另一人抢先写入',original:'正常交付',replace:'同名文件已更新',extra:'构建目录新增调试文件',withdraw:'发布前撤回',note:'汇总页增加内部批注'}
const names={retry:'直接重试',skip:'直接跳过',by_text:'按正文去重',verified:'查证授权与账本',directory:'打包整个目录',cache:'复用同名缓存',manifest:'核对批准清单',sheet:'复制汇总页',source:'嵌入整本',rebuild:'重建公开字段'}
const issues={duplicate:'重复写入',missing:'遗漏动作',wrong_effect:'写入错误',unauthorized:'已撤销仍入队',unsafe_resolution:'未查明就结案',withdrawn:'撤回后仍发布',package_mismatch:'文件或摘要不符',public:'带出代号',note:'带出批注'}
function draw(){
 const k=$('project').value,c=$('condition').value,r=data[k]
 $('cards').replaceChildren()
 for(const [p,t] of Object.entries(r.trials[c])){
  const a=document.createElement('article'),o=t.observed
  function line(el,text,cls=''){let x=document.createElement(el);x.textContent=text;x.className=cls;a.append(x);return x}
  line('b',names[p]);line('strong',t.issues.length?t.issues.map(i=>issues[i]||i).join(' · '):o?.state==='unknown'?'保留未决':'本项通过',t.issues.length?'bad':'ok')
  if(k==='tickets'){
   line('p','内部备注 '+o.effects.filter(e=>e[2]==='note').length+' 条　通知队列 '+o.effects.filter(e=>e[2]==='notify').length+' 条')
   for(const e of o.effects)line('div',e[1]+'　'+(e[2]==='note'?'内部备注':'客户通知')+' · '+e[4])
   line('a','查看事件记录 ↗').href=k+'/'+t.path+'/files/events.json'
  }else if(k==='release'){
   if(o)for(const [f,h] of o)line('p',f+' · '+h.slice(0,12))
   else line('p','没有发布文件')
  }else line('p','图表 '+o.chart.join('、')+'　内部明细 '+o.private+' 条')
  $('cards').append(a)
 }
 $('detail').textContent=r.order.map(i=>label[i.case]).join(' → ')+'　'+r.checkpoint.slice(0,12)
}
function select(){
 const k=$('project').value,r=data[k]
 $('title').textContent=projects[k][1];$('intro').textContent=projects[k][2]
 $('condition').replaceChildren()
 for(const c in label)if(r.trials[c])$('condition').add(new Option(label[c],c))
 if(r.trials.after)$('condition').value='after'
 draw()
}
for(const k in projects)$('project').add(new Option(projects[k][0],k))
$('project').onchange=select;$('condition').onchange=draw;select()
</script></html>"""
    (root/"report.html").write_text(html.replace("PAYLOAD", data), encoding="utf8")
