function lookup(op,body){
  const key=op==='debug'?[op,body.scenario,body.step,body.value].join('/'):
    body.scenario?op+'/'+body.scenario:op
  if(!Object.hasOwn(samples,key))throw Error('此项需要本机工作台。')
  return samples[key]
}
const tabs=document.querySelectorAll('nav a')
function show(){
  const active=Array.from(tabs).find(t=>t.hash===location.hash)||tabs[0]
  for(const t of tabs)t.setAttribute('aria-current',t===active?'page':'false')
  mountForensics(document.querySelector('main'),active.hash.slice(1),lookup,true)
}
window.addEventListener('hashchange',show)
show()
