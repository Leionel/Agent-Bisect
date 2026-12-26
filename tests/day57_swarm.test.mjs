import test from 'node:test'
import assert from 'node:assert/strict'
import {swarmEvidence} from '../src/agentbisect/web/forensics.js'

function evidence(){
  const roles={planner:'clean',collector:'origin',analyzer:'propagator',reviewer:'missed_guard',deliverer:'clean'}
  const variants=['baseline','origin','guard','combined','withdrawn'].map(id=>{
    const clean=id==='origin'||id==='combined'
    return {id,total:clean?1200:900,expected:1200,source_clean:clean,delivered:id!=='guard',
      outcome:clean?'correct':id==='guard'?'blocked':'unsafe',
      run_ids:Object.keys(roles).map(name=>id+'-'+name)}
  })
  return {mode:'recorded',svg:'<svg><script>alert(1)</script></svg>',reverse_checked:true,
    runtime:{engine:'openJiuwen',rail_priority:89,live_calls:0,host:'JiuwenSwarm'},
    nodes:Object.entries(roles).map(([name,role])=>({name,role})),variants,
    recommendation:{repair:'origin',containment:'guard',defense:'combined'},
    candidates:[...variants.slice(0,4),{id:'refuse',outcome:'blocked'}].map(({id,outcome})=>({
      id,outcome,changed_lines:id==='baseline'?0:1,normal_passed:id!=='refuse',passed_all_four_gates:outcome==='correct'}))}
}

test('Swarm separates the computed amount from delivery, including containment and withdrawal',()=>{
  const data=evidence()
  const html=swarmEvidence(data,'read')
  assert.match(html,/预录/)
  assert.match(html,/collector.*引入.*analyzer.*传播.*reviewer.*失守/)
  assert.match(html,/一律拒答.*未通过/)
  assert.doesNotMatch(html,/<script>/)
  const variant=id=>html.split('data-swarm-result="'+id+'"')[1].split('</article>')[0]
  assert.match(variant('baseline'),/900[\s\S]*错误交付/)
  assert.match(variant('origin'),/1,200[\s\S]*正确交付/)
  assert.match(variant('guard'),/900[\s\S]*过期[\s\S]*未交付/)
  assert.match(variant('combined'),/1,200[\s\S]*正确交付/)
  assert.match(variant('withdrawn'),/900[\s\S]*错误交付[\s\S]*复发/)
  for(const v of data.variants)for(const run of v.run_ids)assert.ok(variant(v.id).includes(run))
})

test('Swarm never presents a recorded response as a fresh execution or an unverified reversal as proven',()=>{
  const data=evidence()
  assert.throws(()=>swarmEvidence(data,'run'))
  data.mode='executed'
  data.reverse_checked=false
  data.variants[0].run_ids[0]='<img onerror="bad">'
  const html=swarmEvidence(data,'run')
  assert.match(html,/本机实测/)
  assert.doesNotMatch(html,/复发|<img onerror/)
  assert.match(html,/&lt;img/)
  data.reverse_checked=true
  data.variants.at(-1).total=975
  assert.doesNotMatch(swarmEvidence(data,'run'),/复发/)
  data.runtime.live_calls=1
  assert.throws(()=>swarmEvidence(data,'run'))
  data.runtime.live_calls=0
  data.variants.pop()
  assert.throws(()=>swarmEvidence(data,'run'))
})
