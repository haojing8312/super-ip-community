import test from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { existsSync } from 'node:fs';
registerHooks({resolve(specifier,context,next){
  if(specifier.startsWith('.')&&!/\.[a-z]+$/.test(specifier)){const url=new URL(specifier+'.ts',context.parentURL);if(existsSync(url))return next(url.href,context);}
  return next(specifier,context);
}});
globalThis.window={addEventListener(){}};
globalThis.localStorage={getItem(){return null;},setItem(){}};
const {api}=await import('../src/api.ts');
const {accountReconnect,AccountReconnectController}=await import('../src/account-reconnect.ts');
const {resetReadSession}=await import('../src/request-state.ts');
const {TemplateLibraryState}=await import('../src/template-library-state.ts');
const response=(body,status=200)=>({ok:status<400,status,headers:{get(){}},json:async()=>body});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
test.afterEach(()=>{accountReconnect.reset();resetReadSession();});

test('catalog background budget is separate and explicit operation budgets are preserved',async()=>{
  const original=AbortSignal.timeout,budgets=[];
  AbortSignal.timeout=ms=>{budgets.push(ms);return new AbortController().signal;};
  try{
    globalThis.fetch=async()=>response({items:[]});
    await api('/production/edit-effects');await api('/other');
    await api('/production/jobs',{method:'POST',signal:new AbortController().signal});
    assert.deepEqual(budgets,[60000,20000]);
  }finally{AbortSignal.timeout=original;}
});

test('slow templates stay local when health and account are available; no business request is replayed',async()=>{
  const calls=[];
  globalThis.fetch=async url=>{calls.push(url);if(url==='/api/health')return response({status:'ok'});if(url==='/api/session')return response({status:'authenticated',user:{id:'one'}});throw new DOMException('slow','TimeoutError');};
  await assert.rejects(api('/production/edit-effects?cached_only=true'),{code:'template_catalog_timeout',status:504});
  await tick();
  assert.equal(accountReconnect.snapshot().phase,'connected');
  assert.deepEqual(calls,['/api/production/edit-effects?cached_only=true','/api/health','/api/session']);
});

test('real local outage and account outage still start the single reconnect loop',async()=>{
  for(const localOffline of [true,false]){
    accountReconnect.reset();let reads=0;
    globalThis.fetch=async url=>{reads++;if(url==='/api/health'&&!localOffline)return response({status:'ok'});throw Error('offline');};
    await assert.rejects(api('/production/edit-effects'));
    await tick();
    assert.equal(accountReconnect.snapshot().phase,'waiting');
    assert.equal(reads,localOffline?2:3);
  }
});

test('one resource control error does not mark a healthy session offline',async()=>{
  globalThis.fetch=async url=>url==='/api/health'?response({status:'ok'}):url==='/api/session'?response({status:'authenticated',user:{id:'one'}}):response({error:{code:'control_unavailable',message:'busy resource'}},503);
  await assert.rejects(api('/cloud-media/context'),{code:'control_unavailable'});
  await tick();assert.equal(accountReconnect.snapshot().phase,'connected');
});

test('concurrent failures share probes; logout rejects late failure and next account probes independently',async()=>{
  const connection=new AccountReconnectController();let release,calls=0;
  globalThis.fetch=()=>{calls++;return new Promise(resolve=>{release=resolve;});};
  const first=connection.verify('/one'),second=connection.verify('/two');
  await tick();assert.equal(calls,1);connection.reset();release(response({},503));
  await Promise.all([first,second]);assert.equal(connection.snapshot().phase,'connected');
  globalThis.fetch=async()=>response({},503);
  await connection.verify('/new-account');assert.equal(connection.snapshot().phase,'waiting');connection.reset();
});

test('metadata cards appear before full validation; pending cards cannot become ready on failure',async()=>{
  let finish;const calls=[];const pending={id:'template',revision:'r1',name:'模板',available:false,verification_pending:true};
  const state=new TemplateLibraryState({catalog:async(cached,metadata)=>{calls.push([cached,metadata]);if(metadata)return {items:[pending]};return new Promise(resolve=>{finish=resolve;});},sync:async()=>{}});
  const opened=state.open();await tick();
  assert.deepEqual(state.snapshot().items,[pending]);assert.equal(state.snapshot().checking,true);
  finish({items:[{...pending,available:true,verification_pending:false}],template_library:{status:'ready'}});await opened;
  assert.equal(state.snapshot().items[0].available,true);assert.deepEqual(calls,[[true,true],[undefined,undefined]]);
  await state.open();assert.equal(calls.length,2);
});

test('failed background validation preserves disabled cards and permits an explicit retry',async()=>{
  let fail=true;const item={id:'template',revision:'r1',name:'模板',available:false,verification_pending:true};
  const state=new TemplateLibraryState({catalog:async(cached,metadata)=>{if(metadata)return {items:[item]};if(fail)throw Error('slow');return {items:[{...item,available:true,verification_pending:false}]};},sync:async()=>{fail=false;}});
  await state.open();assert.equal(state.snapshot().items[0].available,false);assert.match(state.snapshot().feedback,/检查尚未完成/);
  await state.check(true);assert.equal(state.snapshot().items[0].available,true);
});
