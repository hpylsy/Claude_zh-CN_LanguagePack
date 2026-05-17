#!/usr/bin/env node
// Static syntax-check every *.js under <root> as an ES module using acorn.
// Reports the first parse error per file with surrounding context, which is
// usually enough to locate the offending replacement string.
//
// Acorn lookup order:
//   1. Local node_modules under diag/         (npm install acorn)
//   2. Global require resolution path
//   3. /tmp/jschk/node_modules                 (one-shot dev location)

const fs = require('fs');
const path = require('path');

function loadAcorn() {
  const candidates = [
    path.join(__dirname, 'node_modules', 'acorn'),
    'acorn',
    '/tmp/jschk/node_modules/acorn',
  ];
  for (const c of candidates) {
    try { return require(c); } catch (_) { /* try next */ }
  }
  console.error('Could not load acorn. Install it with:');
  console.error('  cd diag && npm install acorn');
  process.exit(2);
}
const acorn = loadAcorn();

function walk(dir, out) {
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, ent.name);
    if (ent.isDirectory()) walk(p, out);
    else if (ent.isFile() && p.endsWith('.js')) out.push(p);
  }
  return out;
}

const root = process.argv[2];
if (!root) {
  console.error('usage: node check.js <dir>');
  process.exit(2);
}

const files = walk(root, []);
let failed = 0;
for (const f of files) {
  // Patcher skips audio worklets; mirror that here so we don't false-positive
  // on hand-written DSP modules that intentionally use non-standard syntax.
  if (f.includes('/audio/')) continue;
  let src;
  try { src = fs.readFileSync(f, 'utf8'); } catch (_) { continue; }
  try {
    acorn.parse(src, {
      ecmaVersion: 'latest',
      sourceType: 'module',
      allowAwaitOutsideFunction: true,
      allowImportExportEverywhere: true,
      allowReturnOutsideFunction: true,
    });
  } catch (e) {
    failed++;
    const pos = e.pos ?? -1;
    const before = pos > 0 ? src.slice(Math.max(0, pos - 100), pos) : '';
    const after = pos > 0 ? src.slice(pos, Math.min(src.length, pos + 100)) : '';
    console.log(`FAIL: ${f}`);
    console.log(`  ${e.message}`);
    if (pos > 0) {
      console.log(`  context: ...${JSON.stringify(before)} >>HERE<< ${JSON.stringify(after)}...`);
    }
  }
}
console.log(`\nTotal: ${files.length} checked, ${failed} failed`);
process.exit(failed === 0 ? 0 : 1);
