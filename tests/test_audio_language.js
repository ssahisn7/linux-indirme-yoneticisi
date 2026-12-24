const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../Extension/content.js'), 'utf8');
const row = (left, right) => ({ textContent: left, closest: (s) => s === '.art-setting-item'
  ? { querySelector: (q) => q === '.art-setting-item-right-tooltip' ? { textContent: ` ${right} ` } : null } : null });
let labels = [row('Kalite', '2160p (4K)'), row('Ses', 'Japonca'), row('Alt Yazı Grubu', 'Almanca'), row('Alt Yazı', 'Ayarları')];
const context = { document: { querySelectorAll: (s) => (s === '.art-setting-item-left-text' ? labels : []) } };
vm.createContext(context);
vm.runInContext(source.slice(source.indexOf('function playerLabel('), source.indexOf('function seasonQuality(')), context);
assert.equal(context.playerLabel(false), 'Japonca');
assert.equal(context.playerLabel(true), 'Almanca');   // the group row, not the "Alt Yazı: Ayarları" row
labels = [row('Audio', 'English'), row('Subtitle', 'French')];
assert.equal(context.playerLabel(false), 'English');
assert.equal(context.playerLabel(true), 'French');
labels = [row('Kalite', '1080p')];
assert.equal(context.playerLabel(false), '');   // no such setting: no label
console.log('Player label: dub and subtitle language read from the player menu, missing setting gives empty label passed.');
