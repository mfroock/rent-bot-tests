/* Owner review: the guest's passport or receipt photo, with Approve / Decline. Shown on every view of the inbox.
   It opens by itself when a new review arrives; the rail's "Review" button (with the count) opens it any time.
   Approve takes the phase's pass step, Decline its fail step (POST /api/reviews/<id>). */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const PW_KEY = 'owner_pw';
  const dlg = $('dlgReview');
  if (!dlg) return;

  let reviews = [];
  let index = 0;
  let known = new Set();          // ids already seen: only a new one opens the window by itself
  let busy = false;
  let needPw = false;
  let message = '';
  let selfOpened = false;         // opened by itself for a new photo: closes by itself when nothing is left

  function h(tag, attrs, children) {
    const el = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'value') el.value = v;
      else el.setAttribute(k, v === true ? '' : v);
    });
    (children || []).forEach((c) => { if (c !== null && c !== undefined && c !== false) el.append(c); });
    return el;
  }
  let memPw = '';
  function password() { try { return sessionStorage.getItem(PW_KEY) || memPw; } catch (e) { return memPw; } }
  function setPassword(pw) { memPw = pw; try { sessionStorage.setItem(PW_KEY, pw); } catch (e) { /* storage off */ } }

  async function api(path, method, body) {
    const headers = { 'Content-Type': 'application/json' };
    const pw = password();
    if (pw) headers['X-Owner-Password'] = encodeURIComponent(pw);
    const res = await fetch(path, { method: method || 'GET', headers, body: body === undefined ? undefined : JSON.stringify(body) });
    let d = null;
    try { d = await res.json(); } catch (e) { /* not JSON */ }
    if ((res.status === 401 && d && d.owner_password) || res.status === 429) { const err = new Error((d && d.error) || 'HTTP ' + res.status); err.pw = true; throw err; }
    if (!res.ok) throw new Error((d && d.error) || 'HTTP ' + res.status);
    return d;
  }

  function when(ts) {
    const d = new Date(ts * 1000);
    const today = new Date().toDateString() === d.toDateString();
    return (today ? '' : d.toLocaleDateString() + ' ') + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  function setCount() {
    const c = $('reviewCount');
    if (!c) return;
    c.textContent = needPw ? '!' : String(reviews.length);
    c.hidden = !needPw && !reviews.length;
  }

  // background loads stop while the password is wrong: each wrong try counts towards the server's lockout
  async function load(openId, byOwner) {
    if (needPw && !byOwner) { setCount(); return; }
    try {
      const d = await api('/api/reviews');
      needPw = false;
      message = '';
      const keep = reviews[index] && reviews[index].id;
      reviews = d.reviews || [];
      const fresh = reviews.filter((r) => !known.has(r.id));
      reviews.forEach((r) => known.add(r.id));
      const want = openId || keep;
      const at = want ? reviews.findIndex((r) => r.id === want) : -1;
      index = at >= 0 ? at : Math.min(index, Math.max(0, reviews.length - 1));
      const busyElsewhere = document.querySelector('dialog[open]:not(#dlgReview)');
      if (fresh.length && !dlg.open && !busyElsewhere) {          // a new photo to look at (or waiting at start): open by itself
        index = reviews.indexOf(fresh[0]);
        show();
        selfOpened = true;
      }
      if (dlg.open && selfOpened && !reviews.length) dlg.close();   // e.g. the automatic check approved it
    } catch (e) {
      if (e.pw) { needPw = true; message = password() ? e.message : ''; setPassword(''); } else message = e.message;
    }
    setCount();
    if (dlg.open) render();
  }

  function show() {
    message = '';
    render();
    if (!dlg.open) dlg.showModal();
  }

  function render() {
    const body = $('revBody');
    $('revPos').textContent = reviews.length ? (index + 1) + ' of ' + reviews.length : '';
    $('revPrev').disabled = index <= 0;
    $('revNext').disabled = index >= reviews.length - 1;
    if (needPw) return body.replaceChildren(pwForm());
    const r = reviews[index];
    if (!r) {
      return body.replaceChildren(h('div', { class: 'rev-empty' }, [
        h('p', {}, ['Nothing to review. Every photo and file a guest sends appears here.']),
        message ? h('p', { class: 'error' }, [message]) : null]));
    }
    const photos = r.photos || [];
    let shown = 0;
    const big = h('div', { class: 'rev-photo' });
    const thumbs = h('div', { class: 'rev-thumbs' });
    function pick(i) {
      shown = i;
      const p = photos[i];
      big.replaceChildren(p && p.name ? fileCard(p) : p
        ? h('a', { href: p.url, target: '_blank', rel: 'noopener', title: 'Open the photo full size' }, [
          h('img', { src: p.url, alt: r.kind_name + ' photo from ' + r.chat_title })])
        : h('div', { class: 'rev-nophoto' }, ['The guest has not sent a photo yet. Wait for it, or decide from the chat.']));
      thumbs.querySelectorAll('button').forEach((b, j) => b.classList.toggle('on', j === i));
    }
    photos.forEach((p, i) => thumbs.append(h('button', { type: 'button', title: when(p.at) + (p.earlier ? ' (before this phase)' : ''),
      onclick: () => pick(i) }, [p.name ? '📎' : h('img', { src: p.url, alt: '' })])));
    pick(0);
    const p0 = photos[shown];
    const note = h('input', { type: 'text', id: 'revNote', maxlength: '500', placeholder: 'Note for the chat (optional, the guest does not see it)', autocomplete: 'off' });
    const err = h('p', { class: 'error' }, [message]);
    const decide = async (approve) => {
      if (busy) return;
      busy = true;
      [ok, no].forEach((b) => { b.disabled = true; });
      try {
        await api('/api/reviews/' + r.id, 'POST', { approve, note: note.value.trim() || undefined });
        message = '';
        reviews.splice(index, 1);
        if (index >= reviews.length) index = Math.max(0, reviews.length - 1);
        setCount();
        if (!reviews.length) dlg.close(); else render();
        load();
      } catch (e) {
        if (e.pw) { needPw = true; message = e.message; setPassword(''); setCount(); render(); } else { err.textContent = e.message; load(); }
      } finally {
        busy = false;
        [ok, no].forEach((b) => { b.disabled = false; });
      }
    };
    const isFile = r.kind === 'file';        // no step of the scheme: the owner only looks
    const no = h('button', { type: 'button', class: 'rev-no', onclick: () => decide(false), title: 'Takes the step: ' + r.fail_name }, ['✕ Decline']);
    const ok = h('button', { type: 'button', class: 'rev-ok', onclick: () => decide(true), title: isFile ? 'I have seen it' : 'Takes the step: ' + r.pass_name }, [isFile ? '✓ Done' : '✓ Approve']);
    body.replaceChildren(
      h('div', { class: 'rev-main' }, [big, photos.length > 1 ? thumbs : null]),
      h('div', { class: 'rev-side' }, [
        h('span', { class: 'rev-kind ' + r.kind }, [r.kind_name]),
        h('h3', {}, [r.chat_title || 'Guest']),
        h('p', { class: 'hint' }, [(r.channel ? r.channel + ' · ' : '') + (isFile ? 'sent ' : 'phase «' + r.phase_name + '» · since ') + when(r.at)]),
        p0 && p0.earlier ? h('p', { class: 'rev-warn' }, ['No new photo since this phase started: these are the earlier ones.']) : null,
        isFile ? (r.info ? h('p', { class: 'rev-check ok' }, [r.info]) : null) : checkBox(r),
        r.kind === 'receipt' && r.debt ? h('p', { class: 'rev-debt' }, ['Debt in RealtyCalendar: ', h('b', {}, [r.debt])]) : null,
        r.mode === 'manager' ? h('p', { class: 'hint' }, ['A manager is talking in this chat.']) : null,
        (r.texts || []).length ? h('div', { class: 'rev-texts' }, [h('b', {}, ['Guest wrote']),
          ...r.texts.map((t) => h('p', {}, [t]))]) : null,
        h('button', { type: 'button', class: 'text-btn', onclick: () => {
          dlg.close();
          location.hash = '#chats';
          if (window.inbox) window.inbox.openChat(r.chat_id);
        } }, ['Open the chat']),
        note,
        h('div', { class: 'rev-btns' }, isFile ? [ok] : [no, ok]),
        h('p', { class: 'hint' }, [isFile ? 'Done takes it off this list. The bot\'s scenario does not change.' : 'Approve → «' + r.pass_name + '». Decline → «' + r.fail_name + '».']),
        err]));
    ok.focus();
  }

  // a file that is not a picture: its name and a download link
  function fileCard(p) {
    return h('div', { class: 'rev-file' }, [h('b', {}, ['📎 ' + p.name]),
      p.url ? h('a', { href: p.url, download: p.name }, ['Download the file'])
        : h('span', {}, ['It could not be downloaded here. Open the chat in the messenger to see it.'])]);
  }

  // the passport checker's answer: passed / not passed / not done, the fields it read, and "Check again"
  const FIELD_NAMES = {
    passport: [['full_name', 'Name'], ['birth_date', 'Born'], ['series', 'Series'], ['number', 'Number'],
      ['issue_date', 'Issued'], ['department_code', 'Code'], ['issued_by', 'By']],
    receipt: [['amount', 'Amount'], ['bank_name', 'Bank'], ['operation_date', 'Date'], ['recipient_name', 'To'],
      ['recipient_phone', 'Phone']] };
  function checkBox(r) {
    const c = r.check;
    const again = h('button', { type: 'button', class: 'text-btn', onclick: async () => {
      again.disabled = true;
      try { await api('/api/reviews/' + r.id + '/check', 'POST', {}); load(); } catch (e) { again.textContent = e.message; }
    } }, [c ? 'Check again' : 'Check the ' + (r.kind === 'receipt' ? 'receipt' : 'passport')]);
    const title = (r.kind === 'receipt' ? 'Receipt' : 'Passport') + ' check';
    if (!c) return h('div', { class: 'rev-check' }, [h('b', {}, [title]), h('p', { class: 'hint' }, ['Not checked yet.']), again]);
    if (c.status === 'running') {
      return h('div', { class: 'rev-check' }, [h('b', {}, [title]), h('p', { class: 'hint' }, ['Reading the photo…'])]);
    }
    const cls = c.status === 'error' ? 'err' : (c.ok ? 'ok' : 'bad');
    const head = c.status === 'error' ? 'Not checked' : (c.ok ? '✓ Passed' : '✕ Not passed');
    const rows = (FIELD_NAMES[r.kind] || []).filter(([k]) => c.data && c.data[k])
      .map(([k, name]) => h('tr', {}, [h('th', {}, [name]), h('td', {}, [c.data[k]])]));
    return h('div', { class: 'rev-check ' + cls }, [
      h('b', {}, [title + ': ' + head]),
      h('p', {}, [c.text]),
      rows.length ? h('table', {}, rows) : null,
      c.photo && r.photos && r.photos[0] && r.photos[0].url !== c.photo ? h('p', { class: 'hint' }, ['This was an older photo.']) : null,
      again]);
  }

  function pwForm() {
    const input = h('input', { type: 'password', autocomplete: 'current-password', placeholder: 'Owner password' });
    const go = (ev) => { ev.preventDefault(); setPassword(input.value); load(undefined, true); };
    setTimeout(() => input.focus(), 0);
    return h('form', { class: 'rev-empty', onsubmit: go }, [
      h('p', {}, ['Type the owner password to see the photos.']), message ? h('p', { class: 'error' }, [message]) : null, input,
      h('button', { type: 'submit', class: 'primary' }, ['Unlock'])]);
  }

  $('revClose').addEventListener('click', () => dlg.close());
  dlg.addEventListener('close', () => { selfOpened = false; });
  $('revPrev').addEventListener('click', () => { if (index > 0) { index--; message = ''; render(); } });
  $('revNext').addEventListener('click', () => { if (index < reviews.length - 1) { index++; message = ''; render(); } });
  dlg.addEventListener('keydown', (ev) => {
    if (ev.target.tagName === 'INPUT') return;
    if (ev.key === 'ArrowLeft') $('revPrev').click();
    if (ev.key === 'ArrowRight') $('revNext').click();
  });
  const rail = $('railReview');
  if (rail) rail.addEventListener('click', () => { show(); selfOpened = false; load(undefined, true); });

  window.reviewWindow = { open: (id) => { show(); load(id); } };

  // live: a new review or a decision anywhere; also every 30 s in case the live connection drops
  // the page's live connection is app.js's (one stream per page); only without it open an own one
  document.addEventListener('inbox:reviews', () => load());
  document.addEventListener('inbox:hello', () => load());
  if (!window.inboxLive) {
    try {
      const es = new EventSource('/api/events');
      es.addEventListener('reviews', () => load());
      es.addEventListener('hello', () => load());
    } catch (e) { /* no live updates */ }
  }
  setInterval(() => { if (!document.hidden) load(); }, 30000);
  load();
})();
