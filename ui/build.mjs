import { build } from 'esbuild';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcDir = path.join(__dirname, 'src');
const distDir = path.join(__dirname, 'dist');
fs.mkdirSync(distDir, { recursive: true });

const jsResult = await build({
  entryPoints: [path.join(srcDir, 'app.js')],
  bundle: true,
  minify: true,
  format: 'iife',
  target: ['es2022'],
  write: false,
});

const bundledJs = jsResult.outputFiles[0].text;
const css = fs.readFileSync(path.join(srcDir, 'style.css'), 'utf-8');
const template = fs.readFileSync(path.join(srcDir, 'template.html'), 'utf-8');

const safeJs = bundledJs.replace(/<\/script>/gi, '<\\/script>');
// Verify bundled JS parses cleanly before emitting HTML
new Function(safeJs);

const finalHtml = template
  .replace('/*__INLINE_CSS__*/', () => css)
  .replace('/*__INLINE_JS__*/', () => safeJs);

const outPath = path.join(distDir, 'app.html');
fs.writeFileSync(outPath, finalHtml, 'utf-8');
console.log(`Built ${outPath} (${(Buffer.byteLength(finalHtml, 'utf-8') / 1024).toFixed(1)} KB)`);
