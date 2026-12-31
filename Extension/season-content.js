// Anizium adapter: DOM discovery only; the app owns the persistent queue and user approval.
(() => {
  'use strict';
  if (window.top !== window || location.hostname !== 'anizium.co') return;
  const api = typeof browser !== 'undefined' ? browser : chrome;
  const firefox = typeof browser !== 'undefined' && api.runtime.getURL('').startsWith('moz-extension:');
  function send(msg) {
    return new Promise(resolve => {
      try {
        if (firefox) api.runtime.sendMessage(msg).then(resolve, () => resolve(null));
        else api.runtime.sendMessage(msg, r => resolve(api.runtime.lastError ? null : r));
      } catch { resolve(null); }
    });
  }
  function snapshot() {
    const here = new URL(location.href), season = Number(here.searchParams.get('season'));
    // The current episode is listed too: the site may not link the page to itself (Mushoku Tensei S2 lists 0, 2, 3…).
    const episodes = [...Array.from(document.querySelectorAll('a[href]')).map(a => a.href), location.href].filter(raw => {
      try { const u = new URL(raw); return u.origin === here.origin && u.pathname === here.pathname &&
        Number(u.searchParams.get('season')) === season && /^\d+$/.test(u.searchParams.get('episode') || ''); }
      catch { return false; }
    });
    const seasons = Array.from(document.querySelectorAll('#watchSeasonList option')).map(o =>
      Number(o.value) || Number(o.textContent.match(/\d+/)?.[0])).filter(n => n > 0 && n < 1000);
    return { url: location.href, title: document.title.replace(/\s+\d+\.\s*Sezon\b.*$/i, '').trim(),
      season, seasons: Array.from(new Set(seasons)), episodes: Array.from(new Set(episodes)),
      playerServer: (() => { try { return Number(new URL(document.querySelector('#video_iframe')?.src || '').searchParams.get('server')); } catch { return 0; } })(),
      playerLanguage: (() => { try { return new URL(document.querySelector('#video_iframe')?.src || '').searchParams.get('lang') || ''; } catch { return ''; } })() };
  }
  // Beta is found by its visible label only; no data-id or position is assumed for it.
  function betaButton() {
    return Array.from(document.querySelectorAll('button#sourceSet[data-id]')).find(b => /\bbeta\b/i.test(b.textContent || '')) || null;
  }
  function betaActive() {
    const b = betaButton();
    return !!b && (['aria-pressed', 'aria-selected', 'aria-checked'].some(a => b.getAttribute(a) === 'true') || b.classList.contains('active'));
  }
  api.runtime.onMessage.addListener((msg, _sender, reply) => {
    if (msg?.type === 'seasonSnapshot') reply({...snapshot(), betaActive: betaActive()});
    if (msg?.type === 'seasonSelectSource' && (msg.server === 1 || msg.server === 2 || msg.server === 'beta')) {
      const id = msg.server === 2 ? 'alfa_player_v1' : 'alfa_player_2_v1';
      const button = msg.server === 'beta' ? betaButton() : document.querySelector(`button#sourceSet[data-id="${id}"]`);
      if (button) button.click();
      reply({ok:!!button});
    }
  });
  const host = document.createElement('aside');
  host.style.cssText = 'position:fixed;left:12px;bottom:12px;z-index:2147483647;max-width:320px';
  const root = host.attachShadow({mode:'open'});
  const style = document.createElement('style');
  style.textContent = ':host{font:14px Arial;color:#eee}section{padding:10px;border:1px solid #777;border-radius:8px;background:#202124}button{padding:8px;cursor:pointer}p{margin:8px 0;overflow-wrap:anywhere}';
  const section = document.createElement('section'), button = document.createElement('button'), status = document.createElement('p');
  button.textContent = 'Sezon indir + softsub';
  status.setAttribute('role','status');
  status.textContent = 'Sezonları ve klasörü uygulama penceresinde seçin.';
  button.addEventListener('click', async e => {
    if (!e.isTrusted || button.disabled) return;
    button.disabled = true;
    const r = await send({type:'seasonPreview', descriptor:snapshot()});
    status.textContent = r?.ok ? 'Uygulamada sezon ve klasör seçimini tamamlayın.' : 'Gönderilemedi: ' + (r?.error || 'Uygulama/eklenti bağlantısını kontrol edin.');
    button.disabled = false;
  });
  section.append(button,status); root.append(style,section);
  const watching = () => /^\/watch\/\d+\/?$/.test(location.pathname);
  const sync = () => {
    const show = anime && watching();
    if (show && !host.isConnected) document.documentElement.appendChild(host);
    else if (!show && host.isConnected) host.remove();
  };
  // Shown only while the app's "Anime özellikleri" setting is on (background.js stores it from /ping)
  let anime = false;
  api.storage?.local?.get('animeFeatures').then(r => { anime = r?.animeFeatures === true; sync(); }, () => {});
  api.storage?.onChanged?.addListener(c => { if (c.animeFeatures) { anime = c.animeFeatures.newValue === true; sync(); } });

  async function pulse() {
    if (!anime || !watching()) return;
    const r = await send({type:'seasonPulse'});
    if (r?.error) status.textContent = r.error;
    else if (r?.ok) status.textContent = 'Sezon kuyruğu uygulamadan takip ediliyor.';
  }
  setInterval(sync, 1000);
  setInterval(pulse, 5000);
  pulse();
})();
