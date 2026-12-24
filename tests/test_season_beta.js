const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Runs the real season-content.js against a fake page: the Beta button is found by its visible label only.
const source = fs.readFileSync(path.join(__dirname, '..', 'Extension', 'season-content.js'), 'utf8');
const node = () => ({ style: {}, textContent: '', classList: { contains: () => false }, setAttribute() {},
  addEventListener() {}, append() {}, appendChild() {}, attachShadow() { return { append() {} }; } });
function button(dataId, label, state = {}) {
  const b = { dataId, label, clicks: 0, textContent: label, classList: { contains: c => c === 'active' && !!state.active },
    getAttribute: name => (name in state && name !== 'active' ? String(state[name]) : null), click() { b.clicks += 1; } };
  return b;
}
function harness(buttons) {
  const listeners = [];
  const win = {}; win.top = win;
  const iframe = { src: 'https://player.test/embed?server=1&lang=tr' };
  const doc = {
    title: 'Test', documentElement: { appendChild() {} }, createElement: node,
    querySelectorAll: selector => (selector === 'button#sourceSet[data-id]' ? buttons : []),
    querySelector: selector => {
      if (selector === '#video_iframe') return iframe;
      const m = selector.match(/data-id="([^"]+)"/);
      return m ? buttons.find(b => b.dataId === m[1]) || null : null;
    },
  };
  const chrome = { runtime: { getURL: () => 'chrome-extension://x/', lastError: undefined,
    onMessage: { addListener: fn => listeners.push(fn) }, sendMessage: (msg, cb) => cb && cb(null) } };
  const context = { window: win, location: { hostname: 'anizium.co', pathname: '/watch/1', href: 'https://anizium.co/watch/1?season=4&episode=1' },
    document: doc, chrome, URL, setInterval: () => 0 };
  vm.createContext(context);
  vm.runInContext(source, context);
  // Replies are built inside the VM realm; a JSON round trip gives plain objects so deepStrictEqual compares values only.
  return { send: msg => new Promise(resolve => { listeners[0](msg, {}, reply => resolve(JSON.parse(JSON.stringify(reply)))); }) };
}

async function main() {
  // Beta is reported active only when its own label button carries an active marker.
  let h = harness([button('alfa_player_v1', 'Kaynak 2'), button('alfa_player_7_v1', 'Beta')]);
  assert.equal((await h.send({ type: 'seasonSnapshot' })).betaActive, false);
  h = harness([button('alfa_player_v1', 'Kaynak 2'), button('alfa_player_7_v1', 'Beta', { 'aria-pressed': 'true' })]);
  const snapshot = await h.send({ type: 'seasonSnapshot' });
  assert.equal(snapshot.betaActive, true);
  assert.equal(snapshot.playerServer, 1);

  // Selection clicks the labelled Beta button, never a server-number button.
  const beta = button('alfa_player_7_v1', 'Beta'), kaynak2 = button('alfa_player_v1', 'Kaynak 2');
  h = harness([kaynak2, beta]);
  assert.deepEqual(await h.send({ type: 'seasonSelectSource', server: 'beta' }), { ok: true });
  assert.equal(beta.clicks, 1);
  assert.equal(kaynak2.clicks, 0);

  // No Beta label: an honest refusal, and no button is clicked.
  const kaynak1 = button('alfa_player_2_v1', 'Kaynak 1'), other = button('alfa_player_v1', 'Kaynak 2');
  h = harness([kaynak1, other]);
  assert.deepEqual(await h.send({ type: 'seasonSelectSource', server: 'beta' }), { ok: false });
  assert.equal(kaynak1.clicks + other.clicks, 0);
  assert.equal((await h.send({ type: 'seasonSnapshot' })).betaActive, false);

  // A lookalike label is not Beta; server 2 keeps its own button.
  const betamax = button('alfa_player_8_v1', 'Betamax');
  h = harness([betamax, other]);
  assert.deepEqual(await h.send({ type: 'seasonSelectSource', server: 'beta' }), { ok: false });
  assert.deepEqual(await h.send({ type: 'seasonSelectSource', server: 2 }), { ok: true });
  assert.equal(other.clicks, 1);
  assert.equal(betamax.clicks, 0);

  // Server 1 is still selected by its known id, untouched by the Beta path.
  const first = button('alfa_player_2_v1', 'Kaynak 1'), second = button('alfa_player_v1', 'Kaynak 2'), labelled = button('alfa_player_7_v1', 'Beta');
  h = harness([first, second, labelled]);
  assert.deepEqual(await h.send({ type: 'seasonSelectSource', server: 1 }), { ok: true });
  assert.equal(first.clicks, 1);
  assert.equal(second.clicks + labelled.clicks, 0);
  console.log('Season content: Beta found by label only, active marker verified, honest refusal without a label, server ids unchanged.');
}
main().catch(e => { console.error(e); process.exitCode = 1; });
