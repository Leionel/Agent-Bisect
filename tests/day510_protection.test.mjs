import test from 'node:test'
import assert from 'node:assert/strict'
import {preflightHome,protectionButton,bindProtection,resumeInvestigation} from '../src/agentbisect/web/protection.js'
import {trialEvidence} from '../src/agentbisect/web/trial_evidence.js'

test('home preflight shows relapses without executing checks or exposing source paths',async t=>{
  const post=[]
  const row={kind:'sync',changed:true,target:'private-location',advisor_summary:{
    risk:'high',summary:'unexpected <value>',reemerged:['a'],recommended_checks:[{}],stale_rules:[{}],
  }}
  t.mock.method(globalThis,'fetch',async(path,opts)=>{
    post.push({path,body:JSON.parse(opts.body)})
    return {ok:true,json:async()=>[row,{...row,kind:'git'}]}
  })
  const slot={isConnected:true,hidden:true,dataset:{}}
  await preflightHome({index:{tracking:true},main:{querySelector:()=>null},p:'mine'},slot)
  assert.deepEqual(post,[{path:'/api/tracking',body:{action:'preflight',project:'mine'}}])
  assert.equal(slot.hidden,false)
  assert.equal(slot.dataset.risk,'high')
  assert.match(slot.innerHTML,/1 项回归检查复发/)
  assert.match(slot.innerHTML,/1 条规则待复核/)
  assert.match(slot.innerHTML,/&lt;value&gt;/)
  assert.doesNotMatch(slot.innerHTML,/private-location/)
  row.changed=false
  await preflightHome({index:{tracking:true},main:{querySelector:()=>null},p:'mine'},slot)
  assert.equal(slot.hidden,true)
})

test('L3 protection is limited to checked current-repo guards and posts the reference only',async t=>{
  const meta={inv_id:'ab123',source_id:'123'}
  const ex={name:'guard_1',test_file:'private.py',mode:'continuous_regression',intent:'guard_fix'}
  assert.equal(protectionButton({meta,ex}),'')
  ex.guard_fix_verification={passed:true}
  assert.equal(protectionButton({meta,ex:{...ex,intent:'reproduce_bug'}}),'')
  const html=protectionButton({meta,ex})
  assert.match(html,/一键沉淀/)
  assert.doesNotMatch(html,/private\.py/)
  const btn={dataset:{protect:html.match(/data-protect="([^"]+)"/)[1].replaceAll('&quot;','"')},nextElementSibling:{}}
  let saved
  t.mock.method(globalThis,'fetch',async(path,opts)=>{
    saved={path,body:JSON.parse(opts.body)}
    return {ok:true,json:async()=>({rule:{affected_files:['invoice.py']}})}
  })
  bindProtection({querySelectorAll:()=>[btn]},{p:'mine'})
  await btn.onclick()
  assert.deepEqual(saved,{path:'/api/memory',body:{origin:'L3',inv_id:'ab123',name:'guard_1',action:'protect',project:'mine'}})
  assert.match(btn.textContent,/已保存保护规则/)
})

test('trial evidence keeps simulated imports visible and removes write controls from archives',()=>{
  const meta={inv_id:'ab123',source_id:'123',repo_root:'/demo',script_rel:'invoice.py',budget:{max_trials:6,trials_used:1},
    trials:[{run_id:'run1',returncode:0,stdout:'115',execution_env:'isolated_with_missing_dep_stubs',
      stubbed_imports:[{module:'test_sdk'}]}]}
  const readonly=trialEvidence(meta,true)
  assert.match(readonly,/test_sdk/)
  assert.doesNotMatch(readonly,/data-verify-candidate/)
  assert.doesNotMatch(trialEvidence({...meta,repo_root:null},false),/data-verify-candidate/)
  assert.match(trialEvidence(meta,false),/data-verify-candidate/)
})

test('home resumes the latest investigation in this project only',async t=>{
  const slot={isConnected:true,hidden:true}
  const rows=[
    {project:'other',inv_id:'999',question:'private',updated_at:'2026-12-28'},
    {project:'my lab',inv_id:'123',question:'earlier',updated_at:'2026-12-20'},
    {project:'my lab',inv_id:'456',question:'<invoice>',updated_at:'2026-12-26'},
  ]
  t.mock.method(globalThis,'fetch',async path=>{
    assert.equal(path,'/api/investigator?project=my%20lab')
    return {ok:true,json:async()=>({investigations:rows})}
  })
  await resumeInvestigation('my lab',slot)
  assert.equal(slot.hidden,false)
  assert.match(slot.innerHTML,/inv=456/)
  assert.match(slot.innerHTML,/&lt;invoice&gt;/)
  assert.doesNotMatch(slot.innerHTML,/private|earlier|<invoice>/)
  rows.splice(1)
  const none={isConnected:true,hidden:true}
  await resumeInvestigation('my lab',none)
  assert.equal(none.hidden,true)
})
