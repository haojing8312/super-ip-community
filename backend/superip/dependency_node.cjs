// Task-private installer routing. Original package/lock bytes and URLs stay intact.
const fs = require('node:fs'), path = require('node:path'), cp = require('node:child_process');
const crypto = require('node:crypto'), Module = require('node:module');
const browserStateKey = Symbol.for('superip.managed.browser');

function installBrowser(identity, record) {
  let state = globalThis[browserStateKey];
  if (!state) state = globalThis[browserStateKey] = {patched:new WeakSet(), installed:false};
  if (identity) state.identity = identity;
  if (record) state.record = record;
  if (state.installed) return;
  state.installed = true;
  const selected = () => {
    const value=state.identity;
    if (value) {
      if (!fs.existsSync(value.path) || fs.lstatSync(value.path).isSymbolicLink()) throw Error('MANAGED_BROWSER_UNAVAILABLE');
      if (crypto.createHash('sha256').update(fs.readFileSync(value.path)).digest('hex')!==value.sha256) throw Error('MANAGED_BROWSER_IDENTITY_CHANGED');
      return value.path;
    }
    return process.env.CHROME_PATH && fs.existsSync(process.env.CHROME_PATH) ? process.env.CHROME_PATH : null;
  };
  state.verify = selected;
  const used=(event,browser)=>{
    const version=typeof browser.version==='function' ? browser.version() : '';
    if (state.record && /^\d+(?:\.\d+){1,3}$/.test(version)) state.record(event,{version});
  };
  const load=Module._load;
  Module._load=function(request,parent,main) {
    let result;
    try { result=load.call(this,request,parent,main); }
    catch (error) {
      if (!['playwright','playwright-core'].includes(request) || error.code!=='MODULE_NOT_FOUND' || !process.env.PLAYWRIGHT_PATH) throw error;
      result=load.call(this,process.env.PLAYWRIGHT_PATH,parent,main);
    }
    const chromium=result && result.chromium;
    if (chromium && typeof chromium.launch==='function' && !state.patched.has(chromium)
        && (state.identity || process.env.CHROME_PATH && fs.existsSync(process.env.CHROME_PATH))) {
      state.patched.add(chromium);
      if (state.record) state.record('browser_api_bound');
      const launch=chromium.launch.bind(chromium);
      const executable=typeof chromium.executablePath==='function' ? chromium.executablePath.bind(chromium) : null;
      let native=false,resolved=false;
      if (executable) chromium.executablePath=()=>{
        if (native) return executable();
        const value=selected();
        if (value && !resolved) { resolved=true;if (state.record) state.record('managed_browser_path_resolved'); }
        return value || executable();
      };
      chromium.launch=async options=>{
        // Identity errors fail closed. A protocol/startup mismatch may use the
        // SDK's original pinned browser, never an arbitrary system channel.
        const managed=native ? null : selected();
        let managedError;
        if (managed) {
          try { const browser=await launch({...options,executablePath:managed,headless:true});browser[Symbol.for('superip.managed.browser.used')]=true;used('managed_browser_used',browser);return browser; }
          catch (error) {
            native=true;managedError=error;
            const message=String(error && error.message || '');
            const reason=/timeout|timed out/i.test(message) ? 'launch_timeout' : /protocol|not supported/i.test(message) ? 'protocol_incompatible' : /closed/i.test(message) ? 'browser_closed' : 'launch_failed';
            if (state.record) state.record('managed_browser_failed',{reason});
          }
        }
        const fallback={...options,headless:true};delete fallback.executablePath;delete fallback.channel;
        try { const browser=await launch(fallback);used('sdk_browser_used',browser);return browser; }
        catch (error) { if (managedError && !error.cause) error.cause=managedError;throw error; }
      };
    }
    return result;
  };
}

function reuseBrowserInstall(cfg,file,record,apply) {
  if (!cfg.managed_browser || process.env.SUPERIP_BROWSER_PREPARATION_PROBE==='1') return;
  const entry=path.resolve(process.argv[1]||''),args=process.argv.slice(2);
  if (path.basename(entry)!=='cli.js' || args[0]!=='install' || !args.includes('--only-shell')
      || args.filter(arg=>arg==='chromium'||arg==='chromium-headless-shell').length!==1
      || args.some(arg=>!['install','chromium','chromium-headless-shell','--only-shell'].includes(arg))) return;
  const within=root=>{
    if (typeof root!=='string' || !path.isAbsolute(root)) return false;
    const relative=path.relative(fs.realpathSync(root),fs.realpathSync(entry));
    return relative!=='' && !relative.startsWith('..'+path.sep) && relative!=='..' && !path.isAbsolute(relative);
  };
  let packageRoot;
  try {
    if (![cfg.runtime_cache_root,cfg.npm_cache,path.dirname(path.dirname(file))].some(root=>root&&fs.existsSync(root)&&within(root))) return;
    packageRoot=path.dirname(entry);
    const manifest=JSON.parse(fs.readFileSync(path.join(packageRoot,'package.json'),'utf8'));
    if (!['playwright','playwright-core'].includes(manifest.name) || !manifest.bin
        || !Object.values(typeof manifest.bin==='string'?{bin:manifest.bin}:manifest.bin).some(bin=>path.resolve(packageRoot,bin)===entry)) return;
  } catch { return; }
  // Verify the configured component, then use this exact SDK to actually launch
  // it and draw. No SDK browser directory or installation marker is fabricated.
  globalThis[browserStateKey].verify();
  record('managed_browser_install_probe');
  const probeCode=`const {chromium}=require(process.argv[1]);(async()=>{let browser;try{
    browser=await chromium.launch({headless:true,timeout:10000});
    if(browser[Symbol.for('superip.managed.browser.used')]!==true)throw Error('MANAGED_BROWSER_NOT_USED');
    const page=await browser.newPage();page.setDefaultTimeout(5000);
    await page.setContent('<canvas id="c" width="8" height="8"></canvas>');
    const pixel=await page.evaluate(()=>{const x=c.getContext('2d');x.fillStyle='rgb(1,2,3)';x.fillRect(0,0,8,8);return [...x.getImageData(1,1,1,1).data]});
    if(JSON.stringify(pixel)!=='[1,2,3,255]'||(await page.screenshot()).length<100)throw Error('MANAGED_BROWSER_DRAW_FAILED');
    const version=browser.version();await browser.close();browser=null;console.log(JSON.stringify({ready:true,version}));
  }finally{if(browser)await browser.close()}})().catch(()=>{process.exitCode=1});`;
  const probe=cp.spawnSync(process.execPath,['-e',probeCode,packageRoot],{
    env:apply({...process.env,SUPERIP_BROWSER_PREPARATION_PROBE:'1'}),encoding:'utf8',timeout:30000,maxBuffer:128*1024,windowsHide:true});
  let result;
  try { if(probe.status===0)result=JSON.parse(probe.stdout.trim()); } catch { /* Original SDK installation remains the fallback. */ }
  if (!result || result.ready!==true || !/^\d+(?:\.\d+){1,3}$/.test(result.version)) {
    record('managed_browser_install_native',{reason:probe.error&&probe.error.code==='ETIMEDOUT'?'probe_timeout':'probe_failed'});
    return;
  }
  record('managed_browser_install_reused',{version:result.version});
  // Let the unchanged official CLI install its own pinned recording/host-check
  // utilities. It adds winldd itself on Windows; the browser is supplied above.
  process.argv.splice(2,process.argv.length-2,'install','ffmpeg');
}
function install(explicit) {
  const file=explicit || process.env.SUPERIP_DEPENDENCY_CONTEXT || path.join(process.env.TEMP || process.env.TMPDIR || '', 'superip-dependencies.json');
  if (!fs.existsSync(file)) return;
  if (fs.statSync(file).size>=16384) throw Error('DEPENDENCY_CONTEXT_INVALID');
  const cfg=JSON.parse(fs.readFileSync(file,'utf8'));
  if (cfg.schema!==1 || !/^http:\/\/127\.0\.0\.1:\d+\/[a-f0-9]{64}$/.test(cfg.base)) throw Error('DEPENDENCY_CONTEXT_INVALID');
  if (cfg.playwright_cache!==undefined && (typeof cfg.playwright_cache!=='string' || !path.isAbsolute(cfg.playwright_cache))) throw Error('DEPENDENCY_CONTEXT_INVALID');
  if (cfg.managed_browser!==undefined && (!cfg.managed_browser || typeof cfg.managed_browser.path!=='string'
      || !path.isAbsolute(cfg.managed_browser.path) || !/^[a-f0-9]{64}$/.test(cfg.managed_browser.sha256))) throw Error('DEPENDENCY_CONTEXT_INVALID');
  if (cfg.playwright_cache) Object.assign(process.env,{PLAYWRIGHT_BROWSERS_PATH:cfg.playwright_cache,PLAYWRIGHT_SKIP_BROWSER_GC:'1'});
  const key=Symbol.for('superip.dependency.routing');
  if (globalThis[key]) { if (globalThis[key]!==cfg.base) throw Error('DEPENDENCY_CONTEXT_CHANGED'); return; }
  globalThis[key]=cfg.base;
  const record=(event,details={})=>{try{fs.appendFileSync(file+'.node.jsonl',JSON.stringify({event,...details})+'\n');}catch{}};
  record('dependency_context_ready');
  if (cfg.node_shim === __filename) record('managed_preload_loaded');
  if (cfg.managed_browser) { process.env.CHROME_PATH=cfg.managed_browser.path;installBrowser(cfg.managed_browser,record); }
  // NODE_OPTIONS uses Node's tokenizer, not JS string-literal syntax.
  const preload = '--require "' + __filename.replace(/["\\]/g, '\\$&') + '"';
  const apply = env => ({...Object.fromEntries(Object.entries(env).filter(([name]) =>
    process.platform !== 'win32' || name.toUpperCase() !== 'NODE_OPTIONS')),
    SUPERIP_DEPENDENCY_CONTEXT:file, NODE_OPTIONS:preload,
    ...(cfg.playwright_cache ? {PLAYWRIGHT_BROWSERS_PATH:cfg.playwright_cache,PLAYWRIGHT_SKIP_BROWSER_GC:'1'} : {}),
    ...(cfg.managed_browser ? {CHROME_PATH:cfg.managed_browser.path} : {}),
    PIP_INDEX_URL:cfg.base+'/python/simple/', PIP_EXTRA_INDEX_URL:'', PIP_CONFIG_FILE:process.platform==='win32'?'NUL':'/dev/null',
    PIP_CACHE_DIR:cfg.pip_cache, PIP_RETRIES:'0', PIP_TIMEOUT:'900',
    npm_config_registry:'https://registry.npmjs.org/', npm_config_cache:cfg.npm_cache,
    npm_config_fetch_retries:'0', npm_config_fetch_timeout:'900000', npm_config_audit:'false', npm_config_fund:'false',
    npm_config_update_notifier:'false',
    npm_config_userconfig:process.platform==='win32'?'NUL':'/dev/null'});
  for (const name of ['spawn','spawnSync','execFile','execFileSync']) {
    const original=cp[name];
    cp[name]=function(command,args,options,...rest) {
      if (!Array.isArray(args)) {
        if (typeof args === 'function' && name === 'execFile') {
          options=args;
        } else if (args != null && typeof args === 'object') {
          if (name === 'execFile') rest=[options];
          options=args;
        } else if (args != null) return original.apply(this,arguments);
        args=[];
      }
      if (typeof options==='function' && name==='execFile') return original.call(this,command,args,{env:apply(process.env),windowsHide:true},options);
      if (options!=null && typeof options!=='object') return original.apply(this,arguments);
      return original.call(this,command,args,{...options,env:apply(options?.env||process.env),windowsHide:true},...rest);
    };
  }
  // npm's standard registry transport uses https.request. Route it locally,
  // preserving canonical URLs in package-lock.json and npm's integrity cache.
  if (process.argv.some(arg=>/[\\/]npm-cli\.js$/.test(arg))) {
    Object.assign(process.env,apply(process.env));
    record('npm_transport_ready');
    const https=require('node:https'), http=require('node:http');
    const request=https.request;
    https.request=function(input,options,callback) {
      let opts,cb;
      if (typeof input==='string'||input instanceof URL) {
        const url=new URL(input);opts={protocol:url.protocol,hostname:url.hostname,port:url.port,path:url.pathname+url.search,...(typeof options==='object'?options:{})};
        cb=typeof options==='function'?options:callback;
      } else {opts={...input};cb=typeof options==='function'?options:callback;}
      if ((opts.hostname||opts.host)==='registry.npmjs.org') {
        record('npm_request_routed');
        const target=new URL(cfg.base+'/npm'+(opts.path||'/'));
        const headers={...opts.headers};for(const key of Object.keys(headers)) if(['authorization','cookie','proxy-authorization','host'].includes(key.toLowerCase()))delete headers[key];
        return http.request({...opts,protocol:'http:',hostname:'127.0.0.1',host:'127.0.0.1',port:target.port,path:target.pathname+target.search,agent:undefined,headers},cb);
      }
      return request.apply(this,arguments);
    };
  }
  require('node:module').syncBuiltinESMExports();
  reuseBrowserInstall(cfg,file,record,apply);
}

module.exports={install,installBrowser};
install();
