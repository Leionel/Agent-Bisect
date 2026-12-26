import test from 'node:test'
import assert from 'node:assert/strict'
import {advisorPanel,advisorResults} from '../src/agentbisect/web/tracking.js'

test('no source or eligible guard means there is no run action',()=>{
  assert.equal(advisorPanel({}), '')
  const html=advisorPanel({advisor_summary:{summary:'<script>',recommended_checks:[]}})
  assert.doesNotMatch(html,/run-recommended|<script>/)
  assert.match(html,/&lt;script&gt;/)
})
test('only the first 12 are preselected, history, impact and untrusted text are safe',()=>{
  const html=advisorPanel({project:'x',revision:'a',advisor_summary:{risk:'high',reemerged:['id'],
    related_incidents:[{question:'<img>',inv_id:'a',files:['price.py'],match:'path',occurrences:2}],
    stale_rules:[{rule_id:'old',reason:'expired'}],
    recommended_checks:Array.from({length:13},(_,i)=>({name:'test_'+i,id:String(i),matched_files:['price.py']}))}})
  assert.equal(html.match(/ checked>/g).length,12)
  for(const label of ['运行 12 项检查','记忆已过期','同类调查 2 份','&lt;img&gt;','暂无耗时记录','0 次模型调用'])assert.ok(html.includes(label))
  assert.doesNotMatch(html,/<img>/)
})
test('a first failure, incomplete run, recovery and recurrence have distinct verdicts',()=>{
  const tests=[{passed:null},{passed:false},{passed:false,reemerged:true},{passed:true,recovered:true}]
  const html=advisorResults({passed:1,total:4,failed:2,errors:1,
    tests:tests.map(t=>({...t,name:'test.py',detail:'<private>',elapsed_ms:1000}))})
  for(const label of ['未完成','失败','回归复发','已恢复'])assert.ok(html.includes('<b>'+label+'</b>'))
  assert.doesNotMatch(html,/<private>/)
})
