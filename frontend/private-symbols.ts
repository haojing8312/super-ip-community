import { createHash, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, realpathSync, readdirSync, copyFileSync, writeFileSync, unlinkSync } from 'node:fs';
import path from 'node:path';
import type { Plugin, ResolvedConfig } from 'vite';

/** Hidden maps go into a private maintenance archive, never the shipped web tree. */
export function privateSymbols(): Plugin {
  let config: ResolvedConfig;
  return {
    name: 'superip-private-symbols',
    configResolved(value) {
      config = value;
      for (const destination of [path.resolve(config.root, config.build.outDir), path.resolve(config.root, '../.local/private-symbols')]) {
        let ancestor = destination;
        while (!existsSync(ancestor)) ancestor = path.dirname(ancestor);
        if (/^c:/i.test(destination) || /^c:/i.test(realpathSync(ancestor))) throw new Error('Builds and symbols cannot write to C:');
      }
    },
    writeBundle(_options, bundle) {
      const project = realpathSync(path.resolve(config.root, '..'));
      const output = realpathSync(path.resolve(config.root, config.build.outDir));
      const base = path.join(project, '.local', 'private-symbols');
      mkdirSync(base, { recursive: true });
      const actualBase = realpathSync(base);
      if (/^c:/i.test(actualBase) || !actualBase.startsWith(project + path.sep) || actualBase.startsWith(output + path.sep) || actualBase === output) {
        throw new Error('Private symbols must stay in the E: project .local tree outside web output');
      }
      const destination = path.join(actualBase, randomUUID());
      mkdirSync(destination);
      const digest = (bytes: Buffer) => createHash('sha256').update(bytes).digest('hex');
      const entries: { name: string; sha256: string; bytes: number; private_file?: string }[] = [];
      for (const name of Object.keys(bundle).sort()) {
        const file = path.join(output, name);
        if (!existsSync(file)) continue;
        const raw = readFileSync(file);
        entries.push({ name, sha256: digest(raw), bytes: raw.length });
        if (name.endsWith('.map')) {
          const saved = name.replaceAll('/', '_');
          copyFileSync(file, path.join(destination, saved));
          entries[entries.length - 1].private_file = saved;
          unlinkSync(file);
        }
      }
      if (!entries.some(entry => entry.private_file)) throw new Error('Private source maps were not generated');
      const sourceHashes: { name: string; sha256: string; private_file?: string }[] = [];
      const walk = (directory: string) => {
        for (const entry of readdirSync(directory, { withFileTypes: true })) {
          if (entry.isSymbolicLink()) throw new Error('Unexpected source link');
          const file = path.join(directory, entry.name);
          if (entry.isDirectory() && entry.name !== '__pycache__') walk(file);
          else if (entry.isFile() && /\.(py|pdb)$/.test(entry.name)) {
            const name = path.relative(project, file).replaceAll('\\', '/');
            const saved = name.replaceAll('/', '_');
            if (entry.name.endsWith('.pdb')) copyFileSync(file, path.join(destination, saved));
            sourceHashes.push({ name, sha256: digest(readFileSync(file)), ...(entry.name.endsWith('.pdb') ? { private_file: saved } : {}) });
          }
        }
      };
      walk(path.join(project, 'backend', 'superip'));
      const locks = ['frontend/package-lock.json', 'pyproject.toml'];
      let commit = 'unknown';
      try { commit = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: project, encoding: 'utf8', windowsHide: true }).trim(); } catch { /* Source hashes still identify development builds. */ }
      writeFileSync(path.join(destination, 'index.json'), JSON.stringify({ schema: 1, commit,
        version: JSON.parse(readFileSync(path.join(config.root, 'package.json'), 'utf8')).version,
        entries, sourceHashes, locks: locks.map(name => ({ name, sha256: digest(readFileSync(path.join(project, name))) })) }, null, 2));
    },
  };
}
