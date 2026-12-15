// Generic host rendering for declared HTML clocks and Remotion projects.
import fs from 'node:fs';import path from 'node:path';import http from 'node:http';
import crypto from 'node:crypto';import {once} from 'node:events';import {spawn} from 'node:child_process';import {createRequire} from 'node:module';
const cfg=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const require=createRequire(path.join(cfg.runtime,'package.json'));
const sha=b=>crypto.createHash('sha256').update(b).digest('hex');
const result={profile:'superip-motion-render/1',driver:cfg.driver,images:[],repeatSeekVerified:false};
if(cfg.driver==='remotion'){
 const {bundle}=require('@remotion/bundler'),{getCompositions,selectComposition,renderStill,renderMedia}=require('@remotion/renderer');
 const modules=path.join(cfg.runtime,'node_modules');
 const fix=rules=>{if(Array.isArray(rules)){rules.forEach(fix);return;}if(!rules||typeof rules!=='object')return;if(rules.loader&&String(rules.loader).includes('esbuild-loader'))rules.options={...rules.options,tsconfigRaw:{compilerOptions:{jsx:'react-jsx'}}};for(const key of ['rules','oneOf','use'])if(rules[key])fix(rules[key]);};
 const serveUrl=await bundle({entryPoint:path.resolve(cfg.root,cfg.entry),outDir:path.join(cfg.work,'bundle'),webpackOverride:c=>{fix(c.module.rules);return {...c,cache:false,resolve:{...c.resolve,modules:[modules,...c.resolve.modules||[]]},resolveLoader:{...c.resolveLoader,modules:[modules,...c.resolveLoader?.modules||[]]}};}});
 const available=await getCompositions(serveUrl,{browserExecutable:cfg.browser});
 if(available.length!==1&&!cfg.composition)throw Error('COMPOSITION_SELECTION_REQUIRED');
 const chosen=cfg.composition?available.find(x=>x.id===cfg.composition):available[0];if(!chosen)throw Error('COMPOSITION_NOT_FOUND');
 let inputProps=cfg.parameters;const defaults=chosen.defaultProps||{},keys=Object.keys(defaults);
 if(keys.length===1&&defaults[keys[0]]&&typeof defaults[keys[0]]==='object'&&!Array.isArray(defaults[keys[0]])&&!Object.hasOwn(inputProps,keys[0]))inputProps={[keys[0]]:inputProps};
 const composition=await selectComposition({serveUrl,id:chosen.id,inputProps,browserExecutable:cfg.browser});
 for(const frame of [0,Math.floor(composition.durationInFrames/2),composition.durationInFrames-1]){
  const file=path.join(cfg.work,`frame-${frame}.png`);await renderStill({serveUrl,composition,inputProps,frame,output:file,browserExecutable:cfg.browser,chromiumOptions:{gl:'swangle'}});result.images.push({frame,file,sha256:sha(fs.readFileSync(file))});
 }
 await renderMedia({serveUrl,composition,inputProps,codec:'h264',audioCodec:'aac',outputLocation:cfg.out,browserExecutable:cfg.browser,concurrency:2,chromiumOptions:{gl:'swangle'}});
 result.geometry={width:composition.width,height:composition.height,fps:{num:composition.fps,den:1},frames:composition.durationInFrames,duration:composition.durationInFrames/composition.fps};result.runtimeVersion=JSON.parse(fs.readFileSync(path.join(modules,'@remotion/renderer/package.json'),'utf8')).version;
}else if(cfg.driver==='html'){
 const {chromium}=require(cfg.playwright),root=fs.realpathSync(cfg.root),inputRoot=fs.realpathSync(cfg.inputs),g=cfg.geometry,fps=g.fps.num/g.fps.den,errors=[];
 const mime={'.html':'text/html','.js':'text/javascript','.mjs':'text/javascript','.css':'text/css','.json':'application/json','.svg':'image/svg+xml','.png':'image/png','.jpg':'image/jpeg','.webp':'image/webp','.woff2':'font/woff2','.ttf':'font/ttf','.mp4':'video/mp4'};
 let browser,encoder;
 const server=http.createServer((req,res)=>{try{
  const requested=decodeURIComponent(new URL(req.url,'http://localhost').pathname),inputs=requested.startsWith('/inputs/'),base=inputs?inputRoot:root;
  const file=path.resolve(base,'.'+(inputs?requested.slice(7):requested));
  if(!file.startsWith(base+path.sep)||!fs.statSync(file).isFile()||!fs.realpathSync(file).startsWith(base+path.sep))throw Error();
  const size=fs.statSync(file).size,range=req.headers.range;
  res.setHeader('Content-Type',mime[path.extname(file)]||'application/octet-stream');
  if(range){const m=/^bytes=(\d+)-(\d*)$/.exec(range);if(!m)throw Error();const start=Number(m[1]),end=m[2]?Math.min(Number(m[2]),size-1):size-1;if(start>end||start>=size)throw Error();res.writeHead(206,{'Content-Range':`bytes ${start}-${end}/${size}`,'Content-Length':end-start+1,'Accept-Ranges':'bytes'});fs.createReadStream(file,{start,end}).pipe(res);}
  else{res.setHeader('Content-Length',size);fs.createReadStream(file).pipe(res);}
 }catch{res.writeHead(404).end();}});
 try{
  server.listen(0,'127.0.0.1');await once(server,'listening');const origin=`http://127.0.0.1:${server.address().port}`;
  const mapped=new Set(fs.readdirSync(inputRoot));
  const bind=(value,key='')=>{if(typeof value==='string'&&mapped.has(value)&&!['text','title','label','body','description'].includes(key))return origin+'/inputs/'+encodeURIComponent(value);if(Array.isArray(value))return value.map(x=>bind(x,key));if(value&&typeof value==='object')return Object.fromEntries(Object.entries(value).map(([k,v])=>[k,bind(v,k)]));return value;};
  const parameters=bind(cfg.parameters);
  browser=await chromium.launch({headless:true,executablePath:cfg.browser});
  const context=await browser.newContext({viewport:{width:g.width,height:g.height},serviceWorkers:'block'});
  await context.addInitScript(inputs=>{window.__MOTION_PARAMS=inputs;window.__timelines=window.__timelines||{};},parameters);
  await context.route('**/*',r=>{const u=r.request().url();if(u.startsWith(origin+'/')||u.startsWith('data:')||u.startsWith('blob:'))r.continue();else{errors.push('External request blocked');r.abort();}});
  await context.addInitScript(()=>{window.__hostAudioAttempted=false;for(const name of ['AudioContext','webkitAudioContext'])if(window[name])window[name]=class{constructor(){window.__hostAudioAttempted=true;throw Error('Embedded Web Audio needs a declared audio renderer');}};});
  const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));page.on('response',r=>{if(r.status()>=400)errors.push('Resource failed: '+new URL(r.url()).pathname);});
  await page.goto(origin+'/'+cfg.entry,{waitUntil:'networkidle',timeout:30000});await page.bringToFront();
  await page.evaluate(async()=>{await document.fonts.ready;await Promise.all([...document.images].map(x=>x.decode()));});
  if(await page.evaluate(()=>!!document.querySelector('audio')||window.__hostAudioAttempted))throw Error('EMBEDDED_AUDIO_CONTRACT_REQUIRED');
  const mode=await page.evaluate(()=>typeof window.renderFrame==='function'?'frames':typeof window.seek==='function'?'seconds':Object.values(window.__timelines||{}).length&&Object.values(window.__timelines).every(t=>t&&typeof t.seek==='function'&&typeof t.pause==='function')?'timelines':null);if(!mode)throw Error('FRAME_ENTRY_REQUIRED');result.entry=mode;
  async function frame(index){
   await page.evaluate(async({index,fps,mode,inputs})=>{for(const v of document.querySelectorAll('video')){v.pause();v.muted=true;}if(mode==='frames')await window.renderFrame(index,inputs);else if(mode==='timelines'){for(const timeline of Object.values(window.__timelines))timeline.pause().seek(index/fps,false);}else await window.seek(index/fps,inputs);await Promise.all([...document.querySelectorAll('video')].filter(v=>v.seeking).map(v=>new Promise((resolve,reject)=>{const t=setTimeout(()=>reject(Error('Video seek timed out')),10000);v.addEventListener('seeked',()=>{clearTimeout(t);resolve();},{once:true});})));},{index,fps,mode,inputs:parameters});
   if(errors.length)throw Error(errors.join('\n'));return page.screenshot({type:'png'});
  }
  const middle=Math.floor(g.frames/2),a=await frame(middle);await frame(0);const b=await frame(middle);if(sha(a)!==sha(b))throw Error('FRAME_SEEK_NOT_DETERMINISTIC');result.repeatSeekVerified=true;
  encoder=spawn(cfg.ffmpeg,['-v','error','-nostdin','-n','-f','image2pipe','-framerate',`${g.fps.num}/${g.fps.den}`,'-i','pipe:0','-an','-c:v','libx264','-threads','2','-preset','veryfast','-crf','20','-pix_fmt','yuv420p','-frames:v',String(g.frames),'-movflags','+faststart',cfg.out],{stdio:['pipe','ignore','pipe']});
  encoder.stdin.on('error',()=>{});let stderr='',failure;encoder.stderr.on('data',x=>stderr+=x.toString().slice(0,4096));const done=new Promise((resolve,reject)=>{encoder.on('error',reject);encoder.on('exit',n=>n===0?resolve():reject(Error('Encoder failed: '+stderr)));});done.catch(e=>{failure=e;});
  for(let i=0;i<g.frames;i++){if(failure)throw failure;const png=await frame(i);if([0,middle,g.frames-1].includes(i)){const file=path.join(cfg.work,`frame-${i}.png`);fs.writeFileSync(file,png);result.images.push({frame:i,file,sha256:sha(png)});}if(!encoder.stdin.write(png))await Promise.race([once(encoder.stdin,'drain'),done.then(()=>{throw Error('Encoder ended early');})]);}
  encoder.stdin.end();await done;result.geometry=g;
 }finally{if(encoder&&encoder.exitCode===null)encoder.kill('SIGTERM');if(browser)await browser.close();server.close();}
}else throw Error('UNKNOWN_HOST_RENDERER');
result.output=cfg.out;result.sha256=sha(fs.readFileSync(cfg.out));fs.writeFileSync(cfg.receipt,JSON.stringify(result,null,2));console.log(JSON.stringify(result));
