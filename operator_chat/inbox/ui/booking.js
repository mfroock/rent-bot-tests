/* Booking page: one Avito booking as readable details, and every Avito request as JSON (like Postman). */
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
    (children || []).forEach((c) => { if (c !== null && c !== undefined && c !== false && c !== '') el.append(c); });
    return el;
  }
  const rub = (n) => (n || n === 0 ? Number(n).toLocaleString('ru-RU') + ' ₽' : '');
  const day = (iso) => {
    if (!iso) return '?';
    const d = new Date(iso.slice(0, 10) + 'T00:00:00');
    return isNaN(d) ? iso : d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'long', year: 'numeric' });
  };
  const STATUS = { active: 'good', confirmed: 'good', paid: 'good', pending: 'wait', unpaid: 'wait', canceled: 'bad', cancelled: 'bad' };
  const pill = (cls, text) => h('span', { class: 'st ' + (cls || '') }, [text]);
  const kv = (pairs, cls) => h('dl', { class: 'kv ' + (cls || '') }, pairs
    .filter((p) => p[1] !== '' && p[1] !== null && p[1] !== undefined)
    .flatMap(([k, v, c]) => [h('dt', { class: c }, [k]), h('dd', { class: c }, [v])]));
  const card = (title, ...body) => h('section', { class: 'card' }, [title ? h('h2', {}, [title]) : null, ...body]);
  const link = (href, text) => h('a', { href, target: '_blank', rel: 'noopener' }, [text]);

  let data = null;
  let tab = 'text';
  let picked = -1;          // request shown in the JSON tab; -1 = the whole result

  // ---------- input from the address: /booking?q=..., /booking/<id>, /str/order/seller/<n> ----------
  function fromAddress() {
    const q = new URLSearchParams(location.search).get('q');
    if (q) return q;
    const m = location.pathname.match(/^\/str\/order\/seller\/(\d+)/);
    if (m) return m[1];
    const b = location.pathname.match(/^\/booking\/(.+)$/);
    return b ? decodeURIComponent(b[1]) : '';
  }
  try { tab = localStorage.getItem('booking_tab') === 'json' ? 'json' : 'text'; } catch (e) { /* storage off */ }

  async function load(q) {
    $('q').value = q;
    if (!q) return;
    document.title = 'Booking · ' + ((q.match(/u2[iu]-[\w~-]+/) || q.match(/\d{6,}/) || [q])[0]);
    $('out').replaceChildren(h('div', { class: 'empty' }, ['Asking Avito...']));
    try {
      const res = await fetch('/api/avito/order?q=' + encodeURIComponent(q));
      data = await res.json();
    } catch (err) { data = { error: err.message, requests: [] }; }
    picked = -1;
    render();
  }

  function render() {
    $('tabText').classList.toggle('on', tab === 'text');
    $('tabJson').classList.toggle('on', tab === 'json');
    if (!data) return;
    $('out').replaceChildren(...(tab === 'text' ? detailsView() : jsonView()));
  }

  // ---------- Details: like Avito's order page ----------
  function detailsView() {
    const d = data.details;
    const out = [];
    if (data.error) out.push(h('div', { class: 'err' }, [data.error]));
    if (!d) {
      if (!data.error) out.push(h('div', { class: 'empty' }, ['Nothing found.']));
      out.push(h('p', { class: 'note' }, ['Open the JSON tab to see what Avito answered.']));
      return out;
    }
    const b = d.booking;
    const rules = d.stay_rules || {};
    out.push(card(null, h('div', { class: 'head' }, [
      h('h1', {}, [b ? 'Booking № ' + b.id : 'Chat ' + (d.chat_id || '')]),
      b ? pill(STATUS[(b.status || '').toLowerCase()], b.status_text || b.status || 'unknown') : pill('wait', 'no booking found'),
      h('div', { class: 'links' }, [
        d.order_url ? link(d.order_url, 'Order on Avito ↗') : null,
        d.chat_url ? link(d.chat_url, 'Chat on Avito ↗') : null,
        d.inbox_chat_id ? h('a', { href: '/?chat=' + d.inbox_chat_id }, ['Chat in the inbox']) : null,
      ]),
    ])));

    const grid = h('div', { class: 'grid' });
    if (b) {
      grid.append(card('Stay',
        h('div', { class: 'stay' }, [
          h('div', {}, [h('span', { class: 'lbl' }, ['Check-in']), h('b', {}, [day(b.check_in)]), h('span', {}, [b.check_in_time ? 'from ' + b.check_in_time : 'time not set'])]),
          h('div', { class: 'arrow' }, ['→']),
          h('div', {}, [h('span', { class: 'lbl' }, ['Check-out']), h('b', {}, [day(b.check_out)]), h('span', {}, [b.check_out_time ? 'until ' + b.check_out_time : 'time not set'])]),
        ]),
        h('p', {}, []),
        kv([['Nights', b.nights], ['Guests', b.guests], ['Booking №', b.id ? String(b.id) : '']])));
      grid.append(card('Payment', kv([
        ['Stay cost', rub(b.base_price ?? b.price)], ['Guest pays in total', rub(b.total_for_buyer)],
        ['Prepaid on Avito', rub(b.prepayment ?? b.prepaid)],
        ['Avito commission', rub(b.commission)], ['You get from prepayment', rub(b.owner_amount)],
        ['Balance for the stay', rub(b.remaining_amount ?? b.on_arrival)],
        ['Security deposit', rub(b.safe_deposit)],
        ['To pay at check-in', rub(b.total_to_pay_on_checkin ?? b.on_arrival), 'total'],
      ], 'money'), d.matched_by ? h('p', { class: 'note' }, ['Matched by: ' + d.matched_by]) : null));
      const cn = b.cancellation || {};
      grid.append(card('Cancellation', cn.set ? h('div', {}, [
        h('p', {}, [cn.rules]),
        kv([
          ['Free until', cn.free_until ? day(cn.free_until) + ' ' + cn.free_until.slice(11) : 'no free period'],
          ['Now', cn.free_now ? pill('good', 'free to cancel') : pill('wait', 'penalty applies')],
          ['Kept after free period', rub(cn.penalty_after_free_period)],
          ['Kept if cancelled now', rub(cn.cost_if_cancelled_now)],
          ['Refund if cancelled now', rub(cn.refund_if_cancelled_now)],
          ['Calculated', cn.as_of],
        ], 'money'),
      ]) : h('p', { class: 'note' }, ['Not set. Avito\'s API does not give cancellation rules: copy them from your listing to Settings → Avito → Cancellation rules.'])));
      grid.append(card('Guest', kv([['Name', d.guest.name], ['Phone', d.guest.phone ? link('tel:' + d.guest.phone, d.guest.phone) : ''],
        ['Email', d.guest.email ? link('mailto:' + d.guest.email, d.guest.email) : ''], ['Name in chat', d.guest.name_in_chat],
        ['Avito user id', d.guest.avito_user_id ? String(d.guest.avito_user_id) : '']])));
    } else {
      grid.append(card('Listing rules', kv([['Check-in from', rules.check_in_time], ['Check-out until', rules.check_out_time],
        ['Cancellation', rules.cancellation && rules.cancellation.rules]])));
      grid.append(card('Guest', kv([['Name in chat', d.guest.name_in_chat], ['Avito user id', d.guest.avito_user_id ? String(d.guest.avito_user_id) : '']])));
    }
    const l = d.listing || {};
    grid.append(card('Listing', l.title ? h('div', {}, [
      h('p', {}, [l.url ? link(l.url, l.title) : h('b', {}, [l.title])]),
      kv([['Address', l.address], ['Price', l.price], ['Status', l.status], ['Listing id', l.item_id ? String(l.item_id) : '']]),
    ]) : h('p', { class: 'note' }, ['No listing.'])));
    grid.append(card('Account', kv([['Name', d.account.name], ['Account id', String(d.account.id || '')]])));
    out.push(grid);

    if ((d.other_bookings || []).length) {
      out.push(card('Other bookings of this listing', ...d.other_bookings.map((o) => h('div', { class: 'other' }, [
        pill(STATUS[(o.status || '').toLowerCase()], o.status_text || o.status), ' ',
        h('b', {}, [(o.check_in_at || o.check_in) + ' → ' + (o.check_out_at || o.check_out)]),
        ' · № ' + o.id + (o.name ? ' · ' + o.name : '') + (o.guests ? ' · ' + o.guests + ' guests' : '') + (o.price ? ' · ' + rub(o.price) : ''),
      ]))));
    }
    if ((d.messages || []).length) {
      const box = h('div', { class: 'msgs' }, d.messages.map((m) => h('div', { class: 'm ' + m.from }, [
        h('small', {}, [(m.from === 'you' ? 'You' : m.from === 'guest' ? 'Guest' : 'Avito') + ' · ' + m.at]), m.text])));
      out.push(card('Last messages', box));
      requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; });
    }
    out.push(h('p', { class: 'note' }, ['Avito\'s API does not give: ' + (d.not_in_avito_api || []).join(', ')
      + '. They come from Settings → Avito. Bookings are asked from 30 days back to a year ahead.']));
    return out;
  }

  // ---------- JSON: requests on the left, response on the right ----------
  function jsonView() {
    const reqs = data.requests || [];
    const list = h('nav', { class: 'reqs' }, [
      h('button', { class: picked === -1 ? 'on' : '', onclick: () => { picked = -1; render(); } }, [
        h('span', { class: 'verb' }, ['ALL']), h('span', { class: 'nm' }, ['Whole result']), h('span', { class: 'ms' }, [reqs.length + ' requests'])]),
      ...reqs.map((r, i) => h('button', { class: picked === i ? 'on' : '', title: r.url, onclick: () => { picked = i; render(); } }, [
        h('span', { class: 'verb' }, [r.method]), h('span', { class: 'nm' }, [r.name]),
        h('span', { class: 'code ' + (r.ok ? 'ok' : 'bad') }, [String(r.status || 'ERR')]), h('span', { class: 'ms' }, [r.ms + ' ms'])])),
    ]);
    const r = picked >= 0 ? reqs[picked] : null;
    const body = r ? (r.ok ? r.response : { error: r.error }) : data;
    const text = JSON.stringify(body, null, 2);
    const copy = h('button', { class: 'text-btn', type: 'button', onclick: async (ev) => {
      try { await navigator.clipboard.writeText(text); ev.target.textContent = 'Copied'; } catch (e) { ev.target.textContent = 'Copy failed'; }
      setTimeout(() => { ev.target.textContent = 'Copy'; }, 1500);
    } }, ['Copy']);
    let raw = false;
    const pre = h('div', { class: 'json' }, [tree(body, null, 0)]);
    const toggle = h('button', { class: 'text-btn', type: 'button', onclick: () => {
      raw = !raw; toggle.textContent = raw ? 'Pretty' : 'Raw';
      pre.replaceChildren(raw ? document.createTextNode(text) : tree(body, null, 0));
    } }, ['Raw']);
    const pane = h('section', { class: 'pane' }, [
      h('div', { class: 'urlbar' }, r
        ? [h('span', { class: 'verb' }, [r.method]), h('span', { class: 'u' }, [r.url])]
        : [h('span', { class: 'verb' }, ['GET']), h('span', { class: 'u' }, [location.origin + '/api/avito/order?q=' + encodeURIComponent(data.input || '')])]),
      h('div', { class: 'resbar' }, [
        r ? h('span', {}, ['Status ', h('span', { class: 'code ' + (r.ok ? 'ok' : 'bad') }, [r.status ? String(r.status) + (r.ok ? ' OK' : '') : 'no answer'])]) : null,
        r ? h('span', { class: 'ms' }, ['Time ' + r.ms + ' ms']) : null,
        h('span', { class: 'ms' }, ['Size ' + (new Blob([text]).size / 1024).toFixed(1) + ' KB']),
        h('span', { class: 'sp' }), toggle, copy]),
      pre,
    ]);
    return [data.error ? h('div', { class: 'err' }, [data.error]) : null, h('div', { class: 'pm' }, [list, pane])].filter(Boolean);
  }

  // collapsible, coloured JSON; levels below 3 open by default
  function tree(v, key, depth) {
    const keyEl = key === null ? null : h('span', { class: 'k' }, [JSON.stringify(key) + ': ']);
    if (v === null || typeof v !== 'object') {
      const cls = v === null ? 'z' : typeof v === 'string' ? 's' : typeof v === 'number' ? 'n' : 'b';
      return h('div', { class: 'leaf' }, [keyEl, h('span', { class: cls }, [JSON.stringify(v)])]);
    }
    const arr = Array.isArray(v);
    const entries = arr ? v.map((x, i) => [i, x]) : Object.entries(v);
    const [o, c] = arr ? ['[', ']'] : ['{', '}'];
    if (!entries.length) return h('div', { class: 'leaf' }, [keyEl, o + c]);
    const det = h('details', depth < 3 ? { open: '' } : {}, [
      h('summary', {}, [keyEl, o, h('span', { class: 'hint-n' }, [' ' + entries.length + (arr ? ' items' : ' keys') + ' '])]),
      h('div', { class: 'in' }, entries.map(([k, x]) => tree(x, arr ? null : k, depth + 1))),
      h('div', {}, [c]),
    ]);
    return det;
  }

  // ---------- events ----------
  $('form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const q = $('q').value.trim();
    history.pushState(null, '', '/booking?q=' + encodeURIComponent(q));
    load(q);
  });
  const setTab = (t) => { tab = t; try { localStorage.setItem('booking_tab', t); } catch (e) { /* storage off */ } render(); };
  $('tabText').addEventListener('click', () => setTab('text'));
  $('tabJson').addEventListener('click', () => setTab('json'));
  window.addEventListener('popstate', () => load(fromAddress()));
  render();
  const q = fromAddress();
  if (q) load(q); else $('q').focus();
})();
