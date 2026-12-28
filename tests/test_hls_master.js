const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// The real background.js in a VM; browser APIs this test does not use are inert.
const source = fs.readFileSync(path.join(__dirname, '..', 'Extension', 'background.js'), 'utf8');
const BASE = 'https://cdn.test/a/b/';
const MASTER = ['#EXTM3U', '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="g",LANGUAGE="jpn",URI="audio/index.m3u8"',
  '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",URI="sub/index.m3u8"',
  '#EXT-X-STREAM-INF:BANDWIDTH=9,RESOLUTION=1920x1080,AUDIO="g"', 'x1080p/index.m3u8',
  '#EXT-X-STREAM-INF:BANDWIDTH=5,RESOLUTION=1280x720,AUDIO="g"', `${BASE}x720p/index.m3u8`, ''].join('\r\n');
const PLAIN = '#EXTM3U\n#EXTINF:4,\n1.ts\n#EXT-X-ENDLIST\n';
const settle = () => new Promise((resolve) => setTimeout(resolve, 30));

function extension(pageAnswers) {
  const session = {}, listeners = [], webRequests = [], updated = [], fetched = [];
  const inert = new Proxy(function inert() {}, { get: (_, key) => (key === 'then' ? undefined : inert), apply: () => undefined });
  const withInert = (target) => new Proxy(target, { get: (obj, key) => (key in obj ? obj[key] : key === 'then' ? undefined : inert) });
  const store = (obj) => ({ get: async (key) => ({ [key]: obj[key] }), set: async (patch) => { Object.assign(obj, patch); },
    remove: async (key) => { delete obj[key]; } });
  const answer = (url) => (url === `${BASE}master.m3u8` ? MASTER : PLAIN);
  const chrome = withInert({
    runtime: withInert({ id: 'test', getURL: (p) => `chrome-extension://test/${p}`, onMessage: { addListener: (fn) => { listeners.push(fn); } } }),
    storage: withInert({ local: store({}), session: store(session) }),
    tabs: withInert({ query: async () => [], onUpdated: { addListener: (fn) => { updated.push(fn); } },
      sendMessage: async (_tab, msg) => (msg.type === 'readPlaylist' && pageAnswers ? answer(msg.url) : '') }),
    webRequest: withInert({ onHeadersReceived: { addListener: (fn) => { webRequests.push(fn); } } }),
  });
  const ctx = { chrome, navigator: { userAgent: 'test' }, crypto: { randomUUID: () => '1' }, URL, AbortSignal, atob, console,
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval: () => {},
    fetch: async (url) => { fetched.push(url); return { ok: true, json: async () => ({}), text: async () => answer(url) }; } };
  vm.createContext(ctx);
  vm.runInContext(source, ctx);
  return { ctx, session, fetched, updated,
    seen: (name) => webRequests[0]({ tabId: 7, statusCode: 200, url: BASE + name, frameId: 3,
      responseHeaders: [{ name: 'content-type', value: 'application/vnd.apple.mpegurl' }] }),
    shown: () => new Promise((resolve) => { listeners[0]({ type: 'getMedia', tabId: 7 }, {}, resolve); }) };
}
const names = (list) => Array.from(list, (m) => m.url.slice(BASE.length)).sort();

(async () => {
  for (const pageAnswers of [true, false]) {   // read through the page's frame, or directly when the page cannot
    const env = extension(pageAnswers);
    for (const name of ['x1080p/index.m3u8', 'master.m3u8', 'audio/index.m3u8', 'x720p/index.m3u8', 'other/index.m3u8']) {
      env.seen(name);
      await settle();
    }
    const shown = await env.shown();
    assert.deepEqual(names(shown), ['master.m3u8', 'other/index.m3u8']);
    assert.deepEqual(Array.from(shown, (m) => Boolean(m.master)), [true, false]);   // marked, and first
    assert.equal(shown.find((m) => m.url.endsWith('master.m3u8')).height, 1080);
    assert.equal((await env.ctx.readMedia(7)).length, 5);   // the season queue still sees every list
    assert.equal(env.fetched.some((u) => u.startsWith(BASE)), !pageAnswers);
    env.updated.forEach((fn) => fn(7, { status: 'loading', url: 'https://site.test/next' }));
    await settle();
    assert.deepEqual(names(await env.shown()), []);
    assert.equal(env.session['masters:7'], undefined);
  }
  const { ctx } = extension(true);
  assert.equal(ctx.parseMaster(PLAIN, BASE + 'a.m3u8'), null);
  assert.equal(ctx.parseMaster('<html>', BASE + 'a.m3u8'), null);
  const popup = fs.readFileSync(path.join(__dirname, '..', 'Extension', 'popup.js'), 'utf8');
  const from = popup.indexOf('function sourceTail('), to = popup.indexOf('function buildMediaCard(', from);
  assert(from >= 0 && to > from);
  const tail = vm.runInNewContext(`${popup.slice(from, to)}; sourceTail`, { URL });
  assert.equal(tail(`${BASE}x1080p/index.m3u8?token=1`), 'x1080p/index.m3u8');
  assert.equal(tail('not an address'), '');
  console.log('HLS main playlist: silent quality lists and sound lists are folded into the main playlist.');
})().catch((error) => { console.error(error); process.exit(1); });
