const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(require('node:path').join(__dirname, '..', 'Extension', 'background.js'), 'utf8');
const start = source.indexOf('function namingFor(');
const end = source.indexOf('async function rememberDownload(', start);
assert(start >= 0 && end > start);
const context = { URL, extOf: (value) => value.match(/\.([a-z0-9]+)$/i)?.[1] || '',
  guessName: () => 'video' };
vm.createContext(context);
vm.runInContext(source.slice(start, end), context);

const rule = { 'example.com': { name: '{host}-{title}', subdir: 'Videos/../2026' } };
const result = context.namingFor('https://cdn.example.com/a.mp4', 'https://example.com/watch', 'A.mp4', 'file', rule);
assert.equal(result.filename, 'example.com-A.mp4');
assert.equal(result.subdir, 'Videos/2026');
assert.equal(context.namingFor('https://other.test/a.mp4', '', '', 'file', rule).filename, undefined);
assert.equal(context.namingFor('https://example.com/a.mp4', '', 'A.mp4', 'video',
  { 'example.com': { videoMaxHeight: -1 } }).filename, undefined);

const videoStart = source.indexOf('function instagramVideoSource(');
const videoEnd = source.indexOf('async function sendToApp(', videoStart);
assert(videoStart >= 0 && videoEnd > videoStart);
vm.runInContext(source.slice(videoStart, videoEnd), context);
const rangeUrl = 'https://instagram.fesb5-1.fna.fbcdn.net/video.mp4?oh=signed&bytestart=10&byteend=20';
assert.equal(context.instagramVideoSource(rangeUrl, 'https://www.instagram.com/reel/ABC123/'),
  'https://www.instagram.com/reel/ABC123/');
assert.equal(context.instagramVideoSource(rangeUrl),
  'https://instagram.fesb5-1.fna.fbcdn.net/video.mp4?oh=signed');
assert.equal(context.instagramVideoSource('https://example.com/video.mp4?bytestart=10'),
  'https://example.com/video.mp4?bytestart=10');
const efg = (tag) => encodeURIComponent(Buffer.from(JSON.stringify({ vencode_tag: tag, xpv_asset_id: 42, bitrate: 900 })).toString('base64'));
context.atob = atob;
assert.deepEqual({ ...context.instagramTrack('https://x.fbcdn.net/v.mp4?efg=' + efg('dash_ln_heaac_vbr3_audio')) },
  { asset: '42', audio: true, bitrate: 900 });
assert.equal(context.instagramTrack('https://x.fbcdn.net/v.mp4?efg=' + efg('dash_r2evevp9_q90')).audio, false);
assert.equal(context.instagramTrack('https://x.fbcdn.net/v.mp4'), null);
assert.equal(context.instagramTrack('https://example.com/v.mp4?efg=' + efg('audio')), null);

const ignoredHosts = source.match(/^const IGNORED_HOSTS = .*;$/m)?.[0];
assert(ignoredHosts);
vm.runInContext(ignoredHosts, context);
assert.equal(vm.runInContext('IGNORED_HOSTS.test("scontent.cdninstagram.com")', context), false);
assert.equal(vm.runInContext('IGNORED_HOSTS.test("video.fbcdn.net")', context), false);

const content = fs.readFileSync(require('node:path').join(__dirname, '..', 'Extension', 'content.js'), 'utf8');
const pageStart = content.indexOf('function siteVideoPage(');
const pageEnd = content.indexOf('function scanMedia(', pageStart);
assert(pageStart >= 0 && pageEnd > pageStart);
const pageContext = { URL, location: { hostname: 'www.instagram.com', pathname: '/reels/ABC/',
  href: 'https://www.instagram.com/reels/ABC/' } };
vm.createContext(pageContext);
vm.runInContext(content.slice(pageStart, pageEnd), pageContext);
assert.equal(pageContext.siteVideoPage(), true);
pageContext.location = { hostname: 'www.instagram.com', pathname: '/', href: 'https://www.instagram.com/' };
const article = { querySelector: () => ({ href: 'https://www.instagram.com/p/POST/' }) };
assert.equal(pageContext.instagramVideoPage({ closest: (selector) => selector === 'article' ? article : null }),
  'https://www.instagram.com/p/POST/');

const popup = fs.readFileSync(require('node:path').join(__dirname, '..', 'Extension', 'popup.js'), 'utf8');
const kindStart = popup.indexOf('function mediaKind(');
const kindEnd = popup.indexOf('function siteHost(', kindStart);
assert(kindStart >= 0 && kindEnd > kindStart);
vm.runInContext(popup.slice(kindStart, kindEnd), context);
assert.equal(context.mediaKind({ kind: 'hls', url: 'https://example.com/list' }), 'video');
assert.equal(context.mediaKind({ kind: 'media', type: 'video/mp4', url: 'https://example.com/stream' }), 'video');
assert.equal(context.mediaKind({ kind: 'media', url: 'https://example.com/movie.mp4?token=1' }), 'video');
assert.equal(context.mediaKind({ kind: 'subtitle', url: 'https://example.com/caption.vtt' }), 'file');

const browserStart = popup.indexOf('function browserWorkerEligible(');
const browserEnd = popup.indexOf('function showDetails(', browserStart);
assert(browserStart >= 0 && browserEnd > browserStart);
vm.runInContext(popup.slice(browserStart, browserEnd), context);
assert.equal(context.browserWorkerEligible({ kind: 'media', url: rangeUrl }), false);
assert.equal(context.browserWorkerEligible({ kind: 'media', url: 'https://example.com/video.mp4' }), true);

const worker = fs.readFileSync(require('node:path').join(__dirname, '..', 'Extension', 'browser-download-worker.js'), 'utf8');
const files = new Map([
  ['https://example.com/master.m3u8', '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080\nhigh.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=1280x720\nlow.m3u8'],
  ['https://example.com/low.m3u8', '#EXTM3U\n#EXTINF:1,\na.ts\n#EXTINF:1,\nb.ts\n#EXT-X-ENDLIST'],
  ['https://example.com/a.ts', Uint8Array.from([1, 2])],
  ['https://example.com/b.ts', Uint8Array.from([3])],
]);
const workerContext = { URL, Uint8Array, importScripts() {}, postMessage() {}, self: {},
  fetch: async (url) => {
    const value = files.get(url);
    assert.notEqual(value, undefined, url);
    return { ok: true, text: async () => value,
      arrayBuffer: async () => value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength) };
  } };
vm.createContext(workerContext);
vm.runInContext(worker, workerContext);
workerContext.hlsInput('https://example.com/master.m3u8', 720).then((input) => {
  assert.equal(input.extension, 'ts');
  assert.deepEqual(Array.from(input.bytes), [1, 2, 3]);
  console.log('Browser feature checks passed');
}).catch((error) => { console.error(error); process.exitCode = 1; });
