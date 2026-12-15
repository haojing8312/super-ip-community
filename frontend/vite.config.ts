import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { privateSymbols } from './private-symbols';
import { readFileSync } from 'node:fs';

export default defineConfig({
  define: { 'import.meta.env.VITE_SUPERIP_VERSION': JSON.stringify(JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')).version) },
  base: "./",
  plugins: [react(), privateSymbols()],
  server: { port: 34721, proxy: { "/api": "http://127.0.0.1:34720" } },
  build: { outDir: "dist", sourcemap: 'hidden' },
});
