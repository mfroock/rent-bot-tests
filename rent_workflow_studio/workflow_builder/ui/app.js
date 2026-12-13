/* Blueprint editor: drawing, mouse interaction, inspector forms, server calls. Logic lives in model.js. */
(function () {
  'use strict';

  const M = window.Model;
  const NS = 'http://www.w3.org/2000/svg';
  const W = M.NODE_W;
  const H = M.NODE_H;
  const $ = (id) => document.getElementById(id);

  let scheme = M.ensureLayout(M.newScheme());
  let selected = null;
  const history = new M.History(100);
  let view = { x: 40, y: 60, k: 1 };
  let dirty = false;
  let currentFile = '';
  let problems = { ok: true, errors: [], warnings: [] };
  let validateTimer = null;
  let drag = null;
  let busy = false;
  let activeState = null;
  let scenarioReport = null;
  let chatReport = null;          // the last chat test: failures per phase are marked red on the graph
  let chatKey = '';               // the scheme (without its drawing) the chat test ran on
  let chatOpen = -1;              // the failure whose chat is shown in the panel
  let chatTypos = false;
  let hoverState = null;          // the state under the mouse: its arrows are highlighted
  let showAllLines = false;       // false: arrows into hub states (cancel, admin) are drawn as short stubs
  try { showAllLines = localStorage.getItem('wf_all_lines') === '1'; } catch (e) { /* storage unavailable */ }
  const LABELS_MIN_ZOOM = 0.55;   // arrow labels are hidden below this zoom (they are unreadable anyway)

  const svg = $('canvas');
  const viewport = $('viewport');
  const edgesG = $('edges');
  const nodesG = $('nodes');
  const ghost = $('ghost');
  const gridPat = $('grid');

  // ---------- small DOM helpers ----------
  function svgEl(tag, attrs, text) {
    const e = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach((k) => e.setAttribute(k, attrs[k]));
    if (text != null) e.textContent = text;
    return e;
  }

  function h(tag, attrs, kids) {
    const e = document.createElement(tag);
    Object.keys(attrs || {}).forEach((k) => {
      const v = attrs[k];
      if (k === 'class') e.className = v;
      else if (k.indexOf('on') === 0) e.addEventListener(k.slice(2), v);
      else if (k === 'value') e.value = v;
      else if (k === 'checked' || k === 'disabled') e[k] = !!v;
      else e.setAttribute(k, v);
    });
    (kids || []).forEach((c) => { if (c != null) e.append(c); });
    return e;
  }

  const clip = (t, n) => (t.length > n ? t.slice(0, n - 1) + '…' : t);
  const snap = (v) => Math.round(v / 10) * 10;
  const stateLabel = (id) => { const s = M.find(scheme.states, id); return s ? (s.name || s.id) : id; };
  const eventLabel = (id) => { const e = M.find(scheme.events, id); return e ? (e.name || e.id) : id; };

  // ---------- state changes ----------
  function setDirty(d) {
    dirty = d;
    $('fileName').textContent = (currentFile || 'not saved yet') + (dirty ? ' *' : '');
  }

  function mutate(fn) {
    const before = JSON.stringify(scheme);
    const result = fn(scheme);
    if (result === false) {
      scheme = JSON.parse(before);
      render();
      return false;
    }
    history.recordJSON(before);
    setDirty(true);
    render();
    scheduleValidate();
    return true;
  }

  function replaceScheme(next, recordHistory) {
    if (recordHistory) history.record(scheme);
    scheme = M.ensureLayout(M.normalize(next));
    selected = null;
    render();
    scheduleValidate();
    requestAnimationFrame(fit);
    if (!recordHistory && window.Emulator) window.Emulator.restart();   // another scheme was opened: start the chat again
  }

  function select(sel) {
    selected = sel;
    render();
  }

  function undo() {
    const prev = history.undo(scheme);
    if (!prev) return;
    scheme = prev;
    selected = null;
    setDirty(true);
    render();
    scheduleValidate();
  }

  function redo() {
    const next = history.redo(scheme);
    if (!next) return;
    scheme = next;
    selected = null;
    setDirty(true);
    render();
    scheduleValidate();
  }

  function deleteSelected() {
    if (!selected) return;
    const sel = selected;
    if (sel.kind === 'state' && !confirm('Delete this state and all transitions that touch it?')) return;
    selected = null;
    mutate((s) => { M.removeItem(s, sel.kind, sel.id); });
  }

  // ---------- view ----------
  function applyView() {
    viewport.setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.k})`);
    gridPat.setAttribute('patternTransform', `translate(${view.x} ${view.y}) scale(${view.k})`);
    svg.classList.toggle('far', view.k < LABELS_MIN_ZOOM);
  }

  function toWorld(cx, cy) {
    const r = svg.getBoundingClientRect();
    return { x: (cx - r.left - view.x) / view.k, y: (cy - r.top - view.y) / view.k };
  }

  function fit() {
    const b = M.bounds(scheme);
    const r = svg.getBoundingClientRect();
    if (!b || !r.width) return;
    const pad = 30;
    const k = Math.max(0.04, Math.min(1.2, (r.width - pad * 2) / b.w, (r.height - pad * 2) / b.h));
    view = { k, x: (r.width - b.w * k) / 2 - b.x * k, y: (r.height - b.h * k) / 2 - b.y * k };
    applyView();
  }

  function focusState(id) {
    const p = scheme.layout[id];
    const r = svg.getBoundingClientRect();
    if (!p || !r.width) return;
    const k = Math.max(view.k, 0.7);
    view = { k, x: r.width / 2 - (p.x + W / 2) * k, y: r.height / 2 - (p.y + H / 2) * k };
    applyView();
  }

  // ---------- drawing ----------
  function renderGraph() {
    edgesG.replaceChildren();
    nodesG.replaceChildren();

    const chips = {};
    const labelBg = (g, text, cls) => {
      try {
        const bb = text.getBBox();
        g.insertBefore(svgEl('rect', { x: bb.x - 4, y: bb.y - 1, width: bb.width + 8, height: bb.height + 2, rx: 3, class: cls }), text);
      } catch (err) { /* not measurable yet */ }
    };
    M.computeEdges(scheme, { showAll: showAllLines }).forEach((e) => {
      const sel = selected && selected.kind === 'transition' && selected.id === e.id;
      const g = svgEl('g', { class: 'edge ' + e.kind + (sel ? ' selected' : ''), 'data-from': e.from, 'data-to': e.to });
      const tip = svgEl('title', {}, stateLabel(e.from) + ' → ' + stateLabel(e.to) + '\n' + (e.fullLabel || e.label));
      g.append(tip);
      g.append(svgEl('path', { d: e.d, class: 'edge-hit' }));
      g.append(svgEl('path', { d: e.d, class: 'edge-line', 'marker-end': e.kind === 'stub' ? '' : (sel ? 'url(#arrow-sel)' : 'url(#arrow)') }));
      g.addEventListener('mousedown', (ev) => { ev.stopPropagation(); select({ kind: 'transition', id: e.id }); });
      if (e.kind === 'stub') {
        // all arrows from one state to one hub share a chip "→ Отменено"; clicking it selects the first one
        const c = e.chip;
        if (!chips[c.key]) {
          const text = svgEl('text', { x: c.x, y: c.y + 4, 'text-anchor': 'end', class: 'chip-label' }, c.text);
          g.append(text);
          edgesG.append(g);
          labelBg(g, text, 'chip-bg');
          chips[c.key] = { g, tip, labels: [e.label] };
        } else {
          chips[c.key].labels.push(e.label);
          chips[c.key].tip.textContent = stateLabel(e.from) + ' → ' + stateLabel(e.to) + '\n' + chips[c.key].labels.join('\n');
          if (sel) chips[c.key].g.classList.add('selected');
        }
        return;
      }
      edgesG.append(g);
      if (!e.label) return;
      const text = svgEl('text', { x: e.lx, y: e.ly, 'text-anchor': 'middle', class: 'edge-label' }, clip(e.label, 34));
      g.append(text);
      labelBg(g, text, 'edge-label-bg');
    });

    scheme.states.forEach((st) => {
      const p = scheme.layout[st.id];
      if (!p) return;
      const sel = selected && selected.kind === 'state' && selected.id === st.id;
      const isInit = scheme.initial_state === st.id;
      const fails = chatReport ? (chatReport.by_phase[st.id] || 0) : 0;
      const silent = chatReport ? (chatReport.silent_by_phase[st.id] || 0) : 0;
      const g = svgEl('g', {
        class: 'node' + (sel ? ' selected' : '') + (st.terminal ? ' terminal' : '') + (isInit ? ' initial' : '') + (st.id === activeState ? ' active' : '')
          + (fails ? ' chat-fail' : silent ? ' chat-silent' : '') + (chatReport && chatStale() ? ' chat-stale' : ''),
        transform: `translate(${p.x},${p.y})`, 'data-id': st.id,
      });
      g.append(svgEl('rect', { class: 'node-body', width: W, height: H, rx: 10 }));
      if (st.terminal) g.append(svgEl('rect', { class: 'node-inner', x: 5, y: 5, width: W - 10, height: H - 10, rx: 7 }));
      g.append(svgEl('text', { class: 'node-title', x: W / 2, y: 28, 'text-anchor': 'middle' }, clip(st.name || st.id, 24)));
      g.append(svgEl('text', { class: 'node-id', x: W / 2, y: 46, 'text-anchor': 'middle' }, st.id));
      const timers = scheme.timers.filter((t) => t.in_state === st.id);
      if (timers.length) {
        g.append(svgEl('text', { class: 'node-timer', x: W / 2, y: 62, 'text-anchor': 'middle' },
          'timer ' + timers.map((t) => t.after_seconds + 's').join(', ')));
      }
      if (fails || silent) {
        const badge = svgEl('g', { class: 'fail-badge' + (fails ? '' : ' silent'), transform: `translate(${W - 4},-6)` });
        badge.append(svgEl('rect', { x: -34, y: -9, width: 40, height: 18, rx: 9 }));
        badge.append(svgEl('text', { x: -14, y: 4, 'text-anchor': 'middle' }, fails ? '✗ ' + fails : '… ' + silent));
        badge.append(svgEl('title', {}, fails ? fails + ' guest message(s) the bot failed on in this phase (chat test). Click the phase, the failures are listed on the right.'
          : silent + ' time(s) the bot went on from here without sending text (left to the AI).'));
        g.append(badge);
      }
      if (st.review && st.review.kind) {          // an automatic check step (the inbox reads it: passport / receipt)
        const rv = svgEl('g', { class: 'review-badge ' + st.review.kind, transform: 'translate(6,-6)' });
        const label = st.review.kind === 'receipt' ? '🔎 чек' : '🔎 паспорт';
        rv.append(svgEl('rect', { x: 0, y: -9, width: 74, height: 18, rx: 9 }));
        rv.append(svgEl('text', { x: 37, y: 4, 'text-anchor': 'middle' }, label));
        rv.append(svgEl('title', {}, 'Automatic ' + st.review.kind + ' check (or the owner in the Review window): passed → «'
          + st.review.pass + '», not passed → «' + st.review.fail + '»'));
        g.append(rv);
      }
      if (isInit) {
        g.append(svgEl('line', { class: 'start-line', x1: -26, y1: H / 2, x2: -2, y2: H / 2, 'marker-end': 'url(#arrow-ok)' }));
        g.append(svgEl('circle', { class: 'start-dot', cx: -30, cy: H / 2, r: 5 }));
      }
      const handle = svgEl('circle', { class: 'handle', cx: W, cy: H / 2, r: 8 });
      handle.append(svgEl('title', {}, 'Drag to another state to add a transition. Drop on empty space to create a new state.'));
      handle.addEventListener('mousedown', (ev) => startConnect(ev, st.id));
      g.append(handle);
      g.append(svgEl('title', {}, (st.name || st.id) + (st.description ? '\n' + st.description : '')));
      g.addEventListener('mousedown', (ev) => startMove(ev, st.id));
      g.addEventListener('mouseenter', () => { if (!drag) { hoverState = st.id; highlight(); } });
      g.addEventListener('mouseleave', () => { if (hoverState === st.id) { hoverState = null; highlight(); } });
      nodesG.append(g);
    });
    highlight();
  }

  // the arrows of the state under the mouse (or the selected one) stand out; the rest fade
  function highlight() {
    const focus = hoverState || (selected && selected.kind === 'state' ? selected.id : null);
    svg.classList.toggle('focus', !!focus);
    const near = {};
    edgesG.querySelectorAll('.edge').forEach((g) => {
      const from = g.getAttribute('data-from');
      const to = g.getAttribute('data-to');
      const on = !!focus && (from === focus || to === focus);
      g.classList.toggle('hl', on);
      g.classList.toggle('hl-out', on && from === focus);
      if (on) { near[from] = true; near[to] = true; }
    });
    nodesG.querySelectorAll('.node').forEach((g) => g.classList.toggle('near', !!focus && !!near[g.getAttribute('data-id')]));
  }

  function render() {
    if (selected) {
      const list = selected.kind === 'state' ? scheme.states : scheme.transitions;
      if (!list.some((x) => x.id === selected.id)) selected = null;
    }
    renderGraph();
    renderInspector();
    renderProblems();
    $('btnUndo').disabled = !history.past.length;
    $('btnRedo').disabled = !history.future.length;
    $('fileName').textContent = (currentFile || 'not saved yet') + (dirty ? ' *' : '');
    applyView();
  }

  // ---------- mouse interaction ----------
  function startMove(ev, id) {
    if (ev.button !== 0) return;
    ev.stopPropagation();
    const snapshot = JSON.stringify(scheme);
    const orig = Object.assign({}, scheme.layout[id]);
    selected = { kind: 'state', id };
    render();
    drag = { type: 'move', id, sx: ev.clientX, sy: ev.clientY, orig, moved: false, snapshot };
  }

  function startConnect(ev, id) {
    if (ev.button !== 0) return;
    ev.stopPropagation();
    ev.preventDefault();
    drag = { type: 'connect', from: id };
  }

  svg.addEventListener('mousedown', (ev) => {
    if (ev.button !== 0) return;
    if (ev.target !== svg && ev.target.id !== 'bg') return;
    drag = { type: 'pan', sx: ev.clientX, sy: ev.clientY, ox: view.x, oy: view.y, moved: false };
    svg.style.cursor = 'grabbing';
  });

  svg.addEventListener('dblclick', (ev) => {
    if (ev.target !== svg && ev.target.id !== 'bg') return;
    const w = toWorld(ev.clientX, ev.clientY);
    let newId = null;
    mutate((s) => { newId = M.addState(s, { x: snap(w.x - W / 2), y: snap(w.y - H / 2) }); });
    selected = { kind: 'state', id: newId };
    render();
  });

  svg.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const r = svg.getBoundingClientRect();
    const cx = ev.clientX - r.left;
    const cy = ev.clientY - r.top;
    const k = Math.max(0.25, Math.min(2.5, view.k * Math.exp(-ev.deltaY * 0.0015)));
    const wx = (cx - view.x) / view.k;
    const wy = (cy - view.y) / view.k;
    view = { k, x: cx - wx * k, y: cy - wy * k };
    applyView();
  }, { passive: false });

  window.addEventListener('mousemove', (ev) => {
    if (!drag) return;
    if (drag.type === 'move') {
      const dx = (ev.clientX - drag.sx) / view.k;
      const dy = (ev.clientY - drag.sy) / view.k;
      if (!drag.moved && Math.hypot(dx, dy) * view.k < 3) return;
      drag.moved = true;
      scheme.layout[drag.id] = { x: snap(drag.orig.x + dx), y: snap(drag.orig.y + dy) };
      renderGraph();
    } else if (drag.type === 'pan') {
      const dx = ev.clientX - drag.sx;
      const dy = ev.clientY - drag.sy;
      if (Math.hypot(dx, dy) > 3) drag.moved = true;
      view.x = drag.ox + dx;
      view.y = drag.oy + dy;
      applyView();
    } else if (drag.type === 'connect') {
      const p = scheme.layout[drag.from];
      const w = toWorld(ev.clientX, ev.clientY);
      ghost.setAttribute('d', `M ${p.x + W} ${p.y + H / 2} L ${w.x} ${w.y}`);
      ghost.style.display = 'block';
    }
  });

  window.addEventListener('mouseup', (ev) => {
    if (!drag) return;
    const d = drag;
    drag = null;
    svg.style.cursor = '';
    ghost.style.display = 'none';
    if (d.type === 'move') {
      if (d.moved) { history.recordJSON(d.snapshot); setDirty(true); render(); }
    } else if (d.type === 'pan') {
      if (!d.moved && selected) select(null);
    } else if (d.type === 'connect') {
      const el = document.elementFromPoint(ev.clientX, ev.clientY);
      if (!el || !svg.contains(el)) return;
      const nodeEl = el.closest ? el.closest('.node') : null;
      let newTransition = null;
      if (nodeEl) {
        const to = nodeEl.getAttribute('data-id');
        mutate((s) => { newTransition = M.addTransition(s, d.from, to); });
      } else {
        const w = toWorld(ev.clientX, ev.clientY);
        mutate((s) => {
          const nid = M.addState(s, { x: snap(w.x - W / 2), y: snap(w.y - H / 2) });
          newTransition = M.addTransition(s, d.from, nid);
        });
      }
      if (newTransition) select({ kind: 'transition', id: newTransition });
    }
  });

  window.addEventListener('keydown', (ev) => {
    const tag = (ev.target.tagName || '').toLowerCase();
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select';
    const mod = ev.ctrlKey || ev.metaKey;
    const key = ev.key.toLowerCase();
    if (mod && key === 's') { ev.preventDefault(); save(false); return; }
    if (typing) return;
    if (mod && key === 'z') { ev.preventDefault(); if (ev.shiftKey) redo(); else undo(); }
    else if (mod && key === 'y') { ev.preventDefault(); redo(); }
    else if ((ev.key === 'Delete' || ev.key === 'Backspace') && selected) { ev.preventDefault(); deleteSelected(); }
  });

  window.addEventListener('beforeunload', (ev) => { if (dirty) { ev.preventDefault(); ev.returnValue = ''; } });
  window.addEventListener('resize', () => applyView());

  // ---------- inspector ----------
  const row = (label, control) => h('label', { class: 'row' }, [h('span', {}, [label]), control]);
  const textInput = (value, cb) => h('input', { type: 'text', value: value == null ? '' : String(value), onchange: (e) => cb(e.target.value) });
  const numberInput = (value, cb) => h('input', {
    type: 'number', min: '1', step: '1', value: String(value),
    onchange: (e) => { const n = parseInt(e.target.value, 10); if (n > 0) cb(n); else render(); },
  });
  const area = (value, cb) => h('textarea', { rows: '3', value: value || '', onchange: (e) => cb(e.target.value) });
  const button = (label, cb, cls, disabled) => h('button', { class: cls || '', onclick: cb, disabled: !!disabled }, [label]);
  const check = (label, checked, cb, disabled) => h('label', { class: 'check' }, [
    h('input', { type: 'checkbox', checked: !!checked, disabled: !!disabled, onchange: (e) => cb(e.target.checked) }),
    h('span', {}, [label]),
  ]);

  function select$(options, value, cb) {
    const s = h('select', { onchange: (e) => cb(e.target.value) },
      options.map((o) => h('option', { value: o.value }, [o.label])));
    s.value = value == null ? '' : value;
    return s;
  }

  function checkList(items, chosen, cb, emptyText) {
    if (!items.length) return h('p', { class: 'hint' }, [emptyText]);
    return h('div', {}, items.map((it) => check(
      (it.name || it.description || it.id) + (it.name || it.description ? '  (' + it.id + ')' : ''),
      chosen.indexOf(it.id) !== -1, (on) => cb(it.id, on))));
  }

  const stateOptions = () => scheme.states.map((s) => ({ value: s.id, label: s.name || s.id }));
  const eventOptions = () => scheme.events.map((e) => ({ value: e.id, label: e.name || e.id }));

  function promptNew(kind, attach) {
    const labels = {
      event: 'Event name (what happens, for example: guest arrived):',
      action: 'Action name (what the business app does, for example: send guide):',
      guard: 'Condition name (a yes/no check, for example: passport present):',
    };
    const name = prompt(labels[kind]);
    if (!name || !name.trim()) return;
    mutate((s) => {
      const id = M.addItem(s, kind, { name: name.trim(), description: name.trim() });
      if (attach) attach(s, id);
    });
  }

  function renameWithSelection(kind, id, value) {
    const was = selected && selected.kind === kind && selected.id === id;
    let newId = null;
    const ok = mutate((s) => { newId = M.renameItem(s, kind, id, value); return newId !== null; });
    if (!ok) { alert('That id is invalid or already used. Ids use a-z, 0-9 and _.'); return; }
    if (was) selected = { kind, id: newId };
    render();
  }

  function stateForm(st) {
    const out = [h('h4', {}, ['State'])];
    out.push(row('Name', textInput(st.name, (v) => mutate((s) => { M.find(s.states, st.id).name = v; }))));
    out.push(row('ID', textInput(st.id, (v) => renameWithSelection('state', st.id, v))));
    out.push(row('Description', area(st.description, (v) => mutate((s) => { M.find(s.states, st.id).description = v; }))));
    out.push(row('Bot message when it enters this phase (exact text)',
      area(st.say || '', (v) => mutate((s) => { const x = M.find(s.states, st.id); if (v.trim()) x.say = v; else delete x.say; }))));
    const isInit = scheme.initial_state === st.id;
    out.push(check('Initial state', isInit, (on) => { if (on) mutate((s) => { s.initial_state = st.id; }); }, isInit));
    out.push(check('Terminal state (the process ends here)', !!st.terminal,
      (on) => mutate((s) => { M.find(s.states, st.id).terminal = on; })));

    out.push(h('h4', {}, ['Actions when entering this state']));
    out.push(checkList(scheme.actions, st.on_enter || [], (id, on) => mutate((s) => {
      const x = M.find(s.states, st.id);
      x.on_enter = (x.on_enter || []).filter((a) => a !== id);
      if (on) x.on_enter.push(id);
      if (!x.on_enter.length) delete x.on_enter;
    }), 'No actions yet.'));
    out.push(button('New action', () => promptNew('action', (s, id) => {
      const x = M.find(s.states, st.id);
      x.on_enter = (x.on_enter || []).concat([id]);
    })));

    out.push(h('h4', {}, ['Timers (fire an event after waiting here)']));
    scheme.timers.filter((t) => t.in_state === st.id).forEach((t) => {
      out.push(h('div', { class: 'timer-row' }, [
        numberInput(t.after_seconds, (n) => mutate((s) => { M.find(s.timers, t.id).after_seconds = n; })),
        select$(eventOptions(), t.event, (v) => mutate((s) => { M.find(s.timers, t.id).event = v; })),
        button('Remove', () => mutate((s) => { M.removeItem(s, 'timer', t.id); }), 'danger'),
      ]));
    });
    out.push(h('p', { class: 'hint' }, ['Seconds, then the event. The state needs a transition for that event.']));
    out.push(button('Add timer', () => mutate((s) => M.addTimer(s, st.id) !== null), '', !scheme.events.length));

    out.push(h('h4', {}, ['Outgoing transitions']));
    const outs = scheme.transitions.filter((t) => t.from === st.id);
    if (!outs.length) out.push(h('p', { class: 'hint' }, ['None. Drag from the round handle on the right edge of the node to another node.']));
    outs.forEach((t) => out.push(button(eventLabel(t.event) + '  →  ' + stateLabel(t.to),
      () => select({ kind: 'transition', id: t.id }), 'link')));
    out.push(h('div', { class: 'btn-row' }, [button('Delete state', deleteSelected, 'danger')]));
    return out;
  }

  function transitionForm(t) {
    const out = [h('h4', {}, ['Transition'])];
    out.push(row('From state', select$(stateOptions(), t.from, (v) => mutate((s) => { M.updateTransition(s, t.id, { from: v }); }))));
    out.push(row('To state', select$(stateOptions(), t.to, (v) => mutate((s) => { M.updateTransition(s, t.id, { to: v }); }))));
    out.push(row('Event', select$(eventOptions(), t.event, (v) => mutate((s) => { M.updateTransition(s, t.id, { event: v }); }))));
    out.push(button('New event', () => promptNew('event', (s, id) => { M.updateTransition(s, t.id, { event: id }); })));
    const ev = M.find(scheme.events, t.event);
    if (ev && (ev.source || 'customer') === 'customer') {
      out.push(row('Guest says (bot rules for "' + (ev.name || ev.id) + '", one per line)',
        area((ev.match || []).join('\n'), (v) => mutate((s) => {
          const e = M.find(s.events, t.event);
          const rules = v.split('\n').map((x) => x.trim()).filter(Boolean);
          if (rules.length) e.match = rules; else delete e.match;
        }))));
      out.push(h('p', { class: 'hint' }, ['A word or phrase the guest may write. Special: [photo] = a photo is attached, [any] = any message, re:... = regular expression. The rules belong to the event, so every arrow with this event shares them.']));
    }
    out.push(check('Bot takes this step by itself (auto, no waiting)', !!t.auto,
      (on) => mutate((s) => { const x = M.find(s.transitions, t.id); if (on) x.auto = true; else delete x.auto; })));
    out.push(row('Bot answers (exact text, sent when this arrow is taken)',
      area(t.say || '', (v) => mutate((s) => { const x = M.find(s.transitions, t.id); if (v.trim()) x.say = v; else delete x.say; }))));
    out.push(row('Guard (condition for this path)',
      select$([{ value: '', label: 'none' }].concat(scheme.guards.map((g) => ({ value: g.id, label: g.description || g.id }))), t.guard || '',
        (v) => mutate((s) => { M.updateTransition(s, t.id, { guard: v }); }))));
    out.push(button('New guard', () => promptNew('guard', (s, id) => { M.updateTransition(s, t.id, { guard: id }); })));
    if (scheme.guards.length) {
      out.push(h('h4', {}, ['Facts to set when this arrow is taken']));
      scheme.guards.forEach((g) => {
        const cur = t.set_facts && g.id in t.set_facts ? (t.set_facts[g.id] ? 'yes' : 'no') : '';
        out.push(h('div', { class: 'fact-row' }, [h('span', { title: g.description || '' }, [g.id]),
          select$([{ value: '', label: 'no change' }, { value: 'yes', label: 'set: yes' }, { value: 'no', label: 'set: no' }], cur,
            (v) => mutate((s) => {
              const x = M.find(s.transitions, t.id);
              x.set_facts = x.set_facts || {};
              if (v) x.set_facts[g.id] = v === 'yes'; else delete x.set_facts[g.id];
              if (!Object.keys(x.set_facts).length) delete x.set_facts;
            }))]));
      });
    }
    out.push(h('h4', {}, ['Actions on this transition']));
    out.push(checkList(scheme.actions, t.actions || [], (id, on) => mutate((s) => {
      const x = M.find(s.transitions, t.id);
      const list = (x.actions || []).filter((a) => a !== id);
      if (on) list.push(id);
      M.updateTransition(s, t.id, { actions: list });
    }), 'No actions yet.'));
    out.push(button('New action', () => promptNew('action', (s, id) => {
      M.updateTransition(s, t.id, { actions: (M.find(s.transitions, t.id).actions || []).concat([id]) });
    })));
    out.push(h('p', { class: 'hint' }, ['When several transitions leave one state on the same event, each needs a guard.']));
    out.push(h('div', { class: 'btn-row' }, [button('Delete transition', deleteSelected, 'danger')]));
    return out;
  }

  function libraryList(title, kind) {
    const list = scheme[M.LISTS[kind]];
    const out = [h('h4', {}, [title])];
    list.forEach((item) => {
      const used = M.isUsed(scheme, kind, item.id);
      const second = kind === 'event'
        ? textInput(item.name, (v) => mutate((s) => { M.find(s.events, item.id).name = v; }))
        : textInput(item.description, (v) => mutate((s) => { M.find(s[M.LISTS[kind]], item.id).description = v; }));
      const cells = [textInput(item.id, (v) => renameWithSelection(kind, item.id, v)), second];
      if (kind === 'guard') {
        const w = textInput(item.when || '', (v) => mutate((s) => { const g = M.find(s.guards, item.id); if (v.trim()) g.when = v.trim(); else delete g.when; }));
        w.placeholder = 'live: nights == 1';
        w.title = 'Live condition: an expression over the live data, for example  nights == 1,  hour >= 23 or hour < 8,  weekday in ["fri", "sat", "sun"].  Leave empty for a fact that arrows set.';
        cells.push(w);
      }
      if (kind === 'event') {
        cells.push(select$(['customer', 'staff', 'system', 'timer'].map((x) => ({ value: x, label: x })), item.source || 'customer',
          (v) => mutate((s) => { M.find(s.events, item.id).source = v; })));
      }
      const del = button('X', () => mutate((s) => M.removeItem(s, kind, item.id)), 'danger', used);
      del.title = used ? 'Still used, remove it from transitions first' : 'Delete';
      cells.push(del);
      out.push(h('div', { class: 'lib-row ' + kind }, cells));
    });
    out.push(button('Add ' + kind, () => promptNew(kind, null)));
    return out;
  }

  function processForm() {
    const out = [h('h4', {}, ['Process'])];
    out.push(row('Name', textInput(scheme.name, (v) => mutate((s) => { s.name = v; }))));
    out.push(row('Description', area(scheme.description, (v) => mutate((s) => { s.description = v; }))));
    out.push(row('Bot message when it does not understand (AI off)',
      area(scheme.fallback_message || '', (v) => mutate((s) => { if (v.trim()) s.fallback_message = v; else delete s.fallback_message; }))));
    out.push(check('Rules also understand other word forms and small typos (паспорта, оплатили, оплотил)', scheme.fuzzy_rules !== false,
      (on) => mutate((s) => { if (on) delete s.fuzzy_rules; else s.fuzzy_rules = false; })));
    out.push(row('Instructions for the AI supervisor (your own logic, in plain words)',
      area(scheme.ai_instructions || '', (v) => mutate((s) => { if (v.trim()) s.ai_instructions = v; else delete s.ai_instructions; }))));
    if (scheme.guards.length) {
      out.push(h('h4', {}, ['Facts that are true at the start of a chat']));
      out.push(checkList(scheme.guards, Object.keys(scheme.initial_facts || {}).filter((k) => scheme.initial_facts[k]),
        (id, on) => mutate((s) => {
          s.initial_facts = s.initial_facts || {};
          if (on) s.initial_facts[id] = true; else delete s.initial_facts[id];
          if (!Object.keys(s.initial_facts).length) delete s.initial_facts;
        }), ''));
    }
    out.push(h('h4', {}, ['Live data (known without asking the guest)']));
    (scheme.variables || []).forEach((v, idx) => {
      const set = (fn) => mutate((s) => { fn(s.variables[idx]); });
      const type = select$([{ value: 'number', label: 'number' }, { value: 'choice', label: 'choice' }], v.type || 'number',
        (val) => set((x) => { x.type = val; if (val === 'choice') { x.options = x.options || []; delete x.default; } else { delete x.options; x.default = 0; } }));
      const auto = select$([{ value: '', label: 'set by hand' }, { value: 'hour', label: 'auto: hour now' }, { value: 'weekday', label: 'auto: weekday now' },
        { value: 'day', label: 'auto: day of month' }, { value: 'month', label: 'auto: month' }, { value: 'minute', label: 'auto: minute' }], v.auto || '',
        (val) => set((x) => { if (val) x.auto = val; else delete x.auto; }));
      const idIn = textInput(v.id, (val) => set((x) => { x.id = M.slug(val); }));
      idIn.title = 'id: use it in conditions and in bot texts as {' + v.id + '}';
      const nameIn = textInput(v.name || '', (val) => set((x) => { x.name = val; }));
      nameIn.placeholder = 'name';
      out.push(h('div', { class: 'var-row' }, [idIn, nameIn, type, button('X', () => mutate((s) => { s.variables.splice(idx, 1); if (!s.variables.length) delete s.variables; }), 'danger')]));
      const def = textInput(v.default == null ? '' : v.default, (val) => set((x) => {
        if (val.trim() === '') delete x.default; else x.default = x.type === 'number' ? (Number(val) || 0) : val.trim();
      }));
      def.placeholder = 'default';
      const second = [def, auto];
      if (v.type === 'choice') {
        const opts = textInput((v.options || []).map((o) => (typeof o === 'object' ? o.value + '=' + (o.label || o.value) : o)).join(', '),
          (val) => set((x) => {
            x.options = val.split(',').map((p) => p.trim()).filter(Boolean).map((p) => {
              const k = p.indexOf('=');
              return k === -1 ? { value: p, label: p } : { value: p.slice(0, k).trim(), label: p.slice(k + 1).trim() };
            });
          }));
        opts.placeholder = 'options: fri=Friday, sat=Saturday';
        opts.title = 'value=label, separated by commas. Auto weekday gives mon, tue, wed, thu, fri, sat, sun.';
        out.push(h('div', { class: 'var-row2' }, [opts]));
      }
      out.push(h('div', { class: 'var-row2 two' }, second));
    });
    out.push(button('Add live data', () => mutate((s) => {
      s.variables = s.variables || [];
      s.variables.push({ id: M.uniqueId('value', s.variables.map((x) => x.id)), name: '', type: 'number', default: 0 });
    })));
    out.push(h('p', { class: 'hint' }, ['Examples: number of nights, hour, day of week. The chat shows a field for each, the bot texts can show a value as {id}, the AI is told all of them. To make a live condition, write an expression in the third box of a guard below, for example nights == 1.']));
    out.push(h('p', { class: 'hint' }, ['Double-click the canvas to add a state. Drag a node to move it. Drag the round handle on its right edge to connect it. Scroll to zoom, drag the background to pan.']));
    return out.concat(libraryList('Events', 'event'), libraryList('Actions', 'action'), libraryList('Guards', 'guard'));
  }

  function renderInspector() {
    const box = $('inspector');
    box.replaceChildren(h('h3', {}, ['Inspector']));
    let nodes;
    if (selected && selected.kind === 'state') nodes = stateForm(M.find(scheme.states, selected.id));
    else if (selected && selected.kind === 'transition') nodes = transitionForm(M.find(scheme.transitions, selected.id));
    else nodes = processForm();
    nodes.forEach((n) => box.append(n));
  }

  // ---------- validation ----------
  function scheduleValidate() {
    if (scenarioReport) { scenarioReport = null; renderProblems(); }   // the scheme changed: the old test result is stale
    clearTimeout(validateTimer);
    validateTimer = setTimeout(validateNow, 350);
  }

  async function validateNow() {
    try {
      const data = await api('validate', { method: 'POST', body: JSON.stringify({ scheme }) });
      problems = data;
      const badge = $('status');
      if (data.ok) { badge.textContent = 'valid'; badge.className = 'badge ok'; }
      else { badge.textContent = data.errors.length + ' error' + (data.errors.length === 1 ? '' : 's'); badge.className = 'badge bad'; }
    } catch (err) {
      const badge = $('status');
      badge.textContent = 'server offline';
      badge.className = 'badge bad';
    }
    renderProblems();
    return problems;
  }

  function jumpToProblem(message) {
    const tokens = (message.match(/'([a-z][a-z0-9_]*)'/g) || []).map((t) => t.slice(1, -1));
    for (const id of tokens) {
      if (M.find(scheme.states, id)) { select({ kind: 'state', id }); return; }
      if (M.find(scheme.transitions, id)) { select({ kind: 'transition', id }); return; }
    }
  }

  function chatStale() {
    return chatKey !== schemeKey();
  }

  function schemeKey() {
    const copy = Object.assign({}, scheme);
    delete copy.layout;                // moving a phase on the canvas does not change what the bot does
    return JSON.stringify(copy);
  }

  function renderChatTest(box) {
    const r = chatReport;
    const s = r.summary;
    box.append(h('h3', {}, ['Chat test']));
    if (chatStale()) box.append(h('div', { class: 'problem warning', onclick: () => runChatTest() }, ['The graph changed after this test. Click to run it again.']));
    const pct = s.guest_messages ? (s.understood === s.guest_messages ? '100' : Math.min(99.9, Math.floor(1000 * s.understood / s.guest_messages) / 10)) : 0;
    box.append(h('p', { class: 'hint' }, [s.chats + ' chats, ' + s.guest_messages + ' guest messages written like real guests' + (s.typos ? ' (half with a typo)' : '') +
      '. The bot understood ' + s.understood + ' (' + pct + '%).' + (s.silent ? ' ' + s.silent + ' time(s) it went on without text (left to the AI).' : '')]));
    box.append(h('div', { class: 'problem ' + (s.failures ? 'error' : 'fine') },
      [s.failures ? s.failures + ' failure(s), ' + r.failures.filter((f) => f.kind !== 'silent').length + ' different. Red phases on the graph: click a failure to see it and its chat.'
        : 'No failures: every guest message was understood.']));
    box.append(h('div', { class: 'btn-row' }, [
      check('With typos', chatTypos, (v) => { chatTypos = v; runChatTest(); }),
      button('Run again', () => runChatTest()),
      button('Save notes (.txt)', saveChatNotes),
      button('Hide', () => { chatReport = null; render(); }),
    ]));
    r.failures.forEach((f, i) => {
      if (f.kind === 'silent' && chatOpen !== i) return;          // silent steps are counted above, not listed
      const open = chatOpen === i;
      const item = h('div', { class: 'problem ' + (f.kind === 'silent' ? 'warning' : 'error') + ' chat-failure', onclick: () => {
        chatOpen = open ? -1 : i;
        if (M.find(scheme.states, f.phase)) { select({ kind: 'state', id: f.phase }); focusState(f.phase); } else renderProblems();
        const shown = document.querySelector('.chat-detail');
        if (shown) shown.previousElementSibling.scrollIntoView({ block: 'start' });
      } }, [h('b', {}, [f.phase_name + ': ']), '"' + f.message + '" — ' + f.kind_text + (f.times > 1 ? ' (' + f.times + ' times)' : '')]);
      box.append(item);
      if (open) {
        box.append(h('div', { class: 'chat-detail' }, [
          h('p', {}, ['Guest meant: ' + f.event_name + ' → ' + f.expected_name + '. ' + f.detail + '.']),
          h('p', {}, ['Fix: ' + f.hint]),
          h('p', { class: 'hint' }, ['The bot understands here: ' + (f.allowed.join('; ') || 'nothing')]),
          h('pre', {}, [f.path]),
          h('pre', {}, [f.chat]),
        ]));
      }
    });
  }

  function renderProblems() {
    const box = $('problems');
    box.replaceChildren();
    if (chatReport) renderChatTest(box);
    if (scenarioReport) {
      const r = scenarioReport;
      const s = r.summary || {};
      box.append(h('h3', {}, ['Scenario test']));
      if (s.situations) {
        box.append(h('p', { class: 'hint' }, [s.situations + ' situations checked from ' + (s.starts || 1) + ' start variant(s). Phases reached: ' +
          s.phases_reached + ' of ' + s.phases_total + '. Arrows taken: ' + s.arrows_taken + ' of ' + s.arrows_total + '.']));
        (s.finals || []).forEach((f) => box.append(h('p', { class: 'hint' },
          ['Shortest way to "' + f.name + '": ' + (f.shortest_scenario.join(' → ') || '(start)')])));
      }
      box.append(h('div', { class: 'problem ' + (r.ok ? 'fine' : 'error') },
        [r.ok ? 'All scenarios work.' + (r.warnings.length ? ' ' + r.warnings.length + ' place(s) where the bot needs help.' : '')
          : r.errors.length + ' error(s) found. Click one to see it on the graph.']));
      if (s.variants && s.variants.length > 1) {
        box.append(h('p', { class: 'hint' }, [s.variants.length + ' variations of the live conditions were tested:']));
        s.variants.forEach((v, i) => box.append(h('p', { class: 'hint' }, [(i + 1) + '. ' + (v.live || v.conditions.join(', '))])));
      }
      if (s.chats) {
        box.append(h('p', { class: 'hint' }, [s.chats_ok + ' of ' + s.chats + ' test chats (played as the guest) ended as expected.' +
          (s.by_hand_steps ? ' ' + s.by_hand_steps + ' guest step(s) had no rule and were pressed by hand.' : '')]));
        box.append(h('button', { onclick: saveReport }, ['Save the full report with all chats']));
      }
      const jump = (p) => {
        if (p.transition && M.find(scheme.transitions, p.transition)) select({ kind: 'transition', id: p.transition });
        else if (p.state && M.find(scheme.states, p.state)) { select({ kind: 'state', id: p.state }); focusState(p.state); }
      };
      r.errors.forEach((p) => box.append(h('div', { class: 'problem error', onclick: () => jump(p) }, [p.message])));
      r.warnings.forEach((p) => box.append(h('div', { class: 'problem warning', onclick: () => jump(p) }, [p.message])));
    }
    box.append(h('h3', {}, ['Problems']));
    if (!problems.errors.length && !problems.warnings.length) {
      box.append(h('p', { class: 'hint' }, ['No problems found.']));
      return;
    }
    problems.errors.forEach((m) => box.append(h('div', { class: 'problem error', onclick: () => jumpToProblem(m) }, [m])));
    problems.warnings.forEach((m) => box.append(h('div', { class: 'problem warning', onclick: () => jumpToProblem(m) }, [m])));
  }

  function saveReport() {
    if (!scenarioReport || !scenarioReport.report_text) return;
    const link = h('a', { href: URL.createObjectURL(new Blob([scenarioReport.report_text], { type: 'text/plain' })), download: 'scenario_test_report.txt' }, []);
    document.body.append(link); link.click(); link.remove();
  }

  function saveChatNotes() {
    if (!chatReport) return;
    const link = h('a', { href: URL.createObjectURL(new Blob([chatReport.report_text], { type: 'text/plain' })), download: 'chat_test_notes.txt' }, []);
    document.body.append(link); link.click(); link.remove();
  }

  async function runChatTest() {
    const btn = $('btnChatTest');
    btn.disabled = true;
    try {
      const key = schemeKey();
      chatReport = await api('chattest', { method: 'POST', body: JSON.stringify({ scheme, rounds: 3, typos: chatTypos }) });
      chatKey = key;
      chatOpen = -1;
      render();
      $('problems').scrollIntoView({ block: 'start' });
    } catch (err) { alert('Could not run the chat test:\n' + err.message); }
    btn.disabled = false;
  }

  async function testScenarios() {
    const btn = $('btnTest');
    btn.disabled = true;
    try {
      scenarioReport = await api('scenarios', { method: 'POST', body: JSON.stringify({ scheme }) });
      renderProblems();
      $('problems').scrollIntoView({ block: 'start' });
    } catch (err) { alert('Could not run the test:\n' + err.message); }
    btn.disabled = false;
  }

  // ---------- server ----------
  async function api(path, opts) {
    const options = Object.assign({ headers: { 'Content-Type': 'application/json' } }, opts || {});
    const res = await fetch(path, options);
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    if (!res.ok) {
      let msg = data && data.error ? data.error : 'HTTP ' + res.status;
      if (data && data.errors && data.errors.length) msg += '\n- ' + data.errors.join('\n- ');
      throw new Error(msg);
    }
    return data;
  }

  async function refreshFiles(selectName) {
    try {
      const data = await api('schemes');
      const list = $('fileList');
      list.replaceChildren();
      data.schemes.forEach((s) => list.append(h('option', { value: s.name }, [s.name])));
      if (selectName) list.value = selectName;
    } catch (err) { /* offline */ }
  }

  async function loadTemplates() {
    try {
      const data = await api('templates');
      const list = $('templateList');
      list.replaceChildren();
      data.templates.forEach((t) => list.append(h('option', { value: t.name }, ['Template: ' + t.title])));
      $('btnTemplate').disabled = !data.templates.length;
      if (!data.templates.length) list.append(h('option', { value: '' }, ['No templates']));
    } catch (err) { /* offline */ }
  }

  async function useTemplate() {
    const name = $('templateList').value;
    if (!name) return;
    if (dirty && !confirm('Discard unsaved changes?')) return;
    try {
      const data = await api('templates/' + name);
      history.clear();
      replaceScheme(data.scheme, false);
      currentFile = '';
      setDirty(true);
      render();
      requestAnimationFrame(fit);
      setAssistantStatus('Template opened as a copy. Press Save to keep it under your own name.', false);
    } catch (err) { alert('Could not open template:\n' + err.message); }
  }

  function cleanName(name) {
    return String(name).replace(/\.json$/i, '').replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 64);
  }

  async function save(asNew) {
    let name = currentFile;
    if (!name || asNew) {
      const proposed = prompt('File name (letters, digits, - and _):', currentFile || M.slug(scheme.name));
      if (!proposed) return;
      name = proposed;
    }
    name = cleanName(name);
    if (!name) return;
    await validateNow();
    let allowInvalid = false;
    if (!problems.ok) {
      if (!confirm('The scheme has errors. Save it as a draft anyway? A business app will refuse to load it until they are fixed.')) return;
      allowInvalid = true;
    }
    try {
      await api('schemes/' + name, { method: 'PUT', body: JSON.stringify({ scheme, allow_invalid: allowInvalid }) });
      currentFile = name;
      setDirty(false);
      await refreshFiles(name);
      render();
    } catch (err) { alert('Could not save:\n' + err.message); }
  }

  async function openFile(name) {
    if (!name) return;
    if (dirty && !confirm('Discard unsaved changes?')) return;
    try {
      const data = await api('schemes/' + name);
      history.clear();
      replaceScheme(data.scheme, false);
      currentFile = name;
      setDirty(false);
      render();
      requestAnimationFrame(fit);
      try { localStorage.setItem('wf_last_file', name); } catch (e) { /* storage unavailable */ }
    } catch (err) { alert('Could not open:\n' + err.message); }
  }

  function setAssistantStatus(text, isError) {
    const el = $('assistantStatus');
    el.textContent = text;
    el.className = isError ? 'error' : '';
  }

  function setBusy(b) {
    busy = b;
    $('btnModify').disabled = b;
    $('btnGenerate').disabled = b;
  }

  async function askAI(mode) {
    if (busy) return;
    const text = $('prompt').value.trim();
    if (!text) { setAssistantStatus('Write an instruction first.', true); return; }
    setBusy(true);
    setAssistantStatus('Asking the assistant. This can take a minute...', false);
    try {
      const body = mode === 'generate' ? { prompt: text } : { scheme, instruction: text };
      const data = await api(mode === 'generate' ? 'generate' : 'modify', { method: 'POST', body: JSON.stringify(body) });
      const next = M.normalize(data.scheme);
      const summary = M.describeDiff(M.diff(scheme, next));
      const oldLayout = scheme.layout || {};
      history.record(scheme);
      Object.keys(oldLayout).forEach((id) => {
        if (mode === 'modify' && M.find(next.states, id) && !next.layout[id]) next.layout[id] = oldLayout[id];
      });
      scheme = M.ensureLayout(next);
      selected = null;
      setDirty(true);
      render();
      scheduleValidate();
      if (mode === 'generate') requestAnimationFrame(fit);
      setAssistantStatus('Done in ' + data.attempts + ' attempt(s). Undo restores the previous graph.\n' + summary
        + (data.warnings && data.warnings.length ? '\nWarnings: ' + data.warnings.length : ''), false);
    } catch (err) {
      setAssistantStatus(err.message, true);
    } finally {
      setBusy(false);
    }
  }

  async function restartAI() {
    const btn = $('btnRestartAI');
    if (!confirm('Restart Ollama and reload the AI models? Requests in progress will stop. This can take a few minutes.')) return;
    btn.disabled = true;
    btn.textContent = 'Restarting AI...';
    setAssistantStatus('Restarting Ollama and loading the models again. This can take a few minutes...', false);
    try {
      const res = await fetch('ai/restart', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      let data = null;
      try { data = await res.json(); } catch (e) { /* not JSON */ }
      const steps = data && data.steps ? data.steps.map((s) => '- ' + s).join('\n') : '';
      if (res.ok && data && data.ok) setAssistantStatus('AI restarted.\n' + steps, false);
      else setAssistantStatus('AI restart failed: ' + ((data && data.error) || 'HTTP ' + res.status) + (steps ? '\n' + steps : ''), true);
    } catch (err) {
      setAssistantStatus('AI restart failed: ' + err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = 'Restart AI';
    }
  }

  // ---------- toolbar ----------
  $('btnRestartAI').addEventListener('click', restartAI);
  $('btnModify').addEventListener('click', () => askAI('modify'));
  $('btnGenerate').addEventListener('click', () => {
    if (dirty && !confirm('Generate a new graph? Your current graph stays available through Undo.')) return;
    askAI('generate');
  });
  $('btnUndo').addEventListener('click', undo);
  $('btnRedo').addEventListener('click', redo);
  $('btnFit').addEventListener('click', fit);
  $('btnTest').addEventListener('click', testScenarios);
  $('btnChatTest').addEventListener('click', () => runChatTest());
  $('btnLayout').addEventListener('click', () => { mutate((s) => { s.layout = M.autoLayout(s); }); fit(); });
  const linesButton = () => {
    $('btnLines').classList.toggle('on', showAllLines);
    $('btnLines').textContent = showAllLines ? 'All lines: on' : 'All lines: off';
  };
  linesButton();
  $('btnLines').addEventListener('click', () => {
    showAllLines = !showAllLines;
    try { localStorage.setItem('wf_all_lines', showAllLines ? '1' : ''); } catch (e) { /* storage unavailable */ }
    linesButton();
    renderGraph();
  });
  $('btnSave').addEventListener('click', () => save(false));
  $('btnSaveAs').addEventListener('click', () => save(true));
  $('btnOpen').addEventListener('click', () => openFile($('fileList').value));
  $('btnTemplate').addEventListener('click', useTemplate);
  $('btnNew').addEventListener('click', () => {
    if (dirty && !confirm('Discard unsaved changes?')) return;
    history.clear();
    currentFile = '';
    replaceScheme(M.newScheme(), false);
    setDirty(false);
    render();
  });
  $('btnDownload').addEventListener('click', () => {
    const blob = new Blob([JSON.stringify(scheme, null, 2) + '\n'], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = (currentFile || M.slug(scheme.name)) + '.json';
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
  // the bot's answers as a text file: download, edit in Notepad, load back (server side: answers_file.py)
  $('btnAnswers').addEventListener('click', async () => {
    try {
      const d = await api('answers/export', { method: 'POST', body: JSON.stringify({ scheme }) });
      const url = URL.createObjectURL(new Blob(['\ufeff' + d.text.replace(/\n/g, '\r\n')], { type: 'text/plain;charset=utf-8' }));
      const a = h('a', { href: url, download: 'answers_' + (currentFile || M.slug(scheme.name)) + '.txt' }, []);
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) { alert('Could not make the answers file:\n' + err.message); }
  });
  $('btnLoadAnswers').addEventListener('click', () => $('answersInput').click());
  $('answersInput').addEventListener('change', async (ev) => {
    const file = ev.target.files[0];
    ev.target.value = '';
    if (!file) return;
    try {
      const d = await api('answers/import', { method: 'POST', body: JSON.stringify({ scheme, text: await file.text() }) });
      if (d.changed.length) {
        mutate((s) => { Object.keys(s).forEach((k) => { delete s[k]; }); Object.assign(s, d.scheme); });
        if (window.Emulator) window.Emulator.restart();
      }
      alert((d.changed.length ? 'Changed answers: ' + d.changed.length + '. Check them, then press Save (Undo takes them back).'
        : 'No changed answers in this file.') + (d.problems.length ? '\n\n' + d.problems.join('\n') : ''));
    } catch (err) { alert('The answers were not loaded:\n' + err.message); }
  });
  $('btnUpload').addEventListener('click', () => $('fileInput').click());
  $('fileInput').addEventListener('change', (ev) => {
    const file = ev.target.files[0];
    ev.target.value = '';
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const data = JSON.parse(reader.result);
        if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('not a scheme object');
        replaceScheme(data, true);
        currentFile = cleanName(file.name);
        setDirty(true);
        render();
      } catch (err) { alert('That file is not a valid scheme: ' + err.message); }
    };
    reader.readAsText(file);
  });

  // ---------- hooks for the emulator (chat.js) ----------
  window.Editor = {
    getScheme: () => JSON.parse(JSON.stringify(scheme)),
    setActiveState: (id) => { activeState = id || null; render(); },
    focusState,
    api, h, fit,
  };

  // ---------- start ----------
  render();
  refreshFiles().then(() => {
    // open the scheme used last time; on the first visit open the first saved scheme
    const names = Array.from($('fileList').options).map((o) => o.value);
    let last = '';
    try { last = localStorage.getItem('wf_last_file') || ''; } catch (e) { /* storage unavailable */ }
    const pick = names.indexOf(last) !== -1 ? last : names[0];
    if (pick) { $('fileList').value = pick; openFile(pick); }
  });
  loadTemplates();
  validateNow();
  requestAnimationFrame(fit);
})();
