const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = (name) => fs.readFileSync(path.join(__dirname, '..', 'Extension', name), 'utf8');

const background = read('background.js');
const context = { URL };
vm.createContext(context);
const from = background.indexOf('function withUrlHeight(');
const to = background.indexOf('async function addMedia(', from);
assert(from >= 0 && to > from);
vm.runInContext(background.slice(from, to), context);
const height = (url, extra = {}) => context.withUrlHeight({ url, kind: 'media', ...extra }).height;
assert.equal(height('https://cdn.test/a/x360p/7.1', { height: 720, width: 1280 }), 360);
assert.equal(height('https://cdn.test/a/x720p/7.1'), 720);
assert.equal(height('https://cdn.test/video.mp4', { height: 1080 }), 1080);
assert.equal(height('https://cdn.test/11080p/a.mp4'), undefined);
assert.equal(height('https://cdn.test/720p/a.vtt', { kind: 'subtitle' }), undefined);

const content = read('content.js');
const loop = content.indexOf("for (const el of document.querySelectorAll('video, audio, source'))");
const loopEnd = content.indexOf("document.querySelectorAll('track')", loop);
assert(loop >= 0 && loopEnd > loop);
const video = { tagName: 'VIDEO', currentSrc: 'https://cdn.test/high', videoWidth: 1280, videoHeight: 720, poster: '', getAttribute: () => '' };
const source = (src) => ({ tagName: 'SOURCE', src, closest: () => video, getAttribute: () => '' });
const page = { items: [], reported: new Set(), thumbnail: '', location: { href: 'https://site.test/' }, playerLabel: () => '',
  nearbyImage: () => '', videoFrame: () => '', instagramVideoPage: () => '',
  document: { title: 'T', querySelectorAll: () => [video, source('https://cdn.test/high'), source('https://cdn.test/low')] } };
vm.createContext(page);
vm.runInContext(content.slice(loop, loopEnd), page);
assert.deepEqual(page.items.map((i) => [i.url, i.height]), [['https://cdn.test/high', 720], ['https://cdn.test/low', 0]]);
console.log('Media quality: address quality and playing-source size checks passed.');
