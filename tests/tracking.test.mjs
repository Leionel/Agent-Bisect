import test from 'node:test'
import assert from 'node:assert/strict'
import {impact} from '../src/agentbisect/web/tracking.js'

const source={
  target:'D:/private-project',kind:'sync',branch:'personal',commit:'123456789abc',
  changes:[{path:'private-project/patient-001.csv',kind:'modified'}],
  counts:{added:0,modified:1,deleted:0},changed:true,
}
test('optional summary contains only categories, counts and coverage',()=>{
  const advice=impact(source,['sdk'])
  assert.equal(advice.plan,'sdk')
  assert.match(advice.summary,/输入表 1/)
  assert.doesNotMatch(advice.summary,/private|patient|personal|123456|\.csv|D:/)
  assert.equal(impact(source,[]).plan,null)
})
test('failed access and commit-only changes do not prescribe an experiment',()=>{
  for(const data of [{...source,error:'private-project'},{...source,kind:'git',changes:[],
    counts:{added:0,modified:0,deleted:0},headChanged:true}]){
    const advice=impact(data,['review'])
    assert.equal(advice.plan,undefined)
    assert.doesNotMatch(advice.summary,/private|personal|123456/)
  }
})
test('documentation only does not recommend full assessment',()=>{
  const result=impact({...source,changes:[{path:'README.md',kind:'modified'}]},['review'])
  assert.equal(result.plan,undefined)
  assert.match(result.tip,/文档/)
})
