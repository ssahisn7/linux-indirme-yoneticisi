// Linux Download Manager bridge extension — background script (Chrome MV3 / Safari / Firefox)
'use strict';

const api = globalThis.browser ?? globalThis.chrome;
// Texts follow the app's language (ui-language.js); the vm-based tests have no importScripts and use chrome.i18n.
if (typeof importScripts === 'function') { try { importScripts('ui-language.js'); } catch {} }
const appLanguage = typeof uiLanguage === 'undefined' ? null : uiLanguage;
const languageReady = appLanguage ? appLanguage.load(api).catch(() => {}) : Promise.resolve();
function t(key, subs) {
  const own = appLanguage?.get(key, subs);
  if (own) return own;
  try { return api.i18n.getMessage(key, subs) || key; } catch { return key; }
}
// The app reports its language with every ping: remember it and redraw the menu titles when it changes.
async function followAppLanguage(lang) {
  if (!appLanguage || !['en', 'tr'].includes(lang) || lang === appLanguage.current) return;
  await api.storage.local.set({ uiLanguage: lang });
  await appLanguage.load(api, lang);
  createMenus();
}
// Firefox-based browsers load extension pages from moz-extension:// addresses (content scripts too).
const IS_FIREFOX = api === globalThis.browser && String(api.runtime.getURL('')).startsWith('moz-extension:');
// Safari exposes browser.* with native messaging but no download filename hook.
const IS_SAFARI = !IS_FIREFOX && api === globalThis.browser && Boolean(api.runtime.sendNativeMessage) &&
  !globalThis.chrome?.downloads?.onDeterminingFilename;

const DEFAULTS = { port: 48213, intercept: true, askBeforeIntercept: true, minSizeMB: 0, sniff: true, autoLaunch: true,
  audioLanguage: '', subtitleLanguages: '', siteRules: {} };
// Name of the native messaging host the app registers (Chromium browsers, Firefox); Safari uses its app extension.
const NATIVE_HOST = 'local.linuxdownloadmanager';
const IS_OPERA_GX = /Opera GX|Edition GX/i.test(navigator.userAgent) ||
  (!!navigator.userAgentData?.brands && navigator.userAgentData.brands.some(b => /Opera GX/i.test(b.brand)));
const IS_OPERA = !IS_OPERA_GX && (/OPR\/|Opera/i.test(navigator.userAgent) ||
  (!!navigator.userAgentData?.brands && navigator.userAgentData.brands.some(b => /Opera/i.test(b.brand))));
const BROWSER = IS_FIREFOX ? 'firefox' : IS_SAFARI ? 'safari' : (navigator.brave ? 'brave' : (IS_OPERA_GX ? 'operagx' : (IS_OPERA ? 'opera' : (/Edg\//.test(navigator.userAgent) ? 'edge' : 'chrome'))));

const MEDIA_EXT = /\.(?:mp3|mp4|m4a|m4v|webm|mkv|mov|avi|flv|aac|ogg|opus|wav|flac)(?=[?#]|$)/i;
const SUBTITLE_EXT = /\.(?:srt|vtt|ssa|ass|ttml|sub)(?=[?#&]|$)/i;
// Stream pieces (HLS/DASH segments) are never listed on their own.
const FRAGMENT = /\.(?:ts|m4[sf]|cmf[va]|fmp4|init)(?=[?#]|$)|[/_.-](?:seg(?:ment)?|chunk|frag(?:ment)?)[-_]?\d+/i;
const IGNORED_HOSTS = /(^|\.)googlevideo\.com$|(^|\.)twimg\.com$/i;

// ---------- Persistent season browser driver ----------
function reportBackgroundError(error) {
  console.warn('[Linux Download Manager]', error?.message || String(error));
}
function seasonTabURL(raw) {
  const url = new URL(raw);
  url.hash = 'linux-download-manager-season';
  return url.href;
}
function isSeasonPage(raw) {
  try { const u = new URL(raw); return u.origin === 'https://anizium.co' && /^\/watch\/\d+\/?$/.test(u.pathname); }
  catch { return false; }
}
function sameEpisode(a, b) {
  try { const x = new URL(a), y = new URL(b); return isSeasonPage(a) && isSeasonPage(b) &&
    x.pathname === y.pathname && ['season','episode'].every(k => x.searchParams.get(k) === y.searchParams.get(k)); }
  catch { return false; }
}
function chooseSeasonMedia(items, task, playerLanguage) {
  const lang = value => ({tr:'tur',tur:'tur',en:'eng',eng:'eng'}[String(value || '').toLowerCase()] || '');
  const relevant = items.filter(m => {
    try { const u = new URL(m.url); return u.protocol === 'https:' &&
      ['season','episode'].every(k => !u.searchParams.has(k) || Number(u.searchParams.get(k)) === task[k]); }
    catch { return false; }
  });
  const subtitles = relevant.filter(m => m.kind === 'subtitle' && /\.(srt|vtt)(?:$|[?&])/i.test(m.url));
  const matches = subtitles.filter(m => lang(m.language) === task.language ||
    (!m.language && lang(playerLanguage) === task.language && subtitles.length === 1));
  const movies = relevant.filter(m => ['media','hls','dash'].includes(m.kind) &&
    (/^video\//i.test(m.type || '') || /\.(mp4|m4v|mkv|webm|m3u8|mpd)(?:$|[?&])/i.test(m.url)));
  const height = m => Number((m.url || '').match(/(2160|1440|1080|720|480|360)p/i)?.[1]) || Number(m.height) || Number((m.name || '').match(/(2160|1440|1080|720|480|360)p/i)?.[1]) || 0;
  // Each stage has its own source type; the exact height is enforced through requiredHeight, set from the player.
  // Addresses that already failed in this episode are never picked again; Beta takes only MP4 or HLS (no DASH).
  const avoid = new Set(task.avoid || []);
  const fresh = movies.filter(m => !avoid.has(m.url));
  const candidates = task.stage === 'hls' ? fresh.filter(m => /\.m3u8(?:$|[?&])/i.test(m.url)) :
    ['direct','direct1440','direct1080'].includes(task.stage) ? fresh.filter(m => !/\.(m3u8|mpd)(?:$|[?&])/i.test(m.url)) :
    task.stage === 'beta' ? fresh.filter(m => m.kind !== 'dash' && !/\.mpd(?:$|[?&])/i.test(m.url)) : fresh;
  const allowed = candidates.filter(m => (!task.height || !height(m) || height(m) <= task.height) &&
    (!task.requiredHeight || height(m) === task.requiredHeight));
  allowed.sort((a,b) => height(b) - height(a));
  // Ambiguous languages wait for the user rather than mislabel an arbitrary track as Turkish.
  return allowed.length && matches.length === 1 ? {video:allowed[0], subtitle:matches[0]} : null;
}
// Accepts a player's answer only when it names the highest height the task allows (and the exact height of a fallback stage); a menu still opening is a wait.
function qualityTrusted(reply, cap, exact) {
  if (!reply?.ok) return false;
  if (reply.ready === false && reply.height == null) return true;
  const allowed = (reply.available || []).filter(h => Number.isInteger(h) && h > 0 && (!cap || h <= cap));
  if (exact && reply.height !== exact) return false;
  return Number.isInteger(reply.height) && reply.height > 0 && reply.height === Math.max(...allowed);
}
let seasonClientPromise = null;
function seasonClient() {
  if (!seasonClientPromise) seasonClientPromise = (async () => {
    const state = await api.storage.local.get('seasonClient');
    const id = state.seasonClient || crypto.randomUUID();
    if (!state.seasonClient) await api.storage.local.set({seasonClient:id});
    return id;
  })();
  return seasonClientPromise;
}
let seasonRunning = null;
function seasonTick(sourceTab) {
  if (seasonRunning) return seasonRunning;
  seasonRunning = driveSeason(sourceTab).catch(e => ({ok:false, error:String(e.message || e)})).finally(() => {seasonRunning=null;});
  return seasonRunning;
}
async function driveSeason(sourceTab) {
  const client = await seasonClient();
  let reply;
  try { reply = await bridgeJSON('/seasons/next?client=' + encodeURIComponent(client), {signal:AbortSignal.timeout(15000)}); }
  catch { return {ok:false}; } // Closing the app must not repeatedly launch it.
  const task = reply.next;
  if (!task || !isSeasonPage(task.url)) return {ok:true};
  const tabStorage = api.storage.session || api.storage.local;
  let stored = await api.storage.local.get('seasonTab');
  if (stored.seasonTab == null) stored = await tabStorage.get('seasonTab');
  let tab;
  try { if (stored.seasonTab != null) tab = await api.tabs.get(stored.seasonTab); } catch {}
  if (!tab && sourceTab && isSeasonPage(sourceTab.url)) {
    const current = new URL(sourceTab.url), target = new URL(task.url);
    if (current.pathname === target.pathname && current.searchParams.get('season') === target.searchParams.get('season')) tab = sourceTab;
  }
  if (!tab) {
    const existing = await api.tabs.query({url:'https://anizium.co/*'});
    tab = existing.find(t => { try { return new URL(t.url).hash === '#linux-download-manager-season'; } catch { return false; } });
  }
  if (!tab) {
    tab = await api.tabs.create({url:seasonTabURL(task.url), active:false});
    await api.storage.local.set({seasonTab:tab.id});
    return {ok:true};
  }
  if (stored.seasonTab !== tab.id) await api.storage.local.set({seasonTab:tab.id});
  if (tab.status === 'loading') return {ok:true};
  if (!isSeasonPage(tab.url)) return {ok:false,error:'Yönetilen sezon sekmesi başka sayfaya yönlendi. Yeni sekme açılmadı; aynı sekmede Anizium bölümünü açın.'};
  if (!sameEpisode(tab.url, task.url)) {
    await api.tabs.update(tab.id, {url:seasonTabURL(task.url)});
    return {ok:true};
  }
  if (tab.status !== 'complete') return {ok:true};
  let page;
  try { page = await api.tabs.sendMessage(tab.id, {type:'seasonSnapshot'}, {frameId:0}); } catch { return {ok:true}; }
  if (!page || !sameEpisode(page.url, task.url) || !page.episodes?.length) return {ok:true};
  // Beta has no known server number: it is found and verified by its label, never by a guessed id.
  const beta = task.stage === 'beta', source = task.stage === 'hls' ? 2 : 1, want = beta ? 'beta' : source;
  const switching = beta ? !page.betaActive : page.playerServer !== source;
  const marker = (await api.storage.local.get('seasonSource')).seasonSource;
  const requested = marker?.tabId === tab.id && marker.source === want && Date.now() - (marker.at || 0) < 60000;
  if (switching && requested) return {ok:true}; // the switch was asked a moment ago; wait instead of clicking every pulse
  // Media seen before a source change belongs to the old source: it is dropped at the change, so only the new source's media is captured.
  if (switching || (marker?.tabId === tab.id && marker.source !== want)) {
    await clearMedia(tab.id);
    if (switching) {
      const switched = await api.tabs.sendMessage(tab.id, {type:'seasonSelectSource', server:want}, {frameId:0});
      if (!switched?.ok) return {ok:false,error: beta ? 'Sayfada Beta kaynağı bulunamadı; sezon bekletiliyor.' : 'Seçilen oynatıcı kaynağı açılamadı; sezon durumu kontrol edilmeli.'};
    }
    await api.storage.local.set({seasonSource:{tabId:tab.id, source:want, at:Date.now()}});
    return {ok:true};
  }
  const items = await readMedia(tab.id);
  const frames = [...new Set(items.filter(m => ['media','hls','dash'].includes(m.kind) && Number.isInteger(m.frameId) && m.frameId >= 0).map(m => m.frameId))];
  // Ask only frames that reported media on this tab; a vanished or untrusted frame is skipped, never broadcast to.
  let quality;
  for (const frameId of frames) {
    let result;
    try { result = await api.tabs.sendMessage(tab.id, {type:'seasonQuality', height:task.height}, {frameId}); } catch {}
    if (result) quality = result;
    if (qualityTrusted(quality, task.height, task.exactHeight)) break;
  }
  const play = start => Promise.resolve(api.tabs.sendMessage(tab.id, {type:'seasonPlay', start})).catch(() => {});
  const trusted = qualityTrusted(quality, task.height, task.exactHeight);
  if (!trusted) await play(true);
  if (!trusted) return {ok:false,error:quality?.error || (quality
    ? (task.exactHeight ? `${task.exactHeight}p kalitesi oynatıcıda doğrulanamadı; indirme bekletiliyor.`
      : 'Oynatıcının en yüksek kalitesi doğrulanamadı; indirme bekletiliyor.')
    : 'Oynatıcı çerçevesinden kalite yanıtı alınamadı. Yönetilen bölüm sekmesinde videoyu başlatın; indirme bekletiliyor.')};
  if (!quality.ready) return {ok:true};
  const selected = chooseSeasonMedia(items, {...task, requiredHeight:quality.height}, page.playerLanguage);
  if (!selected) await play(true);
  if (!selected) return {ok:false, error:'Sezon kuyruğu medya bekliyor. Yönetilen bölüm sekmesinde videoyu oynatıp seçilen altyazıyı etkinleştirin.'};
  const media = {};
  for (const role of ['video','subtitle']) {
    const m = selected[role], ck = await cookiesFor(m.url);
    media[role] = {url:m.url, cookieHeader:ck.header, cookies:ck.list, size:Number(m.size) || 0,
      height:role === 'video' ? quality.height : 0};
  }
  const pageUrl = new URL(page.url);
  if (pageUrl.hash === '#linux-download-manager-season') pageUrl.hash = '';
  const result = await bridgeJSON('/seasons/capture', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({id:task.id, token:task.token, client, pageUrl:pageUrl.href, episodes:page.episodes,
      media, availableHeights:quality.available, selectedHeight:quality.height, playerServer:page.playerServer,
      stage:task.stage, attempt:task.attempt, playerBeta:page.betaActive === true, userAgent:navigator.userAgent})});
  if (result.ok) { startProgress(); await play(false); }
  return result;
}
// ---------- Anizium lookup (TürkAnime fallback; app side: anizium_lookup.py) ----------
// The site's search needs this browser's session, so the app asks for it here. Only the series data the pages
// themselves show is read (window._klaus.anime), never the session or account data.
let aniziumLookupRunning = null;
function aniziumLookupTick() {
  if (!aniziumLookupRunning) aniziumLookupRunning = aniziumLookup().catch(reportBackgroundError).finally(() => {aniziumLookupRunning = null;});
  return aniziumLookupRunning;
}
async function pagePoll(tabId, func, args, timeout) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    try {
      const [r] = await api.scripting.executeScript({target:{tabId}, world:'MAIN', func, args});
      if (r?.result) return r.result;
    } catch {}   // the page is still loading
    await new Promise(r => setTimeout(r, 1000));
  }
  return null;
}
// Runs in the anime page. The page's own series data, plus its "Sıra" list (user, 2026-11-28): the franchise's
// series, OVAs and films in watching order, each card "Sıra N" + a link to its page, "Ana Hikayeden Bağımsız" on the
// side stories, "Sıra 1 — şu an bu animedesiniz" on this page's own card. The cards may come after the series data,
// so an empty list is waited for a few seconds.
function aniziumAnimePage(want, started) {
  const a = window._klaus?.anime;
  if (!a || String(a.ID) !== want || document.readyState !== 'complete') return null;
  const RE = /S\u0131ra\s*(\d+)/gi, order = new Map();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const m = /S\u0131ra\s*(\d+)/i.exec(node.nodeValue || '');
    if (!m) continue;
    const n = Number(m[1]);
    // the card: the widest ancestor that still holds this one "Sıra" number only
    let card = node.parentElement;
    for (let up = card?.parentElement, i = 0; up && up !== document.body && i < 8; up = up.parentElement, i++) {
      if ((up.textContent.match(RE) || []).length > 1) break;
      card = up;
    }
    if (!card) continue;
    const link = node.parentElement.closest('a[href*="/anime/"]') || card.querySelector('a[href*="/anime/"]');
    const href = link?.getAttribute('href') || '';
    const id = (/\/anime\/([^/?#]+)/.exec(href) || [])[1] || (/\u015fu an/i.test(card.textContent) ? String(a.ID) : '');
    if (!id || order.has(n)) continue;
    order.set(n, {n, id, independent:/Ana Hikayeden Ba\u011f\u0131ms\u0131z/i.test(card.textContent)});
  }
  if (!order.size && Date.now() - started < 6000) return null;
  return {id:String(a.ID), name:a.name, name_tr:a.name_tr, name_jp:a.name_jp, sef:a.sef, type:a.type, quality:a.quality,
    tmdb_id:a.tmdb_id, seasons:(a.seasons || []).map(s => ({number:s.number,
      episodes:(s.episodes || []).map(e => ({number:e.number, quality:e.quality}))})),
    order:[...order.values()].sort((x, y) => x.n - y.n).slice(0, 60)};
}
async function aniziumLookup() {
  if (!api.scripting) return;
  const client = await seasonClient();
  let reply;
  try { reply = await bridgeJSON('/anizium/lookup/next?client=' + encodeURIComponent(client), {signal:AbortSignal.timeout(15000)}); }
  catch { return; }   // app closed or older: nothing to do
  const task = reply?.next;
  if (!task?.id) return;
  const post = body => bridgeJSON('/anizium/lookup/result', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({id:task.id, client, candidates:[], ...body})});
  let tab;
  try {
    // ids: the pages of a series' "Sıra" list (anizium_lookup.pages), opened without a search
    const byIds = Array.isArray(task.ids) && task.ids.length;
    tab = await api.tabs.create({url: byIds ? 'about:blank'
      : 'https://anizium.co/search?value=' + encodeURIComponent(task.query), active:false});
    const found = byIds ? {ids:task.ids.map(String)} : await pagePoll(tab.id, () => {
      if (/^\/landing\b/.test(location.pathname)) return {landing:true};
      if (!/^\/search\b/.test(location.pathname) || document.readyState !== 'complete') return null;
      const ids = [...document.querySelectorAll('a[href^="/anime/"]')].map(a => a.getAttribute('href').split(/[/?#]/)[2]).filter(Boolean);
      return ids.length ? {ids:[...new Set(ids)]} : (performance.now() > 8000 ? {ids:[]} : null);
    }, [], 25000);
    if (found?.landing) return post({error:"Anizium'da giriş yapılmamış"});
    const candidates = [];
    for (const id of (found?.ids || []).slice(0, byIds ? 40 : 5)) {
      await api.tabs.update(tab.id, {url:'https://anizium.co/anime/' + encodeURIComponent(id)});
      const info = await pagePoll(tab.id, aniziumAnimePage, [id, Date.now()], 20000);
      if (info) candidates.push(info);
    }
    return post({candidates, error: found ? '' : 'Arama sayfası açılmadı'});
  } catch (e) {
    return post({error:String(e?.message || e).slice(0, 200)});
  } finally {
    if (tab) try { await api.tabs.remove(tab.id); } catch {}
  }
}

async function startSeasonAlarm() {
  try { await api.alarms.create('season-queue', {periodInMinutes:1}); }
  catch (error) { reportBackgroundError(error); }
}
if (api.alarms) {
  startSeasonAlarm();
  api.alarms.onAlarm.addListener(async alarm => {
    if (alarm.name !== 'season-queue' || !(await api.storage.local.get('animeFeatures')).animeFeatures) return;
    seasonTick(); aniziumLookupTick();
  });
}

// ---------- Settings ----------
async function getSettings() {
  const { settings: saved } = await api.storage.local.get('settings');
  return Object.assign({}, DEFAULTS, saved);
}
async function setSettings(changes) {
  const merged = Object.assign(await getSettings(), changes);
  await api.storage.local.set({ settings: merged });
}
function base(settings) {
  return 'http://127.0.0.1:' + settings.port;
}
// Every bridge request carries these headers. A web page cannot add custom headers without a CORS preflight,
// and the bridge answers preflights only for extension origins (Chrome leaves out Origin on some extension GETs,
// so Origin alone proves nothing). The id lets the app allow this Chromium extension to use its native host.
const BRIDGE_HEADERS = Object.freeze({ 'X-MCDM-Extension': BROWSER, 'X-MCDM-Extension-Id': api.runtime.id });

// ---------- Talking to the app ----------
const PING_TIMEOUT_MS = 1200;
// After an in-app update (updater.py) the app rewrites the prepared extension folder; reloading picks the new files
// up. Once per app version, so a folder the app did not refresh (loaded from elsewhere) can't make a reload loop.
async function followAppVersion(version) {
  const mine = api.runtime.getManifest().version;
  if (typeof version !== 'string' || !version || version === mine) return;
  const { reloadedFor } = await api.storage.local.get('reloadedFor');
  if (reloadedFor === version) return;
  await api.storage.local.set({ reloadedFor: version });
  api.runtime.reload();
}
async function ping(settings) {
  try {
    const cfg = settings || await getSettings();
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), PING_TIMEOUT_MS);
    const res = await fetch(`${base(cfg)}/ping?browser=${BROWSER}`,
      { headers: BRIDGE_HEADERS, cache: 'no-store', signal: timeout.signal }).finally(() => clearTimeout(timer));
    if (!res.ok) return null;
    const answer = await res.json();
    if (answer?.active > 0) startProgress();
    if (Array.isArray(answer?.captureExtensions)) await api.storage.local.set({ captureExtensions: answer.captureExtensions });
    // Ayarlar ▸ Genel ▸ Anime özellikleri: the anime content scripts show their panels only when this is true
    await api.storage.local.set({ animeFeatures: answer?.animeFeatures === true });
    await followAppLanguage(answer?.language);
    await followAppVersion(answer?.version);
    return answer;
  } catch {
    return null;
  }
}
async function bridgeJSON(path, init = {}) {
  const url = base(await getSettings()) + path;
  const res = await fetch(url, Object.assign({ cache: 'no-store' }, init, { headers: Object.assign({}, BRIDGE_HEADERS, init.headers) }));
  return res.json();
}
// POSTs a JSON body to the app; when the app is not running it is started once and the request repeated.
async function postToApp(cfg, path, body) {
  const send = () => fetch(base(cfg) + path, { method: 'POST', body, headers: Object.assign({ 'Content-Type': 'application/json' }, BRIDGE_HEADERS) });
  let res;
  try {
    res = await send();
  } catch (err) {
    if (!cfg.autoLaunch || !(await ensureApp(cfg))) throw err;
    res = await send();
  }
  const reply = await res.json();
  if (!reply.ok) throw new Error(reply.error || 'app error');
  return reply;
}

// ---------- Progress badge and the popup's download list ----------
// Also keeps the popup history's states in step with the app's list.
async function getDownloads() {
  try {
    const items = (await bridgeJSON('/downloads'))?.items || [];
    const { history = [] } = await api.storage.local.get('history');
    const byId = new Map();
    for (const h of history) if (!byId.has(h.id)) byId.set(h.id, h);
    let dirty = false;
    for (const { id, state } of items) {
      const h = byId.get(id);
      if (h && h.state !== state) { h.state = state; dirty = true; }
    }
    if (dirty) await api.storage.local.set({ history });
    return items;
  } catch {
    return [];
  }
}
async function downloadAction(id, action) {
  try {
    const result = await bridgeJSON('/action', { method: 'POST', body: JSON.stringify({ id, action }),
      headers: { 'Content-Type': 'application/json' } });
    tickProgress();
    return result;
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}
const RUNNING = new Set(['downloading', 'probing']);
const BADGE_BLUE = '#2f6feb', BADGE_GREEN = '#2ebd59';
let progressTimer = null;
let globalBadgeOn = false;
async function paintBadge(text, color, tabId) {
  const where = tabId === undefined ? {} : { tabId };
  try {
    await api.action.setBadgeText({ ...where, text });
    if (color) await api.action.setBadgeBackgroundColor({ ...where, color });
  } catch {}
}
// Tabs normally show their own media count; while downloads run they all show the global progress instead.
async function showGlobalBadgeEverywhere(enabled) {
  let tabs;
  try { tabs = await api.tabs.query({}); } catch { return; }
  for (const { id } of tabs) {
    let text = null;
    if (!enabled) {
      try { const count = (await visibleMedia(id)).length; text = count ? String(count) : ''; } catch { return; }
    }
    try { await api.action.setBadgeText({ tabId: id, text }); } catch {}
  }
}
function badgeTextFor(running) {
  if (running.length > 1) return `${running.length}↓`;
  const sized = running.filter((d) => d.total > 0);
  if (!sized.length) return '…';
  let done = 0, size = 0;
  for (const d of sized) { size += d.total; done += Math.min(d.received, d.total); }
  return `${Math.round((done / size) * 100)}%`;
}
async function tickProgress() {
  const running = (await getDownloads()).filter((d) => RUNNING.has(d.state));
  if (running.length) {
    if (!globalBadgeOn) { globalBadgeOn = true; await showGlobalBadgeEverywhere(true); }
    await paintBadge(badgeTextFor(running), BADGE_BLUE);
    return;
  }
  stopProgress();
  if (!globalBadgeOn) return;
  globalBadgeOn = false;
  await paintBadge('✓', BADGE_GREEN);
  setTimeout(async () => { await paintBadge('', BADGE_BLUE); await showGlobalBadgeEverywhere(false); }, 4000);
}
function startProgress() {
  if (progressTimer) return;
  tickProgress();
  // The polling fetch also keeps the MV3 service worker awake while downloads run.
  progressTimer = setInterval(tickProgress, 1500);
}
function stopProgress() {
  if (!progressTimer) return;
  clearInterval(progressTimer);
  progressTimer = null;
}

async function cookiesFor(url) {
  let jar;
  try { jar = await api.cookies.getAll({ url }); } catch { return { header: '', list: [] }; }
  return {
    header: jar.map(({ name, value }) => name + '=' + value).join('; '),
    list: jar.map(({ name, value, domain, path, secure, expirationDate }) =>
      ({ name, value, domain, path, secure: Boolean(secure), expirationDate: expirationDate || 0 })),
  };
}

function notify(title, body) {
  const text = String(body || '').slice(0, 200);
  try { api.notifications?.create?.('', { type: 'basic', title, message: text, iconUrl: 'icons/icon128.png' }); } catch {}
}
function notifyOffline() { notify(t('notifOfflineTitle'), t('notifOfflineBody')); }

// Applies the user's per-site rule (file name template and sub folder) to a download.
function namingFor(url, referer, filename, kind, rules) {
  let siteHost;
  try { siteHost = new URL(referer || url).hostname.toLowerCase(); }
  catch { return {}; }
  const domain = Object.keys(rules || {}).find((d) => siteHost === d || siteHost.endsWith(`.${d}`));
  const rule = domain === undefined ? null : rules[domain];
  if (!rule) return {};
  if (!(rule.name || rule.subdir)) return { rule };
  const ext = kind !== 'video' ? extOf(filename || url) : '';
  let stem = String(filename || guessName(url, ''));
  if (ext && stem.toLowerCase().endsWith('.' + ext.toLowerCase())) stem = stem.slice(0, -(ext.length + 1));
  const tokens = { title: stem, name: stem, host: siteHost };
  const name = String(rule.name || '{title}')
    .replace(/\{(title|name|host)\}/g, (_m, key) => tokens[key])
    .replace(/[\x00-\x1f<>:"/\\|?*]/g, '_')
    .replace(/[. ]+$/, '')
    .slice(0, 150);
  const subdir = String(rule.subdir || '').split(/[/\\]/)
    .filter((seg) => seg && seg !== '.' && seg !== '..')
    .map((seg) => seg.replace(/[\x00-\x1f<>:"|?*]/g, '_').replace(/[. ]+$/, ''))
    .filter(Boolean)
    .slice(0, 3)
    .join('/');
  return { filename: name ? `${name}${ext ? '.' + ext : ''}` : undefined, subdir, rule };
}

async function rememberDownload(id, url, name) {
  const stored = (await api.storage.local.get('history')).history || [];
  const entry = { id, url, name: name || url, state: 'queued', time: Date.now() };
  await api.storage.local.set({ history: [entry, ...stored].slice(0, 200) });
}

// An Instagram fbcdn clip is fetched from its post page when known, otherwise without byte-range parameters.
function instagramVideoSource(url, referer = '') {
  let media;
  try { media = new URL(url); } catch { return url; }
  if (!isFbcdnMp4(media)) return url;
  let page = null;
  try { if (referer) page = new URL(referer); } catch {}
  if (page && /(^|\.)instagram\.com$/i.test(page.hostname) && /^\/(?:reels?|p|tv)\/[^/]+/i.test(page.pathname)) {
    return `${page.origin}${page.pathname}`;
  }
  media.search = media.search.slice(1).split('&').filter((p) => !/^byte(?:start|end)(?:=|$)/i.test(p)).join('&');
  return media.href;
}
function isFbcdnMp4(u) {
  return /(^|\.)fbcdn\.net$/i.test(u.hostname) && /\.mp4$/i.test(u.pathname);
}
// Instagram serves a clip as two fbcdn .mp4 files, video only and audio only. Both name the same xpv_asset_id
// inside the base64 JSON "efg" query value; the audio file's vencode_tag contains "audio".
function instagramTrack(url) {
  try {
    const parsed = new URL(url);
    if (!isFbcdnMp4(parsed)) return null;
    const meta = JSON.parse(atob(parsed.searchParams.get('efg') || ''));
    if (!meta.xpv_asset_id) return null;
    return { asset: `${meta.xpv_asset_id}`, audio: /audio/i.test(meta.vencode_tag || ''), bitrate: +meta.bitrate || 0 };
  } catch (_) {
    return null;
  }
}

// Hands a download to the app.
async function sendToApp(request) {
  const { url, audioUrl, filename, filenameOverride, referer, kind, quiet, mediaAction, videoMaxHeight, videoContainer } = request;
  const cfg = await getSettings();
  const named = namingFor(url, referer, filename, kind, cfg.siteRules);
  const site = mediaAction ? (named.rule || {}) : {};
  const height = videoMaxHeight ?? site.videoMaxHeight;
  const isVideo = kind === 'video' || (Boolean(mediaAction) && Number.isInteger(height));
  // A captured video+audio pair is the exact clip; after scrolling, the tab URL may already show another reel.
  const pairedAudio = isVideo && audioUrl && audioUrl !== url ? audioUrl : '';
  const sourceUrl = isVideo && !pairedAudio ? instagramVideoSource(url, referer) : url;
  const jar = await cookiesFor(sourceUrl);
  const payload = {
    url: sourceUrl,
    audioUrl: pairedAudio || undefined,
    filename: filenameOverride || named.filename || (isVideo ? '' : filename || ''),
    subdir: named.subdir || '',
    referer: referer || '',
    kind: isVideo ? 'video' : 'file',
    videoMaxHeight: Number.isInteger(height) ? height : undefined,
    videoContainer: videoContainer || site.videoContainer || '',
    audioLanguage: cfg.audioLanguage,
    subtitleLanguages: cfg.subtitleLanguages,
    userAgent: navigator.userAgent,
    cookieHeader: jar.header,
    cookies: jar.list,
  };
  let reply;
  try {
    reply = await postToApp(cfg, '/download', JSON.stringify(payload));
  } catch (err) {
    quiet || notifyOffline();
    return { ok: false, error: String(err) };
  }
  await rememberDownload(reply.id, sourceUrl, payload.filename).catch(() => {});
  quiet || notify(t(isVideo ? 'notifVideoTitle' : 'notifSentTitle'), filename || url);
  startProgress();
  return { ok: true, id: reply.id };
}

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
// Resolves once the app really runs a handed-over download. false = the server turned the app away
// (a one-time ticket the browser already used, one connection per IP and the like).
async function appStarted(id) {
  const deadline = Date.now() + 20000;
  const accepted = new Set(['completed', 'paused', 'queued']);
  while (Date.now() < deadline) {
    await sleep(600);
    const job = (await getDownloads()).find((d) => d.id === id);
    if (!job || job.state === 'failed' || job.state === 'cancelled') return false;
    if (accepted.has(job.state)) return true;
    if (job.state === 'downloading' && (job.received > 0 || job.total > 0)) return true;
  }
  return true;   // still connecting after 20 s; the app keeps it
}

// Starts the app over native messaging: Safari uses its app extension, the others the host the app registered
// in each browser's NativeMessagingHosts folder.
async function launchApp() {
  if (typeof api.runtime.sendNativeMessage !== 'function') return false;
  const host = IS_SAFARI ? 'application.id' : NATIVE_HOST;
  try {
    const answer = await api.runtime.sendNativeMessage(host, { action: 'launchApp' });
    return Boolean(answer?.ok);
  } catch {
    return false;
  }
}

// Same answer as ping(), but a stopped app is started first (waits up to ~12 s).
let pendingLaunch = null;
async function ensureApp(settings) {
  const running = await ping(settings);
  if (running) return running;
  pendingLaunch ??= launchAndWait(settings).finally(() => { pendingLaunch = null; });
  return pendingLaunch;
}
async function launchAndWait(settings) {
  if (!(await launchApp())) return null;
  for (const deadline = Date.now() + 12000; Date.now() < deadline;) {
    await sleep(500);
    const answer = await ping(settings);
    if (answer) return answer;
  }
  return null;
}

// ---------- Which file types the app takes (the app sends the list) ----------
function extOf(name) {
  const bare = String(name || '').split(/[?#]/, 1)[0];
  const dot = /\.([a-z0-9]{1,8})$/i.exec(bare);
  return dot ? dot[1].toLowerCase() : '';
}
function matchesCaptureTypes(app, filename, url) {
  const wanted = Array.isArray(app?.captureExtensions) ? app.captureExtensions : [];
  if (wanted.length === 0) return true;
  let urlPath = '';
  try { urlPath = new URL(url).pathname; } catch {}
  const ext = extOf(filename) || extOf(urlPath);
  return ext !== '' && wanted.includes(ext);
}

// ---------- Asking before a browser download goes to the app ----------
const pendingAsks = new Map();   // id -> resolve(true = app)
const ASK_TIMEOUT_MS = 120000;
// Opens ask.html in a small window; closing it or no answer keeps the download in the browser.
async function askUser(filename) {
  const id = crypto.randomUUID();
  const answer = new Promise((resolve) => pendingAsks.set(id, resolve));
  let win;
  try {
    win = await api.windows.create({ url: `${api.runtime.getURL('ask.html')}#${id}:${encodeURIComponent(filename)}`,
      type: 'popup', width: 440, height: 220, focused: true });
  } catch {
    pendingAsks.delete(id);
    return true;   // no window API (Safari): behave as before
  }
  const onRemoved = (winId) => { if (winId === win.id) pendingAsks.get(id)?.(false); };
  api.windows.onRemoved.addListener(onRemoved);
  const timer = setTimeout(() => pendingAsks.get(id)?.(false), ASK_TIMEOUT_MS);
  const toApp = await answer;
  clearTimeout(timer);
  pendingAsks.delete(id);
  api.windows.onRemoved.removeListener(onRemoved);
  api.windows.remove(win.id).catch(() => {});
  return toApp;
}

// ---------- Taking over browser downloads ----------
async function interceptDownload(item) {
  const cfg = await getSettings();
  const url = item.finalUrl || item.url;
  const tooSmall = cfg.minSizeMB > 0 && item.totalBytes > 0 && item.totalBytes < cfg.minSizeMB * 1048576;
  if (!cfg.intercept || item.byExtensionId || !/^https?:/i.test(url) || tooSmall) return false;
  const name = item.filename || '';
  let app = await ping(cfg);
  // Ask only for a file type the app would take (list remembered from its last answer when it is closed).
  if (!matchesCaptureTypes(app || await api.storage.local.get('captureExtensions'), name, url)) return false;
  if (!app && !cfg.autoLaunch) return false;
  if (cfg.askBeforeIntercept && !(await askUser(name.split(/[\\/]/).pop() || url))) return false;
  app ||= await ensureApp(cfg);
  if (!app || !matchesCaptureTypes(app, name, url)) return false;
  // The browser keeps its connection (Chrome waits at the file-name step, Firefox keeps downloading) until the
  // app has really started, so a server that refuses the app leaves the browser's download untouched.
  const shortName = name.split(/[\\/]/).pop();
  const sent = await sendToApp({ url, filename: shortName, referer: item.referrer, kind: 'file', quiet: true });
  if (sent.ok !== true) return false;
  const dropFromApp = () => downloadAction(sent.id, 'remove');
  const started = await appStarted(sent.id);
  if (!started) {
    await dropFromApp();
    notify(t('notifFallbackTitle'), t('notifFallbackBody')); return false;
  }
  if (IS_FIREFOX && (await browserFinished(item.id))) {
    await dropFromApp();
    return true;
  }
  for (const step of [() => api.downloads.cancel(item.id), () => api.downloads.erase({ id: item.id })]) {
    try { await step(); } catch {}
  }
  notify(t('notifSentTitle'), shortName || url);
  return true;
}
// Firefox: a small file may already be complete in the browser; then the browser's copy wins.
async function browserFinished(id) {
  try {
    const [found] = await api.downloads.search({ id });
    return found?.state === 'complete';
  } catch {
    return false;
  }
}
const filenameStep = api.downloads?.onDeterminingFilename;
if (filenameStep) {
  filenameStep.addListener((item, suggest) => {
    const release = () => { try { suggest(); } catch {} };
    interceptDownload(item).then((took) => { if (!took) release(); }, (err) => { reportBackgroundError(err); release(); });
    return true;   // suggest() is called later
  });
} else if (api.downloads && api.downloads.onCreated) {
  // Firefox has no file-name step: its download is already running. It is left running (a pause would drop the
  // connection and one-time links cannot be reopened) until the app has started; interceptDownload then cancels it.
  api.downloads.onCreated.addListener((item) => interceptDownload(item).catch(reportBackgroundError));
}

// ---------- Media found on pages ----------
const memoryMedia = new Map(); // tabId -> Map(url -> entry), used when storage.session is missing
const mediaKey = (tabId) => `media:${tabId}`;
const MAX_MEDIA = 40;

async function readMedia(tabId) {
  if (!api.storage.session) return [...(memoryMedia.get(tabId)?.values() || [])];
  const key = mediaKey(tabId);
  return (await api.storage.session.get(key))[key] || [];
}
async function writeMedia(tabId, list) {
  if (api.storage.session) await api.storage.session.set({ [mediaKey(tabId)]: list });
  else memoryMedia.set(tabId, new Map(list.map((entry) => [entry.url, entry])));
  const count = (await visibleMedia(tabId, list)).length;
  await paintBadge(count ? `${count}` : '', BADGE_BLUE, tabId);
}
async function clearMedia(tabId) {
  if (api.storage.session) await api.storage.session.remove(mediaKey(tabId));
  await writeMasters(tabId, null);
  memoryMedia.delete(tabId);
  await paintBadge('', null, tabId);
}
async function hideMedia(tabId, key) {
  const kept = (await readMedia(tabId)).filter((m) => m.key !== key);
  await writeMedia(tabId, kept);
}

const VOLATILE_PARAMS = ['range', 'bytes', 'start', 'end', 'rn', 'rbuf', 'r', '_', 'bytestart', 'byteend'];
function normalizeKey(url) {
  let u;
  try { u = new URL(url); } catch { return url; }
  for (const p of VOLATILE_PARAMS) u.searchParams.delete(p);
  const query = u.searchParams.toString();
  return u.origin + u.pathname + (query && `?${query}`);
}

// ---------- HLS main playlists ----------
// A main playlist names one list per quality and, on many sites, a separate one for the sound. A quality's own list is
// then a silent video (user, 2026-12-28), so the lists of a known main playlist are not offered on their own.
const memoryMasters = new Map();   // tabId -> {key of the main playlist: {children: [keys], height}}
const mastersKey = (tabId) => `masters:${tabId}`;
async function readMasters(tabId) {
  if (!api.storage.session) return memoryMasters.get(tabId) || {};
  const key = mastersKey(tabId);
  return (await api.storage.session.get(key))[key] || {};
}
async function writeMasters(tabId, masters) {
  if (!api.storage.session) masters ? memoryMasters.set(tabId, masters) : memoryMasters.delete(tabId);
  else if (masters) await api.storage.session.set({ [mastersKey(tabId)]: masters });
  else await api.storage.session.remove(mastersKey(tabId));
}
// -> {children, height} of a main playlist, null for a plain list of segments.
function parseMaster(text, url) {
  if (!/^\uFEFF?\s*#EXTM3U/.test(text || '') || !/^#EXT-X-STREAM-INF:/m.test(text)) return null;
  const own = normalizeKey(url), children = new Set();
  const add = (address) => { try { children.add(normalizeKey(new URL(address, url).href)); } catch {} };
  let height = 0, variant = false;
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith('#EXT-X-STREAM-INF:')) {
      variant = true;
      height = Math.max(height, Number(line.match(/RESOLUTION=\d+x(\d+)/)?.[1]) || 0);
    } else if (line.startsWith('#EXT-X-MEDIA:')) {
      const address = line.match(/TYPE=(?:AUDIO|VIDEO)\b/) && line.match(/URI="([^"]+)"/)?.[1];
      if (address) add(address);
    } else if (line && !line.startsWith('#') && variant) { add(line); variant = false; }
  }
  children.delete(own);
  return children.size ? { children: [...children], height } : null;
}
let masterWrites = Promise.resolve();   // one at a time: two playlists learned together must not overwrite each other
async function learnMaster(tabId, entry) {
  let text = '';
  // The page's own frame asks first: the server may check the Referer, which an extension page cannot send.
  try { text = await api.tabs.sendMessage(tabId, { type: 'readPlaylist', url: entry.url }, { frameId: entry.frameId >= 0 ? entry.frameId : 0 }) || ''; } catch {}
  if (typeof text !== 'string' || !text) {
    try {
      const res = await fetch(entry.url, { credentials: 'include', signal: AbortSignal.timeout(8000) });
      text = res.ok ? await res.text() : '';
    } catch { return; }
  }
  const master = parseMaster(text, entry.url);
  if (!master) return;
  masterWrites = masterWrites.then(async () => {
    const list = await readMedia(tabId);
    if (!list.some((m) => m.key === entry.key)) return;   // the tab moved on meanwhile
    await writeMasters(tabId, { ...await readMasters(tabId), [entry.key]: master });
    const count = (await visibleMedia(tabId, list)).length;
    await paintBadge(count ? `${count}` : '', BADGE_BLUE, tabId);
  }).catch(reportBackgroundError);
  await masterWrites;
}
// What the popup and the page panel show. The season queue keeps reading the full list: it asks for an exact quality.
async function visibleMedia(tabId, list) {
  const items = list || await readMedia(tabId);
  const masters = await readMasters(tabId);
  const present = items.filter((m) => masters[m.key]);
  if (!present.length) return items;
  const hidden = new Set(present.flatMap((m) => masters[m.key].children));
  return items.filter((m) => !hidden.has(m.key))
    .map((m) => (masters[m.key] ? { ...m, master: true, ...(masters[m.key].height ? { height: masters[m.key].height, width: 0 } : {}) } : m))
    .sort((a, b) => Number(Boolean(b.master)) - Number(Boolean(a.master)));
}

// The DOM scan names the frame that really plays the media. Network hits may come from an older frame,
// so they can move the owner only while no DOM scan has claimed it.
function ownerFrame(current, info) {
  const usable = Number.isInteger(info.frameId) && info.frameId >= 0 && (info.fromDom || !current.fromDom);
  const from = usable ? info : current;
  return { frameId: from.frameId, fromDom: Boolean(from.fromDom) };
}
// Folds a repeated sighting into the stored entry; null when nothing new was learned.
function mergeMedia(known, info, fresh) {
  const next = { ...known };
  let learned = false;
  const owner = ownerFrame(known, info);
  if (owner.frameId !== known.frameId || owner.fromDom !== Boolean(known.fromDom)) { Object.assign(next, owner); learned = true; }
  for (const field of ['thumbnail', 'pageUrl', 'label']) {   // the first label wins: it was read when the file loaded
    if (info[field] && !next[field]) { next[field] = info[field]; learned = true; }
  }
  if (info.language && info.language !== next.language) { next.language = info.language; learned = true; }
  if ((info.height || 0) > (next.height || 0)) { next.height = info.height; next.width = info.width || 0; learned = true; }
  const placeholder = next.name === guessName(info.url, info.type);
  if (info.name && (placeholder || (fresh.kind === 'subtitle' && !next.name.includes('[')))) { next.name = info.name; learned = true; }
  if ((info.size || 0) > (next.size || 0)) { Object.assign(next, fresh, owner, { name: next.name || fresh.name }); learned = true; }
  return learned ? next : null;
}
// The dub or subtitle language the player had selected when it fetched this file; '' when the frame has no such menu.
async function playerLabel(tabId, frameId, kind) {
  try { return String(await api.tabs.sendMessage(tabId, { type: 'playerLabel', subtitle: kind === 'subtitle' }, { frameId }) || '').slice(0, 20); }
  catch { return ''; }
}
// A quality written in the address ("/720p/") beats the size read from the player, which may still show the previous file.
function withUrlHeight(info) {
  if (info.kind === 'subtitle' || /^audio\//i.test(info.type || '')) return info;
  let path;
  try { path = new URL(info.url).pathname; } catch { return info; }
  const height = Number(path.match(/(?<!\d)(2160|1440|1080|720|480|360|240|144)p(?![a-z0-9])/i)?.[1]) || 0;
  return !height || height === info.height ? info : { ...info, height, width: 0 };
}
async function addMedia(tabId, info) {
  if (tabId < 0 || !/^https?:\/\//i.test(info.url || '')) return;
  if (!(await getSettings()).sniff) return;
  const url = instagramVideoSource(info.url);
  const track = instagramTrack(url);
  if (track) return addInstagramTrack(tabId, info, url, track);
  info = withUrlHeight(info);
  const key = normalizeKey(url);
  const fresh = { ...info, url, key, name: info.name || guessName(info.url, info.type) };
  const known = (await readMedia(tabId)).find((m) => m.key === key);
  if (!known && !fresh.label && Number.isInteger(info.frameId) && info.frameId >= 0) {
    fresh.label = await playerLabel(tabId, info.frameId, fresh.kind);
  }
  const merged = known ? mergeMedia(known, info, fresh) : fresh;
  if (!merged) return;
  // Re-read: another event may have changed the list meanwhile.
  const latest = await readMedia(tabId);
  const at = latest.findIndex((m) => m.key === key);
  if (known) {
    if (at < 0) return;
    latest[at] = merged;
  } else {
    if (at >= 0) return;
    latest.unshift(merged);
  }
  await writeMedia(tabId, latest.slice(0, MAX_MEDIA));
  if (!known && fresh.kind === 'hls') learnMaster(tabId, fresh).catch(reportBackgroundError);
}

// One entry per Instagram clip: its best video track (highest bitrate seen) plus the matching audio track.
async function addInstagramTrack(tabId, info, url, track) {
  const key = `ig:${track.asset}`;
  const list = await readMedia(tabId);
  let clip = list.find((m) => m.key === key);
  if (!clip) {
    clip = { ...info, url, key, type: 'video/mp4', name: info.name || `instagram-${track.asset}.mp4`, bitrate: -1 };
    list.unshift(clip);
    list.splice(MAX_MEDIA);
  }
  if (track.audio ? clip.audioUrl === url : track.bitrate <= clip.bitrate) return;
  if (track.audio) clip.audioUrl = url;
  else Object.assign(clip, { url, bitrate: track.bitrate, size: info.size || 0 });
  await writeMedia(tabId, list);
}

const EXT_TAIL = /\.[a-z0-9]{2,5}$/i;
const SCRIPT_EXTS = new Set(['php', 'asp', 'aspx', 'jsp', 'cgi', 'do', 'action']);
const SUBTITLE_FORMATS = { vtt: 'vtt', webvtt: 'vtt', srt: 'srt', ass: 'ass', ssa: 'ssa', sub: 'sub', ttml: 'ttml' };
const TYPE_EXTS = {
  'video/mp4': 'mp4', 'video/webm': 'webm', 'video/quicktime': 'mov', 'audio/mpeg': 'mp3', 'audio/mp4': 'm4a',
  'text/vtt': 'vtt', 'text/x-ssa': 'ass', 'text/x-ass': 'ass', 'application/x-subrip': 'srt', 'application/ttml+xml': 'ttml',
};
const lookup = (table, key) => (Object.hasOwn(table, key) ? table[key] : '');
// Picks a readable file name: the last path part, a file=/name= query value for script URLs, or a type-based extension.
function guessName(url, type) {
  let u, name;
  try {
    u = new URL(url);
    name = decodeURIComponent(u.pathname.split('/').filter(Boolean).pop() || '') || u.hostname;
  } catch {
    return url;
  }
  const query = (...keys) => keys.map((k) => u.searchParams.get(k)).find(Boolean) || '';
  const named = query('file', 'filename', 'name');
  if (EXT_TAIL.test(named)) {
    const pathExt = name.split('.').pop().toLowerCase();
    const scriptOrBare = !EXT_TAIL.test(name) || SCRIPT_EXTS.has(pathExt);
    if (scriptOrBare || (SUBTITLE_EXT.test(named) && !SUBTITLE_EXT.test(name))) name = named.split(/[/\\]/).pop();
  }
  if (!EXT_TAIL.test(name)) {
    const format = lookup(SUBTITLE_FORMATS, query('format', 'ext').toLowerCase());
    if (format) name += '.' + format;
  }
  if (!EXT_TAIL.test(name) && type) {
    const fromType = lookup(TYPE_EXTS, type.toLowerCase());
    if (fromType) name += '.' + fromType;
  }
  return name;
}

function headerVal(headers, wanted) {
  for (const { name, value } of headers || []) if (name.toLowerCase() === wanted) return value;
  return '';
}
const PLAYLIST_HLS = /\.m3u8(?=[?#]|$)/i;
const PLAYLIST_DASH = /\.mpd(?=[?#]|$)/i;
const SUBTITLE_QUERY = /[?&](?:format|type|ext|file|filename|name)=[^&#]*\.(?:vtt|srt|ass|ssa|sub|ttml)|[?&](?:format|type|ext)=(?:vtt|webvtt|srt|ass|ssa|sub|ttml)/i;
const SUBTITLE_TYPE = /text\/(?:vtt|x-ssa|x-ass)|application\/(?:x-subrip|ttml\+xml)/;
// 'hls' | 'dash' | 'subtitle' | 'media', or null for anything not worth listing (segments, pages, images...).
function classify(url, contentType) {
  const ct = String(contentType || '').toLowerCase();
  if (PLAYLIST_HLS.test(url) || ct.includes('mpegurl')) return 'hls';
  if (PLAYLIST_DASH.test(url) || ct.includes('dash+xml')) return 'dash';
  if (FRAGMENT.test(url)) return null;
  if (SUBTITLE_EXT.test(url) || SUBTITLE_QUERY.test(url) || SUBTITLE_TYPE.test(ct)) return 'subtitle';
  if (/^(?:video|audio)\//.test(ct)) return /mp2t|iso\.segment|x-mpegurl/.test(ct) ? null : 'media';
  return ct.includes('octet-stream') && MEDIA_EXT.test(url) ? 'media' : null;
}

const MIN_MEDIA_BYTES = 300 * 1024;
function onMediaHeaders(res) {
  if (res.tabId < 0 || res.statusCode >= 400) return;
  let host = '';
  try { host = new URL(res.url).hostname; } catch {}
  if (host && IGNORED_HOSTS.test(host)) return;
  const type = headerVal(res.responseHeaders, 'content-type');
  const kind = classify(res.url, type);
  if (!kind) return;
  const range = /\/(\d+)/.exec(headerVal(res.responseHeaders, 'content-range'));
  const size = range ? Number.parseInt(range[1], 10) : (Number.parseInt(headerVal(res.responseHeaders, 'content-length'), 10) || 0);
  if (kind === 'media' && size > 0 && size < MIN_MEDIA_BYTES) return;
  addMedia(res.tabId, { url: res.url, type: type.split(';')[0], size, kind, time: Date.now(), frameId: res.frameId })
    .catch(reportBackgroundError);
}
const headersEvent = api.webRequest && api.webRequest.onHeadersReceived;
if (headersEvent) {
  headersEvent.addListener(onMediaHeaders,
    { types: ['main_frame', 'sub_frame', 'object', 'xmlhttprequest', 'media', 'other'], urls: ['<all_urls>'] },
    ['responseHeaders']);
}

api.tabs.onUpdated.addListener((tabId, change) => {
  if (change.status === 'loading' && change.url) clearMedia(tabId).catch(reportBackgroundError);
});
api.tabs.onRemoved.addListener((tabId) => clearMedia(tabId).catch(reportBackgroundError));

// ---------- Right-click menu and keyboard commands ----------
const menus = api.menus ?? api.contextMenus;
const MENU_ITEMS = [
  { id: 'dm-link', title: 'menuDownloadLink', contexts: ['link', 'video', 'audio', 'image'] },
  { id: 'dm-page-video', title: 'menuPageVideo', contexts: ['page', 'video', 'frame', 'action'] },
  { id: 'dm-grab', title: 'menuGrab', contexts: ['page', 'frame', 'selection', 'action'] },
];
// Startup and onInstalled/onStartup both rebuild the menu: run one rebuild at a time, or the second removeAll lands
// before the first one's create calls and Chrome logs "Cannot create item with duplicate id".
let menuRebuild = Promise.resolve();
function createMenus() {
  if (!menus) return;
  menuRebuild = menuRebuild.then(() => new Promise(done => {
    let built = false;
    const build = () => {
      if (built) return;
      built = true;
      for (const item of MENU_ITEMS) {
        // the callback reads lastError: a create failure is reported there, not thrown
        try { menus.create({ ...item, title: t(item.title) }, () => void api.runtime.lastError); } catch {}
      }
      done();
    };
    // Chrome and Safari call back when removeAll is done; Firefox's browser.menus returns a promise instead.
    try {
      const pending = IS_FIREFOX ? menus.removeAll() : menus.removeAll(build);
      if (typeof pending?.then === 'function') pending.then(build, build);
    } catch {
      build();
    }
  }));
}
const onLifecycle = () => languageReady.then(() => { createMenus(); ping(); });
api.runtime.onInstalled.addListener(onLifecycle);
api.runtime.onStartup?.addListener(onLifecycle);
api.commands?.onCommand.addListener(async (name) => {
  const focusedTab = async () => (await api.tabs.query({ active: true, currentWindow: true }))[0];
  if (name === 'download-page-video') {
    const page = await focusedTab();
    const pageUrl = page?.url || '';
    if (/^https?:/i.test(pageUrl)) await sendToApp({ url: pageUrl, referer: pageUrl, kind: 'video' });
    return;
  }
  if (name !== 'open-panel') return;
  const tab = await focusedTab().catch(() => null);
  let opener = null;
  if (api.sidePanel?.open && tab?.windowId != null) opener = () => api.sidePanel.open({ windowId: tab.windowId });
  else if (api.sidebarAction?.open) opener = () => api.sidebarAction.open();
  const shown = opener ? Promise.resolve().then(opener) : Promise.reject(new Error('no side panel'));
  await shown.catch(() => notify(t('popupOpenPanel'), t('popupPanelUnavailable')));
});
menus?.onClicked.addListener((click, tab) => {
  const pageUrl = click.pageUrl || tab?.url;
  switch (click.menuItemId) {
    case 'dm-link': {
      const target = click.linkUrl || click.srcUrl;
      if (target) sendToApp({ url: target, referer: pageUrl, kind: 'file' });
      break;
    }
    case 'dm-page-video':
      if (pageUrl) sendToApp({ url: pageUrl, referer: pageUrl, kind: 'video' });
      break;
    case 'dm-grab':
      grabPage(tab, click);
      break;
  }
});

// ---------- Grab all links of a page ----------
// The clicked frame's content script lists the page's links (only the selected part when there is a selection);
// the app shows them in its grabber window. Cookies go along so same-site links work.
async function grabPage(tab, info) {
  if (!tab || !tab.id) return;
  let found = null;
  try {
    found = await api.tabs.sendMessage(tab.id, { type: 'collectLinks', selection: Boolean(info?.selectionText) },
      { frameId: info?.frameId || 0 });
  } catch {}
  if (!Array.isArray(found?.links)) {
    notify(t('notifGrabFailTitle'), t('notifGrabFailBody'));
    return;
  }
  const cfg = await getSettings();
  const jar = await cookiesFor(found.pageUrl);
  const body = JSON.stringify({ pageUrl: found.pageUrl, title: found.title, links: found.links,
    userAgent: navigator.userAgent, cookieHeader: jar.header });
  try { await postToApp(cfg, '/grab', body); } catch { notifyOffline(); }
}

// ---------- Messages from the popup, side panel and content scripts ----------
api.runtime.onMessage.addListener((msg, sender, reply) => {
  const handle = Object.hasOwn(MESSAGE_HANDLERS, msg?.type) ? MESSAGE_HANDLERS[msg.type] : null;
  Promise.resolve()
    .then(() => (handle ? handle(msg, sender) : null))
    .then(reply, (err) => reply({ ok: false, error: String(err) }));
  return true;   // the answer comes asynchronously
});
const OK = Object.freeze({ ok: true });
const MESSAGE_HANDLERS = {
  async status() {
    const cfg = await getSettings();
    const app = await ping(cfg);
    const remembered = app ? null : (await api.storage.local.get('captureExtensions')).captureExtensions;
    return {
      online: Boolean(app), app, settings: cfg, isSafari: IS_SAFARI,
      clickIntercept: !api.downloads?.onDeterminingFilename,
      canLaunch: Boolean(api.runtime.sendNativeMessage),
      captureExtensions: app?.captureExtensions || remembered || [],
    };
  },
  async seasonPreview(msg, sender) {
    if (!sender.tab || sender.frameId !== 0 || !isSeasonPage(sender.tab.url)) throw new Error('Unsupported page');
    const d = msg.descriptor;
    if (!d || !sameEpisode(d.url, sender.tab.url)) throw new Error('Page changed');
    if (!(await ensureApp(await getSettings()))) throw new Error('Uygulama açılamadı.');
    const items = await readMedia(sender.tab.id);
    const task = {season:d.season, episode:Number(new URL(d.url).searchParams.get('episode')), height:0, language:'tur'};
    const sample = chooseSeasonMedia(items, task, d.playerLanguage) || chooseSeasonMedia(items, {...task, language:'eng'}, d.playerLanguage);
    return bridgeJSON('/seasons/preview', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...d, sampleSize:Number(sample?.video.size) || 0, client:await seasonClient()})});
  },
  async seasonPulse(msg, sender) {
    if (!sender.tab || sender.frameId !== 0 || !isSeasonPage(sender.tab.url)) throw new Error('Unsupported page');
    return seasonTick(sender.tab);
  },
  async animecixOpen(msg, sender) {
    let u;
    try { u = new URL(sender.tab?.url || ''); } catch {}
    if (sender.frameId !== 0 || u?.origin !== 'https://animecix.tv' || !/^\/titles\/\d+/.test(u.pathname)) throw new Error('Unsupported page');
    if (!(await ensureApp(await getSettings()))) throw new Error('Uygulama açılamadı.');
    return bridgeJSON('/animecix/open', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({url:u.href, title:String(msg.title || '').slice(0, 200)})});
  },
  async turkanimeOpen(msg, sender) {
    let u;
    try { u = new URL(sender.tab?.url || ''); } catch {}
    const archive = u && ((u.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(u.hostname)) ||
      (u.origin === 'https://spiritkiller.github.io' && u.pathname.startsWith('/TurkAnimeTV_Arsiv/')));
    if (sender.frameId !== 0 || !archive || !/^#\/anime\/[a-z0-9][a-z0-9-]*/.test(u.hash)) throw new Error('Unsupported page');
    if (!(await ensureApp(await getSettings()))) throw new Error('Uygulama açılamadı.');
    return bridgeJSON('/turkanime/open', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({url:u.href})});
  },
  getMedia: (msg, sender) => visibleMedia(sender.tab?.id ?? msg.tabId),
  hideMedia: async (msg) => { await hideMedia(msg.tabId, msg.key); return OK; },
  history: async () => (await api.storage.local.get('history')).history || [],
  clearHistory: async () => { await api.storage.local.remove('history'); return OK; },
  downloads: () => getDownloads(),
  action: (msg) => downloadAction(msg.id, msg.action),
  download: (msg) => sendToApp(msg),
  browserDownload: (msg) => openBrowserDownload(msg),
  setSettings: async (msg) => { await setSettings(msg.settings || {}); return OK; },
  launchApp: async () => ({ ok: await launchApp() }),
  pageMedia: (msg, sender) => collectPageMedia(msg, sender),
  askAnswer: async (msg) => { pendingAsks.get(msg.id)?.(msg.toApp === true); return OK; },
  askAlive: async () => OK,   // the open ask window keeps the service worker awake
};

const WORKER_HEIGHTS = [-2, -1, 0, 360, 480, 720, 1080, 1440, 2160];
// Opens the in-browser (WASM) download page for a media or HLS item; the job waits in storage under its id.
async function openBrowserDownload(msg) {
  const badHeight = msg.videoMaxHeight != null && !WORKER_HEIGHTS.includes(msg.videoMaxHeight);
  const badContainer = msg.videoContainer && !['mp4', 'mkv', 'webm', 'original'].includes(msg.videoContainer);
  if (!/^https?:\/\//i.test(msg.url || '') || !['hls', 'media'].includes(msg.kind) || badHeight || badContainer) {
    return { ok: false, error: 'Invalid browser download' };
  }
  const id = crypto.randomUUID();
  const key = 'browserJob:' + id;
  await api.storage.local.set({ [key]: { url: msg.url, kind: msg.kind, filename: String(msg.filename || '').slice(0, 160),
    videoMaxHeight: msg.videoMaxHeight || 0, videoContainer: msg.videoContainer || 'mp4' } });
  try {
    await api.tabs.create({ url: `${api.runtime.getURL('browser-download.html')}#${id}` });
    return OK;
  } catch (error) {
    await api.storage.local.remove(key);
    return { ok: false, error: String(error) };
  }
}

// Media the content scripts found in the DOM; a DOM find also fixes which frame owns the entry.
async function collectPageMedia(msg, sender) {
  const tabId = sender.tab?.id;
  if (tabId === undefined) return OK;
  for (const found of msg.items || []) {
    const kind = found.kind || classify(found.url, found.type || '');
    if (!kind && !MEDIA_EXT.test(found.url) && !SUBTITLE_EXT.test(found.url)) continue;
    await addMedia(tabId, {
      url: found.url, type: found.type || '', size: 0, kind: kind || 'media', time: Date.now(), name: found.name,
      pageUrl: found.pageUrl || '', language: String(found.language || '').slice(0, 20), label: String(found.label || '').slice(0, 20),
      // A web address, or the small still content.js cut from the video (capped so storage stays small).
      thumbnail: /^https?:\/\//i.test(found.thumbnail || '') ||
        (/^data:image\/(jpeg|png);base64,/.test(found.thumbnail || '') && found.thumbnail.length < 60000) ? found.thumbnail : '',
      width: Number(found.width) || 0, height: Number(found.height) || 0, frameId: sender.frameId, fromDom: true,
    });
  }
  return OK;
}
