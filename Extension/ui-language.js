// The extension speaks the app's language (app: Settings ▸ General ▸ Language), not the browser's.
// chrome.i18n always follows the browser UI language, so when the app's language differs, the bundled
// _locales/<lang>/messages.json is read and used instead. The app reports its language with every ping;
// the background script remembers it in storage.local.uiLanguage for pages opened while the app is closed.
'use strict';
const uiLanguage = {
  current: '',      // 'en' | 'tr' once known
  messages: null,   // set only when the app's language differs from the browser's
  async load(api, lang) {
    if (!lang) {
      try { lang = (await api.storage.local.get('uiLanguage')).uiLanguage || ''; } catch { lang = ''; }
    }
    if (!['en', 'tr'].includes(lang)) return;
    this.current = lang;
    let browserLang = '';
    try { browserLang = String(api.i18n.getUILanguage() || '').slice(0, 2).toLowerCase(); } catch {}
    this.messages = null;
    if (lang === browserLang) return;
    try {
      const res = await fetch(api.runtime.getURL(`_locales/${lang}/messages.json`));
      this.messages = await res.json();
    } catch {
      this.messages = null;   // keep the browser's language
    }
  },
  // Same placeholder rules as chrome.i18n: "$NAME$" → placeholders.name.content, "$1" → first substitution.
  get(key, subs) {
    const entry = this.messages && Object.hasOwn(this.messages, key) ? this.messages[key] : null;
    if (!entry || typeof entry.message !== 'string') return '';
    const args = subs == null ? [] : [].concat(subs).map(String);
    return entry.message.replace(/\$([a-z0-9_]+)\$/gi, (_m, name) => {
      const content = entry.placeholders?.[name.toLowerCase()]?.content || '';
      return content.replace(/\$(\d)/g, (_n, i) => args[i - 1] ?? '');
    });
  },
};
