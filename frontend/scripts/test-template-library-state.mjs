import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";
const source = await readFile(new URL("../src/template-library-state.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } }).outputText;
const { TemplateLibraryState } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);
const old = { id: "tpl.paper.r1", name: "纸面", revision: "r1" };
const updated = { ...old, id: "tpl.paper.r2", revision: "r2" };
const deferred = () => { let resolve, reject; const promise = new Promise((a,b) => { resolve=a; reject=b; }); return {promise,resolve,reject}; };
const flush = async () => { for (let i=0;i<8;i++) await Promise.resolve(); };

test("local templates display before background metadata check; no package or sync POST", async () => {
  const cloud=deferred(); let sync=0; const calls=[];
  const state=new TemplateLibraryState({catalog:async cached=>{calls.push(cached);return cached?{items:[old]}:cloud.promise;},sync:async()=>{sync++;}});
  const opened=state.open(); await flush();
  assert.deepEqual(state.snapshot().items,[old]); assert.equal(state.snapshot().checking,true);
  cloud.resolve({items:[old],template_library:{status:"ready"}}); await opened;
  assert.equal(state.snapshot().feedback,"已是最新"); assert.deepEqual(calls,[true,undefined]); assert.equal(sync,0);
});
test("simultaneous page mounts share local and cloud reads", async () => {
  const local=deferred();let reads=0,checks=0;
  const state=new TemplateLibraryState({catalog:async cached=>{if(cached){reads++;return local.promise;}checks++;return {items:[updated]};},sync:async()=>{}});
  const first=state.open(), second=state.open(); await flush(); assert.equal(reads,1);
  local.resolve({items:[old]});await Promise.all([first,second]); assert.equal(checks,1);assert.equal(state.snapshot().feedback,"模板目录已更新");
});
test("navigation within five minutes reuses the result; expiry checks again", async () => {
  let now=100,checks=0;const state=new TemplateLibraryState({catalog:async cached=>{if(!cached)checks++;return {items:[old]};},sync:async()=>{}},()=>true,()=>now);
  await state.open();await state.open();assert.equal(checks,1);now+=300001;await state.open();assert.equal(checks,2);
});
test("manual rapid clicks share one forced sync and one fresh local read", async () => {
  const gate=deferred();let posts=0,reads=0;
  const state=new TemplateLibraryState({catalog:async()=>{reads++;return {items:[old]};},sync:async()=>{posts++;return gate.promise;}});
  const a=state.check(true),b=state.check(true);assert.equal(a,b);await flush();assert.equal(posts,1);
  gate.resolve({});await Promise.all([a,b]);assert.equal(reads,1);assert.equal(state.snapshot().checking,false);
});
test("automatic failure retains existing templates and never loops", async () => {
  let checks=0;const state=new TemplateLibraryState({catalog:async cached=>{if(!cached){checks++;throw Error("offline");}return {items:[old]};},sync:async()=>{}});
  await state.open();await state.open();assert.deepEqual(state.snapshot().items,[old]);assert.equal(checks,1);assert.match(state.snapshot().feedback,/仍可使用已有模板/);
});
test("server metadata failure is visible even when catalog HTTP succeeds", async () => {
  const state=new TemplateLibraryState({catalog:async cached=>({items:[old],...(!cached?{template_library:{status:"error"}}:{})}),sync:async()=>{}});
  await state.open();assert.ok(state.snapshot().updateError);assert.equal(state.snapshot().checkedAt,null);assert.deepEqual(state.snapshot().items,[old]);
});
test("offline with an empty cache can recover through explicit retry", async () => {
  let online=false;const state=new TemplateLibraryState({catalog:async()=>{if(!online)throw Error("offline");return {items:[updated]};},sync:async()=>{online=true;}});
  await state.open();assert.equal(state.snapshot().items,null);assert.match(state.snapshot().feedback,/请重试/);
  await state.check(true);assert.deepEqual(state.snapshot().items,[updated]);assert.equal(state.snapshot().readError,null);assert.equal(state.snapshot().updateError,null);
});
test("a successful POST followed by a failed read reports failure and retains cache", async () => {
  let fail=false;const state=new TemplateLibraryState({catalog:async()=>{if(fail)throw Error("read failed");return {items:[old]};},sync:async()=>{fail=true;}});
  await state.open();await state.check(true);assert.ok(state.snapshot().updateError);assert.deepEqual(state.snapshot().items,[old]);
});
test("expired session cannot publish a late result or request a follow-up read", async () => {
  const gate=deferred();let current=true,reads=0;
  const state=new TemplateLibraryState({catalog:async()=>{reads++;return {items:[old]};},sync:()=>gate.promise},()=>current);
  const check=state.check(true);await flush();current=false;gate.resolve({});await check;
  assert.equal(reads,0);assert.equal(state.snapshot().items,null);
});
test("a late old-account local response is discarded", async () => {
  const gate=deferred();let current=true;
  const state=new TemplateLibraryState({catalog:()=>gate.promise,sync:async()=>{}},()=>current);
  const read=state.read();await flush();current=false;gate.resolve({items:[old]});await assert.rejects(read,{name:"AbortError"});assert.equal(state.snapshot().items,null);
});
test("subscribers receive updates and unsubscribe cleanly", async () => {
  let count=0;const state=new TemplateLibraryState({catalog:async()=>({items:[old]}),sync:async()=>{}});
  const stop=state.subscribe(()=>count++);await state.open();assert.ok(count>2);stop();const before=count;await state.check(true);assert.equal(count,before);
});
test("a late background directory cannot overwrite a more recent template preparation read", async () => {
  const gate=deferred(),started=deferred();let ready=false;
  const state=new TemplateLibraryState({catalog:async cached=>{if(cached)return {items:[{...old,available:ready}]};started.resolve();return gate.promise;},sync:async()=>{}});
  const opening=state.open();await started.promise;ready=true;await state.read();
  gate.resolve({items:[{...old,available:false}]});await opening;
  assert.equal(state.snapshot().items[0].available,true);
});
test("manual sync obtains a new read even if another page read started during the sync", async () => {
  const post=deferred(),local=deferred();let reads=0;
  const state=new TemplateLibraryState({catalog:()=>++reads===1?local.promise:Promise.resolve({items:[updated]}),sync:()=>post.promise});
  const checking=state.check(true);await flush();const reading=state.read();await flush();post.resolve({});await flush();local.resolve({items:[old]});
  await Promise.all([checking,reading]);assert.equal(reads,2);assert.deepEqual(state.snapshot().items,[updated]);
});
