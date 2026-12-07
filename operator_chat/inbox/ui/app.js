/* Guest inbox page: chat list with messenger badges, conversation, manager takeover, bell and toasts. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);

  // ---------- messengers ----------
  const PLANE = '<svg viewBox="0 0 24 24"><path d="M3 11.5L20 4l-3 16-5-4.5-3 3v-5l8-7.5-10 6z"/></svg>';
  const PHONE = '<svg viewBox="0 0 24 24"><path d="M8 4l2 4-2 1.5a10 10 0 0 0 6.5 6.5L16 14l4 2-1 3.5c-8 0-15.5-7.5-15.5-15.5z"/></svg>';
  const HOUSE = '<svg viewBox="0 0 24 24"><path d="M4 11l8-7 8 7v9h-5v-6H9v6H4z"/></svg>';
  const NETS = {
    telegram: { color: '#2aabee', icon: PLANE }, whatsapp: { color: '#25d366', icon: PHONE },
    avito: { color: '#0af', text: 'Av' }, booking: { color: '#003580', text: 'B.' }, airbnb: { color: '#ff5a5f', icon: HOUSE },
    instagram: { color: '#d62976', text: 'IG' }, vk: { color: '#0077ff', text: 'VK' }, ostrovok: { color: '#ff6d00', text: 'Os' },
    sutochno: { color: '#6a1b9a', text: 'Su' }, website: { color: '#78909c', text: 'W' }, test: { color: '#9e9e9e', text: 'T' },
  };
  const AVA_COLORS = ['#e17076', '#7bc862', '#65aadd', '#a695e7', '#ee7aae', '#6ec9cb', '#faa774'];
  const ROBOT = '<svg viewBox="0 0 24 24"><rect x="5" y="8" width="14" height="11" rx="3"/><path d="M12 8V5M9 13h.01M15 13h.01"/></svg>';
  const PERSON = '<svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 20c1.5-4 4.5-5.5 8-5.5s6.5 1.5 8 5.5"/></svg>';
  const CHECK1 = '<svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
  const CHECK2 = '<svg viewBox="0 0 24 24"><path d="M2 12.5l4.5 4.5L16 7.5M10 16l1 1L21 7.5"/></svg>';
  const CLOCK = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/></svg>';
  const STATUS_CLASS = { active: 'good', confirmed: 'good', paid: 'good', pending: 'wait', unpaid: 'wait',
    canceled: 'bad', cancelled: 'bad' };
  const ALERT = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 16.5v.01"/></svg>';

  // ---------- state ----------
  let chats = new Map();          // id -> chat
  let current = null;             // open chat id
  let messages = [];              // of the open chat
  let notifications = [];
  let channels = {};              // id -> name
  let filter = 'all';
  let query = '';
  let aiTrigger = 'manual';       // manual: the AI answers only when "AI reply" is pressed; auto: by itself

  // ---------- helpers ----------
  function h(tag, attrs, children) {
    const el = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === undefined || v === null || v === false) return;
      if (k === 'class') el.className = v;
      else if (k === 'html') el.innerHTML = v;            // only our own constant SVG strings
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
    const res = await fetch(path, { method: method || 'GET', headers,
      body: body === undefined ? undefined : JSON.stringify(body) });
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    if (!res.ok) throw new Error((data && data.error) || 'HTTP ' + res.status);
    return data;
  }
  const pad = (n) => String(n).padStart(2, '0');
  const clock = (t) => { const d = new Date(t * 1000); return pad(d.getHours()) + ':' + pad(d.getMinutes()); };
  function shortTime(t) {
    if (!t) return '';
    const d = new Date(t * 1000), now = new Date();
    if (d.toDateString() === now.toDateString()) return clock(t);
    if (now - d < 6 * 864e5) return d.toLocaleDateString(undefined, { weekday: 'short' });
    return pad(d.getDate()) + '.' + pad(d.getMonth() + 1) + '.' + String(d.getFullYear()).slice(2);
  }
  function dayLabel(t) {
    const d = new Date(t * 1000), now = new Date();
    if (d.toDateString() === now.toDateString()) return 'Today';
    if (d.toDateString() === new Date(now - 864e5).toDateString()) return 'Yesterday';
    return d.toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: d.getFullYear() === now.getFullYear() ? undefined : 'numeric' });
  }
  const netName = (c) => channels[c] || (c === 'test' ? 'Test' : c);
  function netDot(channel, cls) {
    const n = NETS[channel] || { color: '#9e9e9e', text: (channel || '?').slice(0, 2) };
    return h('span', { class: 'dot ' + (cls || ''), style: 'background:' + n.color, title: netName(channel), html: n.icon || '' },
      n.icon ? [] : [n.text]);
  }
  function avatar(chat, small) {
    const initials = (chat.title || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase();
    return h('div', { class: 'ava' + (small ? ' small' : '') }, [
      h('div', { class: 'circle', style: 'background:' + AVA_COLORS[chat.id % AVA_COLORS.length] }, [initials || '?']),
      netDot(chat.channel, 'net-badge'),
    ]);
  }
  const WHO = { ai: 'AI assistant', bot: 'Bot', manager: 'You' };

  // ---------- chat list ----------
  function visibleChats() {
    const q = query.toLowerCase();
    return Array.from(chats.values())
      .filter((c) => filter === 'all' || (filter === 'help' ? c.needs_admin : filter === 'manager' ? c.mode === 'manager' : c.channel === filter))
      .filter((c) => !q || (c.title + ' ' + c.username + ' ' + c.last_text).toLowerCase().includes(q))
      .sort((a, b) => b.last_at - a.last_at || b.id - a.id);
  }

  function renderNetworks() {
    const all = Array.from(chats.values());
    const box = $('networks');
    box.replaceChildren();
    const chip = (id, label, n, dot) => h('button', { class: 'net' + (dot ? '' : ' plain') + (filter === id ? ' on' : ''),
      onclick: () => { filter = id; renderNetworks(); renderList(); } }, [dot, label, n ? h('span', { class: 'n' }, [String(n)]) : null]);
    box.append(chip('all', 'All chats', 0));
    const help = all.filter((c) => c.needs_admin).length;
    if (help || filter === 'help') box.append(chip('help', 'Needs you', help));
    const mine = all.filter((c) => c.mode === 'manager').length;
    if (mine || filter === 'manager') box.append(chip('manager', 'Talking', mine));
    const counts = {};
    all.forEach((c) => { counts[c.channel] = (counts[c.channel] || 0) + 1; });
    Object.keys(counts).sort().forEach((ch) => box.append(chip(ch, netName(ch), counts[ch], netDot(ch))));
  }

  function chatRow(c) {
    const preview = c.typing
      ? h('span', { class: 'typing' }, ['AI assistant is typing...'])
      : h('span', {}, [c.last_text || 'No messages']);
    return h('button', { class: 'chat' + (c.id === current ? ' on' : ''), 'data-id': c.id, onclick: () => openChat(c.id) }, [
      avatar(c),
      h('div', { class: 'chat-main' }, [
        h('div', { class: 'row1' }, [
          c.mode === 'manager' ? h('span', { class: 'mode-icon', title: 'You are talking in this chat', html: PERSON }) : null,
          h('span', { class: 'title' }, [c.title]),
          h('span', { class: 'time' }, [shortTime(c.last_at)]),
        ]),
        h('div', { class: 'row2' }, [
          h('span', { class: 'preview' }, [preview]),
          c.needs_admin ? h('span', { class: 'flag', title: c.admin_reason }, ['Needs you']) : null,
          c.draft && c.draft.length ? h('span', { class: 'flag wait', title: 'The bot wrote a reply: it waits for you to send it' }, ['Draft']) : null,
          !c.needs_admin && c.pending && aiTrigger === 'manual' ? h('span', { class: 'flag wait', title: 'New guest messages: press "AI reply" or answer yourself' }, ['Waiting']) : null,
          c.unread && c.id !== current ? h('span', { class: 'badge' + (c.mode === 'manager' ? ' live' : '') }, [String(c.unread)]) : null,
        ]),
      ]),
    ]);
  }

  function renderList() {
    const list = $('chatList');
    const items = visibleChats();
    list.replaceChildren(...items.map(chatRow));
    if (!items.length) {
      list.append(h('div', { class: 'empty-list' }, [chats.size
        ? 'No chats here.'
        : 'No chats yet. Connect Telegram or WhatsApp in Settings, or send a Test message from the menu.']));
    }
  }

  // ---------- conversation ----------
  window.inbox = { openChat: (id) => openChat(id) };
  async function openChat(id) {
    current = id;
    steps = null; renderSteps(); loadSteps(id);
    document.body.classList.add('open');
    $('conv').classList.remove('empty');
    $('input').value = '';
    renderList();
    renderHead();
    let wantInfo = false;
    try { wantInfo = localStorage.getItem('inbox_info') === '1' && window.innerWidth > 1100; } catch (e) { /* storage off */ }
    toggleInfo(wantInfo);
    $('messages').replaceChildren();
    try {
      const data = await api('/api/chats/' + id + '/messages');
      if (current !== id) return;
      chats.set(id, data.chat);
      messages = data.messages;
      renderMessages(true);
      renderHead();
      if (wantInfo) toggleInfo(true);
      markRead();
    } catch (err) { toast({ kind: 'error', text: 'Could not open the chat: ' + err.message }); }
    try { localStorage.setItem('inbox_chat', String(id)); } catch (e) { /* storage off */ }
  }

  // ---------- phase bar: the chat's phase and the staff/system/timer steps the operator can take ----------
  let steps = null;               // GET /api/chats/<id>/steps of the open chat, with .chatId
  let stepsBusy = false;
  let stepsDebounce = 0;
  async function loadSteps(id) {
    try {
      const d = await api('/api/chats/' + id + '/steps');
      if (current !== id) return;
      d.chatId = id;
      steps = d;
    } catch (err) {
      if (current !== id) return;
      steps = { chatId: id, phase: null, steps: [], timers: [], error: err.message };
    }
    renderSteps();
  }
  function scheduleSteps() {
    clearTimeout(stepsDebounce);
    const id = current;
    stepsDebounce = setTimeout(() => { if (id && id === current) loadSteps(id); }, 300);
  }
  const mmss = (sec) => { sec = Math.max(0, Math.round(sec)); return Math.floor(sec / 60) + ':' + pad(sec % 60); };
  function timerLabel(t) {
    if (!t.due_at) return '⏱ ' + t.name + ' (' + mmss(t.after_seconds) + ')';
    const left = t.due_at - Date.now() / 1000;
    return left > 0 ? '⏱ ' + t.name + ' in ' + mmss(left) : '⏱ ' + t.name + ' · due';
  }
  function renderSteps() {
    const bar = $('phaseBar');
    if (!steps || steps.chatId !== current) { bar.hidden = true; return; }
    const ph = steps.phase;
    const chip = (s, cls, label) => h('button', { class: 'step-chip ' + cls, title: s.to ? '→ ' + s.to : 'timer step', disabled: stepsBusy,
      onclick: () => takeStep(s) }, [label]);
    bar.replaceChildren(...[
      h('span', { class: 'phase' + (ph && ph.started ? '' : ' idle') }, ph
        ? ['Phase: ', h('b', {}, [ph.name]), ph.started ? '' : ' (not started)']
        : ['Phase: unknown']),
      ...(steps.steps || []).filter((s) => !(steps.timers || []).some((t) => t.event === s.event))   // a timer is shown once, with its countdown
        .map((s) => chip(s, s.source === 'system' ? 'system' : s.source === 'timer' ? 'timer' : 'staff', s.name)),
      ...(steps.timers || []).map((t) => {
        const el = chip(t, 'timer', timerLabel(t));
        el.dataset.timer = t.event;
        if (t.due_at && t.due_at <= Date.now() / 1000) el.classList.add('due');
        return el;
      }),
      steps.review ? h('button', { class: 'step-chip review', title: 'Open the Review window: approve or decline the photo',
        onclick: () => window.reviewWindow && window.reviewWindow.open(steps.review.id) }, ['🔍 ' + steps.review.kind_name + ' waits for your review']) : null,
      steps.error ? h('span', { class: 'err' }, [steps.error]) : null,
    ].filter(Boolean));
    bar.hidden = false;
  }
  function tickTimers() {
    if (!steps || steps.chatId !== current || document.hidden) return;
    (steps.timers || []).forEach((t) => {
      const el = $('phaseBar').querySelector('[data-timer="' + CSS.escape(t.event) + '"]');
      if (!el) return;
      el.textContent = timerLabel(t);
      el.classList.toggle('due', !!t.due_at && t.due_at <= Date.now() / 1000);
    });
  }
  setInterval(tickTimers, 1000);
  async function takeStep(s) {
    const id = current;
    if (!id || stepsBusy) return;
    if (/Отмен/i.test(s.to || '') && !confirm('Take the step "' + s.name + '"? It leads to "' + s.to + '".')) return;
    stepsBusy = true; renderSteps();
    try {
      const d = await api('/api/chats/' + id + '/event', 'POST', { event: s.event });
      upsertChat(d.chat);
      if (id === current) renderHead();
    } catch (err) {
      toast({ kind: 'error', text: 'Step "' + s.name + '": ' + err.message });
    } finally {
      stepsBusy = false;
      if (id === current) { renderSteps(); loadSteps(id); }
    }
  }

  function renderHead() {
    const c = chats.get(current);
    if (!c) return;
    $('headAvatar').replaceChildren(avatar(c, true));
    $('headTitle').textContent = c.title;
    const sub = $('headSub');
    sub.replaceChildren();
    if (c.typing) sub.append(h('span', { class: 'typing' }, ['AI assistant is typing...']));
    else sub.append(netName(c.channel) + (c.username ? ' · ' + c.username : '') + ' · '
      + (c.mode === 'manager' ? 'you are talking' : aiTrigger === 'manual' ? 'AI answers when you press "AI reply"' : 'AI assistant answers'));
    const ai = $('btnAi');
    ai.hidden = aiTrigger !== 'manual' || c.mode === 'manager';
    ai.disabled = !c.pending || c.typing;
    ai.textContent = c.typing ? 'AI is answering...' : 'AI reply' + (c.pending ? ' (' + c.pending + ')' : '');
    const btn = $('btnMode');
    btn.textContent = c.mode === 'manager' ? 'Return to AI' : 'Take over';
    btn.className = 'mode-btn' + (c.mode === 'manager' ? ' back' : '');
    btn.title = c.mode === 'manager' ? 'Give the chat back to the AI assistant' : 'Stop the AI and talk to the guest yourself';
    const banner = $('helpBanner');
    banner.hidden = !c.needs_admin;
    if (c.needs_admin) {
      banner.replaceChildren(
        h('span', { html: ALERT, style: 'color:var(--ai);display:flex' }),
        h('div', { class: 'txt' }, [h('b', {}, ['The AI asks for your help']), c.admin_reason || '']),
        c.mode === 'manager' ? null : h('button', { class: 'primary', onclick: () => setMode('manager') }, ['Take over']),
        h('button', { class: 'text-btn', onclick: resolve }, ['Dismiss']),
      );
    }
    const strip = $('modeStrip');
    strip.replaceChildren(c.mode === 'manager'
      ? h('span', { class: 'pill', html: PERSON + '<span>You are talking. The AI is silent until you press "Return to AI".</span>' })
      : h('span', { class: 'pill', html: ROBOT + (aiTrigger === 'manual'
        ? '<span>The AI answers only when you press "AI reply". Or write a message to talk yourself.</span>'
        : '<span>The AI assistant answers. Write a message or press "Take over" to talk yourself.</span>') }));
    $('input').placeholder = c.mode === 'manager' ? 'Message' : 'Message (sending takes the chat over)';
    renderDraft(c);
    renderBooking(c);
    renderApartment(c);
    renderPayment(c);
  }

  // ---------- draft: what the bot wants to send (Settings "What the AI writes": show me first) ----------
  let draftSig = '';
  function renderDraft(c) {
    const box = $('draftBox');
    const items = (c && c.draft) || [];
    const sig = c.id + ':' + JSON.stringify(items);
    if (sig === draftSig) return;                 // keep the operator's edits while other things change
    // the same draft with new bot messages added at the end: keep what the operator typed in the old ones
    const old = draftSig.startsWith(c.id + ':') ? JSON.parse(draftSig.slice(String(c.id).length + 1)) : [];
    const extends_ = old.length && old.length <= items.length && old.every((d, i) => d.text === items[i].text);
    const typed = extends_ ? [...box.querySelectorAll('.draft-text')].map((t) => t.value) : [];
    draftSig = sig;
    box.hidden = !items.length;
    if (!items.length) { box.replaceChildren(); return; }
    const fields = items.map((d, i) => {
      const t = h('textarea', { class: 'draft-text', rows: 2, 'aria-label': 'Draft message' });
      t.value = i < typed.length ? typed[i] : d.text;   // a new bot message is added below the operator's edits
      requestAnimationFrame(() => { t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight + 2, 220) + 'px'; });
      t.addEventListener('input', () => { t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight + 2, 220) + 'px'; });
      return t;
    });
    const by = items.some((d) => d.by === 'ai') ? 'The AI' : 'The bot';
    box.replaceChildren(
      h('div', { class: 'draft-head' }, [h('b', {}, [by + ' wants to send']), h('span', {}, [' — not sent yet. Edit it if you like.'])]),
      ...fields,
      h('div', { class: 'draft-actions' }, [
        h('button', { class: 'primary', onclick: () => draftAct('send', fields.map((f) => f.value)) }, ['Send']),
        h('button', { class: 'ghost', title: 'Do not send; the AI goes silent and the text moves into your message field', onclick: () => draftAct('takeover') }, ['Take over']),
        h('button', { class: 'text-btn', title: 'Do not send it', onclick: () => draftAct('discard') }, ['Discard']),
      ]),
    );
  }
  async function draftAct(action, texts) {
    if (!current) return;
    const id = current;
    $('draftBox').querySelectorAll('button').forEach((b) => { b.disabled = true; });
    try {
      const d = await api('/api/chats/' + id + '/draft', 'POST', texts ? { action, texts } : { action });
      if (d.chat) chats.set(id, d.chat);
      if (action === 'takeover' && current === id && d.texts && d.texts.length) {
        const had = $('input').value.trim();
        $('input').value = (had ? had + '\n\n' : '') + d.texts.join('\n\n'); autosize(); $('input').focus();
      }
      draftSig = '';
      renderHead(); renderList(); renderNetworks();
    } catch (err) {
      toast({ kind: 'error', text: 'Draft: ' + err.message });
      draftSig = '';
      try { const r = await api('/api/chats/' + id + '/messages'); chats.set(id, r.chat); } catch (e) { /* offline */ }
      if (current === id) renderHead();
    }
  }

  // ---------- the chat's apartment (instructions from the Owner page) ----------
  const aptBtn = h('button', { id: 'btnApt', class: 'apt-pill', onclick: (ev) => { ev.stopPropagation(); toggleAptPicker(); } });
  const aptMenu = h('div', { id: 'aptMenu', class: 'popup right apt-menu', hidden: true });
  $('convHead').insertBefore(h('div', { class: 'menu-wrap' }, [aptBtn, aptMenu]), $('btnInfo'));
  function renderApartment(c) {
    const a = c.apartment;
    aptBtn.textContent = a ? '🏠 ' + a.name : '🏠 No apartment';
    aptBtn.classList.toggle('none', !a);
    aptBtn.title = (a ? 'Apartment: ' + a.name + (c.apartment_manual ? ' (chosen by hand)' : ' (found by the listing)')
      : 'No apartment: the AI gets only the general instructions') + '. Click to change.';
    if (!aptMenu.hidden && aptMenu.dataset.chat !== String(c.id)) aptMenu.hidden = true;
  }
  async function toggleAptPicker() {
    const was = aptMenu.hidden;
    closePopups();
    if (!was) return;
    const c = chats.get(current);
    if (!c) return;
    aptMenu.dataset.chat = String(c.id);
    aptMenu.replaceChildren(h('div', { class: 'hint', style: 'padding:8px 12px' }, ['Loading apartments...']));
    aptMenu.hidden = false;
    let list = [];
    try { list = (await api('/api/apartments/names')).apartments.filter((a) => a.active); } catch (err) {
      aptMenu.replaceChildren(h('p', { class: 'error', style: 'padding:8px 12px' }, [err.message])); return;
    }
    if (aptMenu.hidden || aptMenu.dataset.chat !== String(current)) return;
    const now = chats.get(current) || c;
    const mark = (on) => h('span', { class: 'apt-check' }, [on ? '✓' : '']);
    aptMenu.replaceChildren(
      h('div', { class: 'popup-head' }, [h('b', {}, ['Apartment of this chat'])]),
      h('button', { onclick: () => chooseApartment(null) }, [mark(!now.apartment_manual),
        h('span', {}, ['Automatic (by the listing)', h('br'), h('small', { class: 'hint' }, [!now.apartment_manual && now.apartment ? 'now: ' + now.apartment.name : 'found from the Avito listing or address'])])]),
      ...list.map((a) => h('button', { onclick: () => chooseApartment(a.id) }, [mark(now.apartment_manual && now.apartment && now.apartment.id === a.id), h('span', {}, [a.name])])),
      list.length ? null : h('div', { class: 'hint', style: 'padding:6px 12px' }, ['No apartments yet.']),
      h('button', { onclick: () => { closePopups(); window.open('/owner', '_blank', 'noopener'); } }, [mark(false), h('span', { class: 'hint' }, ['Edit apartments and instructions…'])]),
    );
  }
  async function chooseApartment(id) {
    const chatId = current;
    closePopups();
    if (!chatId) return;
    try {
      const d = await api('/api/chats/' + chatId + '/apartment', 'POST', { apartment_id: id });
      upsertChat(d.chat);
      if (chatId === current) renderHead();
    } catch (err) { toast({ kind: 'error', text: 'Apartment: ' + err.message }); }
  }

  // ---------- the chat's payment method (default: Settings) ----------
  const payBtn = h('button', { id: 'btnPay', class: 'apt-pill', onclick: (ev) => { ev.stopPropagation(); togglePayBox(); } });
  const payInput = h('input', { type: 'text', maxlength: 500, placeholder: 'перевод по СБП на номер …', style: 'width:100%' });
  const payMsg = h('span', { class: 'hint' });
  const payMenu = h('div', { id: 'payMenu', class: 'popup right apt-menu', hidden: true }, [
    h('div', { class: 'popup-head' }, [h('b', {}, ['Payment method of this chat'])]),
    h('div', { style: 'padding:6px 12px;display:flex;flex-direction:column;gap:6px' }, [payInput,
      h('span', { class: 'hint' }, ['Empty = the default of Settings. The AI tells guests only this method.']),
      h('div', { style: 'display:flex;gap:8px;align-items:center' }, [h('button', { class: 'primary', onclick: () => savePayment(payInput.value) }, ['Save']),
        h('button', { class: 'ghost', onclick: () => savePayment('') }, ['Use default']), payMsg])]),
  ]);
  payMenu.addEventListener('click', (ev) => ev.stopPropagation());
  $('convHead').insertBefore(h('div', { class: 'menu-wrap' }, [payBtn, payMenu]), $('btnInfo'));
  function renderPayment(c) {
    payBtn.textContent = '💳 ' + (c.payment_method ? 'own' : 'default');
    payBtn.classList.toggle('none', !c.payment_method);
    payBtn.title = 'Payment method: ' + (c.payment_method || c.payment_default || 'not set (the administrator will tell)') + '. Click to change.';
    if (!payMenu.hidden && payMenu.dataset.chat !== String(c.id)) payMenu.hidden = true;
  }
  function togglePayBox() {
    const was = payMenu.hidden;
    closePopups();
    const c = chats.get(current);
    if (!was || !c) return;
    payMenu.dataset.chat = String(c.id);
    payInput.value = c.payment_method || '';
    payInput.placeholder = c.payment_default || 'перевод по СБП на номер …';
    payMsg.textContent = '';
    payMenu.hidden = false;
    payInput.focus();
  }
  async function savePayment(text) {
    const chatId = current;
    if (!chatId) return;
    try {
      const d = await api('/api/chats/' + chatId + '/payment', 'POST', { payment_method: text });
      upsertChat(d.chat);
      closePopups();
      if (chatId === current) renderHead();
    } catch (err) { payMsg.textContent = err.message; }
  }

  // ---------- booking (Avito) ----------
  const ddmm = (iso) => (iso && iso.length >= 10 ? iso.slice(8, 10) + '.' + iso.slice(5, 7) : iso || '?');
  const dayMonth = (iso) => {
    if (!iso) return '?';
    const d = new Date(iso + 'T00:00:00');
    return isNaN(d) ? iso : d.toLocaleDateString(undefined, { day: 'numeric', month: 'long', weekday: 'short' });
  };
  const rub = (n) => (n || n === 0 ? Number(n).toLocaleString('ru-RU') + ' ₽' : '');
  const statusPill = (b) => h('span', { class: 'st ' + (STATUS_CLASS[(b.status || '').toLowerCase()] || '') }, [b.status_text || b.status || 'unknown']);
  function renderBooking(c) {
    const ctx = c.context;
    const strip = $('bookingStrip');
    $('btnInfo').hidden = !hasDetails(ctx);
    $('menuJson').hidden = c.channel !== 'avito';
    $('menuPage').hidden = c.channel !== 'avito' || c.external_id.startsWith('test:');
    $('btnDebt').hidden = !realtyEnabled;
    if (debtOpen()) renderDebtResult(c);
    if (!hasDetails(ctx)) { strip.hidden = true; $('info').hidden = true; return; }   // e.g. only a chosen apartment
    const b = ctx.booking;
    strip.hidden = false;
    if (!hasAvito(ctx)) {          // only the RealtyCalendar debt is known (a chat that is not from Avito)
      const r = ctx.realty || {};
      strip.replaceChildren(...[h('span', { class: 'lbl' }, ['RealtyCalendar']),
        h('span', { class: 'txt' }, [(r.result && r.result.address) || (r.query && r.query.address) || '']), debtPill(r)].filter(Boolean));
      if (!$('info').hidden) renderInfo(c);
      return;
    }
    strip.replaceChildren(...[      // replaceChildren() would print a null as the text "null"
      h('span', { class: 'lbl' }, [b ? 'Booking' : 'Listing']),
      b ? statusPill(b) : null,
      h('span', { class: 'txt' }, [b
        ? ddmm(b.check_in) + (b.check_in_time ? ' ' + b.check_in_time : '') + ' – ' + ddmm(b.check_out) + (b.check_out_time ? ' ' + b.check_out_time : '') + (b.nights ? ' · ' + b.nights + ' nights' : '') + (b.guests ? ' · ' + b.guests + ' guests' : '') + (b.price ? ' · ' + rub(b.price) : '') + (b.total_to_pay_on_checkin ? ' · at check-in ' + rub(b.total_to_pay_on_checkin) : '')
        : ((ctx.listing && ctx.listing.title) || '') + ' · booking not found']),
      b && b.cancellation && b.cancellation.free_until
        ? h('span', { class: 'st ' + (b.cancellation.free_now ? 'good' : 'wait') }, [(b.cancellation.free_now ? 'Free cancel until ' : 'Cancel costs ' + rub(b.cancellation.cost_if_cancelled_now) + ' since ') + ddmm(b.cancellation.free_until.slice(0, 10)) + ' ' + b.cancellation.free_until.slice(11)])
        : null,
      debtPill(ctx.realty),
    ].filter(Boolean));
    if (!$('info').hidden) renderInfo(c);
  }
  function cancelBlock(cn) {
    if (!cn || !cn.set) return h('div', { class: 'hint' }, ['Cancellation rules are not set: Settings → Avito → Cancellation rules (Avito\'s API does not give them).']);
    const kv = (pairs) => h('dl', { class: 'kv' }, pairs.filter((p) => p[1] !== '' && p[1] !== null && p[1] !== undefined)
      .flatMap(([k, v]) => [h('dt', {}, [k]), h('dd', {}, [v])]));
    return h('div', {}, [
      h('p', {}, [cn.rules]),
      kv([['Free until', cn.free_until ? dayMonth(cn.free_until.slice(0, 10)) + ' ' + cn.free_until.slice(11) : 'no free period'],
        ['Now', cn.free_now ? statusPill({ status: 'active', status_text: 'free to cancel' }) : statusPill({ status: 'pending', status_text: 'penalty applies' })],
        ['Kept after free period', rub(cn.penalty_after_free_period)],
        ['Kept if cancelled now', rub(cn.cost_if_cancelled_now)], ['Refund if cancelled now', rub(cn.refund_if_cancelled_now)]]),
    ]);
  }
  // ---------- RealtyCalendar debt ----------
  let realtyEnabled = true;       // Settings -> RealtyCalendar -> "Show the debt"
  const hasAvito = (ctx) => !!(ctx && (ctx.listing || ctx.booking || ctx.error));
  const hasDetails = (ctx) => !!(ctx && (hasAvito(ctx) || ctx.realty));
  const dmy = (iso) => (/^\d{4}-\d{2}-\d{2}/.test(iso || '') ? iso.slice(8, 10) + '.' + iso.slice(5, 7) + '.' + iso.slice(0, 4) : iso || '');
  const isoTime = (iso) => (iso ? dmy(iso.slice(0, 10)) + ' ' + iso.slice(11, 16) : '');
  function debtPill(r) {
    if (!r) return null;
    if (r.result) return h('span', { class: 'st ' + (Number(r.result.debt) > 0 ? 'bad' : 'good'), title: 'RealtyCalendar, checked ' + isoTime(r.checked) }, ['Долг: ' + r.result.debt_text]);
    if (r.error) return h('span', { class: 'st wait', title: r.error }, ['RC: error']);
    return null;
  }
  function debtDetails(r) {
    if (!r || (!r.result && !r.error)) return [h('div', { class: 'hint' }, ['Not checked yet.'])];
    if (!r.result) return [h('p', { class: 'error rc-error' }, [r.error]), h('div', { class: 'hint' }, ['Asked ' + isoTime(r.checked) + (r.query ? ' · ' + r.query.address + ', ' + dmy(r.query.date) : '')])];
    const x = r.result;
    return [
      h('div', { class: 'amount ' + (Number(x.debt) > 0 ? 'bad' : 'good') }, [x.debt_text]),
      h('dl', { class: 'kv' }, [['Property', x.address], ['Guest', x.guest], ['Stay', x.check_in ? dmy(x.check_in) + ' – ' + dmy(x.check_out) : ''],
        ['Checked', isoTime(r.checked)], ['Read from', x.source === 'card' ? 'booking card' : x.source === 'api' ? 'booking data (no debt line on the card)' : x.source]]
        .filter((p) => p[1]).flatMap(([k, v]) => [h('dt', {}, [k]), h('dd', {}, [String(v)])])),
    ];
  }
  function debtBlock(r) {
    return h('div', {}, [...debtDetails(r), h('button', { class: 'text-btn', onclick: openDebt }, ['Check debt'])]);
  }
  const debtOpen = () => $('dlgDebt').open;
  function autoQuery(c) {
    const ctx = (c && c.context) || {};
    const address = (ctx.listing && ctx.listing.address) || '';
    const date = dmy((ctx.booking && ctx.booking.check_in) || '');
    return address && date ? { address, date } : null;
  }
  function renderDebtResult(c) {
    const r = c && c.context && c.context.realty;
    const box = $('debtResult');
    if (!r || (!r.result && !r.error)) { box.replaceChildren(); return; }
    box.replaceChildren(...debtDetails(r));
  }
  function openDebt() {
    const c = chats.get(current);
    if (!c) return;
    const q = (c.context && c.context.realty && c.context.realty.query) || autoQuery(c) || {};
    $('debtAddress').value = q.address || '';
    $('debtDate').value = dmy(q.date || '');
    renderDebtResult(c);
    if (!debtOpen()) $('dlgDebt').showModal();
  }
  async function checkDebt() {
    const c = chats.get(current);
    if (!c) return;
    const id = c.id;
    const address = $('debtAddress').value.trim(), date = $('debtDate').value.trim();
    const auto = autoQuery(c);
    const q = (c.context && c.context.realty && c.context.realty.query) || {};
    const useAvito = (!address && !date) || (auto && !q.manual && address === auto.address && date === auto.date);
    if (!useAvito && !(address && date)) { $('debtResult').replaceChildren(h('p', { class: 'error' }, ['Write both the address and the date.'])); return; }
    const btn = $('btnDebtCheck');
    btn.disabled = true; btn.textContent = 'Checking...';
    $('debtResult').replaceChildren(h('span', { class: 'st wait' }, ['Checking RealtyCalendar... (5–20 s)']));
    try {
      const d = await api('/api/chats/' + id + '/debt', 'POST', useAvito ? {} : { address, date });
      upsertChat(d.chat);
      if (id === current) { renderHead(); renderDebtResult(d.chat); }
    } catch (err) {
      $('debtResult').replaceChildren(h('p', { class: 'error' }, [err.message]));
    } finally { btn.disabled = false; btn.textContent = 'Check'; }
  }
  $('btnDebt').addEventListener('click', openDebt);
  $('formDebt').addEventListener('submit', (ev) => {
    if (ev.submitter && ev.submitter.value === 'cancel') return;
    ev.preventDefault();
    checkDebt();
  });

  function renderInfo(c) {
    const ctx = c.context || {};
    const body = $('infoBody');
    const item = ctx.listing || {};
    const b = ctx.booking;
    const kv = (pairs) => h('dl', { class: 'kv' }, pairs.filter((p) => p[1] !== '' && p[1] !== null && p[1] !== undefined)
      .flatMap(([k, v]) => [h('dt', {}, [k]), h('dd', {}, [v])]));
    const avito = hasAvito(ctx);
    body.replaceChildren(
      ...(avito ? [] : [h('h4', {}, ['RealtyCalendar']), debtBlock(ctx.realty)]),
      ...(!avito ? [] : [
      h('h4', {}, ['Listing']),
      item.title ? (item.url ? h('a', { href: item.url, target: '_blank', rel: 'noopener' }, [item.title]) : h('b', {}, [item.title])) : h('div', { class: 'hint' }, ['No listing in this chat']),
      kv([['Address', item.address], ['Price', item.price], ['Listing id', item.item_id ? String(item.item_id) : '']]),
      h('h4', {}, ['Guest booking']),
      b ? h('div', {}, [
        h('div', { class: 'stay' }, [
          h('div', {}, [h('span', { class: 'lbl' }, ['Check-in']), h('b', {}, [dayMonth(b.check_in)]), h('span', {}, [b.check_in_time ? 'from ' + b.check_in_time : ''])]),
          h('div', { class: 'arrow' }, ['→']),
          h('div', {}, [h('span', { class: 'lbl' }, ['Check-out']), h('b', {}, [dayMonth(b.check_out)]), h('span', {}, [b.check_out_time ? 'until ' + b.check_out_time : ''])]),
        ]),
        kv([['Status', statusPill(b)], ['Booking №', b.id ? String(b.id) : ''], ['Nights', b.nights], ['Guests', b.guests]]),
        h('h4', {}, ['Payment']),
        kv([['Stay cost', rub(b.base_price ?? b.price)], ['Guest pays total', rub(b.total_for_buyer)], ['Prepaid', rub(b.prepayment ?? b.prepaid)],
          ['Avito commission', rub(b.commission)], ['You get from prepayment', rub(b.owner_amount)],
          ['Balance for the stay', rub(b.remaining_amount ?? b.on_arrival)], ['Security deposit', rub(b.safe_deposit)],
          ['To pay at check-in', rub(b.total_to_pay_on_checkin ?? b.on_arrival)]]),
        ctx.matched_by ? h('p', { class: 'hint' }, ['Matched by: ' + ctx.matched_by]) : null,
        h('h4', {}, ['Cancellation']),
        cancelBlock(b.cancellation),
        h('h4', {}, ['Guest']),
        kv([['Name', b.name], ['Phone', b.phone], ['Email', b.email]]),
        b.check_in_time ? h('p', { class: 'hint' }, ['Check-in/out times come from Settings → Avito; Avito\'s API gives only the dates.']) : null,
      ]) : h('div', {}, [
        h('div', { class: 'hint' }, ['No booking of this guest was found for this listing. The AI is told there is no booking.']),
        ctx.rules ? kv([['Check-in from', ctx.rules.check_in_time], ['Check-out until', ctx.rules.check_out_time],
          ['Cancellation', ctx.rules.cancellation && ctx.rules.cancellation.rules]]) : null]),
      ctx.other_bookings && ctx.other_bookings.length ? h('h4', {}, ['Other bookings of this listing']) : null,
      ...(ctx.other_bookings || []).map((o) => h('div', { class: 'other' }, [
        statusPill(o), ' ' + ddmm(o.check_in) + ' – ' + ddmm(o.check_out) + (o.name ? ' · ' + o.name : '') + (o.guests ? ' · ' + o.guests + ' guests' : '')])),
      ctx.error ? h('p', { class: 'error' }, ['Avito: ' + ctx.error]) : null,
      h('h4', {}, ['RealtyCalendar']),
      debtBlock(ctx.realty)]),
      h('div', { class: 'info-foot' }, [
        h('span', {}, [ctx.updated ? 'Updated ' + shortTime(ctx.updated) + ' ' + clock(ctx.updated) : '']),
        c.channel === 'avito' ? h('span', {}, [
          h('button', { class: 'text-btn', onclick: openPage }, ['Booking page']),
          h('button', { class: 'text-btn', onclick: openJson }, ['Show JSON']),
          h('button', { class: 'text-btn', onclick: refreshBooking }, ['Refresh'])]) : null,
      ]),
    );
  }
  // raw Avito answers for the open chat, to check that the API works
  let jsonText = '';
  let jsonSource = '';            // the address the window asks; Reload asks it again
  function openPage() {
    const c = chats.get(current);
    if (c) window.open('/booking?q=' + encodeURIComponent(c.external_id), '_blank', 'noopener');
  }
  function openJson() { showJson('/api/chats/' + current + '/avito-raw', 'Avito booking JSON'); }
  async function showJson(url, title) {
    const dlg = $('dlgJson');
    jsonSource = url;
    $('jsonTitle').textContent = title || 'Avito booking JSON';
    if (!dlg.open) dlg.showModal();
    $('jsonSummary').replaceChildren(h('span', { class: 'st wait' }, ['Asking Avito...']));
    $('jsonBody').textContent = '';
    let data;
    try {
      const res = await fetch(url);
      data = await res.json();
    } catch (err) { data = { error: err.message }; }
    if (url !== jsonSource) return;
    jsonText = JSON.stringify(data, null, 2);
    $('jsonBody').textContent = jsonText;
    const sum = [];
    if (data.account) sum.push(h('span', { class: 'st ' + (data.account.error ? 'bad' : 'good') }, [data.account.error ? 'Sign-in failed' : 'Signed in: ' + (data.account.name || data.account.user_id)]));
    (data.steps || []).forEach((s) => sum.push(h('span', { class: 'st ' + (s.ok ? 'good' : 'bad') }, [s.step + ': ' + (s.ok ? 'OK' : 'failed') + ' · ' + s.ms + ' ms'])));
    if (data.order_id && data.listings_checked !== undefined) sum.push(h('span', { class: 'st' }, [data.listings_checked + ' listings checked']));
    if (data.match) sum.push(h('span', { class: 'st ' + (data.match.matched_booking ? 'good' : 'wait') },
      [data.match.bookings_received + ' bookings received · ' + (data.match.matched_booking ? (data.order_id ? 'order found' : 'guest booking found') : 'no booking matches the guest')
        + (data.match.how && !data.order_id ? ' · ' + data.match.how : '')]));
    const mv = data.match && data.match.matched_view;
    if (mv) sum.push(h('span', { class: 'st good' }, [ddmm(mv.check_in) + ' ' + (mv.check_in_time || '') + ' → ' + ddmm(mv.check_out) + ' ' + (mv.check_out_time || '')
      + ' · ' + rub(mv.price) + (mv.commission ? ' · commission ' + rub(mv.commission) : '') + ((mv.total_to_pay_on_checkin ?? mv.on_arrival) ? ' · at check-in ' + rub(mv.total_to_pay_on_checkin ?? mv.on_arrival) : '')]));
    const bk = data.booking || mv;
    if (bk && bk.check_in_at) sum.push(h('span', { class: 'st good' }, ['Check-in ' + bk.check_in_at + ' · check-out ' + bk.check_out_at]));
    if (bk && bk.cancellation) sum.push(h('span', { class: 'st ' + (bk.cancellation.set ? (bk.cancellation.free_now ? 'good' : 'wait') : '') }, [bk.cancellation.set
      ? 'Cancel now: kept ' + rub(bk.cancellation.cost_if_cancelled_now) + (bk.cancellation.free_until ? ' · free until ' + bk.cancellation.free_until : '')
      : 'Cancellation rules not set in Settings']));
    if (data.error) sum.push(h('span', { class: 'st bad' }, [data.error]));
    $('jsonSummary').replaceChildren(...sum);
  }
  $('btnJsonReload').addEventListener('click', () => { if (jsonSource) showJson(jsonSource, $('jsonTitle').textContent); });
  function lookupBooking() {
    const text = $('avitoChatId').value.trim();
    if (!text) { $('avitoChatId').focus(); return; }
    try { localStorage.setItem('inbox_lookup', text); } catch (e) { /* storage off */ }
    const label = (text.match(/u2[iu]-[A-Za-z0-9_~-]+/) || text.match(/order\/(?:seller\/)?(\d+)/) || [text]);
    showJson('/api/avito/booking?chat=' + encodeURIComponent(text), 'Booking details · ' + (label[1] || label[0]));
  }
  $('btnAvitoBooking').addEventListener('click', lookupBooking);
  $('btnAvitoPage').addEventListener('click', () => {
    const text = $('avitoChatId').value.trim();
    if (!text) { $('avitoChatId').focus(); return; }
    try { localStorage.setItem('inbox_lookup', text); } catch (e) { /* storage off */ }
    window.open('/booking?q=' + encodeURIComponent(text), '_blank', 'noopener');
  });
  $('avitoChatId').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); $('btnAvitoPage').click(); } });
  $('btnJsonClose').addEventListener('click', () => $('dlgJson').close());
  $('btnJsonCopy').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(jsonText); $('btnJsonCopy').textContent = 'Copied'; }
    catch (e) { const r = document.createRange(); r.selectNodeContents($('jsonBody')); const s = getSelection(); s.removeAllRanges(); s.addRange(r); }
    setTimeout(() => { $('btnJsonCopy').textContent = 'Copy'; }, 1500);
  });

  function toggleInfo(show) {
    const c = chats.get(current);
    const open = show === undefined ? $('info').hidden : show;
    $('info').hidden = !open || !c || !hasDetails(c.context);
    if (!$('info').hidden) renderInfo(c);
    try { localStorage.setItem('inbox_info', open ? '1' : ''); } catch (e) { /* storage off */ }
  }
  async function refreshBooking(ev) {
    const btn = ev && ev.target;
    if (btn) { btn.disabled = true; btn.textContent = 'Refreshing...'; }
    try {
      const d = await api('/api/chats/' + current + '/context', 'POST', {});
      chats.set(current, d.chat);
      renderHead();
      renderInfo(d.chat);
    } catch (err) { toast({ kind: 'error', text: err.message }); if (btn) { btn.disabled = false; btn.textContent = 'Refresh'; } }
  }

  function bubble(m) {
    if (m.sender === 'note') return h('div', { class: 'note pill' }, [m.text]);
    const out = m.sender !== 'client';
    let tick = '';
    if (out) tick = m.status === 'failed' ? ALERT : m.status === 'sending' ? CLOCK : m.status === 'local' ? CHECK1 : CHECK2;
    const meta = h('span', { class: 'meta', title: m.status === 'failed' ? 'Not delivered: ' + m.error : m.status === 'local' ? 'Test chat: shown here only' : '' },
      [m.status === 'failed' ? 'not delivered ' : '', clock(m.at)]);
    if (tick) meta.insertAdjacentHTML('beforeend', tick);
    return h('div', { class: 'msg ' + (out ? 'out' : 'in') + (m.status === 'failed' ? ' failed' : ''), 'data-id': m.id }, [
      out ? h('span', { class: 'who ' + m.sender }, [WHO[m.sender] || m.sender]) : null,
      m.image ? h('img', { src: m.image, alt: 'Photo from the guest', loading: 'lazy', onclick: () => window.open(m.image, '_blank') }) : null,
      m.text ? document.createTextNode(m.text) : null,
      meta,
    ]);
  }

  function renderMessages(toBottom) {
    const box = $('messages');
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
    box.replaceChildren();
    let lastDay = '';
    messages.forEach((m) => {
      const d = dayLabel(m.at);
      if (d !== lastDay) { box.append(h('div', { class: 'day pill' }, [d])); lastDay = d; }
      box.append(bubble(m));
    });
    const c = chats.get(current);
    if (c && c.typing) box.append(h('div', { class: 'msg in typing-bubble', title: 'AI assistant is typing' }, [h('i'), h('i'), h('i')]));
    if (toBottom || nearBottom) box.scrollTop = box.scrollHeight;
  }

  let readTimer = null;
  function markRead() {
    const c = chats.get(current);
    if (!c || !c.unread || document.hidden) return;
    clearTimeout(readTimer);
    readTimer = setTimeout(() => api('/api/chats/' + c.id + '/read', 'POST', {}).catch(() => {}), 300);
  }

  async function setMode(mode) {
    if (!current) return;
    try {
      const data = await api('/api/chats/' + current + '/mode', 'POST', { mode });
      chats.set(current, data.chat);
      renderHead(); renderList(); renderNetworks();
      if (mode === 'manager') $('input').focus();
    } catch (err) { toast({ kind: 'error', text: err.message }); }
  }
  async function invokeAi() {
    if (!current) return;
    const btn = $('btnAi');
    btn.disabled = true;
    try { const d = await api('/api/chats/' + current + '/ai', 'POST', {}); chats.set(current, d.chat); renderHead(); renderList(); }
    catch (err) { toast({ kind: 'error', text: 'AI reply: ' + err.message }); renderHead(); }
  }
  async function resolve() {
    try { const d = await api('/api/chats/' + current + '/resolve', 'POST', {}); chats.set(current, d.chat); renderHead(); renderList(); renderNetworks(); loadNotifications(); }
    catch (err) { toast({ kind: 'error', text: err.message }); }
  }

  async function sendMessage() {
    const text = $('input').value.trim();
    if (!text || !current) return;
    $('btnSend').disabled = true;
    try {
      await api('/api/chats/' + current + '/send', 'POST', { text });
      $('input').value = '';
      autosize();
    } catch (err) { toast({ kind: 'error', text: 'Not sent: ' + err.message }); }
    $('btnSend').disabled = false;
    $('input').focus();
  }
  function autosize() { const t = $('input'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, 160) + 'px'; }

  // ---------- notifications ----------
  async function loadNotifications() {
    try { notifications = (await api('/api/notifications')).notifications; } catch (e) { return; }
    renderBell();
  }
  const KIND = { help: 'AI asks for help', error: 'Problem', client: 'New message', review: 'Waits for your review', draft: 'Draft waits for you' };
  function renderBell() {
    const unread = notifications.filter((n) => !n.read).length;
    const count = $('bellCount');
    count.hidden = !unread;
    count.textContent = unread > 99 ? '99+' : String(unread);
    const list = $('bellList');
    list.replaceChildren();
    if (!notifications.length) list.append(h('div', { class: 'empty-list' }, ['No notifications yet']));
    notifications.forEach((n) => {
      const c = chats.get(n.chat_id);
      list.append(h('button', { class: 'notif' + (n.read ? '' : ' unread'), onclick: () => { closePopups(); if (c) openChat(c.id); } }, [
        c ? avatar(c, true) : h('div', { class: 'ava small' }, [h('div', { class: 'circle', style: 'background:#9e9e9e', html: ALERT })]),
        h('div', { class: 'body' }, [
          h('b', {}, [c ? c.title : 'Inbox']),
          h('span', { class: 'kind ' + n.kind }, [(KIND[n.kind] || n.kind) + ' · ' + shortTime(n.at)]),
          h('div', {}, [n.text]),
        ]),
      ]));
    });
  }

  // Sound when the bot needs you (it did not understand a guest, an error): two clear tones. Browsers allow sound
  // only after the page was clicked once, so one shared AudioContext is unlocked by the first click or key press.
  let audio = null;
  function audioCtx() {
    try { audio = audio || new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { audio = null; }
    if (audio && audio.state === 'suspended') audio.resume().catch(() => {});
    return audio;
  }
  ['click', 'keydown'].forEach((ev) => document.addEventListener(ev, audioCtx, { once: true, capture: true }));
  function beep() {
    const ctx = audioCtx();
    if (!ctx) return;
    try {
      [[880, 0], [660, 0.22]].forEach(([freq, at]) => {
        const o = ctx.createOscillator(), g = ctx.createGain();
        o.type = 'sine'; o.frequency.value = freq;
        g.gain.setValueAtTime(0.0001, ctx.currentTime + at);
        g.gain.exponentialRampToValueAtTime(0.35, ctx.currentTime + at + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + at + 0.2);
        o.connect(g); g.connect(ctx.destination);
        o.start(ctx.currentTime + at); o.stop(ctx.currentTime + at + 0.21);
      });
    } catch (e) { /* sound not allowed yet */ }
  }

  function toast(n, chat) {
    const box = $('toasts');
    const el = h('div', { class: 'toast ' + (n.kind || ''), role: 'status' }, [
      chat ? avatar(chat, true) : null,
      h('div', { class: 'body' }, [
        h('b', {}, [chat ? chat.title + ' · ' + netName(chat.channel) : (KIND[n.kind] || 'Inbox')]),
        h('span', { class: 'kind ' + n.kind }, [chat ? (KIND[n.kind] || '') : '']),
        h('div', {}, [n.text]),
      ]),
      h('button', { class: 'x', 'aria-label': 'Close', onclick: (ev) => { ev.stopPropagation(); el.remove(); } }, ['×']),
    ]);
    el.addEventListener('click', () => { el.remove(); if (chat) openChat(chat.id); });
    box.prepend(el);
    while (box.children.length > 4) box.lastChild.remove();
    setTimeout(() => el.remove(), n.kind === 'help' || n.kind === 'error' ? 15000 : 6000);
  }

  // ---------- live updates ----------
  function upsertChat(c) {
    if (!c) return;
    chats.set(c.id, c);
  }
  function connect() {
    const es = new EventSource('/api/events');
    // the ONE live connection of this page: review.js gets its events from here (a browser keeps only 6
    // connections per site; every extra open stream leaves fewer for the views and their requests)
    window.inboxLive = true;
    ['hello', 'reviews'].forEach((type) => es.addEventListener(type, () =>
      document.dispatchEvent(new CustomEvent('inbox:' + type))));
    es.addEventListener('hello', () => { setConn(true); loadAll(); });
    es.onerror = () => setConn(false);
    es.addEventListener('message', (ev) => {
      const d = JSON.parse(ev.data);
      upsertChat(d.chat);
      if (d.message.chat_id === current) {
        scheduleSteps();
        const i = messages.findIndex((m) => m.id === d.message.id);
        if (i >= 0) messages[i] = d.message; else messages.push(d.message);
        renderMessages(d.message.sender === 'manager');
        if (d.message.sender === 'client') markRead();
      }
      renderList(); renderNetworks();
      if (d.chat && d.chat.id === current) renderHead();
    });
    es.addEventListener('chat', (ev) => {
      const d = JSON.parse(ev.data);
      upsertChat(d.chat);
      renderList(); renderNetworks();
      if (d.chat.id === current) { renderHead(); scheduleSteps(); }
    });
    es.addEventListener('typing', (ev) => {
      const d = JSON.parse(ev.data);
      const c = chats.get(d.chat_id);
      if (!c) return;
      c.typing = d.on;
      renderList();
      if (d.chat_id === current) { renderHead(); renderMessages(false); }
    });
    es.addEventListener('notification', (ev) => {
      const d = JSON.parse(ev.data);
      upsertChat(d.chat);
      notifications.unshift(d.notification);
      renderBell(); renderList(); renderNetworks();
      if (d.chat && d.chat.id === current) renderHead();
      const visible = d.chat && d.chat.id === current && !document.hidden;
      if (!(d.notification.kind === 'client' && visible)) toast(d.notification, d.chat);
      if (d.notification.kind === 'help' || d.notification.kind === 'error') beep();
    });
    es.addEventListener('notifications_read', loadNotifications);
  }
  function setConn(ok) {
    const el = $('connStatus');
    el.className = ok ? '' : 'bad';
    el.textContent = ok ? statusText : 'Connection to the inbox server lost, reconnecting...';
  }
  let statusText = '';
  async function loadStatus() {
    try {
      const s = await api('/api/status');
      const ai = { off: 'Qwen off', help: 'Qwen helps when stuck', check: 'Qwen checks every message' }[s.ai_mode];
      statusText = 'Scheme: ' + s.scheme + ' · ' + ai + (s.ai_trigger === 'manual' ? ' · AI on request' : ' · AI answers by itself') + ' · Telegram: ' + s.telegram;
      if (s.ai_trigger && s.ai_trigger !== aiTrigger) { aiTrigger = s.ai_trigger; renderList(); if (current) renderHead(); }
      if ($('connStatus').className !== 'bad') $('connStatus').textContent = statusText;
      $('tgStatus').textContent = 'Telegram connection: ' + s.telegram;
      $('avitoStatus').textContent = 'Avito connection: ' + s.avito;
      statusText += ' · Avito: ' + s.avito;
      if ($('connStatus').className !== 'bad') $('connStatus').textContent = statusText;
    } catch (e) { /* offline */ }
  }

  async function loadAll() {
    try {
      const [cs, st] = await Promise.all([api('/api/chats'), api('/api/settings')]);
      channels = st.channels;
      chats = new Map(cs.chats.map((c) => [c.id, c]));
    } catch (e) { return; }
    renderNetworks(); renderList(); loadNotifications(); loadStatus();
    if (current && chats.has(current)) openChat(current);
  }

  // ---------- menus and dialogs ----------
  function closePopups() { document.querySelectorAll('.popup').forEach((p) => { p.hidden = true; }); }
  function toggle(id) { const p = $(id); const was = p.hidden; closePopups(); p.hidden = !was; }
  $('btnMenu').addEventListener('click', (ev) => { ev.stopPropagation(); toggle('menu'); });
  $('btnBell').addEventListener('click', (ev) => { ev.stopPropagation(); toggle('bellPanel'); });
  $('btnChatMenu').addEventListener('click', (ev) => { ev.stopPropagation(); toggle('chatMenu'); });
  document.addEventListener('click', (ev) => { if (!ev.target.closest('.popup')) closePopups(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closePopups(); });
  $('btnReadAll').addEventListener('click', async () => {
    await api('/api/notifications/read', 'POST', {}).catch(() => {});
    notifications.forEach((n) => { n.read = 1; });
    renderBell();
  });
  $('menu').addEventListener('click', (ev) => {
    const act = ev.target.closest('button') && ev.target.closest('button').dataset.act;
    closePopups();
    if (act === 'test') openTest();
    if (act === 'settings') openSettings();
  });
  $('chatMenu').addEventListener('click', async (ev) => {
    const act = ev.target.closest('button') && ev.target.closest('button').dataset.act;
    closePopups();
    if (act === 'resolve') resolve();
    if (act === 'json') openJson();
    if (act === 'page') openPage();
    if (act === 'restart' && confirm('Start the scenario of this chat again from the first step?')) {
      await api('/api/chats/' + current + '/restart', 'POST', {}).catch((err) => toast({ kind: 'error', text: err.message }));
    }
  });

  function openTest() {
    const sel = $('testChannel');
    sel.replaceChildren(...Object.entries(channels).map(([id, name]) => h('option', { value: id }, [name])));
    const cur = chats.get(current);
    let saved = null;
    if (cur && cur.username === 'test chat') {               // the open test chat: go on with it
      sel.value = cur.channel; $('testName').value = cur.title;
      saved = (cur.context || {}).test || null;
    } else {
      // a NEW guest: the same name would continue an old test chat that is already past the passport/receipt
      // checks, and its photos would never reach the Review window again
      const used = new Set([...chats.values()].filter((c) => c.username === 'test chat').map((c) => (c.title || '').toLowerCase()));
      let n = used.size + 1;
      while (used.has(('Гость ' + n).toLowerCase())) n++;
      $('testName').value = 'Гость ' + n;
    }
    if (!saved) { try { saved = JSON.parse(localStorage.getItem('test_settings') || 'null'); } catch (e) { saved = null; } }
    $('testText').value = '';
    $('testPhoto').value = '';
    $('testRestart').checked = false;
    $('dlgTest').showModal();
    $('testText').focus();
    loadTestSettings(saved || {});
  }

  // ---------- test chats: apartment, booking, time and the scheme's other live data ----------
  let testFields = null;          // () => settings, set when the fields are drawn
  const BOOKING_IDS = ['nights', 'guests', 'guest_count'];   // filled from the booking fields above
  async function loadTestSettings(saved) {
    const box = $('testSettings');
    testFields = null;
    let o;
    try { o = await api('/api/test-options'); } catch (err) { box.replaceChildren(h('p', { class: 'error' }, ['Could not load the options: ' + err.message])); return; }
    const data = saved.data || {};
    const apt = h('select', {}, [h('option', { value: '' }, ['Automatic (from the Avito listing)']),
      ...o.apartments.map((a) => h('option', { value: a.id }, [a.name + (a.address ? ' · ' + a.address : '') + (a.active ? '' : ' (inactive)')]))]);
    apt.value = saved.apartment_id || '';
    const checkIn = h('input', { type: 'date', value: saved.check_in || '' });
    const nights = h('input', { type: 'number', min: '1', max: '365', step: '1', value: saved.nights || '', placeholder: 'from booking' });
    const guests = h('input', { type: 'number', min: '1', max: '50', step: '1', value: saved.guests || '', placeholder: 'from booking' });
    const weekdayNote = h('span', { class: 'test-note' });
    const DAYS = ['воскресенье', 'понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота'];
    const showDay = () => {
      const d = checkIn.value ? new Date(checkIn.value + 'T12:00:00') : null;
      weekdayNote.textContent = d && !isNaN(d) ? 'Check-in day: ' + DAYS[d.getDay()] + (nights.value ? ', check-out ' +
        new Date(d.getTime() + nights.value * 86400000).toISOString().slice(0, 10) : '') : '';
    };
    checkIn.addEventListener('input', showDay); nights.addEventListener('input', showDay); showDay();
    const now = new Date();
    const inputs = {};
    const extra = o.variables.filter((v) => !BOOKING_IDS.includes(v.id)).map((v) => {
      let el;
      const real = v.auto === 'hour' ? 'now: ' + now.getHours() : v.auto === 'minute' ? 'now: ' + now.getMinutes()
        : v.auto === 'weekday' ? 'today / check-in day' : v.auto ? 'now' : 'real value';
      if (v.options.length) {
        el = h('select', {}, [h('option', { value: '' }, ['(' + real + ')']), ...v.options.map((x) => h('option', { value: x.value }, [x.label]))]);
      } else if (v.type === 'bool') {
        el = h('select', {}, [h('option', { value: '' }, ['(' + real + ')']), h('option', { value: 'true' }, ['yes']), h('option', { value: 'false' }, ['no'])]);
      } else {
        el = h('input', { type: v.type === 'number' ? 'number' : 'text', placeholder: real,
          min: v.min === null || v.min === undefined ? undefined : String(v.min), max: v.max === null || v.max === undefined ? undefined : String(v.max) });
      }
      const val = data[v.id];
      el.value = val === undefined || val === null ? '' : String(val);
      inputs[v.id] = { el, v };
      return h('label', { title: v.description || '' }, [v.id === 'debt' ? 'Debt for this test guest, ₽ (receipt check)' : v.name, el]);
    });
    const rows = [];
    for (let i = 0; i < extra.length; i += 2) rows.push(h('div', { class: 'test-row two' }, extra.slice(i, i + 2)));
    box.replaceChildren(
      h('label', {}, ['Apartment', apt]),
      h('div', { class: 'test-row' }, [h('label', {}, ['Check-in date', checkIn]), h('label', {}, ['Nights', nights]), h('label', {}, ['Guests', guests])]),
      weekdayNote,
      ...rows,
      ...(o.error ? [h('p', { class: 'error' }, [o.error])] : []),
    );
    testFields = () => {
      const d = {};
      Object.entries(inputs).forEach(([id, { el, v }]) => {
        if (el.value === '') return;
        d[id] = v.type === 'bool' && !v.options.length ? el.value === 'true' : v.type === 'number' ? Number(el.value) : el.value;
      });
      return { apartment_id: apt.value || null, check_in: checkIn.value || null, nights: nights.value ? Number(nights.value) : null,
        guests: guests.value ? Number(guests.value) : null, data: d };
    };
  }
  function readImage(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        // the photo as the guest sent it: re-encoding (JPEG 85 %) made the passport's series/number unreadable for
        // the passport checker. Only a very big file is made smaller (the inbox takes at most 15 MB per message).
        if (file.size <= 8000000 && /^image\/(jpeg|png|webp)$/.test(file.type)) { resolve(reader.result); return; }
        const img = new Image();
        img.onload = () => {
          const k = Math.min(1, 2560 / Math.max(img.width, img.height));
          const c = document.createElement('canvas');
          c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
          c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
          resolve(c.toDataURL('image/jpeg', 0.95));
        };
        img.onerror = () => reject(new Error('that file is not an image'));
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }
  $('formTest').addEventListener('submit', async (ev) => {
    if (ev.submitter && ev.submitter.value === 'cancel') return;
    ev.preventDefault();
    const file = $('testPhoto').files[0];
    try {
      const body = { channel: $('testChannel').value, name: $('testName').value, text: $('testText').value };
      if (file) body.image = await readImage(file);
      if (testFields) {
        body.settings = testFields();
        try { localStorage.setItem('test_settings', JSON.stringify(body.settings)); } catch (e) { /* storage off */ }
      }
      if ($('testRestart').checked) body.restart = true;
      const d = await api('/api/test-message', 'POST', body);
      $('dlgTest').close();
      openChat(d.message.chat_id);
    } catch (err) { alert('Not sent: ' + err.message); }
  });

  async function openSettings() {
    $('setError').textContent = '';
    try {
      const [st, sc] = await Promise.all([api('/api/settings'), api('/api/schemes')]);
      const s = st.settings;
      $('setScheme').replaceChildren(...sc.schemes.map((n) => h('option', { value: n }, [n])));
      if (!sc.schemes.includes(s.scheme)) $('setScheme').prepend(h('option', { value: s.scheme }, [s.scheme + ' (missing)']));
      $('setScheme').value = s.scheme;
      $('setAiMode').value = s.ai_mode;
      $('setAiTrigger').value = s.ai_trigger || 'manual';
      $('setAiSend').value = s.ai_send || 'direct';
      $('setTimersOn').checked = !!(s.timers && s.timers.enabled);
      $('setMyRules').value = (s.my_rules && s.my_rules.text) || '';
      $('setAdminPhone').value = s.admin_phone || '';
      $('setWorkFrom').value = (s.work_hours && s.work_hours.from) || '08:00';
      $('setWorkTo').value = (s.work_hours && s.work_hours.to) || '24:00';
      $('setPayMethod').value = (s.payment && s.payment.default_method) || '';
      $('setDepositTiers').value = ((s.deposit && s.deposit.tiers) || []).map((t) => t.max_nights + ': ' + t.amount).join('\n');
      const sm = s.stay_messages || {};
      $('setStayOn').checked = sm.enabled !== false;
      $('setStayMin').value = sm.check_out_after_minutes !== undefined ? sm.check_out_after_minutes : 5;
      $('setStayHours').value = sm.review_after_hours !== undefined ? sm.review_after_hours : 3;
      $('setStayText').value = sm.check_out_text || '';
      $('setStayReview').value = sm.review_text || '';
      $('setPhotoDays').value = (s.photos && s.photos.delete_after_days !== undefined) ? s.photos.delete_after_days : 3;
      const bk = s.backup || {};
      $('setBackupOn').checked = bk.enabled !== false;
      $('setBackupFolder').value = bk.folder || 'backup';
      $('setBackupKeep').value = bk.keep || 14;
      const rev = s.reviews || {};
      $('setRevOn').checked = rev.enabled !== false;
      $('setRevCheck').checked = rev.passport_check !== false;
      $('setRevReceipt').checked = rev.receipt_check !== false;
      $('setRevAuto').checked = rev.auto_approve !== false;
      $('setRevPhases').value = Object.entries(rev.phases || {}).map(([k, v]) => k + ': ' + (v.kind || 'passport') + ': ' + v.pass + ' / ' + v.fail).join('\n');
      $('setTgOn').checked = s.telegram.enabled; $('setTgToken').value = s.telegram.token;
      $('setWaOn').checked = s.whatsapp.enabled; $('setWaToken').value = s.whatsapp.token;
      $('setWaPhone').value = s.whatsapp.phone_number_id; $('setWaVerify').value = s.whatsapp.verify_token;
      $('setAvitoOn').checked = !s.avito || s.avito.enabled !== false;
      $('setCheckIn').value = (s.avito && s.avito.check_in_time) || '';
      $('setCheckOut').value = (s.avito && s.avito.check_out_time) || '';
      const cn = (s.avito && s.avito.cancellation) || {};
      $('setFreeDays').value = cn.free_days === null || cn.free_days === undefined ? '' : cn.free_days;
      $('setPenalty').value = cn.penalty || '';
      $('setPercent').value = cn.percent || '';
      $('setCancelText').value = cn.text || '';
      $('setPercentWrap').hidden = $('setPenalty').value !== 'percent';
      const rcs = s.realty || {};
      $('setRcOn').checked = rcs.enabled !== false; $('setRcAuto').checked = rcs.auto !== false;
      $('setRcUrl').value = rcs.url || ''; $('setRcToken').value = rcs.token || '';
      $('setRcAge').value = rcs.max_age_minutes ?? 30;
      loadRealtyStatus();
      $('setOutUrl').value = s.webhook.outbound_url; $('setSecret').value = s.webhook.secret;
      $('waUrl').textContent = location.origin + '/webhook/whatsapp';
      $('hookUrl').textContent = location.origin + '/webhook/<channel>  (avito, booking, airbnb, ...)';
      loadStatus();
      $('dlgSettings').showModal();
      checkAvito();
      $('avitoKeysMsg').textContent = $('rcKeysMsg').textContent = '';
      loadKeys();
      try { if (!$('avitoChatId').value) $('avitoChatId').value = localStorage.getItem('inbox_lookup') || ''; } catch (e) { /* storage off */ }
    } catch (err) { toast({ kind: 'error', text: 'Settings: ' + err.message }); }
  }
  async function loadRealtyStatus() {
    $('rcStatus').textContent = 'RealtyCalendar service: checking...';
    try {
      const r = await api('/api/realty/status');
      $('rcStatus').textContent = 'RealtyCalendar service: ' + r.status;
    } catch (err) { $('rcStatus').textContent = 'RealtyCalendar service: ' + err.message; }
  }
  // Settings -> "Who am I on Avito": a live check of the Avito connection
  async function checkAvito() {
    const body = $('avitoWhoBody');
    const btn = $('btnAvitoCheck');
    btn.disabled = true;
    body.replaceChildren(h('span', { class: 'st wait' }, ['Checking Avito...']));
    let d;
    try { d = await api('/api/avito/whoami'); } catch (err) { d = { ok: false, error: err.message, steps: [] }; }
    btn.disabled = false;
    const acc = d.account || {};
    const me = ((d.steps || []).find((s) => s.step.startsWith('2.')) || {}).result || {};
    const bg = d.background_reading || {};
    const fmt = (iso) => (iso ? iso.replace('T', ' ') : 'never');
    const rows = [
      ['Account name', acc.name || me.name], ['Account ID', acc.user_id], ['Email', me.email], ['Phone', me.phone],
      ['Profile', me.profile_url ? h('a', { href: me.profile_url, target: '_blank', rel: 'noopener' }, [me.profile_url]) : ''],
      ['Client ID', d.keys && d.keys.AVITO_CLIENT_ID], ['Secret', d.keys && d.keys.AVITO_CLIENT_SECRET],
      ['Reading chats', d.reading_enabled === false ? 'off in Settings' : bg.status ? 'every ' + bg.every_seconds + ' s' : ''],
      ['Last success', bg.status ? fmt(bg.last_success) : ''], ['Chats seen', bg.status ? String(bg.chats_seen_last_time) : ''],
      ['Messages taken', bg.status ? String(bg.guest_messages_taken_since_start) + ' since start' : ''],
      ['Answers messages after', bg.answering_messages_newer_than ? fmt(bg.answering_messages_newer_than) : ''],
      ['Last error', bg.last_error ? fmt(bg.last_error_at) + ': ' + bg.last_error : ''],
    ].filter((r) => r[1]);
    body.replaceChildren(
      h('span', { class: 'st ' + (d.ok ? 'good' : 'bad') }, [d.ok ? 'Avito API works' : 'Avito API is not working']),
      d.error ? h('p', { class: 'error' }, [d.error]) : null,
      h('div', { class: 'steps' }, (d.steps || []).map((s) => h('span', { class: 'st ' + (s.ok ? 'good' : 'bad') },
        [(s.ok ? '✓ ' : '✗ ') + s.step + ' · ' + s.ms + ' ms' + (s.error ? ': ' + s.error : '')]))),
      rows.length ? h('dl', { class: 'kv' }, rows.flatMap(([k, v]) => [h('dt', {}, [k]), h('dd', {}, [v])])) : null,
      h('details', {}, [h('summary', {}, ['Raw JSON']), h('pre', {}, [JSON.stringify(d, null, 2)])]),
    );
  }
  $('btnAvitoCheck').addEventListener('click', checkAvito);

  // Settings -> Avito keys / RealtyCalendar login: written to the .env files, then "Reload" uses them now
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
        $(id).placeholder = k.set ? 'saved: ' + k.hint : 'not set';
      }
      $(file).textContent = g.file || '';
      const need = KEY_FIELDS[group].slice(0, 2).every(([key]) => (saved[key] || {}).set);
      $(state).textContent = group === 'avito' ? (need ? '✓ keys saved · ' : '✗ keys missing · ') + (g.status || '')
        : (need ? '✓ login saved' : '✗ login missing') + (g.can_restart ? '' : ' · Reload needs start.bat');
    }
  }
  async function loadKeys() {
    try { showKeys(await api('/api/keys')); } catch (err) {
      $('avitoKeysMsg').textContent = $('rcKeysMsg').textContent = 'Keys: ' + err.message;
    }
  }
  async function saveKeys(group) {
    const msg = $(KEY_UI[group][2]);
    const body = {};
    for (const [key, id] of KEY_FIELDS[group]) if ($(id).value.trim()) body[key] = $(id).value.trim();
    if (!Object.keys(body).length) { msg.textContent = 'Type a new value first (empty fields keep the saved ones).'; return false; }
    msg.textContent = 'Saving...';
    try {
      const d = await ownerApi('/api/keys', 'PUT', { [group]: body });
      showKeys(d);
      const changed = (d.changed || {})[group] || [];
      msg.textContent = changed.length ? 'Saved: ' + changed.join(', ') + '. Press Reload to use them now.' : 'Nothing changed.';
      return true;
    } catch (err) { msg.textContent = 'Not saved: ' + err.message; return false; }
  }
  async function reloadKeys(group, btn) {
    const msg = $(KEY_UI[group][2]);
    const typed = KEY_FIELDS[group].some(([, id]) => $(id).value.trim());
    if (typed && !(await saveKeys(group))) return;
    btn.disabled = true;
    msg.textContent = group === 'avito' ? 'Reloading Avito...' : 'Restarting the RealtyCalendar service...';
    try {
      const d = await ownerApi('/api/keys/reload', 'POST', { what: group });
      msg.textContent = (d.ok ? '✓ ' : '✗ ') + d.status;
    } catch (err) { msg.textContent = '✗ ' + err.message; }
    btn.disabled = false;
    loadKeys();
    loadStatus();
    if (group === 'avito') checkAvito(); else setTimeout(loadRealtyStatus, 2500);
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
    const btn = ev.currentTarget, msg = $('rcKeysMsg');
    btn.disabled = true;
    msg.textContent = 'Logging in to RealtyCalendar (up to 2 minutes)...';
    try {
      const d = await ownerApi('/api/keys/test', 'POST', { what: 'realty' });
      msg.textContent = (d.ok ? '✓ ' : '✗ ') + d.message;
    } catch (err) { msg.textContent = '✗ ' + err.message; }
    btn.disabled = false;
  });
  $('setPenalty').addEventListener('change', () => { $('setPercentWrap').hidden = $('setPenalty').value !== 'percent'; });

  $('formSettings').addEventListener('submit', async (ev) => {
    if (ev.submitter && ev.submitter.value === 'cancel') return;
    ev.preventDefault();
    try {
      const revPhases = {};
      for (const line of $('setRevPhases').value.split('\n')) {
        if (!line.trim()) continue;
        const m = line.match(/^\s*([^:\s]+)\s*:\s*(passport|receipt)\s*:\s*([^\/\s]+)\s*\/\s*(\S+)\s*$/);
        if (!m) throw new Error('Owner review phases: write each line as "phase: passport or receipt: approve step / decline step": ' + line.trim());
        revPhases[m[1]] = { kind: m[2], pass: m[3], fail: m[4] };
      }
      const tiers = [];
      for (const line of $('setDepositTiers').value.split('\n')) {
        if (!line.trim()) continue;
        const m = line.match(/^\s*(\d+)\s*[:=]\s*(\d+)\s*(?:₽|р|руб\.?)?\s*$/);
        if (!m) throw new Error('Deposit: write each line as "nights: amount", e.g. 1: 5000 (' + line.trim() + ')');
        tiers.push({ max_nights: Number(m[1]), amount: Number(m[2]) });
      }
      const saveSettings = (b) => api('/api/settings', 'PUT', b).catch(async (err) => {
        if (!/owner password/.test(err.message)) throw err;    // photos, backups, My rules, payment and deposit: only the owner
        const typed = window.prompt('Owner password (needed to change My rules, guest photos, backups, payment method, deposit, administrator phone, work hours or stay messages)');
        if (typed === null) throw err;
        try { sessionStorage.setItem('owner_pw', typed); } catch (e) { /* storage off */ }
        return api('/api/settings', 'PUT', b);
      });
      await saveSettings({
        scheme: $('setScheme').value, ai_mode: $('setAiMode').value, ai_trigger: $('setAiTrigger').value,
        ai_send: $('setAiSend').value,
        reviews: { enabled: $('setRevOn').checked, passport_check: $('setRevCheck').checked,
          receipt_check: $('setRevReceipt').checked,
          auto_approve: $('setRevAuto').checked, phases: revPhases },
        my_rules: { text: $('setMyRules').value },
        admin_phone: $('setAdminPhone').value.trim(),
        work_hours: { from: $('setWorkFrom').value || '08:00', to: $('setWorkTo').value.trim() || '24:00' },
        payment: { default_method: $('setPayMethod').value.trim() },
        deposit: { tiers },
        stay_messages: { enabled: $('setStayOn').checked,
          check_out_after_minutes: $('setStayMin').value === '' ? 5 : Number($('setStayMin').value),
          review_after_hours: $('setStayHours').value === '' ? 3 : Number($('setStayHours').value),
          check_out_text: $('setStayText').value.trim(), review_text: $('setStayReview').value.trim() },
        photos: { delete_after_days: $('setPhotoDays').value === '' ? 3 : Math.round(Number($('setPhotoDays').value)) },
        backup: { enabled: $('setBackupOn').checked, folder: $('setBackupFolder').value.trim() || 'backup',
          keep: $('setBackupKeep').value === '' ? 14 : Math.round(Number($('setBackupKeep').value)) },
        timers: { enabled: $('setTimersOn').checked },
        telegram: { enabled: $('setTgOn').checked, token: $('setTgToken').value.trim() },
        whatsapp: { enabled: $('setWaOn').checked, token: $('setWaToken').value.trim(),
          phone_number_id: $('setWaPhone').value.trim(), verify_token: $('setWaVerify').value.trim() },
        webhook: { outbound_url: $('setOutUrl').value.trim(), secret: $('setSecret').value },
        avito: { enabled: $('setAvitoOn').checked, check_in_time: $('setCheckIn').value, check_out_time: $('setCheckOut').value,
          cancellation: { free_days: $('setFreeDays').value === '' ? null : Math.round(Number($('setFreeDays').value)),
            penalty: $('setPenalty').value, percent: Number($('setPercent').value) || 0, text: $('setCancelText').value.trim() } },
        realty: { enabled: $('setRcOn').checked, auto: $('setRcAuto').checked, url: $('setRcUrl').value.trim(),
          token: $('setRcToken').value, max_age_minutes: $('setRcAge').value === '' ? 30 : Number($('setRcAge').value) },
      });
      realtyEnabled = $('setRcOn').checked;
      if (current) renderHead();
      $('dlgSettings').close();
      loadStatus();
      setTimeout(loadStatus, 1500);
    } catch (err) { $('setError').textContent = err.message; }
  });

  // ---------- composer and header ----------
  $('btnMode').addEventListener('click', () => { const c = chats.get(current); if (c) setMode(c.mode === 'manager' ? 'ai' : 'manager'); });
  $('btnSend').addEventListener('click', sendMessage);
  $('btnAi').addEventListener('click', invokeAi);
  $('btnInfo').addEventListener('click', () => toggleInfo());
  $('btnInfoClose').addEventListener('click', () => toggleInfo(false));
  $('bookingStrip').addEventListener('click', () => toggleInfo(true));
  $('input').addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); sendMessage(); } });
  $('input').addEventListener('input', autosize);
  $('search').addEventListener('input', () => { query = $('search').value.trim(); renderList(); });
  $('btnBack').addEventListener('click', () => { document.body.classList.remove('open'); current = null; $('conv').classList.add('empty'); renderList(); });
  document.addEventListener('visibilitychange', markRead);

  // ---------- start ----------
  try { const last = Number(localStorage.getItem('inbox_chat')); if (last && window.innerWidth > 760) current = last; } catch (e) { /* storage off */ }
  const asked = Number(new URLSearchParams(location.search).get('chat'));   // /?chat=<id>, from the booking page
  if (asked) { current = asked; history.replaceState(null, '', '/'); }
  connect();
  setInterval(loadStatus, 30000);
  api('/api/settings').then((st) => {
    realtyEnabled = !(st.settings.realty && st.settings.realty.enabled === false);
    if (current && chats.get(current)) renderHead();
  }).catch(() => { /* offline */ });
})();
