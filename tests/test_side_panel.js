const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const popup = fs.readFileSync(path.join(__dirname, '../Extension/popup.js'), 'utf8');
const handler = popup.slice(popup.indexOf("$('openPanel').onclick"), popup.indexOf("$('audioLanguage').onchange"));
assert(handler.includes('popupPanelUnavailable'));
async function main() {
  for (const mode of ['success', 'rejected', 'missing', 'no-window', 'firefox']) {
    const elements = { openPanel: {}, statusText: { setAttribute() {} } };
    let opened = 0;
    const open = async () => { opened++; if (mode === 'rejected') throw new Error('Side panel is not available in this window.'); };
    const api = mode === 'missing' ? {} : mode === 'firefox' ? { sidebarAction: { open } } : { sidePanel: { open } };
    const c = { api, tab: mode === 'no-window' ? {} : { windowId: 42 }, currentTab: async () => null,
      $: (id) => elements[id], t: (key) => key };
    vm.createContext(c); vm.runInContext(handler, c);
    await elements.openPanel.onclick();
    assert.equal(opened, ['missing', 'no-window'].includes(mode) ? 0 : 1);
    assert.equal(elements.statusText.textContent, ['success', 'firefox'].includes(mode) ? undefined : 'popupPanelUnavailable');
  }
  const background = fs.readFileSync(path.join(__dirname, '../Extension/background.js'), 'utf8');
  const command = background.slice(background.indexOf('api.commands?.onCommand.addListener('), background.indexOf('menus?.onClicked.addListener('));
  let listener, notice;
  const c = { api: { commands: { onCommand: { addListener(fn) { listener = fn; } } },
    tabs: { query: async () => [{ windowId: 42 }] }, sidePanel: { open: async () => { throw new Error('Unavailable'); } } },
    notify: (...args) => { notice = args; }, t: (key) => key };
  vm.createContext(c); vm.runInContext(command, c);
  await listener('open-panel');
  assert.deepEqual(notice, ['popupOpenPanel', 'popupPanelUnavailable']);
  console.log('Side panel compatibility checks passed');
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
