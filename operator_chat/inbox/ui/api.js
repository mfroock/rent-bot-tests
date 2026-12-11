/* The API keys tab (/api-docs): the keys that connect this app to Avito and RealtyCalendar, and nothing else.
   GET /api/keys shows what is saved (never the values), PUT /api/keys saves, POST /api/keys/reload connects with them,
   POST /api/keys/test logs in to RealtyCalendar. Changing keys needs the owner password when one is set (asked once,
   kept for this tab like on the Owner page). Pasting cleans the value; "Paste everything at once" fills the fields. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  function h(tag, attrs, children) {
    const el = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v);
    });
    (children || []).forEach((c) => { if (c !== null && c !== undefined && c !== false) el.append(c); });
    return el;
  }
  function ownerPw() { try { return sessionStorage.getItem('owner_pw') || ''; } catch (e) { return ''; } }
  async function api(path, method, body) {
    const headers = { 'Content-Type': 'application/json' };
    if (ownerPw()) headers['X-Owner-Password'] = encodeURIComponent(ownerPw());   // same password as Owner / Review
    const res = await fetch(path, { method: method || 'GET', headers, cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body) });
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    if (!res.ok) throw new Error((data && data.error) || 'HTTP ' + res.status);
    return data;
  }
  async function ownerApi(path, method, body) {
    try { return await api(path, method, body); } catch (err) {
      if (!/owner password/.test(err.message)) throw err;
      const typed = window.prompt('Owner password (needed to change the keys)');
      if (typed === null) throw err;
      try { sessionStorage.setItem('owner_pw', typed); } catch (e) { /* storage off */ }
      return api(path, method, body);
    }
  }

  const KEY_FIELDS = {
    avito: [['AVITO_CLIENT_ID', 'keyAvitoId'], ['AVITO_CLIENT_SECRET', 'keyAvitoSecret'], ['AVITO_USER_ID', 'keyAvitoUser'],
      ['AVITO_POLL_SECONDS', 'keyAvitoPoll']],
    realty: [['RC_LOGIN', 'keyRcLogin'], ['RC_PASSWORD', 'keyRcPassword'], ['RC_API_TOKEN', 'keyRcToken']],
  };
  const KEY_UI = { avito: ['avitoKeysState', 'avitoKeysFile', 'avitoKeysMsg'], realty: ['rcKeysState', 'rcKeysFile', 'rcKeysMsg'] };
  function showKeys(d) {
    for (const group of ['avito', 'realty']) {
      const g = d[group] || {}, saved = g.keys || {};
      const [state, file] = KEY_UI[group];
      for (const [key, id] of KEY_FIELDS[group]) {
        const k = saved[key] || {};
        $(id).value = '';
        $(id).classList.remove('filled');
        $(id).placeholder = k.set ? 'saved — paste a new one to replace it' : 'paste here';
        if (key === 'AVITO_POLL_SECONDS') $(id).placeholder = k.set ? k.hint : '10';
        const chip = document.querySelector('.key-saved[data-for="' + id + '"]');
        if (chip) { chip.textContent = k.set ? '✓ saved' + (k.hint ? ' · ' + k.hint : '') : 'not set'; chip.classList.toggle('on', !!k.set); }
      }
      $(file).textContent = g.file || '';
      const need = KEY_FIELDS[group].slice(0, 2).every(([key]) => (saved[key] || {}).set);
      $(state).className = 'key-state ' + (need ? 'ok' : 'bad');
      $(state).textContent = group === 'avito' ? (need ? 'Keys saved' : 'Keys missing') + (g.status ? ' · ' + g.status : '')
        : (need ? 'Login saved' : 'Login missing') + (g.can_restart ? '' : ' · Reload needs start.bat');
    }
  }
  // a message under a key card: kind ok / bad / '' (neutral)
  function keyMsg(group, text, kind) {
    const m = $(KEY_UI[group][2]);
    m.textContent = text;
    m.className = 'key-msg' + (kind ? ' ' + kind : '');
  }
  // pasting keys: strip what comes along when copying (spaces, quotes, "Client ID:" or "AVITO_CLIENT_ID=" in front)
  const KEY_NAMES = {
    avito: [[/^(avito_)?client[\s_-]*id$/i, 'keyAvitoId'], [/^(avito_)?client[\s_-]*secret$/i, 'keyAvitoSecret'],
      [/^(avito_)?user[\s_-]*id$|^(id\s*)?(профил|пользоват)/i, 'keyAvitoUser'], [/^avito_poll_seconds$/i, 'keyAvitoPoll']],
    realty: [[/^(rc_)?login$|^e-?mail$|^логин$|^почта$|^телефон$/i, 'keyRcLogin'], [/^(rc_)?password$|^пароль$/i, 'keyRcPassword'],
      [/^(rc_api_)?token$|^токен$/i, 'keyRcToken']],
  };
  function cleanKey(text, keepSpaces) {
    let v = String(text || '').replace(/[\u200b\u00a0]/g, ' ').trim();
    const pair = v.match(/^([A-Za-zА-Яа-яЁё_ -]{2,40})\s*[:=]\s*(.+)$/);      // only a label we know, so "abc==" stays
    const known = (l) => /^[A-Z]+_[A-Z0-9_]+$/.test(l) || Object.values(KEY_NAMES).some((list) => list.some(([re]) => re.test(l)));
    if (pair && known(pair[1].trim())) v = pair[2].trim();
    v = v.replace(/^["'«“]+|["'»”]+$/g, '').trim();
    return keepSpaces ? v : v.replace(/\s+/g, '');
  }
  function fillFromBlock(group, text) {            // "Client ID: x\nClient secret: y" or .env lines -> the fields
    let n = 0;
    String(text || '').split(/\r?\n/).forEach((line) => {
      const m = line.match(/^\s*([A-Za-zА-Яа-яЁё_ -]{2,40}?)\s*[:=]\s*(.+?)\s*$/);
      if (!m) return;
      const hit = KEY_NAMES[group].find(([re]) => re.test(m[1].trim()));
      if (!hit) return;
      const input = $(hit[1]);
      input.value = cleanKey(m[2], input.hasAttribute('data-keep-spaces'));
      input.classList.toggle('filled', !!input.value);
      n += 1;
    });
    return n;
  }
  document.querySelectorAll('.keys-card input[data-key]').forEach((input) => {
    const box = h('span', { class: 'key-box' });
    input.replaceWith(box);
    box.append(input);
    const keep = input.hasAttribute('data-keep-spaces');
    input.addEventListener('paste', (ev) => {
      const text = (ev.clipboardData || window.clipboardData).getData('text');
      const group = input.closest('#avitoKeys') ? 'avito' : 'realty';
      ev.preventDefault();
      if (/\n/.test(text.trim()) && fillFromBlock(group, text)) { keyMsg(group, 'Filled from what you pasted. Check and press Save and connect.', ''); return; }
      input.value = cleanKey(text, keep);
      input.classList.toggle('filled', !!input.value);
    });
    input.addEventListener('input', () => input.classList.toggle('filled', !!input.value.trim()));
    const paste = h('button', { type: 'button', title: 'Paste from the clipboard' }, ['Paste']);
    paste.addEventListener('click', async () => {
      const group = input.closest('#avitoKeys') ? 'avito' : 'realty';
      try {
        const text = await navigator.clipboard.readText();
        input.value = cleanKey(text, keep);
        input.classList.toggle('filled', !!input.value);
        input.focus();
      } catch (e) { keyMsg(group, 'The browser did not allow reading the clipboard: click the field and press Ctrl+V.', 'bad'); }
    });
    if (input.hasAttribute('data-secret')) {
      const eye = h('button', { type: 'button', title: 'Show or hide what you typed', 'aria-pressed': 'false' }, ['Show']);
      eye.addEventListener('click', () => {
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        eye.textContent = show ? 'Hide' : 'Show';
        eye.setAttribute('aria-pressed', String(show));
      });
      box.append(eye);
    }
    box.append(paste);
  });
  document.querySelectorAll('.paste-all').forEach((d) => {
    const area = d.querySelector('textarea');
    area.addEventListener('input', () => {
      const group = d.dataset.group;
      const n = fillFromBlock(group, area.value);
      keyMsg(group, n ? 'Filled ' + n + (n === 1 ? ' field' : ' fields') + '. Check them and press Save and connect.'
        : 'Nothing recognised yet: each line should look like "Client ID: …" or "Login: …".', n ? '' : 'bad');
      if (n) area.value = '';
    });
  });
  async function loadKeys() {
    try { showKeys(await api('/api/keys')); } catch (err) {
      keyMsg('avito', 'Could not read the saved keys: ' + err.message, 'bad');
      keyMsg('realty', 'Could not read the saved login: ' + err.message, 'bad');
    }
  }
  async function saveKeys(group) {
    const body = {};
    for (const [key, id] of KEY_FIELDS[group]) if ($(id).value.trim()) body[key] = $(id).value.trim();
    if (!Object.keys(body).length) { keyMsg(group, 'Paste or type a new value first (empty fields keep the saved ones).', 'bad'); return false; }
    keyMsg(group, 'Saving…', '');
    try {
      const d = await ownerApi('/api/keys', 'PUT', { [group]: body });
      showKeys(d);
      const changed = (d.changed || {})[group] || [];
      keyMsg(group, changed.length ? 'Saved. Press Save and connect to use them now.' : 'Nothing changed: these values were already saved.', 'ok');
      return true;
    } catch (err) { keyMsg(group, 'Not saved: ' + err.message, 'bad'); return false; }
  }
  async function reloadKeys(group, btn) {
    const typed = KEY_FIELDS[group].some(([, id]) => $(id).value.trim());
    if (typed && !(await saveKeys(group))) return;
    btn.disabled = true;
    keyMsg(group, group === 'avito' ? 'Connecting to Avito…' : 'Restarting the RealtyCalendar service…', '');
    try {
      const d = await ownerApi('/api/keys/reload', 'POST', { what: group });
      keyMsg(group, (d.ok ? 'Connected: ' : 'Not connected: ') + d.status, d.ok ? 'ok' : 'bad');
    } catch (err) { keyMsg(group, 'Not connected: ' + err.message, 'bad'); }
    btn.disabled = false;
    loadKeys();
  }
  for (const [group, list] of Object.entries(KEY_FIELDS)) {   // Enter in a key field saves the key, not the whole window
    list.forEach(([, id]) => $(id).addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); saveKeys(group); }
    }));
  }
  $('btnAvitoKeysSave').addEventListener('click', () => saveKeys('avito'));
  $('btnRcKeysSave').addEventListener('click', () => saveKeys('realty'));
  $('btnAvitoReload').addEventListener('click', (ev) => reloadKeys('avito', ev.currentTarget));
  $('btnRcReload').addEventListener('click', (ev) => reloadKeys('realty', ev.currentTarget));
  $('btnRcTest').addEventListener('click', async (ev) => {     // log in to realtycalendar.ru now with the saved login
    const btn = ev.currentTarget;
    btn.disabled = true;
    keyMsg('realty', 'Logging in to RealtyCalendar (up to 2 minutes)…', '');
    try {
      const d = await ownerApi('/api/keys/test', 'POST', { what: 'realty' });
      keyMsg('realty', (d.ok ? 'Login works: ' : 'Login failed: ') + d.message, d.ok ? 'ok' : 'bad');
    } catch (err) { keyMsg('realty', 'Login failed: ' + err.message, 'bad'); }
    btn.disabled = false;
  });

  loadKeys();
})();
