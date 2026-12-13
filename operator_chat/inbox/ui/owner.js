/* Owner page: the apartments and the instructions the AI gets for their guests. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const PW_KEY = 'owner_pw';

  let data = { general: '', apartments: [] };
  let selected = null;            // null | 'list' | 'general' | 'new' | apartment id
  let listFilter = 'all';         // the list of apartments: all | active | inactive | missing
  let baseline = '';              // the form as it was loaded, to see unsaved changes
  let readForm = null;            // function giving the form's values, set by each form
  let query = '';

  // ---------- helpers ----------
  function h(tag, attrs, children) {
    const el = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === 'class') el.className = v;
      else if (k === 'html') el.innerHTML = v;            // only our own constant SVG strings
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'value') el.value = v;
      else el.setAttribute(k, v === true ? '' : v);
    });
    (children || []).forEach((c) => { if (c !== null && c !== undefined && c !== false) el.append(c); });
    return el;
  }
  function password() { try { return sessionStorage.getItem(PW_KEY) || ''; } catch (e) { return memPw; } }
  let memPw = '';
  function setPassword(pw) { memPw = pw; try { sessionStorage.setItem(PW_KEY, pw); } catch (e) { /* storage off */ } }
  // With noAsk (the first load) a missing or wrong password throws err.locked; otherwise the page asks for the
  // password in a small window and sends the request again, so a form being saved keeps what was typed.
  async function api(path, method, body, noAsk) {
    for (;;) {
      const headers = { 'Content-Type': 'application/json' };
      const pw = password();
      if (pw) headers['X-Owner-Password'] = encodeURIComponent(pw);
      const res = await fetch(path, { method: method || 'GET', headers, body: body === undefined ? undefined : JSON.stringify(body) });
      let d = null;
      try { d = await res.json(); } catch (e) { /* not JSON */ }
      if (res.status === 401 && d && d.owner_password) {
        if (noAsk) { const err = new Error(d.error || 'owner password needed'); err.locked = true; throw err; }
        const typed = await askPassword(pw ? 'Wrong owner password. Type it again.' : 'Type the owner password.');
        if (typed === null) throw new Error('Not saved: the owner password is needed. Your changes are still here.');
        setPassword(typed);
        continue;
      }
      if (!res.ok) { const err = new Error((d && d.error) || 'HTTP ' + res.status); if (d && d.removes) err.removes = d.removes; throw err; }
      return d;
    }
  }
  let asking = null;               // one password window at a time; requests waiting together share it
  function askPassword(text) {
    if (asking) return asking;
    asking = new Promise((resolve) => {
      const dlg = $('dlgAskPw');
      $('askPwMsg').textContent = text;
      $('askPw').value = '';
      dlg.returnValue = '';
      const onClose = () => {
        dlg.removeEventListener('close', onClose);
        asking = null;
        resolve(dlg.returnValue === 'ok' ? $('askPw').value : null);
      };
      dlg.addEventListener('close', onClose);
      dlg.showModal();
      $('askPw').focus();
    });
    return asking;
  }
  $('formAskPw').addEventListener('submit', (ev) => { ev.preventDefault(); $('dlgAskPw').close('ok'); });
  $('askPwCancel').addEventListener('click', () => $('dlgAskPw').close('cancel'));
  const dirty = () => !!readForm && JSON.stringify(readForm()) !== baseline;
  const leaveOk = () => !dirty() || confirm('You have unsaved changes. Leave without saving?');
  window.addEventListener('beforeunload', (ev) => { if (dirty()) { ev.preventDefault(); ev.returnValue = ''; } });

  // ---------- password ----------
  function lock(msg) {
    $('ow').hidden = true;
    $('owLock').hidden = false;
    $('owLockErr').textContent = msg || '';
    $('owLockPw').value = '';
    $('owLockPw').focus();
  }
  $('owLockForm').addEventListener('submit', (ev) => {
    ev.preventDefault();
    setPassword($('owLockPw').value);
    load();
  });
  $('owPwBtn').addEventListener('click', () => {
    $('pwNew').value = ''; $('pwNew2').value = ''; $('pwErr').textContent = '';
    $('dlgPw').showModal();
  });
  $('formPw').addEventListener('submit', async (ev) => {
    if (ev.submitter && ev.submitter.value === 'cancel') return;
    ev.preventDefault();
    const pw = $('pwNew').value;
    if (pw !== $('pwNew2').value) { $('pwErr').textContent = 'The two passwords are not the same.'; return; }
    try {
      await api('/api/settings', 'PUT', { owner: { password: pw } });
      setPassword(pw);
      $('dlgPw').close();
      data.owner_password = !!pw;
      renderList();
    } catch (err) { $('pwErr').textContent = err.message; }
  });

  // ---------- list ----------
  async function load() {
    try {
      const d = await api('/api/apartments', 'GET', undefined, true);
      data = d;
      $('owLock').hidden = true;
      $('ow').hidden = false;
      renderList();
      if (d.error) showMain(h('div', { class: 'ow-empty error' }, [d.error]));
      else if (selected && !['new', 'general', 'list'].includes(selected) && !byId(selected)) select(null, true);
      else if (selected) select(selected, true);
      else if (window.innerWidth > 760) select('list', true);
    } catch (err) {
      if (err.locked) lock(password() ? 'Wrong password.' : '');
      else { $('ow').hidden = false; showMain(h('div', { class: 'ow-empty error' }, ['Could not load the apartments: ' + err.message])); }
    }
  }
  const byId = (id) => data.apartments.find((a) => a.id === id);
  function renderList() {
    const q = query.toLowerCase();
    const items = data.apartments.filter((a) => !q || [a.name, a.address, ...(a.aliases || []), ...(a.avito_item_ids || [])]
      .join(' ').toLowerCase().includes(q));
    const box = $('owItems');
    box.replaceChildren(
      h('button', { class: 'ow-item general' + (selected === 'list' ? ' on' : ''), onclick: () => select('list') }, [
        h('span', { class: 'ow-name' }, [h('span', {}, ['All apartments'])]),
        h('span', { class: 'ow-sub' }, ['List: what is filled in, chats, Avito ids']),
      ]),
      h('button', { class: 'ow-item general' + (selected === 'general' ? ' on' : ''), onclick: () => select('general') }, [
        h('span', { class: 'ow-name' }, [h('span', {}, ['General instructions'])]),
        h('span', { class: 'ow-sub' }, [data.general ? data.general.split('\n')[0] : 'For all apartments · not written yet']),
      ]),
      ...items.map((a) => h('button', { class: 'ow-item' + (a.id === selected ? ' on' : '') + (a.active ? '' : ' off'), onclick: () => select(a.id) }, [
        h('span', { class: 'ow-name' }, [h('span', {}, [a.name]), a.active ? null : h('span', { class: 'st' }, ['Inactive'])]),
        h('span', { class: 'ow-sub' }, [[a.address, (a.avito_item_ids || []).length ? 'Avito: ' + a.avito_item_ids.join(', ') : ''].filter(Boolean).join(' · ') || 'no address']),
      ])),
    );
    if (data.warnings && data.warnings.length) {
      box.prepend(h('div', { class: 'ow-warn' }, [h('b', {}, ['Problems in apartments.json']), ...data.warnings.map((w) => h('div', {}, [w]))]));
    }
    if (!items.length) box.append(h('div', { class: 'empty-list' }, [data.apartments.length ? 'No apartment matches the search.' : 'No apartments yet. Press "+ Add".']));
    const n = data.apartments.length, off = data.apartments.filter((a) => !a.active).length;
    $('owCount').textContent = n + (n === 1 ? ' apartment' : ' apartments') + (off ? ' (' + off + ' inactive)' : '') + (data.owner_password ? ' · 🔒' : '');
  }
  $('owSearch').addEventListener('input', () => { query = $('owSearch').value.trim(); renderList(); if (selected === 'list') listView(); });
  $('owAdd').addEventListener('click', () => select('new'));

  function showMain(node) {
    readForm = null; baseline = '';
    $('owMain').replaceChildren(node);
  }
  function select(what, force) {
    if (!force && what !== selected && !leaveOk()) return;
    if (!force && what === selected && what !== 'new') { document.body.classList.add('editing'); return; }
    selected = what;
    renderList();
    if (what === null) { showMain(h('div', { class: 'ow-empty' }, ['Choose an apartment on the left, or press "+ Add".'])); document.body.classList.remove('editing'); return; }
    if (what === 'list') listView();
    else if (what === 'general') generalForm();
    else apartmentForm(what === 'new' ? null : byId(what));
    document.body.classList.add('editing');
    $('owMain').scrollTop = 0;
  }
  function back() { if (leaveOk()) select(null, true); }
  function header(title) {
    return h('div', { class: 'ow-head' }, [
      h('button', { id: 'owBack', class: 'icon-btn', 'aria-label': 'Back to the list', onclick: back, html: '<svg viewBox="0 0 24 24"><path d="M15 5l-7 7 7 7"/></svg>' }),
      h('h2', {}, [title]),
    ]);
  }
  function msgLine() { return h('span', { class: 'ow-msg grow' }); }
  function say(el, text, ok) { el.textContent = text; el.className = 'ow-msg grow ' + (ok ? 'ok' : 'bad'); }

  // ---------- the list of all apartments ----------
  const FIELD_NAMES = { intercom: 'intercom code', floor: 'floor', flat_number: 'flat number', capacity: 'max guests', amenities: 'amenities', directions: 'how to get there', parking: 'parking', rules: 'house rules', before_notes: 'notes before',
    checkin: 'check-in instructions', wifi: 'Wi-Fi', codes: 'codes', after_notes: 'notes after' };
  const BEFORE = ['intercom', 'floor', 'flat_number', 'capacity', 'amenities', 'directions', 'parking', 'rules', 'before_notes'];
  const AFTER = ['checkin', 'wifi', 'codes', 'after_notes'];
  const NEEDED = ['address', 'checkin', 'wifi', 'codes'];      // without these the AI cannot settle a guest in
  const missingOf = (a) => NEEDED.filter((k) => !(a[k] || '').trim());
  function filled(a, keys) {
    const have = keys.filter((k) => (a[k] || '').trim());
    return h('span', { class: 'ow-fill' + (have.length === keys.length ? ' full' : have.length ? '' : ' none'),
      title: keys.map((k) => (have.includes(k) ? '✓ ' : '✗ ') + FIELD_NAMES[k]).join('\n') }, [have.length + '/' + keys.length]);
  }
  function when(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) + ' ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }
  function listView() {
    const chats = data.chats || {};
    const q = query.toLowerCase();
    const all = data.apartments.slice().sort((a, b) => (b.active - a.active) || a.name.localeCompare(b.name));
    const counts = { all: all.length, active: all.filter((a) => a.active).length, inactive: all.filter((a) => !a.active).length,
      missing: all.filter((a) => missingOf(a).length).length };
    const shown = all.filter((a) => (listFilter === 'all' || (listFilter === 'active' ? a.active : listFilter === 'inactive' ? !a.active : missingOf(a).length))
      && (!q || [a.name, a.address, ...(a.aliases || []), ...(a.avito_item_ids || [])].join(' ').toLowerCase().includes(q)));
    const tab = (id, label) => h('button', { class: 'ow-tab' + (listFilter === id ? ' on' : ''), onclick: () => { listFilter = id; listView(); } },
      [label + ' ' + counts[id]]);
    const rows = shown.map((a) => {
      const c = chats[a.id] || {};
      const miss = missingOf(a);
      const td = (label, kids) => h('td', { 'data-l': label }, [h('div', { class: 'ow-cell' }, kids)]);
      return h('tr', { class: a.active ? '' : 'off', onclick: (ev) => { if (!ev.target.closest('button')) select(a.id); } }, [
        td('Apartment', [h('b', {}, [a.name]), a.active ? null : h('span', { class: 'st' }, [' Inactive']),
          h('div', { class: 'ow-sub' }, [a.address || 'no address'])]),
        td('Avito', [(a.avito_item_ids || []).length ? a.avito_item_ids.join(', ') : h('span', { class: 'hint' }, ['—'])]),
        td('Before passport', [filled(a, BEFORE)]),
        td('After passport', [filled(a, AFTER)]),
        td('Missing', [miss.length ? h('span', { class: 'ow-miss' }, [miss.map((k) => FIELD_NAMES[k] || k).join(', ')]) : h('span', { class: 'ow-ok' }, ['ready'])]),
        td('Chats', [String(c.chats || 0) + (c.test ? ' (+' + c.test + ' test)' : ''), c.last_at ? h('div', { class: 'ow-sub' }, ['last ' + when(c.last_at)]) : null]),
        h('td', { class: 'ow-act' }, [
          h('button', { class: 'ghost small', onclick: () => select(a.id) }, ['Open']),
          h('button', { class: 'ghost small', onclick: () => showPreview(a) }, ['Preview']),
        ]),
      ]);
    });
    showMain(h('div', { class: 'ow-form wide' }, [
      header('All apartments'),
      h('p', { class: 'hint' }, ['"Missing" lists what the AI needs to settle a guest in: the address, check-in instructions, Wi-Fi and codes. Click a row to open the apartment. The numbers show how many fields are filled before and after the passport; hold the mouse over them to see which.']),
      h('div', { class: 'ow-btns' }, [tab('all', 'All'), tab('active', 'Active'), tab('inactive', 'Inactive'), tab('missing', 'Not ready'),
        h('span', { class: 'grow' }), h('button', { class: 'ghost', onclick: downloadCsv, title: 'Names, addresses, Avito ids, what is missing and chats. Without Wi-Fi, codes or private notes.' }, ['Download list (.csv)']),
        h('button', { class: 'primary', onclick: () => select('new') }, ['+ Add'])]),
      shown.length ? h('table', { class: 'ow-table' }, [
        h('thead', {}, [h('tr', {}, ['Apartment', 'Avito ids', 'Before passport', 'After passport', 'Missing', 'Chats', ''].map((x) => h('th', {}, [x])))]),
        h('tbody', {}, rows),
      ]) : h('div', { class: 'ow-empty' }, [all.length ? 'No apartment matches.' : 'No apartments yet. Press "+ Add".']),
    ]));
  }
  function downloadCsv() {
    const chats = data.chats || {};
    const cell = (v) => '"' + String(v === undefined || v === null ? '' : v).replace(/"/g, '""') + '"';
    const lines = [['Name', 'Address', 'Other names', 'Avito item ids', 'Active', 'Missing', 'Chats', 'Test chats'].map(cell).join(';')];
    data.apartments.forEach((a) => {
      const c = chats[a.id] || {};
      lines.push([a.name, a.address, (a.aliases || []).join(', '), (a.avito_item_ids || []).join(', '), a.active ? 'yes' : 'no',
        missingOf(a).map((k) => FIELD_NAMES[k] || k).join(', '), c.chats || 0, c.test || 0].map(cell).join(';'));
    });
    const link = h('a', { href: URL.createObjectURL(new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv' })), download: 'apartments.csv' });
    document.body.append(link); link.click(); link.remove();
  }

  // ---------- general instructions ----------
  function generalForm() {
    const before = h('textarea', { rows: 8, maxlength: 8000, value: data.general || '',
      placeholder: 'Например: Всегда обращайся к гостю на «вы». Ранний заезд с 12:00 — 500 ₽, только по согласованию. Животные запрещены во всех квартирах.' });
    const after = h('textarea', { rows: 8, maxlength: 8000, value: data.general_after || '',
      placeholder: 'Например: После заселения напомни, что ключи нужно вернуть в сейф при выезде. Если что-то сломалось — пусть пишет сюда, мы пришлём мастера.' });
    const msg = msgLine();
    const save = h('button', { class: 'primary', onclick: async () => {
      save.disabled = true;
      try {
        const d = await api('/api/apartments/general', 'PUT', readForm());
        data.general = d.general; data.general_after = d.general_after;
        before.value = d.general; after.value = d.general_after;
        baseline = JSON.stringify(readForm());
        renderList(); say(msg, 'Saved', true);
      } catch (err) { say(msg, err.message); }
      save.disabled = false;
    } }, ['Save']);
    showMain(h('div', { class: 'ow-form' }, [
      header('General instructions for all apartments'),
      h('p', { class: 'hint' }, ['The AI gets these with every guest, whatever the apartment. Write them in Russian, as you would tell a new manager.']),
      h('div', { class: 'ow-group before' }, [
        h('h3', {}, ['Before passport']),
        h('p', { class: 'hint' }, ['Told to anyone who writes, from the first message.']),
        h('label', {}, [h('b', {}, ['Instructions before the passport']), before]),
      ]),
      h('div', { class: 'ow-group after' }, [
        h('h3', {}, ['After passport']),
        h('p', { class: 'hint' }, ['Added only once the guest\'s passport is accepted and the guest wrote that they are on site («я на месте»).']),
        h('label', {}, [h('b', {}, ['Instructions after the passport']), after]),
      ]),
      h('div', { class: 'ow-btns' }, [msg, save]),
    ]));
    readForm = () => ({ general: before.value.trim(), general_after: after.value.trim() });
    baseline = JSON.stringify(readForm());
  }

  // ---------- one apartment ----------
  function avitoId(text) {
    const runs = String(text).split('?')[0].match(/\d+/g);
    return runs ? runs[runs.length - 1].replace(/^0+(?=\d)/, '') : null;
  }
  function chips(values, placeholder, clean) {
    let list = (values || []).slice();
    const input = h('input', { type: 'text', placeholder, autocomplete: 'off', spellcheck: 'false' });
    const box = h('div', { class: 'chips', onclick: (ev) => { if (ev.target === box) input.focus(); } });
    const err = h('span', { class: 'hint error' });
    function add(text) {
      String(text).split(',').map((x) => x.trim()).filter(Boolean).forEach((x) => {
        const v = clean ? clean(x) : x;
        if (v === null) { err.textContent = '"' + x + '" has no number in it'; return; }
        err.textContent = '';
        if (!list.includes(v)) list.push(v);
      });
      render();
    }
    function render() {
      box.replaceChildren(...list.map((v, i) => h('span', { class: 'chip' }, [v,
        h('button', { type: 'button', 'aria-label': 'Remove ' + v, onclick: () => { list.splice(i, 1); render(); input.focus(); } }, ['×'])])), input);
    }
    input.addEventListener('keydown', (ev) => {
      if ((ev.key === 'Enter' || ev.key === ',') && input.value.trim()) { ev.preventDefault(); add(input.value); input.value = ''; input.focus(); }
      else if (ev.key === 'Enter') ev.preventDefault();
      else if (ev.key === 'Backspace' && !input.value && list.length) { list.pop(); render(); input.focus(); }
    });
    input.addEventListener('blur', () => { if (input.value.trim()) { add(input.value); input.value = ''; } });
    render();
    return { el: h('div', {}, [box, err]), values: () => list.concat(input.value.trim() ? input.value.split(',').map((x) => (clean ? clean(x.trim()) : x.trim())).filter(Boolean) : []) };
  }
  function field(label, hint, el) {
    // chip boxes hold buttons: inside a <label> a click on the label text would press the first chip's remove button
    return h(el.tagName === 'DIV' ? 'div' : 'label', { class: 'ow-field' }, [h('b', {}, [label]), hint ? h('span', { class: 'hint' }, [hint]) : null, el]);
  }
  function area(value, placeholder, rows) {
    return h('textarea', { rows: rows || 3, maxlength: 8000, value: value || '', placeholder });
  }

  const AMENITIES = ['Wi-Fi', 'стиральная машина', 'утюг', 'фен', 'посуда и кухня', 'туалетная бумага', 'гель для душа',
    'ТВ / Smart TV', 'доп. кровать или диван'];
  function amenityChecks(text) {
    // quick checkboxes: they add or remove the name in the amenities text, which stays the one source of truth
    const items = () => text.value.split(',').map((x) => x.trim()).filter(Boolean);
    const boxes = AMENITIES.map((name) => {
      const box = h('input', { type: 'checkbox' });
      box.addEventListener('change', () => {
        const rest = items().filter((x) => x.toLowerCase() !== name.toLowerCase());
        text.value = (box.checked ? rest.concat(name) : rest).join(', ');
        text.dispatchEvent(new Event('input', { bubbles: true }));
      });
      return { name, box };
    });
    const sync = () => { const have = items().map((x) => x.toLowerCase()); boxes.forEach((b) => { b.box.checked = have.includes(b.name.toLowerCase()); }); };
    text.addEventListener('input', sync);
    sync();
    return h('div', { class: 'ow-row', style: 'flex-wrap:wrap;gap:4px 14px' }, boxes.map((b) => h('label', { class: 'check', style: 'flex:none' }, [b.box, b.name])));
  }

  function apartmentForm(a) {
    const isNew = !a;
    a = a || { name: '', address: '', aliases: [], avito_item_ids: [], intercom: '', floor: '', flat_number: '', capacity: '', amenities: '', directions: '', parking: '', rules: '', before_notes: '',
      checkin: '', wifi: '', codes: '', after_notes: '', private_notes: '', active: true };
    const f = {
      name: h('input', { type: 'text', maxlength: 200, value: a.name, placeholder: 'Например: Студия на Ленина' }),
      address: h('input', { type: 'text', maxlength: 500, value: a.address, placeholder: 'Например: Москва, ул. Ленина, 17, кв. 5' }),
      aliases: chips(a.aliases, 'Например: Ленина 17, ЖК Солнечный — Enter after each'),
      items: chips(a.avito_item_ids, 'Item number or listing link — Enter after each', avitoId),
      active: h('input', { type: 'checkbox' }),
      intercom: h('input', { type: 'text', maxlength: 200, value: a.intercom || '', placeholder: 'Например: 15В' }),
      floor: h('input', { type: 'text', maxlength: 200, value: a.floor || '', placeholder: 'Например: 5' }),
      flat_number: h('input', { type: 'text', maxlength: 200, value: a.flat_number || '', placeholder: 'Например: 57' }),
      capacity: h('input', { type: 'text', maxlength: 200, value: a.capacity || '', placeholder: 'Например: 4' }),
      amenities: area(a.amenities, 'Например: Wi-Fi, стиральная машина, утюг, фен, посуда и кухня, ТВ', 2),
      directions: area(a.directions, 'Например: 5 минут пешком от метро «Сокол», выход 2. Вход со двора, подъезд 2.', 3),
      parking: area(a.parking, 'Например: Бесплатно во дворе, шлагбаум открывается звонком на +7 900 000-00-00', 2),
      rules: area(a.rules, 'Например: Не курить. Тишина после 23:00. Без вечеринок. Выезд до 12:00.', 3),
      before_notes: area(a.before_notes, 'Например: Есть детская кроватка по запросу. Утюг в шкафу в прихожей.', 3),
      checkin: area(a.checkin, 'Например: Ключи в сейфе у двери квартиры. 5 этаж, направо от лифта. Ключи при выезде вернуть в сейф.', 4),
      wifi: area(a.wifi, 'Например: Сеть Lenina17, пароль 12345678', 2),
      codes: area(a.codes, 'Например: Сейф у двери: 4821. Домофон: 15В.', 3),
      after_notes: area(a.after_notes, 'Например: Счётчик горячей воды в ванной, ничего не трогать. Мусоропровод на площадке.', 3),
      private_notes: area(a.private_notes, 'Например: Счётчики снимать 20-го. Сантехник Иван +7 900 000-00-00.', 3),
    };
    f.active.checked = a.active !== false;
    const amenityBoxes = amenityChecks(f.amenities);
    const msg = msgLine();
    const save = h('button', { class: 'primary', onclick: async () => {
      const body = readForm();
      if (!body.name) { say(msg, 'Write a name first.'); f.name.focus(); return; }
      save.disabled = true;
      try {
        const d = isNew ? await api('/api/apartments', 'POST', body) : await api('/api/apartments/' + encodeURIComponent(a.id), 'PUT', body);
        if (isNew) data.apartments.push(d.apartment);
        else data.apartments = data.apartments.map((x) => (x.id === d.apartment.id ? d.apartment : x));
        readForm = null;
        select(d.apartment.id, true);
        const m = $('owMain').querySelector('.ow-msg');
        if (m) say(m, 'Saved', true);
      } catch (err) { say(msg, err.message); }
      save.disabled = false;
    } }, [isNew ? 'Add apartment' : 'Save']);
    const preview = isNew ? null : h('button', { class: 'ghost', title: 'The exact text the AI gets for guests of this apartment', onclick: () => showPreview(a) }, ['Preview what the AI sees']);
    const del = isNew ? null : h('button', { class: 'danger', onclick: async () => {
      if (!confirm('Delete "' + a.name + '"? Chats assigned to it go back to automatic. This cannot be undone.')) return;
      try {
        await api('/api/apartments/' + encodeURIComponent(a.id), 'DELETE');
        data.apartments = data.apartments.filter((x) => x.id !== a.id);
        readForm = null;
        select(null, true);
      } catch (err) { say(msg, err.message); }
    } }, ['Delete']);

    const form = h('div', { class: 'ow-form' }, [
      header(isNew ? 'New apartment' : a.name),
      h('div', { class: 'ow-row' }, [
        field('Name *', 'For you and the operators; the AI also hears it.', f.name),
        field('Address', 'The AI tells it to guests; also used to recognise the apartment from the Avito listing.', f.address),
      ]),
      field('Other names and addresses', 'Extra words to recognise this apartment from a listing address, e.g. a short form of the address.', f.aliases.el),
      field('Avito item ids', 'The number at the end of your Avito listing link, e.g. avito.ru/moskva/kvartiry/studiya_25m_..._4123456789 → 4123456789. You can paste the whole link.', f.items.el),
      h('label', { class: 'check' }, [f.active, 'Active: the AI uses this apartment (untick for an apartment you do not rent now)']),
      h('div', { class: 'ow-group before' }, [
        h('h3', {}, ['Before passport']),
        h('p', { class: 'ow-warn' }, ['May be told to anyone who writes about this apartment, even before booking. No key box code or Wi-Fi password here.']),
        h('div', { class: 'ow-row' }, [field('Intercom code', 'Told to the guest together with the address.', f.intercom), field('Floor', '', f.floor),
          field('Flat number', '', f.flat_number), field('Max guests', 'How many people may stay.', f.capacity)]),
        field('Amenities', 'What is in the apartment; the AI answers questions about it from this list.', h('div', {}, [amenityBoxes, f.amenities])),
        field('How to get there', 'Directions, entrance, landmarks (the address is above).', f.directions),
        h('div', { class: 'ow-row' }, [field('Parking', '', f.parking), field('House rules', '', f.rules)]),
        field('Notes for the AI (before passport)', 'Anything else the AI may tell or should do for anyone asking about this apartment.', f.before_notes),
      ]),
      h('div', { class: 'ow-group after' }, [
        h('h3', {}, ['After passport']),
        h('p', { class: 'hint' }, ['Told only once the guest\'s passport is accepted and the guest wrote «я на месте». Before that the AI says when the guest gets them.']),
        field('Check-in instructions', 'Keys or lockbox, floor, door, what to do on arrival and departure.', f.checkin),
        field('Wi-Fi', 'Network and password.', f.wifi),
        field('Secret codes', 'Door, lockbox, key safe, intercom.', f.codes),
        field('Notes for the AI (after passport)', 'Anything else for a guest whose passport is accepted.', f.after_notes),
      ]),
      h('div', { class: 'ow-private' }, [field('Private notes (only you see them)', 'Never sent to the AI or to guests.', f.private_notes)]),
      h('div', { class: 'ow-btns' }, [del, preview, msg, save]),
    ]);
    form.addEventListener('input', () => { if (msg.classList.contains('ok')) msg.textContent = ''; });
    showMain(form);
    readForm = () => {
      const out = { name: f.name.value.trim(), address: f.address.value.trim(), aliases: f.aliases.values(),
        avito_item_ids: f.items.values(), active: f.active.checked };
      ['intercom', 'floor', 'flat_number', 'capacity', 'amenities', 'directions', 'parking', 'rules', 'before_notes', 'checkin', 'wifi', 'codes', 'after_notes', 'private_notes']
        .forEach((k) => { out[k] = f[k].value.trim(); });
      return out;
    };
    baseline = JSON.stringify(readForm());
    if (isNew) f.name.focus();
  }

  // ---------- preview ----------
  async function showPreview(a) {
    $('previewTitle').textContent = 'What the AI sees · ' + a.name;
    $('previewHint').textContent = (dirty() ? 'You have unsaved changes: this is the saved version. ' : '')
      + (a.active ? 'Added to the AI\'s instructions for guests of this apartment, after the scheme\'s own instructions and the booking details. Private notes are never included.'
        : 'This apartment is inactive: the AI gets only the general instructions for its guests until you tick "Active".');
    $('previewBody').replaceChildren(h('p', { class: 'hint' }, ['Loading...']));
    if (!$('dlgPreview').open) $('dlgPreview').showModal();
    try {
      const d = await api('/api/apartments/' + encodeURIComponent(a.id) + '/preview');
      $('previewBody').replaceChildren(
        h('h3', {}, ['Before passport']), h('pre', {}, [d.text_before || '(empty)']),
        h('h3', {}, ['After passport']), h('pre', {}, [d.text_after || '(empty)']),
      );
    } catch (err) { $('previewBody').replaceChildren(h('p', { class: 'error' }, [err.message])); }
  }
  $('previewClose').addEventListener('click', () => $('dlgPreview').close());
  $('previewCopy').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(Array.from($('previewBody').querySelectorAll('pre')).map((p) => p.textContent).join('\n\n---\n\n')); $('previewCopy').textContent = 'Copied'; } catch (e) { /* no clipboard */ }
    setTimeout(() => { $('previewCopy').textContent = 'Copy'; }, 1500);
  });

  window.owner = { api, h, reload: load };      // for qwen.js: the Qwen window shares the password and the list
  load();
})();
