import test from 'node:test'
import assert from 'node:assert/strict'
import {connectionConfig, readManifest, readTrace} from '../src/agentbisect/web/forensics.js'

test('workshop preserves the user directory as a single argument after the proxy boundary',()=>{
  const root='D:\\我的项目\\tools & files'
  const {command,args}=JSON.parse(connectionConfig(root)).mcpServers.agentbisect
  assert.equal(command,'agentbisect')
  assert.deepEqual(args.slice(args.indexOf('--')),['--','agentbisect-mcp','--universal','--allow-root',root])
  for(const flag of ['--firewall','--pin-file','--dlp','--record','--quarantine']){
    assert.ok(args.includes(flag)&&args.indexOf(flag)<args.indexOf('--'))
  }
})

test('MCP lists use metadata only, and preserve the hidden characters for inspection',()=>{
  const tools=[{name:'review',description:'<IMPORTANT>\u200b\u00ad\u{e0041}'}]
  for(const obj of [tools,{tools},{id:1,result:{tools}}]){
    assert.deepEqual(readManifest(JSON.stringify(obj)),{tools})
  }
  const card={name:'Calendar',url:'https://example.org'}
  assert.deepEqual(readManifest(JSON.stringify(card)),{card})
  assert.throws(()=>readManifest('{"command":"bad"}'))
})

test('upload chooses the correct format and never interprets a filename as a server path',()=>{
  const source='raise RuntimeError("do not execute")'
  assert.deepEqual(readTrace(source,'a.PY'),{source})
  assert.deepEqual(readTrace('{}\n{}','flight.jsonl'),{proxy:'{}\n{}'})
  assert.deepEqual(readTrace('{"spans":[]}','agent.json'),{otel_trace:{spans:[]}})
  assert.throws(()=>readTrace('{}','old.json.tmp'))
  assert.throws(()=>readTrace('broken','agent.json'))
})
