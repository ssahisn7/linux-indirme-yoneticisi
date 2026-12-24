'use strict';
const api = typeof browser !== 'undefined' ? browser : chrome;
const $ = (id) => document.getElementById(id);
const t = (key) => uiLanguage.get(key) || api.i18n.getMessage(key) || key;   // app's language first (ui-language.js)

async function start() {
  await uiLanguage.load(api);
  $('jobTitle').textContent = t('browserWorkerTitle');
  $('jobHint').textContent = t('browserWorkerHint');
  const id = location.hash.slice(1);
  if (!/^[a-f0-9-]{36}$/.test(id)) throw new Error(t('browserWorkerMissing'));
  const key = 'browserJob:' + id;
  const stored = await api.storage.local.get(key);
  const job = stored[key];
  await api.storage.local.remove(key);
  if (!job || !/^https?:\/\//i.test(job.url)) throw new Error(t('browserWorkerMissing'));
  const worker = new Worker('browser-download-worker.js');
  worker.onmessage = async ({ data }) => {
    if (data.type === 'progress') {
      $('jobStatus').textContent = data.text;
      $('jobProgress').value = Math.max(0, Math.min(100, data.percent || 0));
    } else if (data.type === 'done') {
      worker.terminate();
      const url = URL.createObjectURL(new Blob([data.bytes], { type: data.mime }));
      try {
        await api.downloads.download({ url, filename: data.filename, saveAs: false });
        $('jobProgress').value = 100;
        $('jobStatus').textContent = t('browserWorkerDone');
      } catch (error) {
        $('jobStatus').textContent = String(error);
      }
      // The blob URL stays valid while this tab remains open and the browser finishes saving it.
    } else if (data.type === 'error') {
      worker.terminate();
      $('jobStatus').textContent = data.message;
    }
  };
  worker.onerror = (event) => {
    $('jobStatus').textContent = event.message || t('browserWorkerFailed');
    worker.terminate();
  };
  worker.postMessage(job);
}

start().catch((error) => { $('jobStatus').textContent = String(error); });
