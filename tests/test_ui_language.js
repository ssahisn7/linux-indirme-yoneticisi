const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// ui-language.js: the extension uses the app's language even when the browser speaks another one.
const source = fs.readFileSync(path.join(__dirname, '..', 'Extension', 'ui-language.js'), 'utf8');
const tr = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'Extension', '_locales', 'tr', 'messages.json'), 'utf8'));
function setup(browserLang, stored) {
  const fetched = [];
  const api = { i18n: { getUILanguage: () => browserLang },
    storage: { local: { get: async () => ({ uiLanguage: stored }) } }, runtime: { getURL: (p) => 'ext://' + p } };
  const context = { fetch: async (url) => { fetched.push(url); return { json: async () => tr }; } };
  vm.createContext(context);
  vm.runInContext(source + '\nthis.uiLanguage = uiLanguage;', context);
  return { ui: context.uiLanguage, api, fetched };
}
async function main() {
  const english = setup('en-US', 'tr');
  await english.ui.load(english.api);
  assert.equal(english.ui.current, 'tr');
  assert.deepEqual(english.fetched, ['ext://_locales/tr/messages.json']);
  assert.equal(english.ui.get('popupConnected', ['1.7.0']), 'Uygulama bağlı · v1.7.0');
  assert.equal(english.ui.get('popupActive', '3'), '3 indirme sürüyor');
  assert.equal(english.ui.get('noSuchKey'), '');

  const same = setup('tr', 'tr');   // browser already Turkish: chrome.i18n does the job, nothing is fetched
  await same.ui.load(same.api);
  assert.equal(same.ui.messages, null);
  assert.equal(same.fetched.length, 0);

  const unknown = setup('en', '');  // app language not known yet: browser language stays
  await unknown.ui.load(unknown.api);
  assert.equal(unknown.ui.current, '');
  assert.equal(unknown.ui.get('popupSettings'), '');
  console.log('UI language checks passed');
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
