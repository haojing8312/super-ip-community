// Private content processes use the workbench's verified browser and stay hidden.
require('./motiongit_browser.cjs');
require('./dependency_node.cjs');
const Module = require('node:module');
const cp = require('node:child_process');
if (process.platform === 'win32') {
  for (const name of ['spawn', 'spawnSync']) {
    const original = cp[name];
    cp[name] = function(command, args, options) {
      if (!Array.isArray(args)) { options = args; args = []; }
      const childOptions={...options,windowsHide:true};
      return original.call(this, command, args, childOptions);
    };
  }
  Module.syncBuiltinESMExports();
}
require('./dependency_node.cjs').installBrowser();
