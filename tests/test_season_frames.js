const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Runs the real background.js in a VM. Browser APIs the tests do not use are inert, so the file's own
// top-level registration code runs unchanged.
const source = fs.readFileSync(path.join(__dirname, '..', 'Extension', 'background.js'), 'utf8');
const SEASON_URL = 'https://anizium.co/watch/1?season=4&episode=1';
const TASK = { id: 'job', token: 'token', season: 4, episode: 1, language: 'tur', height: 0, stage: 'direct', exactHeight: 0, attempt: '', url: SEASON_URL };
const NO_CONNECTION = () => { throw Error('Could not establish connection. Receiving end does not exist.'); };
const flush = () => new Promise((resolve) => setImmediate(resolve));

const inert = new Proxy(function inert() {}, { get: (_, key) => (key === 'then' ? undefined : inert), apply: () => undefined });
const withInert = (target) => new Proxy(target, { get: (obj, key) => (key in obj ? obj[key] : key === 'then' ? undefined : inert) });

function extension() {
  const local = {}, session = {}, sent = [], fetched = [], listeners = [], webRequests = [];
  const env = { local, session, sent, fetched, state: { reply: NO_CONNECTION, playerLanguage: 'tr', downloads: [], task: TASK, page: { playerServer: 1, betaActive: false } } };
  const store = (obj) => ({
    get: async (key) => ({ [key]: obj[key] }),
    set: async (patch) => { Object.assign(obj, patch); },
    remove: async (key) => { delete obj[key]; },
  });
  const tab = { id: 7, status: 'complete', url: SEASON_URL };
  const chrome = withInert({
    runtime: withInert({ id: 'test', getURL: (p) => `chrome-extension://test/${p}`,
      onMessage: { addListener: (fn) => { listeners.push(fn); } } }),
    storage: withInert({ local: store(local), session: store(session) }),
    tabs: withInert({
      get: async (id) => { if (id !== tab.id) throw Error('closed'); return tab; },
      query: async () => [],
      sendMessage: async (tabId, msg, opts) => {
        env.sent.push({ msg, frameId: opts?.frameId });
        if (msg.type === 'seasonSnapshot') return { url: SEASON_URL, episodes: [SEASON_URL], playerLanguage: env.state.playerLanguage, playerServer: env.state.page.playerServer, betaActive: env.state.page.betaActive };
        return env.state.reply(opts?.frameId, msg);
      },
    }),
    webRequest: withInert({ onHeadersReceived: { addListener: (fn) => { webRequests.push(fn); } } }),
    cookies: { getAll: async () => [] },
  });
  const ctx = { chrome, navigator: { userAgent: 'test' }, crypto: { randomUUID: () => '11111111-1111-4111-8111-111111111111' },
    URL, AbortSignal, atob, console, setTimeout, clearTimeout, setInterval: () => 0, clearInterval: () => {},
    fetch: async (url, init) => {
      const { pathname } = new URL(url);
      fetched.push({ pathname, body: init?.body ? JSON.parse(init.body) : null });
      if (pathname === '/downloads') return { ok: true, json: async () => ({ items: env.state.downloads }) };
      if (pathname === '/seasons/next') return { ok: true, json: async () => ({ ok: true, next: env.state.task }) };
      return { ok: true, json: async () => ({ ok: true }) };
    } };
  vm.createContext(ctx);
  vm.runInContext(source, ctx);
  env.ctx = ctx;
  env.pageMedia = (frameId, items) => new Promise((resolve) => {
    listeners[0]({ type: 'pageMedia', items }, { tab: { id: 7 }, frameId }, resolve);
  });
  env.networkMedia = (frameId, url, size) => {
    webRequests[0]({ tabId: 7, statusCode: 200, url, frameId,
      responseHeaders: [{ name: 'content-type', value: 'video/mp4' }, { name: 'content-length', value: String(size) }] });
  };
  env.tick = () => vm.runInContext('seasonTick()', ctx);
  local.seasonTab = 7;
  return env;
}

const quality = (height, available = [1080, 2160], extra = {}) => ({ ok: true, height, available, ready: true, ...extra });
const mediaItem = (url, frameId, extra = {}) => ({ url, kind: 'media', type: 'video/mp4', size: 123456789, frameId, ...extra });
const subtitle = (language = 'tr') => ({ url: 'https://cdn.test/file.vtt', kind: 'subtitle', language, frameId: 42 });
const captures = (env) => env.fetched.filter((f) => f.pathname === '/seasons/capture');
const qualityCalls = (env) => env.sent.filter((s) => s.msg.type === 'seasonQuality');

async function frameOwnership() {
  const env = extension();
  const url = 'https://cdn.test/2160p.mp4';
  await env.pageMedia(4, [{ url, kind: 'media', type: 'video/mp4', height: 2160 }]);
  assert.equal(env.session['media:7'][0].frameId, 4);
  // The same media is reported again by the new player frame, with the same height and size.
  await env.pageMedia(9, [{ url, kind: 'media', type: 'video/mp4', height: 2160 }]);
  assert.equal(env.session['media:7'].length, 1);
  assert.equal(env.session['media:7'][0].frameId, 9);
  // Network metadata from the old frame must not take the DOM owner back, even when it is larger.
  env.networkMedia(4, url, 900000000);
  await flush();
  assert.equal(env.session['media:7'][0].size, 900000000);
  assert.equal(env.session['media:7'][0].frameId, 9);
  env.networkMedia(4, url, 900000000);
  await flush();
  assert.equal(env.session['media:7'][0].frameId, 9);
  // Without a DOM owner, network metadata keeps the latest frame as before.
  const other = 'https://cdn.test/1080p.mp4';
  env.networkMedia(4, other, 500000000);
  await flush();
  env.networkMedia(6, other, 500000000);
  await flush();
  assert.equal(env.session['media:7'].find((m) => m.url === other).frameId, 6);
}

async function downloadsList() {
  const env = extension();
  env.state.downloads = [{ id: 'd1', state: 'downloading' }];
  env.local.history = [{ id: 'd1', state: 'queued' }];
  const items = await vm.runInContext('getDownloads()', env.ctx);
  assert.deepEqual(items, [{ id: 'd1', state: 'downloading' }]);
  assert.equal(env.local.history[0].state, 'downloading');
}

async function vanishedFrameStillCaptures() {
  const env = extension();
  env.session['media:7'] = [mediaItem('https://cdn.test/2160p.mp4', 11), mediaItem('https://cdn.test/2160p-live.mp4', 42), subtitle()];
  env.state.reply = (frameId) => (frameId === 11 ? NO_CONNECTION() : quality(2160));
  const result = await env.tick();
  assert.equal(result.ok, true);
  assert.deepEqual(qualityCalls(env).map((s) => s.frameId), [11, 42]);
  assert.equal(captures(env).length, 1);
  assert.equal(captures(env)[0].body.selectedHeight, 2160);
}

async function unresponsiveFramesRefuse() {
  const env = extension();
  env.session['media:7'] = [mediaItem('https://cdn.test/2160p.mp4', 11), subtitle()];
  const result = await env.tick();
  assert.equal(result.ok, false);
  assert.equal(captures(env).length, 0);
  // With no known player frame there is no broadcast to every frame of the tab.
  env.sent.length = 0;
  env.session['media:7'] = [mediaItem('https://cdn.test/2160p.mp4', undefined)];
  assert.equal((await env.tick()).ok, false);
  assert.equal(qualityCalls(env).length, 0);
  assert.equal(captures(env).length, 0);
}

async function unknownOrLowQualityRefuses() {
  const cases = [
    { reply: { ok: true, ready: true }, name: 'unknown quality' },
    { reply: quality(1080, [1080, 2160]), name: 'low quality below the highest available' },
    { reply: quality(2160, [1080, 2160]), cap: 1080, name: 'quality above the cap' },
  ];
  for (const { reply, cap, name } of cases) {
    const env = extension();
    env.session['media:7'] = [mediaItem('https://cdn.test/2160p.mp4', 42), mediaItem('https://cdn.test/1080p.mp4', 42), subtitle()];
    env.state.task = { ...TASK, height: cap || 0 };
    env.state.reply = () => reply;
    const result = await env.tick();
    assert.equal(result.ok, false, name);
    assert.equal(captures(env).length, 0, name);
  }
  // A capped request with a legitimately highest allowed quality still captures.
  const env = extension();
  env.session['media:7'] = [mediaItem('https://cdn.test/1080p.mp4', 42), subtitle()];
  env.state.task = { ...TASK, height: 1080 };
  env.state.reply = () => quality(1080, [1080, 2160]);
  assert.equal((await env.tick()).ok, true);
  assert.equal(captures(env)[0].body.selectedHeight, 1080);
}

async function wrongLanguageRefuses() {
  const env = extension();
  env.session['media:7'] = [mediaItem('https://cdn.test/2160p.mp4', 42), subtitle('en')];
  env.state.playerLanguage = 'en';
  env.state.reply = () => quality(2160);
  const result = await env.tick();
  assert.equal(result.ok, false);
  assert.equal(captures(env).length, 0);
}

async function menuOpeningWaits() {
  const env = extension();
  env.session['media:7'] = [mediaItem('https://cdn.test/2160p.mp4', 42), subtitle()];
  env.state.reply = () => ({ ok: true, ready: false });
  const result = await env.tick();
  assert.equal(result.ok, true);
  assert.equal(result.error, undefined);
  assert.equal(captures(env).length, 0);
}

// Switching to Beta drops the cached MP4/HLS of the previous source; only Beta's own media can then be captured.
async function betaDropsOldSourceMedia() {
  const env = extension();
  // The old HLS has a known 1080p height and is not avoided: kept in the cache, it would be captured instead of Beta.
  const oldMp4 = 'https://cdn.test/old-1080p.mp4', oldHls = 'https://cdn.test/old-1080p/master.m3u8', betaMp4 = 'https://cdn.test/beta-1080.mp4';
  env.session['media:7'] = [mediaItem(oldMp4, 42), mediaItem(oldHls, 42, { kind: 'hls' }), subtitle()];
  env.state.task = { ...TASK, stage: 'beta', height: 1080, exactHeight: 1080, attempt: 'b1', avoid: [oldMp4] };
  env.state.page = { playerServer: 2, betaActive: false };
  env.state.reply = (frameId, msg) => {
    if (msg.type !== 'seasonSelectSource') return quality(1080);
    env.state.page.betaActive = true;
    return { ok: true };
  };
  assert.equal((await env.tick()).ok, true);
  assert.equal(env.session['media:7'], undefined);
  assert.equal(env.sent.filter((s) => s.msg.type === 'seasonSelectSource' && s.msg.server === 'beta').length, 1);
  await env.pageMedia(42, [{ url: betaMp4, kind: 'media', type: 'video/mp4', height: 1080 }, subtitle()]);
  assert.equal((await env.tick()).ok, true);
  assert.equal(captures(env).length, 1);
  assert.equal(captures(env)[0].body.media.video.url, betaMp4);
  assert.equal(captures(env)[0].body.stage, 'beta');
  assert.equal(captures(env)[0].body.attempt, 'b1');
}

async function main() {
  await downloadsList();
  await frameOwnership();
  await vanishedFrameStillCaptures();
  await unresponsiveFramesRefuse();
  await unknownOrLowQualityRefuses();
  await wrongLanguageRefuses();
  await menuOpeningWaits();
  await betaDropsOldSourceMedia();
  console.log('Season frames: DOM owner refresh, network merge, getDownloads, stale frame recovery, quality refusals and the Beta source-change cache drop passed.');
}
main().catch((e) => { console.error(e); process.exitCode = 1; });
