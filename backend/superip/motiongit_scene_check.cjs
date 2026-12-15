// Run the published page in Chromium before the expensive encoder starts.
const fs = require('node:fs');

async function check({p, declared}) {
  const table = window.SCENES;
  if (!table || typeof window.init !== 'function' || typeof window.getSfxEvents !== 'function' || typeof window.renderFrame !== 'function' ||
      Object.keys(table).sort().join('|') !== [...declared].sort().join('|')) {
    return {ok:false, contractMismatch:true};
  }
  if (p === null) return {ok:true, registrySize:declared.length};
  let index = 0;
  const issue = (field, reason) => ({
    ok:false, path:['scenes', index, field], reason:`scenes[${index}].${field}: ${reason}`
  });
  const total = p.duration || p.scenes.reduce((sum, scene) => sum + scene.dur, 0);
  for (const [i, scene] of p.scenes.entries()) {
    index = i;
    const type = Object.hasOwn(table, scene.type) ? scene.type : p.sentenceTypeMap?.[scene.type];
    if (!Object.hasOwn(table, type)) return issue('type', 'choose a native scene or map this alias using sentenceTypeMap: ' + declared.join(', '));
    if (['light_type','dark_title_cups'].includes(type)) {
      if (typeof scene.title !== 'string') return issue('title', 'supply the typed title as a string');
      if (!Number.isFinite(scene.typeStart)) return issue('typeStart', 'supply a finite typing start time in seconds');
      if (!Number.isFinite(scene.cps) || scene.cps <= 0) return issue('cps', 'supply positive finite characters per second');
    }
  }
  // Observe each native generator with its actual scaled scene duration/start.
  const original = new Map();
  let failure;
  for (const [type, impl] of Object.entries(table)) {
    if (!impl.sfx) continue;
    original.set(impl, impl.sfx);
    const indices = p.scenes.map((s,i) => (Object.hasOwn(table,s.type) ? s.type : p.sentenceTypeMap?.[s.type]) === type ? i : -1).filter(i => i >= 0);
    let next = 0;
    impl.sfx = function(scene, emit) {
      index = indices[next++];
      const missing = new Set();
      const observed = new Proxy(scene, {get(target, key) {
        const value = target[key];
        if (value == null && typeof key === 'string') missing.add(key);
        return value;
      }});
      try {
        return original.get(impl).call(this, observed, (offset, kind) => {
          const time = scene.start + offset;
          if (!Number.isFinite(time) || time < 0 || time > total) {
            failure = issue([...missing][0] || 'sfx', `${type} generated an invalid sound time; check its timing fields and duration`);
            throw Error('invalid sound time');
          }
          emit(offset, kind);
        });
      } catch (error) {
        // Include only technical field names, never a scene's text.
        const field = /\bs\.([A-Za-z_]\w*)/.exec(error.message)?.[1] || [...missing][0] || 'sfx';
        failure ||= issue(field, `check the required ${type} scene fields and their types`);
        throw error;
      }
    };
  }
  try {
    // Frame files do not participate in scene resolution or sound generation.
    // init otherwise eagerly decodes the entire presenter before returning.
    const params = p.host ? {...p, host:{...p.host, frameCount:0}} : p;
    const duration = await window.init(params);
    const events = window.getSfxEvents();
    if (!Array.isArray(events) || events.some(e => !Number.isFinite(e?.t) || e.t < 0 || e.t > duration + .0005)) {
      return issue('sfx', 'the final sound timeline contains an invalid timestamp');
    }
    // Exercise drawing branches with the native canvas as well as the sound path.
    // Derive probe times from exact input durations, not getScenes() rounded labels.
    const sum = p.scenes.reduce((n,s) => n+s.dur, 0);
    let start = 0;
    for (const [i,scene] of p.scenes.entries()) {
      index = i;
      const span = duration * scene.dur / sum;
      try {
        for (const fraction of [.05,.5,.95]) window.renderFrame(start + span * fraction);
      } catch (error) {
        const field = /\bs\.([A-Za-z_]\w*)/.exec(error.message)?.[1] || 'draw';
        return issue(field, 'native drawing failed; check selected scene fields and theme against the template example');
      }
      start += span;
    }
    return {ok:true, scenes:p.scenes.length, events:events.length};
  } catch (error) {
    if (failure) return failure;
    throw error;
  } finally {
    for (const [impl, fn] of original) impl.sfx = fn;
  }
}

async function run(cfg) {
  const { chromium } = require(cfg.playwright);
  const browserLog = cfg.receipt + '.browser.log';
  // Headless Shell otherwise falls back to a log beside its executable on Windows.
  const context = await chromium.launchPersistentContext(cfg.profile || cfg.receipt + '.profile', {
    serviceWorkers:'block', executablePath:cfg.browser,
    args:['--enable-logging=stderr','--log-file=' + browserLog], env:{...process.env, CHROME_LOG_FILE:browserLog}});
  try {
    const page = await context.newPage();
    const origin = 'http://scene-preflight.invalid/';
    await page.route('**/*', route => {
      const url = route.request().url();
      const key = url.startsWith(origin) && url.slice(origin.length);
      if (!key || !Object.hasOwn(cfg.resources,key)) return route.abort();
      return route.fulfill({body:cfg.resources[key], contentType:key === cfg.entry ? 'text/html' : 'text/javascript'});
    });
    await page.goto(origin + cfg.entry);
    const result = await page.evaluate(check, {p:cfg.parameters, declared:cfg.nativeTypes});
    fs.writeFileSync(cfg.receipt, JSON.stringify(result), {flag:'wx'});
  } finally { await context.close(); }
}
module.exports = {check};
if (require.main === module) {
  run(JSON.parse(fs.readFileSync(process.argv[2], 'utf8'))).catch(error => { console.error(error); process.exitCode = 1; });
}
