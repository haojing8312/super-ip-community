// Run one Studio for one local workbench draft. The parent owns its lifetime.
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import { join, resolve, relative, isAbsolute } from 'node:path';
import { createReadStream } from 'node:fs';
import { createHash, randomBytes } from 'node:crypto';
import { createInterface } from 'node:readline';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { mkdir, writeFile, rename, stat } from 'node:fs/promises';

const [runtime, draft] = process.argv.slice(2);
const require = createRequire(join(resolve(runtime), 'package.json'));
console.error('Loading local editor');
const { startStudio } = await import(pathToFileURL(require.resolve('openfilm/server')));
const key = randomBytes(32).toString('hex');
console.error('Starting local editor');
const studio = await startStudio({port: 0, key, stays: true, openBrowser() {}, openPath() {}});
const headers = {'x-studio-key': key, 'content-type': 'application/json', origin: studio.origin};
async function api(route, body) {
  const response = await fetch(studio.origin + route, {
    headers, method: body === undefined ? 'GET' : 'POST', body: JSON.stringify(body),
    signal: AbortSignal.timeout(route === '/api/projects' ? 60000 : 15000)
  });
  if (!response.ok) throw new Error('Studio API ' + response.status + ' ' + route);
  return response.json();
}
console.error('Opening local project');
const {project} = await api('/api/projects', {path: join(draft, 'film'), create: false});
const url = new URL('/open', studio.origin);
url.searchParams.set('key', key);
url.searchParams.set('to', '/projects/' + encodeURIComponent(project.id));
console.log(JSON.stringify({url: url.href, project: project.id}));
const receipts = join(draft, 'receipts');
await mkdir(receipts, {recursive: true});
const runFile = promisify(execFile);
const saved = new Set();
const submitting = new Set();
const requests = join(draft, 'requests');
await mkdir(requests, {recursive:true});
const active = new Map();
const filmBase = '/api/plugins/film/projects/' + encodeURIComponent(project.id);
async function updateRequest(id, record) {
  const path = join(requests, id + '.json');
  await writeFile(path + '.part', JSON.stringify(record));
  await rename(path + '.part', path);
}
async function render(id, fallbackFps) {
  const path = join(requests, id + '.json');
  const state = {status:'submitting', pid:process.pid};
  if (submitting.has(id)) return;
  submitting.add(id);
  try { await stat(path); return; }
  catch (e) { if (e.code !== 'ENOENT') throw e; }
  await updateRequest(id, state);
  try {
    const {rev} = await api(filmBase + '/film', {});
    const {settings} = await api(filmBase + '/settings');
    const fps = settings.fps ?? fallbackFps;
    const {exports} = await api(filmBase + '/exports', {filmRev:rev, jobs:[
      {kind:'video', codec:'h264', fps, scale:1, quality:'standard', hardware:false, burnSubtitles:true}
    ]});
    const jobId = exports[0].id;
    const record = {...state, status:'rendering', export_id:jobId, revision:rev};
    await updateRequest(id, record);
    active.set(jobId, {id, record});
  } catch(e) { await updateRequest(id, {...state, status:'failed', error:e.message}); }
}
const queue = '/api/plugins/film/projects/' + encodeURIComponent(project.id) + '/exports?view=queue';
let pending;
async function capture() {
  const {exports: jobs} = await api(queue);
  for (const job of jobs ?? []) {
    if (job.project !== project.id || job.kind !== 'video') continue;
    const request = active.get(job.id);
    if (request && ['waiting','running'].includes(job.status)) {
      const progress = Math.floor((job.progress || 0) * 100);
      if (job.phase !== request.record.phase || progress >= (request.record.percent || 0) + 5) {
        request.record = {...request.record, phase:job.phase, percent:progress};
        await updateRequest(request.id, request.record);
      }
    }
    if (request && ['failed','cancelled'].includes(job.status)) {
      await updateRequest(request.id, {...request.record, status:'failed', error:job.error || job.status});
      active.delete(job.id);
    }
    if (job.status !== 'done' || saved.has(job.id)) continue;
    if (!/^[a-zA-Z0-9_-]{1,100}$/.test(job.id)) continue;
    const output = job.outputs?.[0];
    if (!output || !output.toLowerCase().endsWith('.mp4')) continue;
    // Only files exported into the owned directory may be adopted into the workbench.
    const name = relative(process.env.OPENFILM_EXPORTS, resolve(output));
    if (isAbsolute(name) || name.startsWith('..') || !name) continue;
    const info = await stat(output);
    const hash = createHash('sha256');
    for await (const block of createReadStream(output)) hash.update(block);
    let fps = job.ask.fps;
    if (!fps && job.framesTotal > 0) {
      const {stdout} = await runFile(process.env.SUPERIP_EXPORT_PROBE, ['-v','error','-select_streams','v:0',
        '-show_entries','stream=avg_frame_rate','-of','json',output], {windowsHide:true,timeout:15000});
      const [numerator,denominator] = JSON.parse(stdout).streams[0].avg_frame_rate.split('/').map(Number);
      fps = numerator / denominator;
    }
    const seconds = job.framesTotal / fps;
    const receipt = {sha256: hash.digest('hex'), seconds, revision:request?.record.revision, id: job.id, file: name, bytes: info.size, finished: job.finishedAt, project: project.id};
    const file = join(receipts, job.id + '.json');
    await writeFile(file + '.part', JSON.stringify(receipt));
    await rename(file + '.part', file);
    if (request) {
      await updateRequest(request.id, {...request.record, status:'done'});
      active.delete(job.id);
    }
    saved.add(job.id);
  }
}
function poll() {
  return pending ??= capture().catch(error => console.error(error.message)).finally(() => { pending = undefined; });
}
const interval = setInterval(poll, 1250);
const input = createInterface({input: process.stdin});
input.on('line', line => {
  const [command,id,rate] = line.split(' ');
  if (command === 'render' && /^[a-f0-9]{32}$/.test(id) && Number(rate) >= 1 && Number(rate) <= 120)
    void render(id,Number(rate)).catch(error => console.error(error.message));
});
input.on('close', async () => {
  clearInterval(interval);
  // The upstream HTTP client may keep idle sockets referenced after Studio shuts down.
  const deadline = setTimeout(() => process.exit(0), 6000);
  await poll();
  await studio.close();
  clearTimeout(deadline);
  setTimeout(() => process.exit(0), 75);
});
