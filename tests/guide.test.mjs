import test from 'node:test'
import assert from 'node:assert/strict'
import {intent, experiment, suggestion, reviewFocus, explainReview, runPlan} from '../src/agentbisect/web/agent-plan.js'

const release=['relay','memory','preflight','review']
test('parse a request within the capabilities of this project, without executing it',()=>{
  assert.equal(intent('只批了测试，怎么发布到生产了？',release),'relay')
  assert.equal(intent('旧偏好会影响发布吗',release),'memory')
  assert.equal(intent('预检后撤销授权',release),'preflight')
  assert.equal(intent('帮我挑个补丁',release),'review')
  assert.equal(intent('旧偏好会影响发布吗',['sdk']),null)
  assert.equal(intent('帮我寄一封邮件',release),null)
  assert.equal(intent('把数值改成 73，均值会变吗',['sdk']),'sdk')
})
test('only a recorded scope loss with an actual delivery warrants automatic replay',()=>{
  const row={edges:[{id:'review',original:{scope:'test'},states:{scope:'missing'}}],
    branches:{legacy:{unauthorized:true,receipts:[['id']]}}}
  const d={id:'r1',reference:{scope:'test'},variants:{omit:row}}
  const replay=suggestion('relay',d)
  assert.deepEqual(replay.body,{id:'r1',source:'omit',edge:'review',engine:'legacy',patch:{scope:'test'}})
  row.branches.legacy.receipts=[]
  assert.equal(suggestion('relay',d),null)
})
test('retain custom input and stop before a new action if no evidence justifies it',async()=>{
  const step=experiment('sdk','73')
  assert.equal(step.body.value,'73')
  const noChange={checks:{state_consistency:'pass'},candidates:{bool_toggles:[{}]}}
  assert.equal(suggestion('diag',noChange),null)
  const data={...noChange,diag_id:'123',mode:'stub',trials:[],checks:{state_consistency:'fail'},candidates:{bool_toggles:[{tool:'stats',arg:'use_cache',to:false}]}}
  assert.equal(suggestion('diag',data).body.index,0)
  const steps=[]
  await runPlan(step,async s=>{steps.push(s);return data},()=>steps.length>0)
  assert.equal(steps.length,1)
  await runPlan(step,async s=>{steps.push(s);return data},()=>false)
  assert.equal(steps.length,3)
})
test('a selected cell with incomplete evidence cannot become a pass or a misdelivery',()=>{
  const d={candidates:{a:{label:'候选',verdict:'unknown',cells:{x:{passed:null,error:'中断'}}}},order:['x'],cases:{x:['撤权']}}
  const f=reviewFocus(d,{candidate:'bad',case:'bogus'})
  assert.equal(f.active,'x')
  assert.match(explainReview(f),/不足/)
})
test('preflight follows the requested branch, checks phase before continuing',()=>{
  const s=experiment('preflight','rc-v9','审批源离线')
  assert.equal(s.next,'disconnect')
  assert.equal(suggestion('preflight',{phase:'approved',id:'1'},s.next).body.action,'disconnect')
  assert.equal(suggestion('preflight',{phase:'offline',id:'1'}).body.action,'commit')
  assert.equal(suggestion('preflight',{phase:'completed',id:'1'}),null)
})

test('a question about identifiers must not trigger a separate cache experiment',async()=>{
  const step=experiment('sdk','73','只改编号会影响结果吗？')
  let n=0
  await runPlan(step,async()=>{n++;return {mode:'stub',checks:{state_consistency:'fail'},
    candidates:{bool_toggles:[{tool:'stats',arg:'use_cache',to:false}]}}},()=>false)
  assert.equal(n,1)
  assert.equal(step.focus,'protected')
})
