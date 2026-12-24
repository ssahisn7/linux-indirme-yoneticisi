// TürkAnime archive adapter (local copy or GitHub Pages): only sends the page URL; the app reads the archive's
// b/<slug>.js and owns quality/folder choice and which fansub/player link works.
(() => {
  'use strict';
  const local = ['127.0.0.1', 'localhost'].includes(location.hostname) && location.protocol === 'http:';
  const pages = location.hostname === 'spiritkiller.github.io' && location.pathname.startsWith('/TurkAnimeTV_Arsiv/');
  if (window.top !== window || !(local || pages) || !/(^\/|search\.html)$/.test(location.pathname)) return;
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
  const host = document.createElement('aside');
  host.style.cssText = 'position:fixed;left:12px;bottom:12px;z-index:2147483647;max-width:320px';
  const root = host.attachShadow({mode:'open'});
  const style = document.createElement('style');
  style.textContent = ':host{font:14px Arial;color:#eee}section{padding:10px;border:1px solid #777;border-radius:8px;background:#202124}button{padding:8px;cursor:pointer}p{margin:8px 0;overflow-wrap:anywhere}';
  const section = document.createElement('section'), button = document.createElement('button'), status = document.createElement('p');
  button.textContent = 'Sezon indir';
  status.setAttribute('role','status');
  status.textContent = 'Kaliteyi ve klasörü uygulama penceresinde seçin; çalışan kaynak bölüm bölüm aranır.';
  button.addEventListener('click', async e => {
    if (!e.isTrusted || button.disabled) return;
    button.disabled = true;
    const r = await send({type:'turkanimeOpen'});
    status.textContent = r?.ok ? 'Uygulamada sezon seçimini tamamlayın.' : 'Gönderilemedi: ' + (r?.error || 'Uygulama/eklenti bağlantısını kontrol edin.');
    button.disabled = false;
  });
  section.append(button,status); root.append(style,section);
  // The archive is a hash router (#/anime/<slug>/...): the panel follows in-page navigation.
  const sync = () => {
    const show = anime && /^#\/anime\/[a-z0-9][a-z0-9-]*/.test(location.hash);
    if (show && !host.isConnected) document.documentElement.appendChild(host);
    else if (!show && host.isConnected) host.remove();
  };
  // Shown only while the app's "Anime özellikleri" setting is on (background.js stores it from /ping)
  let anime = false;
  api.storage?.local?.get('animeFeatures').then(r => { anime = r?.animeFeatures === true; sync(); }, () => {});
  api.storage?.onChanged?.addListener(c => { if (c.animeFeatures) { anime = c.animeFeatures.newValue === true; sync(); } });
  window.addEventListener('hashchange', sync);
  sync();
})();
