// Host-side Windows launch compatibility. The verified official helper and
// template bytes stay intact; no Chromium sandbox flags are removed or added.
// Keep the private headless page drawing when Windows considers it occluded.
const childProcess = require('node:child_process');
const { syncBuiltinESMExports } = require('node:module');
if (process.platform === 'win32') {
  const spawn = childProcess.spawn;
  childProcess.spawn = function(file, args, options) {
    const privateBrowser = Array.isArray(args) && args.includes('--headless') && args.includes('--remote-debugging-pipe') && args.some(value => value.startsWith('--user-data-dir='));
    if (privateBrowser) {
      args = [...args, '--disable-gpu', '--disable-background-timer-throttling',
        '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
        '--run-all-compositor-stages-before-draw', '--disable-new-content-rendering-timeout',
        '--disable-features=CalculateNativeWinOcclusion,PaintHolding'];
    }
    const child = spawn.call(this, file, args, options);
    if (privateBrowser && process.argv.includes('prepare')) {
      // Activate this headless target before capture. Wait for its real CDP ack;
      // keep the helper's screenshot parameters, response and deadline intact.
      const pipe = child.stdio[3], write = pipe.write, pending = new Map();
      let buffer = '';
      child.stdio[4].on('data', bytes => {
        if (!pending.size) { buffer = ''; return; }
        buffer += bytes.toString();
        let end;
        while ((end = buffer.indexOf('\0')) >= 0) {
          const line = buffer.slice(0, end); buffer = buffer.slice(end + 1);
          try {
            const reply = JSON.parse(line), request = pending.get(reply.id);
            if (request) { pending.delete(reply.id); write.call(pipe, ...request); }
          } catch { /* The official helper owns protocol error handling. */ }
        }
      });
      pipe.write = function(chunk, ...rest) {
        try {
          const request = JSON.parse(String(chunk).replace(/\0$/, ''));
          if (request.method === 'Page.captureScreenshot' && Number.isInteger(request.id) && request.id > 0) {
            pending.set(-request.id, [chunk, ...rest]);
            return write.call(pipe, JSON.stringify({id: -request.id, method: 'Page.bringToFront', sessionId: request.sessionId, params: {}}) + '\0');
          }
        } catch { /* Forward unknown messages untouched. */ }
        return write.call(pipe, chunk, ...rest);
      };
    }
    return child;
  };
  syncBuiltinESMExports();
}
