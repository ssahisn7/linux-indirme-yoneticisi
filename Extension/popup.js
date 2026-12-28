'use strict';
const api = globalThis.browser ?? globalThis.chrome;
function $(id) { return document.getElementById(id); }
if (new URLSearchParams(location.search).has('panel')) document.documentElement.classList.add('panel');
function t(key, subs) {
  const own = uiLanguage.get(key, subs);   // the app's language when it differs from the browser's (ui-language.js)
  if (own) return own;
  try { return api.i18n.getMessage(key, subs) || key; } catch { return key; }
}

// Elements name their message key; translated titles double as accessible names.
function applyI18n() {
  for (const node of document.querySelectorAll('[data-i18n]')) node.textContent = t(node.dataset.i18n);
  for (const node of document.querySelectorAll('[data-i18n-title]')) { node.title = t(node.dataset.i18nTitle); node.setAttribute('aria-label', node.title); }
  try { document.documentElement.lang = uiLanguage.current || api.i18n.getUILanguage(); } catch { document.documentElement.lang = 'en'; }
}

// Firefox refuses a callback argument: there runtime.sendMessage only returns a promise.
const IS_FIREFOX = api === globalThis.browser && String(api.runtime.getURL('')).startsWith('moz-extension:');

function send(msg) {
  return new Promise((resolve) => {
    const fail = () => resolve(null);
    try {
      if (IS_FIREFOX) api.runtime.sendMessage(msg).then(resolve, fail);
      else api.runtime.sendMessage(msg, (answer) => (api.runtime.lastError ? fail() : resolve(answer)));
    } catch { fail(); }
  });
}
const askStatus = () => send({ type: 'status' });
const saveSettings = (settings) => send({ type: 'setSettings', settings });
const UNITS = ['B', 'KB', 'MB', 'GB'];
function fmtSize(bytes) {
  if (!bytes) return '';
  let value = bytes, unit = 0;
  for (; value >= 1024 && unit < UNITS.length - 1; unit++) value /= 1024;
  return `${value.toFixed(unit ? 1 : 0)} ${UNITS[unit]}`;
}

let tab = null;
let currentSiteRule = {};
let dialogMedia = null;
let dialogRemember = false;

async function currentTab() {
  const [active] = await api.tabs.query({ active: true, currentWindow: true });
  return active;
}

async function refresh() {
  const st = await askStatus();
  const app = st?.online ? st.app : null;
  if (app?.language && app.language !== uiLanguage.current) {   // the app's language changed: redraw in it
    await uiLanguage.load(api, app.language);
    applyI18n();
    loadMedia();
  }
  $('dot').classList.toggle('on', Boolean(app));
  let line = t('popupOffline');
  if (app) {
    line = t('popupConnected', [String(app.version)]);
    if (app.active) line += ` · ${t('popupActive', [String(app.active)])}`;
  }
  $('statusText').textContent = line;
  $('offline').classList.toggle('hidden', Boolean(app));
  $('launch').classList.toggle('hidden', !st?.canLaunch);
  const s = st?.settings;
  if (!s) return;
  $('intercept').checked = Boolean(s.intercept);
  $('askBeforeIntercept').checked = s.askBeforeIntercept !== false;
  $('sniff').checked = Boolean(s.sniff);
  $('autoLaunch').checked = s.autoLaunch !== false;
  $('port').value = s.port;
  $('minSize').value = s.minSizeMB || 0;
  $('audioLanguage').value = s.audioLanguage || '';
  $('subtitleLanguages').value = s.subtitleLanguages || '';
}

function mediaKind(m) {
  return ['hls', 'dash', 'video-page'].includes(m.kind) || /^(video|audio)\//i.test(m.type || '') || /\.(mp4|m4v|webm|mkv|mov|mp3|m4a|aac|ogg)(?:[?#]|$)/i.test(m.url) ? 'video' : 'file';
}

function siteHost() {
  try { return new URL(tab?.url).hostname.toLowerCase(); } catch { return ''; }
}

async function updateSiteRule(patch) {
  const domain = siteHost();
  if (!domain) return;
  const st = await askStatus();
  const siteRules = { ...(st?.settings?.siteRules || {}) };
  siteRules[domain] = { ...(siteRules[domain] || {}), ...patch };
  await send({ type: 'setSettings', settings: { siteRules } });
  currentSiteRule = siteRules[domain];
}

function copyUrl(url) {
  const input = document.createElement('textarea');
  input.value = url; input.style.position = 'fixed'; input.style.opacity = '0';
  document.body.appendChild(input); input.select();
  let copied = false;
  try { copied = document.execCommand('copy'); } catch {}
  input.remove();
  if (copied) return Promise.resolve(true);
  return navigator.clipboard?.writeText(url).then(() => true, () => false) || Promise.resolve(false);
}

async function sendMedia(m, options = {}, button) {
  if (currentSiteRule.copyUrl && !options.skipCopy) {
    const copied = await copyUrl(m.url);
    if (button) button.textContent = t(copied ? 'popupCopied' : 'copyFailed');
    return;
  }
  if (button) { button.disabled = true; button.textContent = '…'; }
  const kind = mediaKind(m);
  const r = await send({ type: 'download', url: m.url, audioUrl: m.audioUrl, filename: m.name || '', referer: m.pageUrl || tab?.url || '',
    kind, mediaAction: kind === 'video', filenameOverride: m.episodeName || undefined, ...options });
  if (button) { button.textContent = r?.ok ? t('popupSent') : t('popupError'); button.disabled = false; }
  loadDownloads();
}

function openDownloadAs(m, remember = false) {
  dialogMedia = m;
  dialogRemember = remember;
  $('downloadName').value = (m.episodeName || m.name || '').replace(/\.(mp4|mkv|webm|mov|m3u8|mpd)$/i, '').slice(0, 160);
  $('downloadQuality').value = '0';
  $('downloadContainer').value = 'mp4';
  $('downloadEngine').value = 'desktop';
  $('downloadEngine').querySelector('option[value="browser"]').disabled = !browserWorkerEligible(m);
  $('downloadDialog').showModal();
  $('downloadName').focus();
}

function browserWorkerEligible(m) {
  try { if (/(^|\.)fbcdn\.net$/i.test(new URL(m.url).hostname)) return false; } catch {}
  return m.kind === 'hls' || (m.kind !== 'dash' && m.kind !== 'video-page' && mediaKind(m) === 'video');
}

async function sendBrowserMedia(m, options = {}, button) {
  if (!browserWorkerEligible(m)) return;
  if (button) { button.disabled = true; button.textContent = '…'; }
  const r = await send({ type: 'browserDownload', url: m.url, kind: m.kind,
    filename: options.filenameOverride || m.episodeName || m.name || '', videoMaxHeight: options.videoMaxHeight || 0,
    videoContainer: options.videoContainer || 'mp4' });
  if (button) { button.disabled = false; button.textContent = t(r?.ok ? 'browserWorkerStarted' : 'popupError'); }
}

function showDetails(card, m) {
  const existing = card.querySelector('.media-details');
  if (existing) { existing.remove(); return; }
  const details = document.createElement('div'); details.className = 'media-details';
  const info = document.createElement('p'); info.textContent = [m.type || m.kind || t('kindMedia'), fmtSize(m.size), m.width && m.height ? `${m.width}×${m.height}` : ''].filter(Boolean).join(' · ');
  const url = document.createElement('p'); url.textContent = m.url;
  details.append(info, url);
  if (/^(video|audio)\//i.test(m.type || '') && !['hls', 'dash'].includes(m.kind)) {
    const player = document.createElement(m.type.startsWith('audio/') ? 'audio' : 'video');
    player.controls = true; player.preload = 'metadata'; player.src = m.url;
    if (m.thumbnail && player.tagName === 'VIDEO') player.poster = m.thumbnail;
    details.appendChild(player);
  }
  card.appendChild(details);
}

function menuButton(menu, label, action) {
  const item = document.createElement('button'); item.type = 'button'; item.role = 'menuitem'; item.textContent = t(label);
  item.onclick = () => { menu.classList.add('hidden'); action(); };
  menu.appendChild(item);
}

// Every entry of a page gets the page's own episode name, so the end of the address is what tells them apart.
function sourceTail(url) {
  try {
    const parts = new URL(url).pathname.split('/').filter(Boolean).slice(-2).map((part) => (part.length > 40 ? '…' + part.slice(-39) : part));
    return parts.join('/');
  } catch { return ''; }
}

function buildMediaCard(m) {
  const card = document.createElement('li'); card.className = 'media-card';
  // No still: a direct video file previews itself (muted, plays on hover); streams and blobs cannot.
  const playable = !m.thumbnail && /^https?:/i.test(m.url) && !['hls', 'dash', 'video-page'].includes(m.kind) &&
    (/^video\//i.test(m.type || '') || /\.(mp4|m4v|webm|mov)(?:[?#]|$)/i.test(m.url));
  const poster = document.createElement(m.thumbnail ? 'img' : playable ? 'video' : 'div');
  poster.className = m.thumbnail || playable ? 'poster' : 'poster poster-fallback';
  if (m.thumbnail) { poster.src = m.thumbnail; poster.alt = ''; }
  else if (playable) {
    Object.assign(poster, { muted: true, loop: true, playsInline: true, preload: 'metadata', src: m.url });
    poster.onmouseenter = () => poster.play().catch(() => {});
    poster.onmouseleave = () => poster.pause();
    poster.onerror = () => poster.classList.add('poster-fallback');
  } else poster.textContent = '▶';
  poster.title = t('menuDetails'); poster.onclick = () => showDetails(card, m);
  const body = document.createElement('div'); body.className = 'media-body';
  const titleRow = document.createElement('div'); titleRow.className = 'media-title-row';
  const badge = document.createElement('span'); badge.className = 'kind-badge';
  badge.textContent = m.kind === 'hls' ? 'HLS' : m.kind === 'dash' ? 'DASH' : m.kind === 'video-page' ? 'WEB' : 'FILE';
  const title = document.createElement('span'); title.className = 'media-title'; title.textContent = m.episodeName || m.name || m.url; title.title = title.textContent;
  const close = document.createElement('button'); close.className = 'close-media'; close.textContent = '×'; close.title = t('popupRemove'); close.setAttribute('aria-label', close.title);
  close.onclick = async () => { await send({ type: 'hideMedia', tabId: tab.id, key: m.key }); loadMedia(); };
  titleRow.append(badge, title, close);
  const source = document.createElement('div'); source.className = 'media-source'; source.textContent = m.kind === 'video-page' ? '' : sourceTail(m.url);
  const actions = document.createElement('div'); actions.className = 'media-actions';
  const edit = document.createElement('button'); edit.className = 'edit-button'; edit.textContent = '✎'; edit.title = t('menuDownloadAs'); edit.setAttribute('aria-label', edit.title);
  edit.onclick = () => openDownloadAs(m);
  const tags = document.createElement('div'); tags.className = 'media-tags';
  const type = document.createElement('span'); type.className = 'media-tag';
  type.textContent = m.kind === 'hls' ? 'M3U8' : m.kind === 'dash' ? 'MPD' : (m.type?.split('/')[1] || m.url.match(/\.([a-z0-9]+)(?:[?#]|$)/i)?.[1] || 'VIDEO').toUpperCase().slice(0, 8);
  tags.appendChild(type);
  if (m.master) { const main = document.createElement('span'); main.className = 'media-tag master'; main.textContent = t('mediaMaster'); main.title = t('mediaMasterHint'); tags.appendChild(main); }
  if (m.height > 0) { const quality = document.createElement('span'); quality.className = 'media-tag quality'; quality.textContent = m.height + 'p'; tags.appendChild(quality); }
  if (m.label) { const label = document.createElement('span'); label.className = 'media-tag'; label.textContent = m.label; tags.appendChild(label); }
  const split = document.createElement('div'); split.className = 'split-download';
  const download = document.createElement('button'); download.type = 'button'; download.textContent = '⊕ ' + t('popupDownload');
  download.onclick = () => sendMedia(m, {}, download);
  const expand = document.createElement('button'); expand.type = 'button'; expand.textContent = '▾'; expand.title = t('menuDetails'); expand.setAttribute('aria-label', t('menuActions'));
  const menu = document.createElement('div'); menu.className = 'menu hidden'; menu.setAttribute('role', 'menu');
  if (mediaKind(m) === 'video') menuButton(menu, 'menuAudioVideo', () => sendMedia(m, { videoMaxHeight: 0, skipCopy: true }));
  menuButton(menu, 'menuDownloadAs', () => openDownloadAs(m));
  menuButton(menu, 'menuAlwaysDownloadAs', () => openDownloadAs(m, true));
  if (browserWorkerEligible(m)) menuButton(menu, 'menuBrowserDownload', () => sendBrowserMedia(m, {}, download));
  if (mediaKind(m) === 'video') {
    menu.appendChild(document.createElement('hr'));
    menuButton(menu, 'menuAudioOnly', () => sendMedia(m, { videoMaxHeight: -1, skipCopy: true }));
    menuButton(menu, 'menuAlwaysAudioOnly', async () => { await updateSiteRule({ videoMaxHeight: -1 }); sendMedia(m, { skipCopy: true }); });
  }
  menu.appendChild(document.createElement('hr'));
  menuButton(menu, 'menuCopyUrl', async () => { download.textContent = t(await copyUrl(m.url) ? 'popupCopied' : 'copyFailed'); });
  menuButton(menu, 'menuAlwaysCopyUrl', async () => { const copied = copyUrl(m.url); await updateSiteRule({ copyUrl: true }); download.textContent = t(await copied ? 'popupCopied' : 'copyFailed'); });
  menu.appendChild(document.createElement('hr'));
  menuButton(menu, 'menuSmartnaming', () => { $('settingsSection').open = true; $('siteName').focus(); });
  menuButton(menu, 'menuDetails', () => showDetails(card, m));
  expand.onclick = (event) => { event.stopPropagation(); document.querySelectorAll('.menu').forEach((other) => { if (other !== menu) other.classList.add('hidden'); }); menu.classList.toggle('hidden'); };
  split.append(download, expand);
  actions.append(edit, tags, split); body.append(titleRow, source, actions); card.append(poster, body, menu);
  return card;
}

// Episode file names ("<Dizi> - S01E13") from the page's content script, the same ones its page panel shows.
async function episodeNames(list) {
  if (!tab?.id || !list.length) return [];
  try {
    const items = list.map(({ kind, name, url }) => ({ kind, name, url }));
    const names = await api.tabs.sendMessage(tab.id, { type: 'episodeNames', items }, { frameId: 0 });
    return Array.isArray(names) ? names : [];
  } catch {
    return [];   // no content script on this page
  }
}

async function loadMedia() {
  tab = (await currentTab()) || null;
  const st = await askStatus();
  const host = siteHost();
  currentSiteRule = Object.entries(st?.settings?.siteRules || {}).find(([domain]) => host === domain || host.endsWith('.' + domain))?.[1] || {};
  const found = tab ? await send({ type: 'getMedia', tabId: tab.id }) : null;
  const list = found || [];
  // Instagram network clips are stored under their reel's address: they borrow that reel card's still.
  const stills = new Map(list.filter((m) => m.thumbnail).map((m) => [m.url, m.thumbnail]));
  list.forEach((m) => { if (!m.thumbnail) m.thumbnail = stills.get(m.url) || ''; });
  const names = await episodeNames(list);
  list.forEach((m, i) => { if (names[i]) m.episodeName = names[i]; });
  $('media').replaceChildren(...list.map(buildMediaCard));
  $('count').textContent = list.length > 0 ? `(${list.length})` : '';
  $('noMedia').classList.toggle('hidden', list.length !== 0);
}

$('refreshMedia').onclick = loadMedia;
document.addEventListener('click', (event) => { if (!event.target.closest('.split-download, .menu')) document.querySelectorAll('.menu').forEach((menu) => menu.classList.add('hidden')); });
document.addEventListener('keydown', (event) => { if (event.key === 'Escape') document.querySelectorAll('.menu').forEach((menu) => menu.classList.add('hidden')); });
$('downloadDialog').addEventListener('close', async () => {
  if ($('downloadDialog').returnValue !== 'download' || !dialogMedia) return;
  const m = dialogMedia;
  const videoMaxHeight = Number($('downloadQuality').value);
  const videoContainer = $('downloadContainer').value;
  const filenameOverride = $('downloadName').value.trim();
  if (dialogRemember) await updateSiteRule({ videoMaxHeight, videoContainer });
  if ($('downloadEngine').value === 'browser') await sendBrowserMedia(m, { videoMaxHeight, videoContainer, filenameOverride });
  else await sendMedia(m, { videoMaxHeight, videoContainer, filenameOverride, skipCopy: true });
});

// ---------- Running downloads ----------
// Rows that ran while the popup is open stay listed so their final state can be read.
const watched = new Set();
const STATE_KEYS = { queued: 'stateQueued', paused: 'statePaused', probing: 'stateProbing',
  completed: 'stateCompleted', failed: 'stateFailed', cancelled: 'stateCancelled' };
const isRunning = (d) => d.state === 'downloading' || d.state === 'probing';
const isFinished = (d) => ['completed', 'failed', 'cancelled'].includes(d.state);
let dlTimer = null;

async function loadDownloads() {
  const rows = ((await send({ type: 'downloads' })) || []).filter((d) => {
    if (isRunning(d)) watched.add(d.id);
    return isRunning(d) || d.state === 'queued' || d.state === 'paused' || watched.has(d.id);
  });
  const list = $('dl');
  $('noDl').classList.toggle('hidden', rows.length !== 0);
  // Rows are rebuilt only when the set changes; in-place updates keep the buttons clickable.
  const signature = rows.map((d) => d.id).join('|');
  if (list.dataset.ids !== signature) {
    list.dataset.ids = signature;
    list.replaceChildren(...rows.map(buildRow));
  }
  rows.forEach((d) => updateRow(d));
}

function el(tag, className, props = {}) {
  return Object.assign(document.createElement(tag), { className }, props);
}
function buildRow(d) {
  const act = (button, fallback) => send({ type: 'action', id: d.id, action: button.dataset.action || fallback }).then(loadDownloads);
  const bar = el('div', 'bar');
  bar.append(el('div', 'fill'));
  const info = el('div', 'info');
  info.append(el('div', 'name'), bar, el('div', 'meta'));
  const toggle = el('button', 'icon toggle');
  toggle.onclick = () => act(toggle);
  const cancel = el('button', 'icon cancel', { textContent: '✕', title: t('popupCancel') });
  cancel.onclick = () => act(cancel, 'cancel');
  const actions = el('div', 'actions');
  actions.replaceChildren(toggle, cancel);
  const row = document.createElement('li');
  row.dataset.id = d.id;
  row.append(info, actions);
  return row;
}

function updateRow(d) {
  const row = $('dl').querySelector(`li[data-id="${d.id}"]`);
  if (!row) return;
  const running = isRunning(d), finished = isFinished(d);
  const percent = d.total > 0 ? Math.min(100, Math.round((d.received / d.total) * 100)) : (d.state === 'completed' ? 100 : 0);
  const nameEl = row.querySelector('.name');
  nameEl.textContent = nameEl.title = d.name;
  const spinning = running && d.total <= 0;
  const bar = row.querySelector('.bar');
  bar.className = ['bar', spinning && 'indeterminate', d.state === 'completed' && 'done', d.state === 'failed' && 'failed'].filter(Boolean).join(' ');
  bar.firstElementChild.style.width = spinning ? '' : `${percent}%`;
  const details = [];
  if (d.state !== 'downloading') {
    details.push(running && d.stage ? d.stage : t(STATE_KEYS[d.state] || d.state));
    if (d.error && d.state === 'failed') details.push(d.error);
  } else {
    if (d.total > 0) details.push(`${percent}%`, `${fmtSize(d.received)} / ${fmtSize(d.total)}`);
    if (d.speed > 0) details.push(`${fmtSize(d.speed)}/s`);
    if (d.stage) details.push(d.stage);
  }
  row.querySelector('.meta').textContent = details.join(' · ');
  const toggle = row.querySelector('.toggle');
  toggle.classList.toggle('hidden', finished);
  Object.assign(toggle, running ? { textContent: '❚❚', title: t('popupPause') } : { textContent: '▶', title: t('popupResume') });
  toggle.dataset.action = running ? 'pause' : 'resume';
  const cancel = row.querySelector('.cancel');
  cancel.dataset.action = finished ? 'remove' : 'cancel';
  cancel.title = t(finished ? 'popupRemove' : 'popupCancel');
}

// ---------- Buttons and settings ----------
async function pageTab() {
  tab ||= await currentTab();
  return tab?.url ? tab : null;
}
$('pageVideo').onclick = async () => {
  const page = await pageTab();
  if (!page) return;
  const button = $('pageVideo');
  button.textContent = t('popupSending');
  const answer = await send({ type: 'download', url: page.url, filename: page.title || '', referer: page.url, kind: 'video' });
  button.textContent = t(answer?.ok ? 'popupStarted' : 'popupFailed');
  loadDownloads();
  setTimeout(() => { button.textContent = t('popupPageVideo'); }, 2500);
};
$('pageLink').onclick = async () => {
  const page = await pageTab();
  if (!page) return;
  await send({ type: 'download', url: page.url, referer: page.url, kind: 'file' });
  window.close();
};
$('launch').onclick = () => send({ type: 'launchApp' }).then(() => setTimeout(refresh, 1500));
// Each toolbar control saves its own settings key.
const SETTING_INPUTS = {
  intercept: (input) => ({ intercept: input.checked }),
  askBeforeIntercept: (input) => ({ askBeforeIntercept: input.checked }),
  sniff: (input) => ({ sniff: input.checked }),
  autoLaunch: (input) => ({ autoLaunch: input.checked }),
  port: (input) => ({ port: Number.parseInt(input.value, 10) || 48213 }),
  minSize: (input) => ({ minSizeMB: Number.parseInt(input.value, 10) || 0 }),
};
for (const [id, read] of Object.entries(SETTING_INPUTS)) {
  $(id).onchange = (event) => {
    const saved = saveSettings(read(event.target));
    if (id === 'port') saved.then(refresh);
  };
}
$('openPanel').onclick = async () => {
  try {
    if (api.sidebarAction?.open) await api.sidebarAction.open();
    else if (api.sidePanel?.open) {
      const active = tab || await currentTab();
      if (active?.windowId == null) throw new Error('No browser window');
      await api.sidePanel.open({ windowId: active.windowId });
    } else throw new Error('Side panel unavailable');
  } catch {
    $('statusText').textContent = t('popupPanelUnavailable');
    $('statusText').setAttribute('role', 'status');
  }
};
$('audioLanguage').onchange = (e) => {
  const value = e.target.value.trim().toLowerCase();
  if (!value || /^[a-z]{2,3}(?:-[a-z0-9]{2,8})?$/.test(value)) send({ type: 'setSettings', settings: { audioLanguage: value } });
};
$('subtitleLanguages').onchange = (e) => {
  const value = e.target.value.trim().toLowerCase();
  if (!value || /^[a-z]{2,3}(?:-[a-z0-9]{2,8})?(?:,[a-z]{2,3}(?:-[a-z0-9]{2,8})?)*$/.test(value))
    send({ type: 'setSettings', settings: { subtitleLanguages: value } });
};
$('historySection').ontoggle = async () => {
  if (!$('historySection').open) return;
  const rows = await send({ type: 'history' }) || [];
  $('history').replaceChildren(...rows.map((item) => {
    const row = document.createElement('li');
    const a = document.createElement('a'); a.href = item.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
    a.textContent = item.name; a.title = item.url;
    row.append(a, document.createTextNode(' · ' + item.state));
    return row;
  }));
};
$('clearHistory').onclick = async () => {
  await send({ type: 'clearHistory' });
  $('history').replaceChildren();
};
$('saveSiteRule').onclick = async () => {
  const domain = $('siteDomain').value.trim().toLowerCase();
  if (!/^(?:[a-z0-9-]+\.)+[a-z0-9-]+$/.test(domain)) return;
  const st = await askStatus();
  const siteRules = { ...(st?.settings?.siteRules || {}) };
  siteRules[domain] = { ...(siteRules[domain] || {}), name: $('siteName').value.trim() || '{title}', subdir: $('siteFolder').value.trim() };
  await send({ type: 'setSettings', settings: { siteRules } });
  $('saveSiteRule').textContent = t('siteSaved');
};
$('deleteSiteRule').onclick = async () => {
  const domain = $('siteDomain').value.trim().toLowerCase();
  const st = await askStatus();
  const siteRules = { ...(st?.settings?.siteRules || {}) };
  delete siteRules[domain];
  await send({ type: 'setSettings', settings: { siteRules } });
  $('siteName').value = ''; $('siteFolder').value = '';
};

uiLanguage.load(api).finally(() => {
  applyI18n();
  refresh();
  loadMedia();
  loadDownloads();
  dlTimer = setInterval(loadDownloads, 2000);
});
currentTab().then(async (tab) => {
  try {
    const domain = new URL(tab.url).hostname;
    $('siteDomain').value = domain;
    const st = await askStatus();
    const rule = st?.settings?.siteRules?.[domain];
    if (rule) { $('siteName').value = rule.name || ''; $('siteFolder').value = rule.subdir || ''; }
  } catch {}
});
