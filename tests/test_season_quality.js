const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../Extension/content.js'), 'utf8');
let selected = 1080, clicks = [], available = [2160,1440,1080,720,480,360];
let custom = false;
const controls = () => available.map(value => ({value: String(value),textContent: `${value}p (4K)`,
  closest: () => null,
  getAttribute: name => name === 'data-plyr' ? (custom ? null : 'quality') : name === 'aria-checked' && selected === value ? 'true' : 'false',
  click: () => { selected = value; clicks.push(value); }}));
const context = {document: {querySelector: () => ({videoHeight:0}),querySelectorAll:controls}};
vm.createContext(context);
vm.runInContext(source.slice(source.indexOf('function seasonQuality('), source.indexOf('// Site grabber:')), context);
let result = context.seasonQuality(0);
assert.equal(result.height,2160);assert.equal(result.ready,false);assert.deepEqual(clicks,[2160]);
result = context.seasonQuality(0);
assert.equal(result.ready,true);assert.deepEqual(clicks,[2160]);
assert.equal(context.seasonQuality(1080).height,1080);
available = [1080,720];
assert.equal(context.seasonQuality(0).height,1080);
custom = true;available = [2160,1080];selected = 1080;
assert.equal(context.seasonQuality(0).height,2160);
assert.equal(context.seasonQuality(0).ready,true);
let menuOpen = false, artSelected = 1080, rowClicks = [];
context.document.querySelectorAll = selector => {
  if (!selector.includes('.art-setting-item-left-text')) return [];
  const labels = [{textContent:'Kalite',getAttribute:()=>null,
    closest:()=>({click:()=>{menuOpen=true;}})}];
  if (menuOpen) for (const height of [2160,1440,1080,720]) {
    const row = {classList:{contains: value=>value==='art-current' && artSelected===height},
      click:()=>{rowClicks.push(height);artSelected=height;}};
    labels.push({textContent:height===2160?'2160p (4K)':`${height}p`,getAttribute:()=>null,
      closest: selector=>selector==='.art-setting-item'?row:null,
      click:()=>{throw Error('Must click the Artplayer item, not the text child');}});
  }
  return labels;
};
result=context.seasonQuality(0);
assert.equal(result.ok,true);assert.equal(result.ready,false);assert.equal(menuOpen,true);
result=context.seasonQuality(0);
assert.equal(result.height,2160);assert.equal(result.ready,false);assert.deepEqual(rowClicks,[2160]);
result=context.seasonQuality(0);
assert.equal(result.ready,true);assert.deepEqual(rowClicks,[2160]);
assert.equal(context.seasonQuality(1080).height,1080);
context.document.querySelectorAll=controls;
available = [];
assert.equal(context.seasonQuality(0).ok,false);
context.document.querySelector = () => null;
assert.equal(context.seasonQuality(0),null);
console.log('Player quality: standard/custom menu, no wrapper assumption, highest quality and safe unknown-list handling passed.');
