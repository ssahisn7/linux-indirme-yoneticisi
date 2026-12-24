const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(require('node:path').join(__dirname, '..', 'Extension', 'background.js'), 'utf8');
const start = source.indexOf('const pendingAsks = ');
const end = source.indexOf('// ---------- Taking over browser downloads', start);
assert(start >= 0 && end > start);

function harness(createFails) {
  const removed = [];
  const listeners = new Set();
  const context = { crypto, setTimeout, clearTimeout, encodeURIComponent, created: null,
    api: { runtime: { getURL: (p) => 'ext://x/' + p }, windows: {
      async create(opts) { if (createFails) throw new Error('no windows'); context.created = opts; return { id: 7 }; },
      async remove(id) { removed.push(id); },
      onRemoved: { addListener: (f) => listeners.add(f), removeListener: (f) => listeners.delete(f) },
    } } };
  vm.createContext(context);
  vm.runInContext(source.slice(start, end) + '\nthis.pendingAsks = pendingAsks;', context);
  return { context, removed, listeners };
}
const idOf = (ctx) => ctx.created.url.split('#')[1].split(':')[0];
const tick = () => new Promise((r) => setImmediate(r));

(async () => {
  // "Download with app" answers true and closes the window.
  let h = harness(false);
  let asked = h.context.askUser('BİL_101.pdf');
  await tick();
  assert.match(h.context.created.url, /ask\.html#[0-9a-f-]{36}:B%C4%B0L_101\.pdf$/);
  h.context.pendingAsks.get(idOf(h.context))(true);
  assert.equal(await asked, true);
  assert.deepEqual(h.removed, [7]);
  assert.equal(h.listeners.size, 0);

  // Closing the window keeps the download in the browser.
  h = harness(false);
  asked = h.context.askUser('a.pdf');
  await tick();
  for (const f of h.listeners) f(7);
  assert.equal(await asked, false);

  // No window API (Safari): behaves as before and hands over.
  h = harness(true);
  assert.equal(await h.context.askUser('a.pdf'), true);
  console.log('ask before intercept: ok');
})().catch((e) => { console.error(e); process.exit(1); });
