/* Documents: guest photos (passports, receipts) and when each is deleted from the disk; download one guest's photos
   as a .zip before that. Tabs: Guest files, Passport check and Receipt check (the checkers' own pages, loaded when
   their tab is opened), Backups (Make a backup now). The rail's "Docs" button opens it.
   GET /api/photos, GET /api/photos/<chat>.zip, GET/POST /api/backups (X-Owner-Password when an owner password is set). */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const PW_KEY = 'owner_pw';
  const dlg = $('dlgDocs');
  const btn = $('railDocs');
  if (!dlg || !btn) return;
  let memPw = '';

  function h(tag, attrs, children) {
    const el = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? '' : v);
    });
    (children || []).forEach((c) => { if (c !== null && c !== undefined && c !== false) el.append(c); });
    return el;
  }
  function password() { try { return sessionStorage.getItem(PW_KEY) || memPw; } catch (e) { return memPw; } }
  function setPassword(pw) { memPw = pw; try { sessionStorage.setItem(PW_KEY, pw); } catch (e) { /* storage off */ } }

  async function call(path, method, asBlob) {
    for (let attempt = 0; attempt < 2; attempt++) {
      const headers = { 'Content-Type': 'application/json' };
      const pw = password();
      if (pw) headers['X-Owner-Password'] = encodeURIComponent(pw);
      const res = await fetch(path, { method: method || 'GET', headers, body: method === 'POST' ? '{}' : undefined });
      if (res.status === 401 && attempt === 0) {
        const typed = window.prompt('Owner password');
        if (typed === null) throw new Error('owner password needed');
        setPassword(typed);
        continue;
      }
      if (!res.ok) {
        let msg = res.status + '';
        try { msg = (await res.json()).error || msg; } catch (e) { /* not JSON */ }
        throw new Error(msg);
      }
      return asBlob ? res.blob() : res.json();
    }
    throw new Error('wrong owner password');
  }

  const fmt = (t) => new Date(t * 1000).toLocaleString([], { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
  function left(t) {
    const s = t - Date.now() / 1000;
    if (s <= 0) return 'deleted at the next check';
    const hrs = Math.floor(s / 3600);
    return hrs >= 24 ? 'deleted in ' + Math.floor(hrs / 24) + ' d ' + (hrs % 24) + ' h' : 'deleted in ' + hrs + ' h';
  }

  async function download(g) {
    try {
      const blob = await call('/api/photos/' + g.chat_id + '.zip', 'GET', true);
      const a = h('a', { href: URL.createObjectURL(blob), download: 'guest-' + g.chat_id + '-photos.zip' });
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    } catch (err) { $('docsError').textContent = err.message; }
  }

  async function loadFiles() {
    const list = $('docsList');
    list.replaceChildren(h('p', { class: 'hint' }, ['Loading…']));
    try {
      const ph = await call('/api/photos');
      $('docsDays').textContent = ph.delete_after_days
        ? 'Guest photos are deleted ' + ph.delete_after_days + ' day(s) after they came (Settings → Guest photos). Download them before that.'
        : 'Guest photos are never deleted (Settings → Guest photos).';
      list.replaceChildren(...(ph.guests.length ? ph.guests.map((g) => h('div', { class: 'docs-guest' }, [
        h('div', { class: 'docs-head' }, [
          h('b', {}, [g.title]), ' ', h('span', { class: 'hint' }, [g.photos.length + ' photo(s)' + (g.held ? ' · kept until the review is decided' : '')]),
          h('button', { type: 'button', class: 'text-btn', onclick: () => download(g) }, ['Download .zip'])]),
        h('div', { class: 'docs-photos' }, g.photos.map((p) => h('figure', {}, [
          p.name ? h('a', { href: p.url, download: p.name }, ['📎 ' + p.name])
            : h('a', { href: p.url, target: '_blank', rel: 'noopener' }, [h('img', { src: p.url, alt: 'guest photo', loading: 'lazy' })]),
          h('figcaption', {}, [fmt(p.at) + (p.delete_at && !g.held ? ' · ' + left(p.delete_at) : '')])]))),
      ])) : [h('p', { class: 'hint' }, ['No guest photos are stored now.'])]));
    } catch (err) { list.replaceChildren(); showError('files', err); }
  }

  async function loadBackups() {
    const bk = $('docsBackups');
    bk.replaceChildren(h('p', { class: 'hint' }, ['Loading…']));
    try {
      const b = await call('/api/backups');
      bk.replaceChildren(
        h('p', { class: 'hint' }, [b.settings.enabled ? 'A backup is made every day into ' + b.folder + ' (the newest ' + b.settings.keep + ' are kept; guest photos are not copied).' : 'Daily backups are off (Settings → Backups).']),
        ...b.backups.slice(0, 5).map((x) => h('div', { class: 'hint' }, [x.name + ' · ' + Math.round(x.size / 1024) + ' KB'])));
    } catch (err) { bk.replaceChildren(); showError('backups', err); }
  }

  // ---------- the checkers: their own pages in a frame, or one sentence when they are not running ----------
  const CHECKS = {
    passports: { src: '/passports/', title: 'Passport checker', box: 'docsPassports', off: 'The passport checker is not running. Until it is, passport photos wait for you in Review.' },
    receipts: { src: '/receipts/', title: 'Receipt checker', box: 'docsReceipts', off: 'The receipt checker is not running. Until it is, receipts wait for you in Review.' },
  };
  async function loadCheck(tab) {
    const c = CHECKS[tab]; const box = $(c.box);
    if (box.querySelector('iframe')) return;
    box.replaceChildren(h('p', { class: 'hint', role: 'status' }, ['Loading…']));
    let ok = false;
    try { ok = (await fetch(c.src, { cache: 'no-store', headers: { Accept: 'text/html' } })).ok; } catch (e) { /* the inbox is down */ }
    if (ok) return box.replaceChildren(h('iframe', { src: c.src, title: c.title }));
    box.replaceChildren(h('div', { class: 'docs-off', role: 'status' }, [
      h('b', {}, [c.title + ' is off']), h('p', {}, [c.off + ' It is set up once on the computer that runs the app: see README_FIRST.txt.']),
      h('button', { type: 'button', class: 'ghost', onclick: () => { $(c.box).focus(); loadCheck(tab); } }, ['Try again'])]));
  }

  // ---------- tabs ----------
  const tabs = [...$('docsTabs').querySelectorAll('[role=tab]')];
  let active = 'files';
  function showError(tab, err) { if (tab === active) $('docsError').textContent = err.message; }
  function select(tab, focus) {
    active = tab;
    $('docsError').textContent = '';
    tabs.forEach((t) => {
      const on = t.dataset.tab === tab;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
      t.classList.toggle('on', on);
      $(t.getAttribute('aria-controls')).hidden = !on;
      if (on) { if (focus) t.focus(); t.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
    });
    if (tab === 'files') loadFiles();
    else if (tab === 'backups') loadBackups();
    else loadCheck(tab);
  }
  $('docsTabs').addEventListener('click', (ev) => { const t = ev.target.closest('[role=tab]'); if (t) select(t.dataset.tab); });
  $('docsTabs').addEventListener('keydown', (ev) => {
    const i = tabs.indexOf(document.activeElement);
    const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[ev.key];
    if (i < 0 || to === undefined) return;
    ev.preventDefault();
    select(tabs[(to + tabs.length) % tabs.length].dataset.tab, true);
  });

  function open(tab) { if (!dlg.open) dlg.showModal(); select(tab, true); }
  btn.addEventListener('click', () => open(active));
  window.addEventListener('open-docs', (ev) => open(ev.detail));
  if (window.openDocsTab) open(window.openDocsTab);          // an old #receipts / #passports link (shell.js)
  $('docsBackupNow').addEventListener('click', async () => {
    try { await call('/api/backups', 'POST'); loadBackups(); } catch (err) { $('docsError').textContent = err.message; }
  });
  $('docsClose').addEventListener('click', () => dlg.close());
})();
