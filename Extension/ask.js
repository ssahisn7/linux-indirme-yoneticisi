'use strict';
const api = typeof browser !== 'undefined' ? browser : chrome;
const $ = (id) => document.getElementById(id);
const t = (key) => uiLanguage.get(key) || api.i18n.getMessage(key) || key;   // app's language first (ui-language.js)

const [id, file = ''] = location.hash.slice(1).split(':');
const answer = (toApp) => api.runtime.sendMessage({ type: 'askAnswer', id, toApp }).finally(() => window.close());
$('askApp').onclick = () => answer(true);
$('askBrowser').onclick = () => answer(false);
setInterval(() => api.runtime.sendMessage({ type: 'askAlive' }).catch(() => {}), 10000);
$('askFile').textContent = decodeURIComponent(file);
uiLanguage.load(api).catch(() => {}).then(() => {
  $('askQuestion').textContent = t('askQuestion');
  $('askApp').textContent = t('askApp');
  $('askBrowser').textContent = t('askBrowser');
  $('askApp').focus();
});
