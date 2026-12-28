const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../Extension/content.js'), 'utf8');
const panel = source.slice(source.indexOf('  function episodeFilename('), source.indexOf('  installPagePanel();'));
assert(panel.includes('function installPagePanel()'));
const href = 'https://anizium.co/watch/392491316?season=1&episode=1';
const title = 'Food Wars! Shokugeki no Soma 1. Sezon 1. Bölüm İzle - Anizium';
const media = [
  { key: 'v', url: 'https://cdn.test/video.mp4', name: '2160p.mp4', kind: 'media', type: 'video/mp4' },
  { key: 's', url: 'https://cdn.test/file.vtt', name: 'file.vtt', kind: 'subtitle' },
];
function setup({ previous = false, offline = false } = {}) {
  const elements = [], requests = [];
  function element(tag) {
    const e = { tag, children: [], listeners: {}, isConnected: true,
      append(...items) { this.children.push(...items); }, appendChild(item) { this.children.push(item); },
      setAttribute() {}, addEventListener(type, fn) { this.listeners[type] = fn; },
      attachShadow(options) { assert.equal(options.mode, 'open'); return element('shadow'); }, style: {} };
    elements.push(e);
    return e;
  }
  const win = {}; win.top = win;
  const context = { URL, window: win, location: new URL(href), document: { title, createElement: element, documentElement: element('html') },
    setInterval() { return 1; }, clearInterval() {},
    send: async (msg) => {
      requests.push(msg);
      if (msg.type === 'getMedia') return media;
      if (msg.type === 'downloads') return [{ id: 'old', name: 'episode', state: 'completed', total: 100, received: 100 }];
      if (msg.type === 'history') return previous ? [{ id: 'old', url: media[0].url, name: 'Food Wars! Shokugeki no Soma - S01E01', state: 'completed' }] : [];
      if (msg.type === 'download') return offline ? { ok: false, error: 'offline' } : { ok: true, id: 'new' };
    } };
  vm.createContext(context); vm.runInContext(panel, context);
  return { context, elements, requests };
}
const tick = () => new Promise((resolve) => setImmediate(resolve));
async function main() {
  const { context: c } = setup();
  assert.equal(c.episodeFilename(title, href, media[0]), 'Food Wars! Shokugeki no Soma - S01E01');
  assert.equal(c.episodeFilename('Anizium - Türkçe Dublaj & 4K İzleme Platformu', href, media[0]), '');   // title not loaded yet
  assert.equal(c.episodeFilename(title, href.replace('episode=1', 'episode=26'), media[1]), 'Food Wars! Shokugeki no Soma - S01E26.vtt');
  assert.equal(c.episodeFilename(title, 'https://anizium.co/watch/?season=x&episode=1', media[0]), '');
  assert.equal(c.episodeFilename('A/B: C 1. Sezon', href, media[0]), 'A B  C - S01E01');
  assert.equal(c.episodeFilename(title, href, { kind: 'subtitle', url: 'https://cdn.test/unknown' }), '');
  const movie = 'https://anizium.co/watch/123';   // anime films have no season/episode in the address
  assert.equal(c.episodeFilename('Suzume Film İzle - Anizium', movie, media[0]), 'Suzume');
  assert.equal(c.episodeFilename('Suzume İzle - Anizium', movie, media[1]), 'Suzume.vtt');
  assert.equal(c.episodeFilename('Suzume - Anizium', movie, media[0]), 'Suzume');
  assert.equal(c.episodeFilename('Suzume', 'https://anizium.co/watch/123?season=1', media[0]), '');
  // Address without season/episode: the site's own heading ("<name> S1 B12") still marks a series episode.
  const dm = 'Is It Wrong to Try to Pick Up Girls in a Dungeon';
  assert.equal(c.episodeFilename(dm, movie, media[0], 'IS IT WRONG TO TRY TO PİCK UP .. S1 B12'), `${dm} - S01E12`);
  assert.equal(c.episodeFilename(`${dm} 1. Sezon 12. Bölüm İzle - Anizium`, movie, media[1]), `${dm} - S01E12.vtt`);
  assert.equal(c.episodeFilename('IS IT WRONG .. S1 B12', movie, media[0], 'IS IT WRONG .. S1 B12'), 'IS IT WRONG .. - S01E12');
  assert.equal(c.episodeFilename('Suzume', movie, media[0], 'Suzume'), 'Suzume');   // films keep the bare name
  assert.equal(c.episodeFilename(dm, href, media[0], 'X S3 B7'), `${dm} - S01E01`);   // the address wins when present
  // The panel renames a row when the address changes, unless the user already typed a name.
  const moved = setup(); moved.context.location = new URL(movie); moved.context.installPagePanel(); await tick();
  const inputs = () => moved.elements.filter((e) => e.tag === 'input');
  assert.equal(inputs()[0].value, 'Food Wars! Shokugeki no Soma - S01E01');   // from the page title
  inputs()[1].value = 'kendi adim';
  moved.context.location = new URL(href.replace('episode=1', 'episode=12'));
  moved.elements.find((e) => e.textContent === 'Yakalanan medyayı yenile').listeners.click({ isTrusted: true }); await tick();
  assert.equal(inputs()[0].value, 'Food Wars! Shokugeki no Soma - S01E12');
  assert.equal(inputs()[1].value, 'kendi adim');
  const test = setup(); test.context.installPagePanel(); await tick();
  const video = test.elements.find((e) => e.textContent === 'Videoyu indir');
  const subtitle = test.elements.find((e) => e.textContent === 'Altyazıyı indir');
  assert(video && subtitle);
  await video.listeners.click({ isTrusted: false });
  assert.equal(test.requests.filter((r) => r.type === 'download').length, 0);
  await video.listeners.click({ isTrusted: true });
  await video.listeners.click({ isTrusted: true });
  await subtitle.listeners.click({ isTrusted: true });
  const sent = test.requests.filter((r) => r.type === 'download');
  assert.equal(sent.length, 2);
  assert.equal(sent[0].kind, 'video'); assert.equal(sent[0].videoMaxHeight, 0);
  assert.equal(sent[1].kind, 'file'); assert(sent[1].filenameOverride.endsWith('S01E01.vtt'));
  const offline = setup({ offline: true }); offline.context.installPagePanel(); await tick();
  const retry = offline.elements.find((e) => e.textContent === 'Videoyu indir');
  await retry.listeners.click({ isTrusted: true });
  assert.equal(retry.disabled, false);
  assert(offline.elements.some((e) => e.textContent?.includes('Gönderilemedi: offline')));
  const previous = setup({ previous: true }); previous.context.installPagePanel(); await tick();
  assert(previous.elements.find((e) => e.textContent === 'Videoyu indir').disabled);
  assert(previous.elements.some((e) => e.textContent?.includes('completed — 100%')));
  const iframe = setup(); iframe.context.window.top = {}; iframe.context.installPagePanel();
  assert(!iframe.elements.some((e) => e.tag === 'aside'));
  const other = setup(); other.context.location = new URL('https://other.test/watch'); other.context.installPagePanel();
  assert(!other.elements.some((e) => e.tag === 'aside'));

  const background = fs.readFileSync(path.join(__dirname, '../Extension/background.js'), 'utf8');
  let listener;
  const bg = { api: { runtime: { onMessage: { addListener(fn) { listener = fn; } } } }, visibleMedia: async (id) => id };
  vm.createContext(bg); vm.runInContext(background.slice(background.lastIndexOf('api.runtime.onMessage.addListener(')), bg);
  assert.equal(await new Promise((resolve) => listener({ type: 'getMedia', tabId: 999 }, { tab: { id: 7 } }, resolve)), 7);
  assert.equal(await new Promise((resolve) => listener({ type: 'getMedia', tabId: 999 }, {}, resolve)), 999);
  console.log('Page panel checks passed');
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
