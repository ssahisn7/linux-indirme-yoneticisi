const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'Extension', 'season-content.js'), 'utf8');

async function open(pathname, animeFeatures) {
  const attached = new Set(), timers = [], sent = [];
  const node = () => { const n = { style: {}, setAttribute() {}, addEventListener() {}, append() {}, attachShadow: () => ({ append() {} }),
    remove() { attached.delete(n); }, get isConnected() { return attached.has(n); } }; return n; };
  const window = {}; window.top = window;
  const location = { hostname: 'anizium.co', pathname, href: 'https://anizium.co' + pathname };
  const chrome = { runtime: { getURL: () => 'chrome-extension://x/', onMessage: { addListener() {} },
    sendMessage: (msg, cb) => { sent.push(msg.type); cb(null); } },
    storage: { local: { get: async () => ({ animeFeatures }) }, onChanged: { addListener() {} } } };
  vm.runInNewContext(source, { window, location, chrome, URL, setInterval: fn => timers.push(fn),
    document: { title: 'Test', createElement: node, documentElement: { appendChild: n => attached.add(n) } } });
  await new Promise(setImmediate);
  return { sent, shown: () => attached.size, go: p => { location.pathname = p; timers.forEach(fn => fn()); } };
}

(async () => {
  const page = await open('/anime/682325073', true);
  assert.equal(page.shown(), 0);
  page.go('/anime/682325073');
  assert.deepEqual(page.sent, []);
  page.go('/watch/682325073');
  assert.equal(page.shown(), 1);
  assert.deepEqual(page.sent, ['seasonPulse']);
  page.go('/');
  assert.equal(page.shown(), 0);

  assert.equal((await open('/watch/1', true)).shown(), 1);
  const off = await open('/', false);
  off.go('/watch/1');
  assert.equal(off.shown(), 0);
  console.log('Season panel: follows in-page navigation, hidden off watch pages and while the setting is off.');
})().catch(e => { console.error(e); process.exitCode = 1; });
