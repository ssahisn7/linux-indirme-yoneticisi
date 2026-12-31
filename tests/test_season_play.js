const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = (f) => fs.readFileSync(path.join(__dirname, '..', 'Extension', f), 'utf8');
const content = read('content.js');

function menuNames() {
  for (const [name, found] of [['Kalite', true], ['Kalite tercihi', true], ['Quality', true], ['Quality preference', true], ['Ses', false], ['Kalite kontrol', false]]) {
    let clicks = 0;
    const row = { textContent: name, getAttribute: () => null, closest: () => ({ click: () => { clicks += 1; } }) };
    const ctx = { document: { querySelector: () => ({}), querySelectorAll: () => [row] } };
    vm.runInNewContext(content.slice(content.indexOf('function seasonQuality('), content.indexOf('let seasonVideo')), ctx);
    const result = ctx.seasonQuality(0);
    assert.equal(result.ok, found, name);
    assert.equal(clicks, found ? 1 : 0, name);
  }
}

function player(hostname, { top = false, played = 0, paused = true } = {}) {
  const video = { paused, muted: false, played: { length: played }, calls: [], play() { this.calls.push('play'); this.paused = false; this.played.length = 1; return Promise.resolve(); },
    pause() { this.calls.push('pause'); this.paused = true; } };
  const window = {}; window.top = top ? window : {};
  const ctx = { window, location: { hostname }, document: { querySelector: () => video }, Promise };
  vm.runInNewContext(content.slice(content.indexOf('let seasonVideo'), content.indexOf('// Site grabber:')), ctx);
  return { video, set: ctx.seasonPlay };
}

function startsOnlyUnplayedPlayer() {
  let p = player('x.anizium.co');
  p.set(true); p.set(true);
  assert.deepEqual(p.video.calls, ['play']);
  assert.equal(p.video.muted, true);
  p.set(false);
  assert.deepEqual(p.video.calls, ['play', 'pause']);
  assert.equal(p.video.muted, false);
  p.set(true);
  assert.equal(p.video.calls.length, 2);

  p = player('x.anizium.co');
  p.set(true); p.video.muted = false; p.set(false);
  assert.deepEqual(p.video.calls, ['play']);

  for (const other of [player('x.anizium.co', { played: 1 }), player('x.anizium.co', { paused: false }), player('ads.test'),
    player('x.anizium.co.evil.test'), player('x.anizium.co', { top: true })]) {
    other.set(true); other.set(false);
    assert.deepEqual(other.video.calls, []);
  }
}

async function driver() {
  const background = read('background.js');
  const url = 'https://anizium.co/watch/1?season=1&episode=2';
  const sent = [];
  let media = [];
  const ctx = { URL, AbortSignal, console, navigator: { userAgent: 'test' }, seasonClient: async () => 'c', clearMedia: async () => {}, startProgress() {},
    readMedia: async () => media, cookiesFor: async () => ({ header: '', list: [] }), seasonTabURL: (u) => u,
    bridgeJSON: async (p) => (p.startsWith('/seasons/next') ? { next: { id: 'j', token: 't', season: 1, episode: 2, language: 'tur', height: 0, stage: 'direct', exactHeight: 0, url } } : { ok: true }),
    api: { storage: { local: { get: async (k) => (k === 'seasonTab' ? { seasonTab: 7 } : {}), set: async () => {} } },
      tabs: { get: async () => ({ id: 7, status: 'complete', url }), sendMessage: async (_id, msg) => {
        if (msg.type === 'seasonSnapshot') return { url, episodes: [url], playerServer: 1, playerLanguage: 'tr' };
        if (msg.type === 'seasonQuality') return { ok: true, height: 2160, available: [2160], ready: true };
        sent.push(msg);
        throw Error('no receiver');
      } } } };
  vm.runInNewContext(background.slice(background.indexOf('function isSeasonPage('), background.indexOf('let seasonClientPromise'))
    + background.slice(background.indexOf('async function driveSeason('), background.indexOf('// ---------- Anizium lookup')), ctx);
  const starts = () => JSON.stringify(sent.splice(0).map((m) => [m.type, m.start]));
  assert.equal((await ctx.driveSeason()).ok, false);
  assert.equal(starts(), '[["seasonPlay",true]]');
  media = [{ url: 'https://cdn.test/2160p.mp4', kind: 'media', type: 'video/mp4', frameId: 3 }];
  assert.equal((await ctx.driveSeason()).ok, false);
  assert.equal(starts(), '[["seasonPlay",true]]');
  media.push({ url: 'https://cdn.test/file.vtt', kind: 'subtitle', language: 'tr', frameId: 3 });
  assert.equal((await ctx.driveSeason()).ok, true);
  assert.equal(starts(), '[["seasonPlay",false]]');
}

menuNames();
startsOnlyUnplayedPlayer();
driver().then(() => console.log('Season play: new quality menu name, silent start of an unplayed player, pause after capture.'),
  (e) => { console.error(e); process.exitCode = 1; });
