import { readFileSync } from 'node:fs'
import vm from 'node:vm'
import test from 'node:test'
import assert from 'node:assert/strict'
import ts from 'typescript'

// Match the other frontend tests: use the project's compiler rather than
// relying on native TypeScript loading (not available in every supported
// Node 20/22 build or when native type stripping is disabled).
const clientSource=readFileSync(new URL('../src/lib/notification-client.ts',import.meta.url),'utf8')
const compiled=ts.transpileModule(clientSource,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText
const { notificationClickId, notificationRouteHash, notificationProjectNotice, githubNoticeTarget, protocolLaunchHash, readNoticeOnClose, notificationClient, notificationDismissed } =
  await import('data:text/javascript;base64,'+Buffer.from(compiled).toString('base64'))

const base='https://devstack.test'
const mailId='M'.repeat(22)
const id='mail-'+mailId
const route='/#/mail/'+mailId
const source=readFileSync(new URL('../public/sw.js',import.meta.url),'utf8')

function worker(existing=false, origin=base){
  const listeners=new Map()
  const calls=[]
  const client={url:origin+'/#/dashboard',navigate:async url=>{calls.push(['navigate',url]);return client},focus:async()=>calls.push(['focus'])}
  const self={
    location:{origin},navigator:{},
    registration:{showNotification:async(title,options)=>calls.push(['show',title,options])},
    clients:{matchAll:async()=>existing?[client]:[],openWindow:async url=>calls.push(['open',url])},
    addEventListener:(type,handler)=>listeners.set(type,handler)
  }
  vm.runInNewContext(source,{self,URL,fetch:async(url,options)=>calls.push(['fetch',url,options])})
  return {calls,hasListener:type=>listeners.has(type),dispatch:async(type,event)=>{
    let done
    listeners.get(type)({...event,waitUntil:p=>{done=p}})
    await done
  }}
}

test('Web Push listener is retired but an existing notification can still be opened',async()=>{
  const w=worker()
  assert.equal(w.hasListener('push'),false)
  let closed=false
  await w.dispatch('notificationclick',{notification:{data:{route,id},close:()=>{closed=true}}})
  assert.equal(closed,true)
  assert.deepEqual(w.calls,[['open',base+route+'?notice='+id]])
})

test('existing window is focused and older notifications recover the ID from the tag',async()=>{
  const w=worker(true)
  await w.dispatch('notificationclick',{notification:{tag:'devstack-'+id,data:{route},close(){}}})
  assert.deepEqual(w.calls,[['navigate',base+route+'?notice='+id],['focus']])
})

test('a .local PWA opens its own HTTPS origin without targeting the private legacy host',async()=>{
  const origin='https://devstack.local'
  const w=worker(true,origin)
  await w.dispatch('notificationclick',{notification:{data:{route,id},close(){}}})
  assert.deepEqual(w.calls,[['navigate',origin+route+'?notice='+id],['focus']])
})

test('invalid routes and IDs never navigate outside DevStack or create a read marker',async()=>{
  const w=worker()
  await w.dispatch('notificationclick',{notification:{tag:'devstack-invalid',data:{route:'https://evil.invalid/',id:'invalid'},close(){}}})
  assert.deepEqual(w.calls,[['open',base+'/#/dashboard']])
})

test('fragment parser keeps the normal route and validates the complete journal ID',()=>{
  const hash=route.slice(1)+'?notice='+id
  assert.equal(notificationClickId(hash),id)
  assert.equal(notificationRouteHash(hash),route.slice(1))
  assert.equal(notificationClickId('#/mail/'+mailId+'?notice=invalid'),undefined)
  assert.equal(notificationClickId('#/unknown?notice='+id),undefined)
  assert.equal(notificationClickId(hash+'&other=1'),undefined)
  assert.equal(notificationClickId('#/mail/'+mailId),undefined)
})

test('Windows project clicks resolve only the matching authenticated approval notice while the marker is current',()=>{
  const opened='op-'+'a'.repeat(32),other='op-'+'b'.repeat(32)
  const hash='#/projects?notice='+opened
  const item={id:opened,category:'project',kind:'info',route:'/#/project/site-docs'}
  const unrelated={...item,id:other,route:'/#/project/other'}
  assert.equal(notificationProjectNotice(opened,[unrelated,item],hash),item)
  for(const rows of [[],[unrelated],[item,item],[{...item,category:'mail'}],[{...item,kind:'success'}],
    ...['/#/projects','/#/project/../other','/#/project/site?x=1','https://example.invalid/'].map(route=>[{...item,route}])]){
    assert.equal(notificationProjectNotice(opened,rows,hash),undefined)
  }
  for(const next of ['#/projects','#/settings','#/projects?notice='+other,'#/project/other?notice='+opened,hash+'&x=1']){
    assert.equal(notificationProjectNotice(opened,[item],next),undefined)
  }
})

test('Windows only opens the Paperclip panel for a matching authenticated start refusal',()=>{
  const opened='op-'+'f'.repeat(32),hash='#/projects?notice='+opened
  const item={id:opened,section:'paperclip',category:'project',kind:'error',route:'/#/extensions/local-ai'}
  assert.equal(notificationProjectNotice(opened,[item],hash),item)
  assert.equal(githubNoticeTarget(item),undefined)
  for(const change of [{kind:'info'},{section:undefined},{category:'service'},{route:'/#/extensions/github'},
    {route:'https://example.invalid'},{id:'op-'+'e'.repeat(32)}]){
    assert.equal(notificationProjectNotice(opened,[{...item,...change}],hash),undefined)
  }
  assert.equal(notificationProjectNotice(opened,[item,item],hash),undefined)
  assert.equal(notificationProjectNotice(opened,[item],'#/settings?notice='+opened),undefined)
})

test('only the authenticated GitHub event targets the section, including Windows PWA clicks',()=>{
  const opened='op-'+'c'.repeat(32)
  const item={id:opened,category:'project',kind:'info',section:'github',route:'/#/project/site-docs'}
  const hash=protocolLaunchHash('#/protocol?uri='+encodeURIComponent('web+devstack://open/projects?notice='+opened))
  assert.deepEqual(githubNoticeTarget(notificationProjectNotice(opened,[item],hash)),{slug:'site-docs',id:opened})
  for(const change of [{section:undefined},{section:'browser'},{category:'service'},{kind:'success'},
    {id:'job-'+'c'.repeat(32)},{route:'/#/projects'},{route:'/#/project/other?github'},{route:'https://example.com/'}]){
    assert.equal(githubNoticeTarget({...item,...change}),undefined)
  }
})

test('manifest protocol launches normalize to the existing route and exact journal marker',()=>{
  const manifest=JSON.parse(readFileSync(new URL('../public/manifest.webmanifest',import.meta.url),'utf8'))
  assert.deepEqual(manifest.launch_handler,{client_mode:'navigate-existing'})
  assert.deepEqual(manifest.protocol_handlers,[{protocol:'web+devstack',url:'/#/protocol?uri=%s'}])
  const launch=uri=>manifest.protocol_handlers[0].url.replace('%s',encodeURIComponent(uri)).slice(1)
  assert.equal(protocolLaunchHash(launch('web+devstack://open/mail')),'#/mail')
  assert.equal(protocolLaunchHash(launch('web+devstack://open/new')),'#/new')
  assert.equal(protocolLaunchHash(launch('web+devstack://open/projects')),'#/projects')
  assert.equal(protocolLaunchHash(launch('web+devstack://open/new?notice='+id)),'#/dashboard')
  assert.equal(protocolLaunchHash(launch('web+devstack://open/mail/'+mailId+'?notice='+id)),route.slice(1)+'?notice='+id)
  assert.equal(protocolLaunchHash(launch('web+devstack://open/projects?notice=op-'+'a'.repeat(32))),'#/projects?notice=op-'+'a'.repeat(32))
  assert.equal(protocolLaunchHash('#/mail'),undefined)
  for(const uri of [
    'https://evil.invalid/',
    'web+devstack://evil.invalid/mail',
    'web+devstack://open//evil.invalid/',
    'web+devstack://open/../mail',
    'web+devstack://open/mail?notice=invalid',
    'web+devstack://open/mail/'+mailId+'?notice=mail-'+'N'.repeat(22),
    'web+devstack://open/mail/'+mailId+'?notice='+id+'&extra=1',
    'web+devstack://open/mail\n',
    'web+devstack://open/mail?url=https://evil.invalid/',
    'web+devstack://open/'+ 'a'.repeat(600)
  ])assert.equal(protocolLaunchHash(launch(uri)),'#/dashboard',uri)
  assert.equal(protocolLaunchHash('#/protocol?uri=%zz'),'#/dashboard')
})

test('worker leaves only the named client with the existing session and CSRF header',async()=>{
  const w=worker()
  const client='c'.repeat(32)
  const csrf='a'.repeat(64)
  const data={type:'devstack:notification-leave',client,csrf,url:'https://example.invalid/'}
  const event={data,origin:base,source:{type:'window'}}
  await w.dispatch('message',{...event,origin:'https://example.invalid'})
  await w.dispatch('message',{...event,source:{type:'worker'}})
  await w.dispatch('message',{...event,data:{...data,csrf:'invalid'}})
  await w.dispatch('message',{...event,data:{...data,client:'invalid'}})
  assert.deepEqual(w.calls,[])
  await w.dispatch('message',event)
  const [[operation,url,options]]=w.calls
  assert.equal(operation,'fetch')
  assert.equal(url,'/api/notifications/leave')
  assert.equal(options.method,'POST')
  assert.equal(options.credentials,'same-origin')
  assert.equal(options.headers['X-CSRF-Token'],csrf)
  assert.deepEqual(JSON.parse(options.body),{client})
})

test('closing a visible terminal toast emits one exact event, never read all',()=>{
  const events=[]
  const saved=Object.fromEntries(['window','document','CustomEvent'].map(key=>[key,Object.getOwnPropertyDescriptor(globalThis,key)]))
  const documentFixture={visibilityState:'visible'}
  try{
    Object.defineProperty(globalThis,'window',{configurable:true,value:{dispatchEvent:event=>events.push(event)}})
    Object.defineProperty(globalThis,'document',{configurable:true,value:documentFixture})
    Object.defineProperty(globalThis,'CustomEvent',{configurable:true,value:class{constructor(type,options){this.type=type;this.detail=options.detail}}})
    const close=readNoticeOnClose(id)
    assert.deepEqual(events,[])
    close()
    close()
    assert.equal(events.length,1)
    assert.equal(events[0].type,notificationDismissed)
    assert.deepEqual(events[0].detail,{id,client:notificationClient})
    assert.equal(readNoticeOnClose('invalid'),undefined)
    const stale=readNoticeOnClose(id,'0'.repeat(32))
    stale()
    documentFixture.visibilityState='hidden'
    const hidden=readNoticeOnClose('op-'+'a'.repeat(32))
    hidden()
    documentFixture.visibilityState='visible'
    hidden()
    assert.equal(events.length,1)
  }finally{
    for(const [key,descriptor] of Object.entries(saved)){
      if(descriptor)Object.defineProperty(globalThis,key,descriptor)
      else delete globalThis[key]
    }
  }
})
