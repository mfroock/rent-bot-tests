/* Documents: guest photos (passports, receipts) and when each is deleted from the disk; download one guest's photos
   as a .zip before that. Also the daily backups (Make a backup now). The rail's "Docs" button opens it.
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

  async function load() {
    $('docsError').textContent = '';
    const list = $('docsList'); const bk = $('docsBackups');
    list.replaceChildren(h('p', { class: 'hint' }, ['Loading…']));
    try {
      const ph = await call('/api/photos');          // one after the other: the password is asked only once
      const b = await call('/api/backups');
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
      bk.replaceChildren(
        h('p', { class: 'hint' }, [b.settings.enabled ? 'A backup is made every day into ' + b.folder + ' (the newest ' + b.settings.keep + ' are kept; guest photos are not copied).' : 'Daily backups are off (Settings → Backups).']),
        ...b.backups.slice(0, 5).map((x) => h('div', { class: 'hint' }, [x.name + ' · ' + Math.round(x.size / 1024) + ' KB'])));
    } catch (err) {
      list.replaceChildren();
      $('docsError').textContent = err.message;
    }
  }

  btn.addEventListener('click', () => { dlg.showModal(); load(); });
  $('docsBackupNow').addEventListener('click', async () => {
    try { await call('/api/backups', 'POST'); load(); } catch (err) { $('docsError').textContent = err.message; }
  });
  $('docsClose').addEventListener('click', () => dlg.close());
})();
