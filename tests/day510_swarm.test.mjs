import test from 'node:test'
import assert from 'node:assert/strict'
import {swarmEvidence} from '../src/agentbisect/web/forensics.js'

test('native archive gives no causal badges for observations and preserves a branching graph',()=>{
  for(const size of [1,3,8,45]){
    const nodes=Array.from({length:size},(_,i)=>({name:i?'tool-'+i:'<sensitive>',role:'unresolved',span_id:'s'+i}))
    const dag={nodes:nodes.map(n=>({id:n.span_id})),edges:nodes.slice(1).map(n=>({source:'s0',target:n.span_id}))}
    const data={mode:'archive',svg:'<svg/>',status:'missing_fact',reason:'missing_rail_checkpoints_or_join',
      trajectory:{source:'swarm_archive',excluded_running:1},nodes,dag}
    const html=swarmEvidence(data,'archive')
    assert.ok(html.includes(size+' 个节点 · '+(size-1)+' 条关联'))
    assert.match(html,/归因证据不足/)
    assert.match(html,/&lt;sensitive&gt;/)
    assert.doesNotMatch(html,/采购|复发|<sensitive>|正确交付/)
    if(size>1)assert.ok(html.includes('tool-'+(size-1)))
    if(size>40)assert.match(html,/40 个节点/)
    assert.throws(()=>swarmEvidence({...data,status:'confirmed',reverse_checked:true},'archive'))
    assert.throws(()=>swarmEvidence(data,'run'))
  }
})
