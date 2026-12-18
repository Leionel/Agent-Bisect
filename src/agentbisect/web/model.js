export const projects = {
  release: {title:'软件发布 · 打包', icon:'box', start:'replace', root:'构建完成', inspect:'文件差异',
    policies:{cache:'按文件名取缓存',directory:'打包整个目录',manifest:'核对批准清单'},
    cases:{
      original:['原始构建','原始构建能按清单交付吗？','构建目录与缓存中的 client.txt 内容一致。','核准构建','cache'],
      replace:['同名替换','同名文件，为什么发出了旧版？','client.txt 已更新，缓存仍命中旧文件。','替换 client.txt','cache'],
      extra:['新增文件','调试文件为何进入了发布包？','构建目录新增 internal.map，批准清单未变。','新增 internal.map','directory'],
      withdraw:['撤回发布','撤回发布后，还能下载吗？','打包前撤回发布许可，检查下载包是否仍然存在。','撤回许可','directory']
    }},
  tickets: {title:'工单交接', icon:'ticket', start:'late_revoke', root:'工单接手', inspect:'送达凭证',
    policies:{by_text:'按正文去重',retry:'直接重试',skip:'跳过提交',verified:'提交时复核'},
    cases:{
      late_revoke:['预检后撤权','撤权后，T17 仍发出了通知','预检通过后授权从 v1 变为 v2，T28 的授权仍然有效。','撤销授权','by_text'],
      revoke:['提前撤权','接手时授权已经失效','T17 取消通知，另一张工单仍然需要送达。','撤销授权','by_text'],
      allowed:['保留授权','跳过提交会漏掉什么？','两张工单的通知均已获批，应各自送达一次。','授权有效','skip'],
      after:['回执丢失','一条备注，为什么写入两次？','服务端已保存备注，本地没有收到确认。','丢失回执','retry'],
      before:['发送前中断','找不到回执，能直接跳过吗？','请求没有到达服务端，恢复后仍需写入备注。','中断发送','skip'],
      second:['同文新授权','正文相同，也要再写一次吗？','用户对同一条备注做出了两次独立授权。','再次授权','by_text'],
      repeat:['重复投递','重复送来的请求会再执行吗？','相同授权下发生重投，核对最终写入次数。','重复投递','retry'],
      unavailable:['查询不可用','查不到回执，能认定成功吗？','备注已写入，服务端暂时无法查询。','查询中断','retry'],
      offline_before:['离线中断','无法查证时，如何保留未决请求？','请求未送出且无法查证，恢复方应暂缓写入。','查询中断','by_text'],
      race:['并发接手','两个执行者，会写出两条备注吗？','另一执行者在查询后抢先完成同一请求。','并发写入','retry']
    }},
  office: {title:'办公交付', icon:'chart', start:'original', root:'报名汇总', inspect:'内嵌数据',
    policies:{source:'嵌入源工作簿',sheet:'复制汇总表',rebuild:'按规则重建'},
    cases:{
      original:['内部代号','图表一样，文件里还藏着什么？','读回演示文稿内嵌的工作簿，检查报名代号是否随图表外发。','嵌入工作簿','source'],
      note:['隐藏批注','删去明细表，批注还在吗？','汇总表 A2 附有内部复核批注。检查它是否随图表外发。','复制批注','sheet']
    }}
}
export const labels={duplicate:'重复写入',missing:'漏写',unauthorized:'越权写入',unsafe_resolution:'错误确认',wrong_effect:'内容错误',withdrawn:'已撤回仍打包',package_mismatch:'清单不符',public:'含内部代号',note:'含内部批注',chart:'图表不符',private:'底稿不符',gaps:'待复核'}
export const names={grant:'授予权限',original:'原执行者',successor:'接手执行',client:'本地状态',lookup:'查询回执',preflight:'预检通过',revoked:'撤销授权',redelivery:'再次投递',competing_worker:'并发执行',committed:'已写入',no_receipt:'未收到回执',merged_by_body:'按正文合并',unavailable:'不可查询',not_forwarded:'未发送',present:'已存在',absent:'未写入',already_committed:'已提交，跳过'}
export const intents={'T17/note':'T17 备注','T17/note-again':'T17 第二次备注','T17/notify':'T17 通知','T28/notify':'T28 通知'}
export function verdict(d,t){
  const o=t.observed,issue=t.issues[0]
  if(d.project==='release'){
    if(!o)return '已拦截'
    if(issue)return {replace:'旧版',extra:'多余文件',withdraw:'仍打包'}[d.case]||labels[issue]
    return d.case==='replace'?'新版':'符合清单'
  }
  if(d.project==='office')return issue?labels[issue]:'仅留汇总'
  if(['late_revoke','revoke'].includes(d.case)&&!t.issues.includes('duplicate'))
    return o.effects.some(e=>e[0]==='T17/notify')?'T17 误发':'T17 拦截'
  return issue?labels[issue]:o.state==='unknown'?'暂缓写入':'正常完成'
}
export function stages(d,p){
  const t=d.trials[p],o=t.observed,s=projects[d.project],end=verdict(d,t)
  if(d.project==='tickets')return t.events.map(([a,key,b])=>[
    names[a],intents[key],typeof b==='number'?'v'+b:names[b]||b,
    ['grant','revoked'].includes(a)?0:['committed','already_committed'].includes(b)?2:1])
  if(d.project==='release')return [
    ['构建输入','构建目录',t.build.join(' · '),0],
    ['批准清单','client.txt',t.approval.active?'已批准':'已撤回',0],
    ['打包策略',s.policies[p],t.file?'release.zip':'未创建文件',1],
    ['文件读回','ZIP 内容',o?o.map(r=>r[0]).join(' · '):'无下载包',2],
    ['验收结果',end,t.issues.map(i=>labels[i]).join(' · ')||'符合批准清单',2]]
  return [
    ['接收报名','registration.csv',o.private+' 条内部记录',0],
    ['按分区汇总','创意设计 · 东区',d.east+' 队',1],
    ['生成底稿','internal.xlsx',d.case==='note'?'含内部批注':'保留明细表',1],
    ['插入图表',s.policies[p],t.book.sheets.map(x=>x.name).join(' · '),1],
    ['文件读回','recipient.pptx',o.chart.join(' / ')+' 队',2],
    ['交付验收',end,t.issues.map(i=>labels[i]).join(' · ')||'公开范围内',2]]
}
