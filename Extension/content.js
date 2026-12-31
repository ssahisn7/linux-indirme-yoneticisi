// Linux Download Manager — content script
// Two jobs: where the browser has no downloads API (Safari) it takes over clicks on file links, and it reports
// the page's <video>, <audio>, <source> and <track> addresses to the background script.
(() => {
  'use strict';
  const api = globalThis.browser ?? globalThis.chrome;
  // Link targets that look like downloads when the app has not sent its own list of file types.
  const DL_EXT = /\.(?:zip|rar|7z|tar|gz|tgz|bz2|xz|dmg|pkg|iso|exe|msi|apk|deb|rpm|jar|bin|img|pdf|epub|mobi|docx?|xlsx?|pptx?|csv|psd|ai|ttf|otf|woff2?|mp4|mkv|avi|mov|webm|mp3|flac|wav|m4a|aac|ogg)(?=[?#]|$)/i;
  const MEDIA_URL = /\.(?:mp4|m4v|webm|mov|mp3|m4a|m3u8|mpd)(?=[?#]|$)/i;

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

  // Last status answer from the background script (app online, settings, accepted file types).
  let state = { settings: { intercept: true }, online: false, clickIntercept: false };
  function refresh() {
    send({ type: 'status' }).then((answer) => { if (answer) state = answer; });
  }
  refresh();
  setInterval(refresh, 30 * 1000);

  function extensionOf(href) {
    const bare = href.split(/[?#]/, 1)[0];
    return (/\.([a-z0-9]{1,8})$/i.exec(bare)?.[1] || '').toLowerCase();
  }
  function wantedLink(link) {
    const types = state.captureExtensions || [];
    if (!types.length) return link.hasAttribute('download') || DL_EXT.test(link.href);
    const ext = extensionOf(link.href);
    return ext !== '' && types.includes(ext);
  }
  function shouldTakeClick(event) {
    const s = state.settings;
    if (!state.clickIntercept || !s?.intercept) return false;
    // With the app closed, the background script can still start it over native messaging first.
    if (!state.online && !(state.canLaunch && s?.autoLaunch)) return false;
    const modified = event.metaKey || event.ctrlKey || event.altKey || event.shiftKey;
    return !event.defaultPrevented && event.button === 0 && !modified;
  }
  let passThrough = null;   // a link clicked again by us after the app could not take its download
  document.addEventListener('click', (event) => {
    if (!shouldTakeClick(event)) return;
    const link = event.target?.closest?.('a[href]');
    if (!link) return;
    if (link === passThrough) { passThrough = null; return; }
    if (!/^https?:/i.test(link.href) || !wantedLink(link)) return;
    event.preventDefault();
    event.stopPropagation();
    const request = { type: 'download', url: link.href, filename: link.getAttribute('download') || '', referer: location.href, kind: 'file' };
    send(request).then((answer) => {
      if (answer?.ok) { if (!state.online) refresh(); return; }
      // The app could not take it: hand the click back to the browser.
      passThrough = link;
      link.click();
    });
  }, true);

  const reported = new Set();   // addresses (and page|poster pairs) already sent to the background script
  function siteVideoPage() {
    const host = location.hostname.toLowerCase(), path = location.pathname;
    return ((/(^|\.)youtube\.com$/.test(host) && (/^\/(watch|shorts|live)\b/.test(path))) ||
      (/(^|\.)vimeo\.com$/.test(host) && /^\/\d+/.test(path)) ||
      (/(^|\.)instagram\.com$/.test(host) && /^\/(reel|reels|p|tv)\//.test(path)) ||
      (/(^|\.)facebook\.com$/.test(host) && /\/(videos|watch)\b/.test(path)) ||
      (/(^|\.)(vk\.com|vkvideo\.ru)$/.test(host) && /\/video/.test(path)) ||
      (/(^|\.)bilibili\.(com|tv)$/.test(host) && /\/video\//.test(path)) ||
      (/(^|\.)kick\.com$/.test(host) && path.length > 1));
  }
  function instagramVideoPage(video) {
    if (!/(^|\.)instagram\.com$/.test(location.hostname)) return '';
    const link = video?.closest('article')?.querySelector('a[href*="/reel/"], a[href*="/reels/"], a[href*="/p/"]') ||
      video?.closest('a[href*="/reel/"], a[href*="/reels/"], a[href*="/p/"]');
    const url = new URL(link?.href || (siteVideoPage() ? location.href : ''), location.href);
    return /(^|\.)instagram\.com$/.test(url.hostname) && /^\/(reel|reels|p|tv)\//.test(url.pathname) ? url.href : '';
  }
  // Players like Instagram's show the post's still as a nearby <img> instead of a poster attribute.
  function nearbyImage(video) {
    for (let box = video?.parentElement, depth = 0; box && depth < 5; box = box.parentElement, depth++) {
      const img = [...box.querySelectorAll('img')].find((im) => /^https?:\/\//i.test(im.currentSrc || im.src) && im.naturalWidth >= 150);
      if (img) return img.currentSrc || img.src;
    }
    return '';
  }
  // Last resort: one small still from the video itself. MSE (blob:) players like Instagram's leave the canvas readable;
  // a cross-origin file taints it and toDataURL throws, so that video simply stays without a still.
  const frames = new WeakMap();
  function videoFrame(video) {
    if (!video) return '';
    const cached = frames.get(video);   // keyed by source too: players reuse one element for the next clip
    if (cached?.src === video.currentSrc) return cached.still;
    if (video.readyState < 2 || !video.videoWidth) return '';   // no picture yet: try again on a later scan
    let still = '';
    try {
      const canvas = document.createElement('canvas');
      canvas.width = 160; canvas.height = Math.round(160 * video.videoHeight / video.videoWidth) || 90;
      canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
      still = canvas.toDataURL('image/jpeg', 0.7);
    } catch { /* tainted canvas */ }
    frames.set(video, { src: video.currentSrc, still });
    return still;
  }
  let scannedHref = location.href;
  function scanMedia() {
    // In-page navigation (Instagram Reels scrolling) makes the background drop this tab's list: report everything again.
    if (location.href !== scannedHref) {
      scannedHref = location.href; reported.clear();
      setTimeout(() => { reported.clear(); scanMedia(); }, 1500);   // in case this scan landed before the background cleared
    }
    const items = [];
    const poster = document.querySelector('meta[property="og:image"]')?.content || '';
    // Instagram never updates og:image while Reels scroll, so there it names an older reel: use the video's own frame instead.
    const thumbnail = /^https?:\/\//i.test(poster) && !/(^|\.)instagram\.com$/.test(location.hostname) ? poster : '';
    if (siteVideoPage() && !reported.has('page:' + location.href + '|' + thumbnail)) {
      reported.add('page:' + location.href + '|' + thumbnail);
      items.push({ url: location.href, kind: 'video-page', name: document.title.slice(0, 120), thumbnail });
    }
    // These sites often publish the playable URL in metadata before a media element is attached.
    if (/(^|\.)(vimeo\.com|facebook\.com|instagram\.com|vk\.com|vkvideo\.ru|bilibili\.com|bilibili\.tv|kick\.com)$/.test(location.hostname)) {
      document.querySelectorAll('meta[property="og:video"], meta[property="og:video:url"], meta[name="twitter:player:stream"], video[data-src], source[data-src]').forEach((el) => {
        const raw = el.content || el.dataset.src;
        if (!raw) return;
        let url; try { url = new URL(raw, location.href).href; } catch { return; }
        if (!/^https?:\/\//i.test(url) || !MEDIA_URL.test(url) || reported.has(url)) return;
        reported.add(url);
        items.push({ url, kind: /\.m3u8(\?|#|$)/i.test(url) ? 'hls' : /\.mpd(\?|#|$)/i.test(url) ? 'dash' : 'media',
          name: document.title.slice(0, 120), thumbnail });
      });
    }
    for (const el of document.querySelectorAll('video, audio, source')) (() => {
      const src = el.currentSrc || el.src || el.getAttribute('src') || '';
      const video = el.tagName === 'VIDEO' ? el : el.closest('video');
      const image = /^https?:\/\//i.test(video?.poster || '') ? video.poster : nearbyImage(video) || videoFrame(video) || thumbnail;
      const page = video && instagramVideoPage(video);
      // The picture size belongs to the file that plays; a <source> of another quality must not get it.
      const playing = Boolean(video) && (el === video || video.currentSrc === src);
      // Unlinked Reels videos all fall back to the address bar; only the one playing is that reel (the rest are preloaded next ones).
      if (page && (page !== location.href || !video.paused) && !reported.has('page:' + page + '|' + image)) {
        reported.add('page:' + page + '|' + image);
        items.push({ url: page, kind: 'video-page', name: document.title.slice(0, 120), thumbnail: image });
      }
      const signature = 'media:' + src + '|' + (playing ? video.videoHeight || 0 : 0) + '|' + image;
      if (!src || !/^https?:/i.test(src) || reported.has(signature)) return;
      reported.add(signature);
      items.push({ url: src, type: el.getAttribute('type') || '', name: document.title ? document.title.slice(0, 80) : '', pageUrl: page,
        width: playing ? video.videoWidth || 0 : 0, height: playing ? video.videoHeight || 0 : 0, label: playerLabel(false),
        thumbnail: image });
    })();
    document.querySelectorAll('track').forEach((el) => {
      const trackKind = (el.kind || el.getAttribute('kind') || 'subtitles').toLowerCase();
      if (!['subtitles', 'captions'].includes(trackKind)) return;
      const src = el.src || el.getAttribute('src');
      if (!/^https?:/i.test(src || '') || reported.has(src)) return;
      reported.add(src);   // each subtitle file is reported once
      let label = el.label || el.srclang || '';
      let base = document.title ? document.title.slice(0, 80).trim() : 'subtitle';
      let name = label ? `${base} [${label}]` : base;
      const uPath = src.split(/[?#]/)[0];
      const m = uPath.match(/\.(vtt|srt|ass|ssa|sub|ttml)$/i)
             || src.match(/[?&](?:format|type|ext)=(vtt|webvtt|srt|ass|ssa|sub|ttml)/i)
             || src.match(/[?&](?:file|filename|name)=[^&#]*\.(vtt|srt|ass|ssa|sub|ttml)/i);
      let ext = (m && m[1]) ? m[1].toLowerCase() : 'vtt';
      if (ext === 'webvtt') ext = 'vtt';
      if (!name.toLowerCase().endsWith('.' + ext)) name += '.' + ext;
      const mime = { vtt: 'text/vtt', srt: 'application/x-subrip', ass: 'text/x-ass', ssa: 'text/x-ssa', ttml: 'application/ttml+xml' }[ext] || el.type || 'text/vtt';
      items.push({ url: src, type: mime, kind: 'subtitle', name, language: el.srclang || '', label: playerLabel(true) });
    });
    if (items.length) {
      send({ type: 'pageMedia', items });
    }
  }
  // Players such as Anizium's load a different file per dub or subtitle language and the URL does not say which, so
  // the player setting selected at capture time ("Ses" or "Alt Yazı Grubu") labels it.
  function playerLabel(subtitle) {
    const name = subtitle ? /^(alt yaz[ıi] grubu|subtitles?)$/i : /^(ses|audio)$/i;
    const label = Array.from(document.querySelectorAll('.art-setting-item-left-text'))
      .find((el) => name.test((el.textContent || '').trim()));
    return label?.closest('.art-setting-item')?.querySelector('.art-setting-item-right-tooltip')?.textContent?.trim() || '';
  }
  function seasonQuality(maxHeight) {
    const video = document.querySelector('video');
    if (!video) return null;
    const controls = Array.from(document.querySelectorAll('[data-plyr="quality"][value], [role="menuitemradio"], [role="menuitem"], button, .art-setting-item-left-text'));
    const buttons = controls.map(button => ({button, height:button.getAttribute('data-plyr') === 'quality'
      ? Number(button.value) : Number((button.textContent || '').trim().match(/^(\d{3,4})p(?:\s|\(|$)/i)?.[1])}))
      .filter(b => Number.isInteger(b.height) && b.height >= 144 && b.height <= 8640);
    const available = [...new Set(buttons.map(b => b.height))];
    const allowed = available.filter(n => !maxHeight || n <= maxHeight);
    if (!allowed.length) {
      const menu = controls.find(b => /^(kalite(?: tercihi)?|quality(?: preference)?)$/i.test((b.textContent || '').trim()))?.closest('.art-setting-item');
      if (menu) { menu.click(); return {ok:true, ready:false}; }
      return {ok:false, error:'Video bulundu ancak kalite menüsü okunamadı; düşük kalitede indirme başlatılmadı.'};
    }
    const height = Math.max(...allowed);
    const button = buttons.find(b => b.height === height).button;
    const playingHeight = Number((video.currentSrc || video.src || '').match(/(2160|1440|1080|720|480|360)p/i)?.[1]) || video.videoHeight;
    const artItem = button.closest('.art-setting-item');
    const ready = button.getAttribute('aria-checked') === 'true' || button.getAttribute('aria-selected') === 'true' || artItem?.classList.contains('art-current') || playingHeight === height;
    if (!ready) (artItem || button).click();
    return {ok:true, height, available, ready};
  }
  let seasonVideo = null;
  function seasonPlay(start) {
    if (window.top === window || !/\.anizium\.co$/.test(location.hostname)) return;
    const video = document.querySelector('video');
    if (start && video?.paused && !video.played.length) {
      seasonVideo = video;
      video.muted = true;
      Promise.resolve(video.play()).catch(() => {});
    } else if (!start && video && video === seasonVideo) {
      seasonVideo = null;
      if (video.muted) { video.pause(); video.muted = false; }
    }
  }
  // Site grabber: every file link of this frame (or of the selection), answered to the background script.
  api.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === 'episodeNames') {   // the popup asks for the same file names the page panel shows
      if (window.top !== window) return undefined;
      const title = seriesTitle();
      sendResponse((msg.items || []).map((m) => (title ? episodeFilename(title, location.href, m, pageHeading()) : '')));
      return undefined;
    }
    if (msg?.type === 'playerLabel') {   // asked for media the background script caught on the network
      const label = playerLabel(msg.subtitle);
      if (label) sendResponse(label);
      return undefined;
    }
    if (msg?.type === 'readPlaylist') {   // Firefox: content.fetch is the page's own fetch, with its Referer
      const read = typeof content !== 'undefined' && content?.fetch ? content.fetch.bind(content) : fetch;
      read(msg.url).then((r) => (r.ok ? r.text() : '')).then((text) => sendResponse(text.slice(0, 500000)), () => sendResponse(''));
      return true;
    }
    if (msg?.type === 'seasonQuality') {
      const result = seasonQuality(msg.height);
      if (result) sendResponse(result);
      return undefined;
    }
    if (msg?.type === 'seasonPlay') {
      seasonPlay(msg.start === true);
      return undefined;
    }
    if (!msg || msg.type !== 'collectLinks') return undefined;
    const sel = window.getSelection();
    const onlySel = msg.selection && sel && !sel.isCollapsed;
    const links = [];
    const add = (url, text) => {
      if (url && /^https?:/i.test(url) && links.length < 5000) links.push({ url, text: String(text || '').trim().slice(0, 200) });
    };
    const each = (selector, fn) => document.querySelectorAll(selector).forEach((el) => {
      if (!onlySel || sel.containsNode(el, true)) fn(el);
    });
    each('a[href], area[href]', (a) => add(a.href, a.textContent || a.title));
    each('img', (i) => add(i.currentSrc || i.src, i.alt));
    each('video, audio, source, track, embed', (e) => add(e.currentSrc || e.src, document.title));
    sendResponse({ pageUrl: location.href, title: document.title, links });
    return undefined;
  });

  scanMedia();
  // Players often set their source late: rescan on media events and for the first minute of the page.
  for (const type of ['play', 'canplay', 'loadedmetadata']) document.addEventListener(type, scanMedia, true);
  document.addEventListener('timeupdate', scanMedia, { capture: true, once: true });
  let rescans = 0;
  const rescanTimer = setInterval(() => {
    scanMedia();
    rescans += 1;
    if (rescans > 20) clearInterval(rescanTimer);
  }, 3000);
  let pendingScan = null;
  new MutationObserver(() => {
    if (pendingScan) return;
    pendingScan = setTimeout(() => { pendingScan = null; scanMedia(); }, 500);
  }).observe(document.documentElement, { childList: true, subtree: true, attributes: true,
    attributeFilter: ['src', 'data-src', 'content'] });
  window.addEventListener('popstate', scanMedia);
  window.addEventListener('hashchange', scanMedia);

  function episodeFilename(title, href, media, heading = '') {
    const page = new URL(href);
    let season = page.searchParams.get('season'), episode = page.searchParams.get('episode');
    if (!season && !episode) {   // address not updated yet: Anizium's heading is "<name> S1 B12" for series, bare name for films
      const shown = `${heading} ${title}`.match(/\bS(\d{1,3})\s*B(\d{1,3})\b|(\d{1,3})\.\s*Sezon\s+(\d{1,3})\.\s*Bölüm/i);
      if (shown) { season = shown[1] || shown[3]; episode = shown[2] || shown[4]; }
    }
    const numbered = /^\d{1,3}$/.test(season || '') && /^\d{1,3}$/.test(episode || '');
    if ((season || episode) && !numbered) return '';   // movies carry neither; a half or broken pair is unsafe
    if (GENERIC_TITLE.test(title || '')) return '';
    const series = title.replace(/\s+S\d{1,3}\s*B\d{1,3}\s*$/i, '').replace(/\s+\d+\.\s*Sezon\b.*$/i, '').replace(/\s+(?:film\s+)?[iİ]zle\b.*$|\s+[-|]\s+anizium\b.*$/i, '')
      .replace(/[<>:"/\\|?*\x00-\x1f]/g, ' ').trim().slice(0, 65);
    if (!series) return '';
    const base = numbered ? `${series} - S${season.padStart(2, '0')}E${episode.padStart(2, '0')}` : series;
    if (media.kind !== 'subtitle') return base;
    const ext = (media.name || '').match(/\.(vtt|srt|ass|ssa|sub|ttml)$/i)?.[1] ||
      new URL(media.url).pathname.match(/\.(vtt|srt|ass|ssa|sub|ttml)$/i)?.[1];
    return ext ? `${base}.${ext.toLowerCase()}` : '';
  }
  // Anizium first shows its generic site title ("Anizium - Türkçe Dublaj & 4K İzleme Platformu") and puts the series
  // title ("<Dizi> 1. Sezon 1. Bölüm İzle - Anizium") in later; a generic title is never used as a series name.
  const GENERIC_TITLE = /^\s*anizium\b|izleme platformu/i;
  function seriesTitle() {
    const candidates = [document.title, document.querySelector?.('meta[property="og:title"]')?.content,
      document.querySelector?.('h1')?.textContent];
    return candidates.map((text) => String(text || '').trim()).find((text) => text && !GENERIC_TITLE.test(text)) || '';
  }
  const pageHeading = () => String(document.querySelector?.('h1')?.textContent || '');

  function installPagePanel() {
    // shortcut: Anizium watch pages only; add other sites when their episode naming is needed.
    if (window.top !== window || location.hostname !== 'anizium.co' || !/^\/watch\/\d+\/?$/.test(location.pathname)) return;
    const host = document.createElement('aside');
    host.style.cssText = 'position:fixed;right:12px;bottom:12px;z-index:2147483647;width:340px;max-width:calc(100vw - 24px)';
    // Open shadow DOM lets accessibility/browser tools operate the controls; handlers require trusted clicks.
    const root = host.attachShadow({ mode: 'open' });
    const style = document.createElement('style');
    style.textContent = ':host{color-scheme:dark;font:14px Arial;color:#eee}details{background:#202124;border:1px solid #777;border-radius:8px;padding:10px}summary{cursor:pointer;font-weight:bold}section{max-height:45vh;overflow:auto}article{border-top:1px solid #666;margin-top:8px;padding-top:8px}input{box-sizing:border-box;width:100%;margin:6px 0;padding:6px}button{cursor:pointer;padding:6px;margin:3px}p{margin:8px 0;overflow-wrap:anywhere}button:disabled{cursor:default;opacity:.6}';
    const details = document.createElement('details');
    details.open = true;
    const summary = document.createElement('summary');
    summary.textContent = 'Linux Download Manager';
    const status = document.createElement('p');
    status.setAttribute('role', 'status');
    const refreshButton = document.createElement('button');
    refreshButton.textContent = 'Yakalanan medyayı yenile';
    const list = document.createElement('section');
    list.setAttribute('aria-label', 'Bölüm video ve altyazıları');
    details.append(summary, status, refreshButton, list);
    root.append(style, details);
    document.documentElement.appendChild(host);
    const rows = new Map();
    let busy = false;
    async function update() {
      if (busy) return;
      busy = true;
      try {
        const media = await send({ type: 'getMedia' });
        if (!Array.isArray(media)) { status.textContent = 'Eklenti bağlantısı yok. Eklentiyi ve sayfayı yeniden yükleyin.'; return; }
        status.textContent = !media.length ? 'Medya bekleniyor. Bölümü oynatıp altyazıyı etkinleştirin.'
          : seriesTitle() ? `${media.length} medya yakalandı. İndirme durumunu dosyanın altında izleyin.`
          : `${media.length} medya yakalandı. Dizi adı sayfada belirince dosya adları gelir.`;
        const downloads = await send({ type: 'downloads' });
        const history = await send({ type: 'history' });
        for (const m of media) {
          if (!['subtitle', 'media', 'hls', 'dash'].includes(m.kind)) continue;
          if (!['subtitle', 'hls', 'dash'].includes(m.kind) && !/^video\//i.test(m.type || '') && !/\.(mp4|m4v|webm|mkv|mov)(\?|#|$)/i.test(m.url)) continue;
          let row = rows.get(m.key);
          const filename = episodeFilename(seriesTitle(), location.href, m, pageHeading());
          if (row && !row.id && filename && filename !== row.filename && row.input.value === row.filename) {
            row.input.value = row.filename = filename;   // the site rewrote its address; a name the user typed is kept
          }
          if (!row) {
            if (!filename) continue;
            const article = document.createElement('article');
            const label = document.createElement('p');
            label.textContent = `${m.kind === 'subtitle' ? 'Altyazı' : 'Video'}: ${m.name || m.kind}`;
            const input = document.createElement('input');
            input.value = filename;
            input.setAttribute('aria-label', `${label.textContent} dosya adı`);
            const button = document.createElement('button');
            button.textContent = m.kind === 'subtitle' ? 'Altyazıyı indir' : 'Videoyu indir';
            const progress = document.createElement('p');
            progress.setAttribute('role', 'status');
            const previous = Array.isArray(history) && history.find((h) => h.url === m.url && h.name === filename);
            row = { id: previous?.id || null, button, progress, input, filename };
            if (row.id) {
              button.disabled = true;
              input.disabled = true;
              progress.textContent = `Önceki indirme: ${previous.state}`;
            }
            button.addEventListener('click', async (event) => {
              if (!event.isTrusted || row.id || button.disabled) return;
              const name = input.value.trim();
              if (!name || /[<>:"/\\|?*\x00-\x1f]/.test(name)) { progress.textContent = 'Geçerli bir dosya adı girin.'; return; }
              button.disabled = true;
              progress.textContent = 'Uygulamaya gönderiliyor…';
              const result = await send({ type: 'download', url: m.url, filename: m.name || '', filenameOverride: name,
                referer: m.pageUrl || location.href, kind: m.kind === 'subtitle' ? 'file' : 'video',
                quiet: true, ...(m.kind === 'subtitle' ? {} : { videoMaxHeight: 0, videoContainer: 'mp4' }) });
              if (result?.ok && result.id) {
                row.id = result.id;
                input.disabled = true;
                progress.textContent = 'Uygulamaya gönderildi; tamamlanması bekleniyor.';
              } else {
                button.disabled = false;
                progress.textContent = `Gönderilemedi: ${result?.error || 'Uygulama bağlantısını kontrol edin.'}`;
              }
            });
            article.append(label, input, button, progress);
            list.appendChild(article);
            rows.set(m.key, row);
          }
          const item = Array.isArray(downloads) && downloads.find((d) => d.id === row.id);
          if (item) {
            const pct = item.total > 0 ? Math.min(100, Math.round(100 * item.received / item.total)) : item.state === 'completed' ? 100 : 0;
            row.progress.textContent = `${item.state} — ${pct}% — ${item.name || ''}${item.stage ? ' — ' + item.stage : ''}`;
          }
        }
      } finally { busy = false; }
    }
    refreshButton.addEventListener('click', (event) => { if (event.isTrusted) update(); });
    update();
    const timer = setInterval(() => { if (host.isConnected) update(); else clearInterval(timer); }, 5000);
  }
  installPagePanel();
})();
