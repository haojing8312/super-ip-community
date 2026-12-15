import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import test from 'node:test';
import ts from 'typescript';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
const source=await readFile(new URL('../src/template-browser-model.ts',import.meta.url),'utf8');
const presenterSource=await readFile(new URL('../src/template-presenter.ts',import.meta.url),'utf8');
const presenterCode=ts.transpileModule(presenterSource,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText;
const presenterUrl=`data:text/javascript;base64,${Buffer.from(presenterCode).toString('base64')}`;
const compiled=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText.replace("'./template-presenter'",JSON.stringify(presenterUrl));
const {presenterLabel,presenterDescription}=await import(presenterUrl);
const {templateIdentity,initialTemplateBrowse,recommendTemplates,filterTemplates,readTemplatePreferences}=await import(`data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`);
const {templateAspects,templateAspectLabel}=await import(`data:text/javascript;base64,${Buffer.from(compiled).toString('base64')}`);
test('single, dual and unknown aspect labels reflect declared capability',()=>{
  assert.deepEqual(templateAspects({aspect:'portrait'}),['portrait']);
  assert.equal(templateAspectLabel({aspect:'portrait'}),'竖屏');
  assert.equal(templateAspectLabel({aspects:['portrait','landscape']}),'横竖屏');
  assert.equal(templateAspectLabel({}),'画幅未标注');
});
const items=Array.from({length:82},(_,i)=>({id:`tpl.demo-${i}.r1`,name:['口播讲解','知识图文','产品宣传','照片相册','音乐短片','片头转场'][i%6]+i,modes:[i%2?'narration':'presenter'],aspect:i%3?'landscape':'portrait'}));
const prefs={favorites:['tpl.demo-1','tpl.demo-40'],recent:['tpl.demo-40','tpl.demo-1']};
const browse=()=>({...initialTemplateBrowse(),section:'all'});
const compatible=item=>item.modes.includes('narration')?'':'需要配音';
test('optional person is a single template in both input modes and has an explicit label',()=>{
  const dual={...items[0],presenter:'optional',modes:['presenter','narration']};
  for(const kind of ['optional','presenter','narration'])assert.deepEqual(filterTemplates([dual],{...browse(),kind},prefs,()=>''),[dual]);
  for(const kind of ['required','unsupported'])assert.equal(filterTemplates([dual],{...browse(),kind},prefs,()=>'' ).length,0);
  assert.equal(presenterLabel(dual),'人物可选');assert.match(presenterDescription(dual),/数字人.*只用配音/);
  assert.equal(presenterLabel({modes:['presenter']}),'人物必需');assert.equal(presenterLabel({modes:['narration']}),'不支持人物');
});
test('recommendation starts with eight distinct templates without mutating input',()=>{const before=JSON.stringify(items);const result=recommendTemplates(items);assert.equal(result.length,8);assert.equal(new Set(result.map(i=>i.id)).size,8);assert.equal(JSON.stringify(items),before)});
test('diverse recommendation and deterministic ordering',()=>{assert.deepEqual(recommendTemplates(items),recommendTemplates(items));assert.equal(new Set(recommendTemplates(items).map(i=>i.name.replace(/\d/g,''))).size,6)});
test('default recommendations respect current source',()=>{const result=filterTemplates(items,initialTemplateBrowse(),prefs,compatible);assert.equal(result.length,8);assert.ok(result.every(i=>i.modes.includes('narration')))});
test('all still defaults to compatible templates',()=>assert.equal(filterTemplates(items,browse(),prefs,compatible).length,41));
test('manually disabling compatibility makes all templates browsable',()=>assert.equal(filterTemplates(items,{...browse(),compatibleOnly:false},prefs,compatible).length,82));
test('search can discover an incompatible template after explicit opt out',()=>assert.deepEqual(filterTemplates(items,{...browse(),compatibleOnly:false,query:'产品宣传80'},prefs,compatible).map(i=>i.id),['tpl.demo-80.r1']));
test('favorites and recent do not bypass the default source filter',()=>{
  for(const section of ['favorites','recent']){
    assert.ok(filterTemplates(items,{...browse(),section},prefs,compatible).every(i=>i.modes.includes('narration')));
    assert.equal(filterTemplates(items,{...browse(),section,compatibleOnly:false},prefs,compatible).length,2);
  }
});
test('category, aspect and mode combine instead of overwriting',()=>{const result=filterTemplates(items,{...browse(),category:'音乐短片',aspect:'landscape',kind:'presenter'},prefs,()=> '');assert.ok(result.length>0);assert.ok(result.every(i=>i.name.startsWith('音乐')&&i.aspect==='landscape'&&i.modes.includes('presenter')))});
test('favorites survive revision changes',()=>{const revised=items.map(i=>({...i,id:i.id.replace('.r1','.r2')}));assert.deepEqual(filterTemplates(revised,{...browse(),section:'favorites'},prefs,()=> '').map(i=>i.id),['tpl.demo-1.r2','tpl.demo-40.r2'])});
test('recent uses visit order, not catalog order',()=>assert.deepEqual(filterTemplates(items,{...browse(),section:'recent'},prefs,()=> '').map(i=>i.id),['tpl.demo-40.r1','tpl.demo-1.r1']));
test('unknown, empty and unavailable preference storage degrade safely',()=>{globalThis.localStorage={getItem:()=>'{bad'};assert.deepEqual(readTemplatePreferences('x'),{favorites:[],recent:[]});globalThis.localStorage={getItem:()=>{throw Error('disabled')}};assert.deepEqual(readTemplatePreferences('x'),{favorites:[],recent:[]})});
test('preference records reject malformed array values and bound history',()=>{globalThis.localStorage={getItem:()=>JSON.stringify({favorites:[1,null,'tpl.demo-1'],recent:Array(30).fill('a')})};assert.deepEqual(readTemplatePreferences('x').favorites,['tpl.demo-1']);assert.equal(readTemplatePreferences('x').recent.length,20)});
test('legacy identities stay intact',()=>{assert.equal(templateIdentity('video-talkcraft'),'video-talkcraft');assert.equal(templateIdentity('01'),'01');assert.equal(templateIdentity('tpl.paper.r2'),'tpl.paper')});
test('empty recommendation does not bypass source compatibility',()=>assert.equal(filterTemplates(items,initialTemplateBrowse(),prefs,()=> 'wrong source').length,0));
test('dual aspect templates match both manual aspect filters',()=>{
  const dual={...items[0],aspect:undefined,aspects:['portrait','landscape']};
  for(const aspect of ['portrait','landscape']) assert.deepEqual(filterTemplates([dual],{...browse(),aspect},prefs,()=>''),[dual]);
});
const require=createRequire(import.meta.url);
const statusSource=await readFile(new URL('../src/TaskProgressStatus.tsx',import.meta.url),'utf8');
const statusCompiled=ts.transpileModule(statusSource,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX}}).outputText;
const exports={};new Function('require','exports',statusCompiled)(name=>name.endsWith('.css')?{}:require(name),exports);
const markup=props=>renderToStaticMarkup(React.createElement(exports.default,{status:'running',label:'正在处理',...props}));
test('real numeric progress is displayed and clamped',()=>{assert.match(markup({progress:62}),/>62%/);assert.match(markup({progress:120}),/>100%/);assert.match(markup({progress:-1}),/>0%/)});
test('unknown, nonfinite, queued or stale progress is not fabricated',()=>{for(const props of [{},{progress:null},{progress:NaN},{progress:Infinity},{status:'queued',progress:0},{progress:62,stale:true}])assert.doesNotMatch(markup(props),/<progress/)});
test('stale status retains previous stage and clear freshness warning',()=>{const html=markup({stage:'正在合成',progress:20,stale:true});assert.match(html,/上次状态：/);assert.match(html,/正在合成/);assert.match(html,/进度暂未更新/)});
test('terminal status overrides an old success stage retained by a failed job',()=>{const html=markup({status:'interrupted',label:'已中断',stage:'已完成',progress:100});assert.match(html,/已中断/);assert.doesNotMatch(html,/已完成|<progress/)});
test('completed status is not duplicated as two identical labels',()=>{const html=markup({status:'succeeded',label:'已完成',stage:'已完成',progress:100});assert.equal((html.match(/已完成/g)||[]).length,1)});
