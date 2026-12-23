import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import {dirname, join} from 'node:path'

function parseAttrs(str){
  const attrs=new Map()
  for(const m of str.matchAll(/([a-zA-Z0-9_-]+)(?:="([^"]*)")?/g)){
    attrs.set(m[1],m[2]??'')
  }
  return attrs
}

function createFakeDom(){
  const keyListeners=[]
  let openDialog=false
  let activeElement={focused:false,focus(){this.focused=true}}

  class FakeElement{
    constructor(tag){
      this.tag=tag
      this.className=''
      this.attrs=new Map()
      this.children=[]
      this.listeners=new Map()
      this._html=''
      this.value=''
      this.removed=false
      this.classList={
        added:[],
        add:c=>{this.classList.added.push(c);this.className=(this.className+' '+c).trim()},
      }
    }
    setAttribute(k,v){this.attrs.set(k,String(v))}
    getAttribute(k){return this.attrs.has(k)?this.attrs.get(k):null}
    hasAttribute(k){return this.attrs.has(k)}
    removeAttribute(k){this.attrs.delete(k)}
    addEventListener(type,fn){
      if(!this.listeners.has(type))this.listeners.set(type,[])
      this.listeners.get(type).push(fn)
    }
    focus(){activeElement=this}
    scrollIntoView(){}
    remove(){
      this.removed=true
      const i=document.body.children.indexOf(this)
      if(i>=0)document.body.children.splice(i,1)
    }
    set innerHTML(html){
      this._html=String(html)
      if(this.tag==='div'&&this._html.includes('ab-cmd-dialog')){
        const inputMatch=this._html.match(/<input\s+([^>]+)>/)
        this._input=new FakeElement('input')
        if(inputMatch)this._input.attrs=parseAttrs(inputMatch[1])
        const listMatch=this._html.match(/<ul\s+([^>]+)>/)
        this._list=new FakeElement('ul')
        if(listMatch)this._list.attrs=parseAttrs(listMatch[1])
      }
    }
    get innerHTML(){return this._html}
    querySelector(sel){
      if(sel==='input')return this._input||null
      if(sel==='.ab-cmd-list')return this._list||null
      if(sel==='.is-active')return this._html.includes('is-active')?{scrollIntoView(){}}:null
      return null
    }
  }

  const document={
    get activeElement(){return activeElement},
    set activeElement(v){activeElement=v},
    body:{
      children:[],
      append(el){this.children.push(el)},
    },
    createElement(tag){return new FakeElement(tag)},
    querySelector(sel){
      if(sel.includes('dialog[open]')&&openDialog)return {tag:'dialog',open:true}
      if(sel.includes('.ab-modal-backdrop')){
        return this.body.children.find(el=>el.className.includes('ab-modal-backdrop'))||null
      }
      return null
    },
    addEventListener(type,fn,capture=false){
      if(type==='keydown')keyListeners.push({fn,capture:Boolean(capture)})
    },
    removeEventListener(type,fn,capture=false){
      if(type==='keydown'){
        const idx=keyListeners.findIndex(l=>l.fn===fn&&l.capture===Boolean(capture))
        if(idx>=0)keyListeners.splice(idx,1)
      }
    },
  }

  function dispatchKey(key,{ctrlKey=false,metaKey=false,shiftKey=false,defaultPrevented=false}={}){
    let prevented=defaultPrevented
    let stopped=false
    const event={
      key,
      ctrlKey,
      metaKey,
      shiftKey,
      get defaultPrevented(){return prevented},
      preventDefault(){prevented=true},
      stopPropagation(){stopped=true},
      stopImmediatePropagation(){stopped=true},
    }
    // Capture phase first, then bubble phase
    for(const phase of [true,false]){
      for(const l of [...keyListeners]){
        if(l.capture===phase){
          l.fn(event)
          if(stopped)return event
        }
      }
    }
    return event
  }

  return {
    document,
    dispatchKey,
    setOpenDialog(v){openDialog=v},
    get keyListenerCount(){return keyListeners.length},
  }
}

const dom=createFakeDom()
globalThis.document=dom.document
globalThis.location={hash:''}

const {openCommandPalette,installCommandPalette}=await import('../src/agentbisect/web/command_palette.js')

const wait=ms=>new Promise(r=>setTimeout(r,ms))

test('command palette exposes combobox ARIA attributes, named listbox, and flat options without nested buttons',async()=>{
  const prev={focused:false,focus(){this.focused=true}}
  dom.document.activeElement=prev
  const modes=[]
  openCommandPalette({p:'demo',projects:new Map([['p1',{title:'Project One'}]])},{setMode:m=>modes.push(m)})

  const backdrop=dom.document.body.children.at(-1)
  assert.ok(backdrop,'palette backdrop should be mounted')
  const input=backdrop.querySelector('input')
  const list=backdrop.querySelector('.ab-cmd-list')

  assert.equal(input.getAttribute('role'),'combobox')
  assert.equal(input.getAttribute('aria-autocomplete'),'list')
  assert.equal(input.getAttribute('aria-controls'),'ab-cmd-listbox')
  assert.equal(input.getAttribute('aria-expanded'),'true')
  assert.equal(input.getAttribute('aria-label'),'筛选命令')
  assert.equal(input.getAttribute('aria-activedescendant'),'ab-cmd-opt-0')

  assert.equal(list.getAttribute('id'),'ab-cmd-listbox')
  assert.equal(list.getAttribute('role'),'listbox')
  assert.equal(list.getAttribute('aria-label'),'可用命令列表')

  const optionMatches=[...list.innerHTML.matchAll(/<li\b[^>]*\brole="option"[^>]*>([\s\S]*?)<\/li>/g)]
  assert.ok(optionMatches.length>=7,'should render command options')
  for(const [full,inner] of optionMatches){
    assert.doesNotMatch(inner,/<(button|a|input|select|textarea)\b/i,'option must not contain nested interactive controls')
    assert.match(full,/id="ab-cmd-opt-\d+"/)
    assert.match(full,/data-cmd-idx="\d+"/)
  }

  // ArrowDown and ArrowUp update aria-activedescendant and wrap cleanly
  dom.dispatchKey('ArrowDown')
  assert.equal(input.getAttribute('aria-activedescendant'),'ab-cmd-opt-1')
  dom.dispatchKey('ArrowUp')
  assert.equal(input.getAttribute('aria-activedescendant'),'ab-cmd-opt-0')
  dom.dispatchKey('ArrowUp')
  assert.equal(input.getAttribute('aria-activedescendant'),`ab-cmd-opt-${optionMatches.length-1}`)

  // Empty filter removes aria-activedescendant, marks empty item role="presentation", and Enter is a no-op
  input.value='zzzz-no-such-command'
  input.oninput()
  assert.equal(input.hasAttribute('aria-activedescendant'),false)
  assert.match(list.innerHTML,/<li class="ab-cmd-empty" role="presentation">/)
  dom.dispatchKey('Enter')
  assert.equal(modes.length,0,'Enter with no matches must be a safe no-op')

  // Escape closes palette and restores focus to previous element
  dom.dispatchKey('Escape')
  await wait(160)
  assert.equal(dom.document.body.children.length,0)
  assert.equal(prev.focused,true)
})

test('pointer click on flat option executes command and closes palette',async()=>{
  const modes=[]
  openCommandPalette({p:'demo'},{setMode:m=>modes.push(m)})
  const backdrop=dom.document.body.children.at(-1)
  const list=backdrop.querySelector('.ab-cmd-list')

  list.onclick({target:{closest:sel=>sel==='[data-cmd-idx]'?{dataset:{cmdIdx:'1'}}:null}})
  await wait(160)
  assert.deepEqual(modes,['pro'])
  assert.equal(dom.document.body.children.length,0)
})

test('Ctrl+K respects e.defaultPrevented, blocks stacking over dialog[open], and has single ownership',async()=>{
  installCommandPalette(()=>({p:'demo'}),{})

  // 1. Already-prevented Ctrl+K must not open the palette
  dom.dispatchKey('k',{ctrlKey:true,defaultPrevented:true})
  assert.equal(dom.document.body.children.length,0)

  // 2. Open native <dialog open> must block opening command palette
  dom.setOpenDialog(true)
  dom.dispatchKey('k',{ctrlKey:true})
  assert.equal(dom.document.body.children.length,0)
  dom.setOpenDialog(false)

  // 3. Ctrl+Shift+K must not open the command palette (reserved for legacy condition drawer)
  dom.dispatchKey('k',{ctrlKey:true,shiftKey:true})
  assert.equal(dom.document.body.children.length,0)

  // 4. Normal Ctrl+K opens a single palette modal, single Escape closes it
  dom.dispatchKey('k',{ctrlKey:true})
  assert.equal(dom.document.body.children.length,1)
  dom.dispatchKey('Escape')
  await wait(160)
  assert.equal(dom.document.body.children.length,0)

  // 5. Legacy app.js must require Shift for its K shortcut so bare Ctrl+K has single ownership
  const here=dirname(fileURLToPath(import.meta.url))
  const appJs=readFileSync(join(here,'../src/agentbisect/web/app.js'),'utf8')
  for(const m of appJs.matchAll(/\(e\.ctrlKey\|\|e\.metaKey\)[^\n]{0,120}['"]k['"]/g)){
    assert.match(m[0],/e\.shiftKey/,'legacy app.js must not bind bare Ctrl+K without Shift')
  }
})
