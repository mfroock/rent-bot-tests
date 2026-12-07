/* Pure logic of the blueprint editor: editing a scheme, layout, edge geometry, undo history.
   No DOM here, so it can be tested with Node. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.Model = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const NODE_W = 190;
  const NODE_H = 72;
  const LISTS = { state: 'states', event: 'events', action: 'actions', guard: 'guards', transition: 'transitions', timer: 'timers' };

  const find = (list, id) => (list || []).find((x) => x.id === id);
  const ids = (list) => (list || []).map((x) => x.id);

  function slug(text) {
    let s = String(text == null ? '' : text).toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
    if (!s) s = 'item';
    if (!/^[a-z]/.test(s)) s = 'x_' + s;
    return s.slice(0, 60);
  }

  function uniqueId(base, taken) {
    const b = slug(base);
    let id = b;
    let n = 2;
    while (taken.indexOf(id) !== -1) { id = b + '_' + n; n++; }
    return id;
  }

  function numbered(prefix, taken) {
    let n = 1;
    while (taken.indexOf(prefix + n) !== -1) n++;
    return prefix + n;
  }

  function normalize(s) {
    ['states', 'events', 'transitions', 'timers', 'actions', 'guards'].forEach((k) => { if (!Array.isArray(s[k])) s[k] = []; });
    if (!s.layout || typeof s.layout !== 'object' || Array.isArray(s.layout)) s.layout = {};
    if (!s.schema_version) s.schema_version = '1.0';
    if (typeof s.name !== 'string') s.name = '';
    return s;
  }

  function newScheme(name) {
    return {
      schema_version: '1.0',
      name: name || 'New process',
      description: '',
      initial_state: 'start',
      states: [
        { id: 'start', name: 'Start', description: '' },
        { id: 'done', name: 'Done', description: '', terminal: true },
      ],
      events: [{ id: 'next', name: 'Next', description: '', source: 'system' }],
      transitions: [{ id: 't1', from: 'start', event: 'next', to: 'done' }],
      timers: [],
      actions: [],
      guards: [],
      layout: { start: { x: 80, y: 120 }, done: { x: 380, y: 120 } },
    };
  }

  function isUsed(s, kind, id) {
    if (kind === 'event') return s.transitions.some((t) => t.event === id) || s.timers.some((t) => t.event === id);
    if (kind === 'action') return s.transitions.some((t) => (t.actions || []).includes(id)) || s.states.some((st) => (st.on_enter || []).includes(id));
    if (kind === 'guard') return s.transitions.some((t) => t.guard === id || (t.set_facts && id in t.set_facts)) || !!(s.initial_facts && id in s.initial_facts);
    return false;
  }

  function renameItem(s, kind, oldId, newRaw) {
    const item = find(s[LISTS[kind]], oldId);
    if (!item) return null;
    const newId = slug(newRaw);
    if (newId === oldId) return oldId;
    if (ids(s[LISTS[kind]]).indexOf(newId) !== -1) return null;
    item.id = newId;
    if (kind === 'state') {
      if (s.initial_state === oldId) s.initial_state = newId;
      s.transitions.forEach((t) => { if (t.from === oldId) t.from = newId; if (t.to === oldId) t.to = newId; });
      s.timers.forEach((t) => { if (t.in_state === oldId) t.in_state = newId; });
      if (s.layout && s.layout[oldId]) { s.layout[newId] = s.layout[oldId]; delete s.layout[oldId]; }
    } else if (kind === 'event') {
      s.transitions.forEach((t) => { if (t.event === oldId) t.event = newId; });
      s.timers.forEach((t) => { if (t.event === oldId) t.event = newId; });
    } else if (kind === 'action') {
      s.transitions.forEach((t) => { if (t.actions) t.actions = t.actions.map((a) => (a === oldId ? newId : a)); });
      s.states.forEach((st) => { if (st.on_enter) st.on_enter = st.on_enter.map((a) => (a === oldId ? newId : a)); });
    } else if (kind === 'guard') {
      const move = (o) => { if (o && oldId in o) { o[newId] = o[oldId]; delete o[oldId]; } };
      s.transitions.forEach((t) => { if (t.guard === oldId) t.guard = newId; move(t.set_facts); });
      move(s.initial_facts);
    }
    return newId;
  }

  function removeItem(s, kind, id) {
    if (kind === 'event' || kind === 'action' || kind === 'guard') {
      if (isUsed(s, kind, id)) return false;
    }
    if (kind === 'state') {
      s.transitions = s.transitions.filter((t) => t.from !== id && t.to !== id);
      s.timers = s.timers.filter((t) => t.in_state !== id);
      if (s.layout) delete s.layout[id];
    }
    s[LISTS[kind]] = s[LISTS[kind]].filter((x) => x.id !== id);
    if (kind === 'state' && s.initial_state === id) s.initial_state = s.states.length ? s.states[0].id : '';
    return true;
  }

  function addItem(s, kind, props) {
    props = props || {};
    const list = s[LISTS[kind]];
    const id = uniqueId(props.id || props.name || kind, ids(list));
    const item = { id };
    if (kind === 'event') {
      item.name = props.name || id;
      item.description = props.description || '';
      item.source = props.source || 'customer';
    } else {
      item.description = props.description || props.name || '';
    }
    list.push(item);
    return id;
  }

  function addState(s, opts) {
    opts = opts || {};
    const name = opts.name || 'New state';
    const id = uniqueId(name, ids(s.states));
    s.states.push({ id, name, description: '' });
    if (!s.layout) s.layout = {};
    s.layout[id] = { x: opts.x == null ? 80 : opts.x, y: opts.y == null ? 80 : opts.y };
    if (!s.initial_state) s.initial_state = id;
    return id;
  }

  function addTransition(s, from, to, eventId) {
    if (!eventId) eventId = addItem(s, 'event', { name: 'New event', source: 'customer' });
    const id = numbered('t', ids(s.transitions));
    s.transitions.push({ id, from, event: eventId, to });
    return id;
  }

  function updateTransition(s, id, patch) {
    const t = find(s.transitions, id);
    if (!t) return false;
    Object.keys(patch).forEach((k) => {
      if (k === 'guard' && !patch.guard) delete t.guard;
      else if (k === 'actions' && (!patch.actions || !patch.actions.length)) delete t.actions;
      else t[k] = patch[k];
    });
    return true;
  }

  function addTimer(s, stateId) {
    if (!s.events.length) return null;
    const id = uniqueId('timer', ids(s.timers));
    s.timers.push({ id, in_state: stateId, after_seconds: 600, event: s.events[0].id });
    return id;
  }

  // ---------- layout ----------
  const HUB_MIN = 6;           // a state entered from this many other states is a "hub" (cancel, call the admin)
  const GAP_X = NODE_W + 120;  // between columns
  const GAP_Y = NODE_H + 46;   // between states in a column
  const GAP_DUMMY = 26;        // between a long arrow's bend points and their neighbours

  // States entered from many different states. Their arrows would cross the whole graph, so they are left out of
  // the layout's ranking and drawn as short stubs ("→ Отменено") unless all lines are asked for.
  function hubStates(s, min) {
    const limit = min || HUB_MIN;
    const sources = {};
    (s.transitions || []).forEach((t) => {
      if (t.from === t.to) return;
      (sources[t.to] = sources[t.to] || {})[t.from] = true;
    });
    const out = {};
    Object.keys(sources).forEach((id) => {
      if (id !== s.initial_state && Object.keys(sources[id]).length >= limit && find(s.states, id)) out[id] = true;
    });
    return out;
  }

  // Layered left-to-right layout (Sugiyama style): break cycles, rank by longest path, order each column by the
  // barycentre of its neighbours to cut crossings, then straighten. Hubs go in a row under the graph.
  function autoLayout(s) {
    const states = ids(s.states);
    if (!states.length) return {};
    const hubs = hubStates(s);
    const main = states.filter((id) => !hubs[id]);
    const inMain = {};
    main.forEach((id) => { inMain[id] = true; });
    const succ = {};
    main.forEach((id) => { succ[id] = []; });
    (s.transitions || []).forEach((t) => {
      if (t.from !== t.to && inMain[t.from] && inMain[t.to] && succ[t.from].indexOf(t.to) === -1) succ[t.from].push(t.to);
    });

    // 1. remove back edges with a DFS from the initial state, then from every state not reached yet
    const color = {};
    const dag = {};
    main.forEach((id) => { dag[id] = []; });
    const visit = (root) => {
      const stack = [[root, 0]];
      color[root] = 1;
      while (stack.length) {
        const top = stack[stack.length - 1];
        const next = succ[top[0]][top[1]++];
        if (next === undefined) { color[top[0]] = 2; stack.pop(); continue; }
        if (color[next] === 1) continue;               // back edge: closes a cycle
        dag[top[0]].push(next);
        if (!color[next]) { color[next] = 1; stack.push([next, 0]); }
      }
    };
    if (inMain[s.initial_state]) visit(s.initial_state);
    main.forEach((id) => { if (!color[id]) visit(id); });

    // 2. rank = longest path from a source
    const indeg = {};
    main.forEach((id) => { indeg[id] = 0; });
    main.forEach((id) => dag[id].forEach((n) => { indeg[n]++; }));
    const rank = {};
    const queue = main.filter((id) => indeg[id] === 0);
    queue.forEach((id) => { rank[id] = 0; });
    if (inMain[s.initial_state] && rank[s.initial_state] === undefined) rank[s.initial_state] = 0;
    for (let qi = 0; qi < queue.length; qi++) {
      const cur = queue[qi];
      dag[cur].forEach((n) => {
        rank[n] = Math.max(rank[n] || 0, rank[cur] + 1);
        if (--indeg[n] === 0) queue.push(n);
      });
    }
    main.forEach((id) => { if (rank[id] === undefined) rank[id] = 0; });
    // pull each state as close to its successors as possible (shortens long arrows), keeping sources at 0
    for (let k = queue.length - 1; k >= 0; k--) {
      const id = queue[k];
      if (!dag[id].length || rank[id] === 0) continue;
      const minNext = Math.min.apply(null, dag[id].map((n) => rank[n]));
      if (minNext - 1 > rank[id]) rank[id] = minNext - 1;
    }

    // 3. columns, with bend points ("dummies") on arrows that skip columns
    const layers = [];
    const put = (id, r) => { (layers[r] = layers[r] || []).push(id); };
    const order = [];
    const seen = {};
    const bfs = inMain[s.initial_state] ? [s.initial_state] : [];
    main.forEach((id) => { if (rank[id] === 0 && bfs.indexOf(id) === -1) bfs.push(id); });
    for (let i = 0; i < bfs.length; i++) {
      if (seen[bfs[i]]) continue;
      seen[bfs[i]] = true;
      order.push(bfs[i]);
      dag[bfs[i]].forEach((n) => { if (!seen[n]) bfs.push(n); });
    }
    main.forEach((id) => { if (!seen[id]) order.push(id); });
    order.forEach((id) => put(id, rank[id]));
    const up = {};
    const down = {};
    const link = (a, b) => { (down[a] = down[a] || []).push(b); (up[b] = up[b] || []).push(a); };
    const dummy = {};
    let dn = 0;
    main.forEach((id) => dag[id].forEach((n) => {
      let prev = id;
      for (let r = rank[id] + 1; r < rank[n]; r++) {
        const d = '\u0000d' + (dn++);
        dummy[d] = true;
        put(d, r);
        link(prev, d);
        prev = d;
      }
      link(prev, n);
    }));
    for (let r = 0; r < layers.length; r++) layers[r] = layers[r] || [];

    // 4. order each column by the barycentre of its neighbours, sweeping right then left
    const idx = {};
    const reindex = () => layers.forEach((L) => L.forEach((id, i) => { idx[id] = i; }));
    reindex();
    const bary = (id, nbrs) => {
      const list = nbrs[id] || [];
      if (!list.length) return idx[id];
      return list.reduce((a, n) => a + idx[n], 0) / list.length;
    };
    for (let it = 0; it < 12; it++) {
      const forward = it % 2 === 0;
      const rs = forward ? layers.map((_, i) => i).slice(1) : layers.map((_, i) => i).reverse().slice(1);
      rs.forEach((r) => {
        const nbrs = forward ? up : down;
        const b = {};
        layers[r].forEach((id) => { b[id] = bary(id, nbrs); });
        layers[r].sort((a, c) => b[a] - b[c] || idx[a] - idx[c]);
        layers[r].forEach((id, i) => { idx[id] = i; });
      });
    }

    // 5. y positions: start stacked, then move each state toward its neighbours without overlapping
    const size = (id) => (dummy[id] ? GAP_DUMMY : GAP_Y);
    const y = {};
    layers.forEach((L) => { let acc = 0; L.forEach((id) => { y[id] = acc; acc += size(id); }); });
    const settle = (L, want) => {
      // keep the order; place as close as possible to "want" with the minimal gaps (forward then backward pass)
      const n = L.length;
      if (!n) return;
      const pos = L.map((id) => want[id]);
      for (let i = 1; i < n; i++) pos[i] = Math.max(pos[i], pos[i - 1] + (size(L[i - 1]) + size(L[i])) / 2);
      for (let i = n - 2; i >= 0; i--) pos[i] = Math.min(pos[i], pos[i + 1] - (size(L[i]) + size(L[i + 1])) / 2);
      for (let i = 1; i < n; i++) pos[i] = Math.max(pos[i], pos[i - 1] + (size(L[i - 1]) + size(L[i])) / 2);
      L.forEach((id, i) => { y[id] = pos[i]; });
    };
    for (let it = 0; it < 10; it++) {
      const forward = it % 2 === 0;
      const rs = forward ? layers.map((_, i) => i) : layers.map((_, i) => i).reverse();
      rs.forEach((r) => {
        const want = {};
        layers[r].forEach((id) => {
          const nb = (up[id] || []).concat(down[id] || []);
          want[id] = nb.length ? nb.reduce((a, n) => a + y[n], 0) / nb.length : y[id];
        });
        settle(layers[r], want);
      });
    }

    const out = {};
    let minY = Infinity;
    let maxY = -Infinity;
    main.forEach((id) => { minY = Math.min(minY, y[id]); maxY = Math.max(maxY, y[id]); });
    main.forEach((id) => { out[id] = { x: 80 + rank[id] * GAP_X, y: Math.round(80 + y[id] - minY) }; });

    // 6. hubs: a row under the graph, each under the middle of the states that lead to it
    const hubList = Object.keys(hubs);
    const hx = {};
    hubList.forEach((hId) => {
      const from = (s.transitions || []).filter((t) => t.to === hId && out[t.from]).map((t) => out[t.from].x);
      hx[hId] = from.length ? from.reduce((a, v) => a + v, 0) / from.length : 80;
    });
    hubList.sort((a, b) => hx[a] - hx[b]);
    let lastX = -Infinity;
    const rowY = Math.round(80 + (maxY - minY) + NODE_H + 140);
    hubList.forEach((hId) => {
      const x = Math.max(hx[hId], lastX + NODE_W + 60);
      out[hId] = { x: Math.round(x), y: rowY };
      lastX = x;
    });
    return out;
  }

  const validPos = (p) => !!p && isFinite(p.x) && isFinite(p.y);

  function overlaps(s, pos) {
    return Object.keys(s.layout).some((id) => {
      const p = s.layout[id];
      return validPos(p) && Math.abs(p.x - pos.x) < NODE_W + 30 && Math.abs(p.y - pos.y) < NODE_H + 30;
    });
  }

  function freeSpot(s, base) {
    for (let k = 0; k < 40; k++) {
      const dy = (k === 0 ? 0 : (k % 2 ? 1 : -1) * Math.ceil(k / 2)) * 110;
      const pos = { x: base.x, y: base.y + dy };
      if (!overlaps(s, pos)) return pos;
    }
    return base;
  }

  function ensureLayout(s) {
    normalize(s);
    Object.keys(s.layout).forEach((id) => { if (!find(s.states, id)) delete s.layout[id]; });
    const missing = s.states.filter((st) => !validPos(s.layout[st.id]));
    if (!missing.length) return s;
    if (missing.length === s.states.length) { s.layout = autoLayout(s); return s; }
    missing.forEach((st) => {
      let base = null;
      for (const t of s.transitions) {
        const other = t.from === st.id ? t.to : (t.to === st.id ? t.from : null);
        if (other && validPos(s.layout[other])) {
          base = { x: s.layout[other].x + (t.from === other ? 300 : -300), y: s.layout[other].y };
          break;
        }
      }
      if (!base) {
        let maxX = 0;
        Object.keys(s.layout).forEach((id) => { if (validPos(s.layout[id]) && s.layout[id].x > maxX) maxX = s.layout[id].x; });
        base = { x: maxX + 300, y: 80 };
      }
      s.layout[st.id] = freeSpot(s, base);
    });
    return s;
  }

  function anchor(pos, toward) {
    const cx = pos.x + NODE_W / 2;
    const cy = pos.y + NODE_H / 2;
    const dx = toward.x - cx;
    const dy = toward.y - cy;
    if (dx === 0 && dy === 0) return { x: cx, y: cy };
    const tx = dx === 0 ? Infinity : (NODE_W / 2 + 2) / Math.abs(dx);
    const ty = dy === 0 ? Infinity : (NODE_H / 2 + 2) / Math.abs(dy);
    const t = Math.min(tx, ty);
    return { x: cx + dx * t, y: cy + dy * t };
  }

  const r1 = (v) => Math.round(v * 10) / 10;
  const bez = (p0, c0, c1, p1, t) => {
    const u = 1 - t;
    return {
      x: u * u * u * p0.x + 3 * u * u * t * c0.x + 3 * u * t * t * c1.x + t * t * t * p1.x,
      y: u * u * u * p0.y + 3 * u * u * t * c0.y + 3 * u * t * t * c1.y + t * t * t * p1.y,
    };
  };
  const cubic = (p0, c0, c1, p1) => `M ${r1(p0.x)} ${r1(p0.y)} C ${r1(c0.x)} ${r1(c0.y)} ${r1(c1.x)} ${r1(c1.y)} ${r1(p1.x)} ${r1(p1.y)}`;

  // One drawing per transition. kind: "forward" (left to right), "back" (an arc under the states), "side" (same
  // column), "self" (a loop), "stub" (into a hub, drawn short: chip says where it goes; opts.showAll draws it fully).
  // Ports: the arrows leaving a state are spread along its right edge in the order of their targets, and the arrows
  // entering it along its left edge, so they do not all meet in one point.
  function computeEdges(s, opts) {
    const o = opts || {};
    const pos = s.layout || {};
    const hubs = o.hubs || (o.showAll ? {} : hubStates(s));
    const eventName = (id) => { const e = find(s.events, id); return e && e.name ? e.name : id; };
    const stateName = (id) => { const st = find(s.states, id); return st && st.name ? st.name : id; };
    const cy = (id) => pos[id].y + NODE_H / 2;
    const items = [];
    s.transitions.forEach((t) => {
      const a = pos[t.from];
      const b = pos[t.to];
      if (!validPos(a) || !validPos(b)) return;
      let kind;
      if (t.from === t.to) kind = 'self';
      else if (hubs[t.to] && !o.showAll) kind = 'stub';
      else if (b.x >= a.x + NODE_W + 20) kind = 'forward';
      else if (Math.abs(b.x - a.x) < NODE_W + 20) kind = 'side';
      else kind = 'back';
      items.push({ t, kind, label: (t.auto ? 'auto: ' : '') + eventName(t.event) + (t.guard ? ' [' + t.guard + ']' : '') });
    });

    // ports for forward arrows
    const outs = {};
    const ins = {};
    items.forEach((it) => {
      if (it.kind !== 'forward') return;
      (outs[it.t.from] = outs[it.t.from] || []).push(it);
      (ins[it.t.to] = ins[it.t.to] || []).push(it);
    });
    const spread = (list, key, other) => {
      list.sort((p, q) => cy(other(p)) - cy(other(q)) || (p.t.id < q.t.id ? -1 : 1));
      list.forEach((it, i) => { it[key] = (i + 1) / (list.length + 1); });
    };
    Object.keys(outs).forEach((id) => spread(outs[id], 'outF', (it) => it.t.to));
    Object.keys(ins).forEach((id) => spread(ins[id], 'inF', (it) => it.t.from));

    const pairCount = {};
    const pairIndex = (it) => {
      const k = it.kind + '|' + it.t.from + '|' + it.t.to;
      pairCount[k] = (pairCount[k] || 0) + 1;
      return pairCount[k] - 1;
    };
    const stubIndex = {};
    const stubSlots = {};
    const edges = [];
    items.forEach((it) => {
      const t = it.t;
      const a = pos[t.from];
      const b = pos[t.to];
      const base = { id: t.id, from: t.from, to: t.to, label: it.label, kind: it.kind };
      if (it.kind === 'self') {
        // loops of one state nest; loops with the same event (variants with different guards) share one label
        const i = pairIndex(it);
        const cx = a.x + NODE_W / 2;
        const height = 44 + i * 16;
        const sx = cx - 22 - i * 4;
        const ex = cx + 22 + i * 4;
        const same = items.filter((x) => x.kind === 'self' && x.t.from === t.from && x.t.event === t.event);
        const last = same[same.length - 1] === it;
        edges.push(Object.assign(base, {
          d: `M ${sx} ${a.y} C ${sx - 30} ${a.y - height} ${ex + 30} ${a.y - height} ${ex} ${a.y}`,
          lx: cx, ly: a.y - 0.75 * height - 8,
          label: last ? (same.length > 1 ? '×' + same.length + ' ' + eventName(t.event) : it.label) : '',
          fullLabel: it.label,
        }));
        return;
      }
      if (it.kind === 'stub') {
        // one chip per (state, hub); several chips of one state stack under it
        const key = t.from + '>' + t.to;
        if (stubIndex[key] === undefined) {
          stubSlots[t.from] = (stubSlots[t.from] || 0) + 1;
          stubIndex[key] = stubSlots[t.from] - 1;
        }
        const k = stubIndex[key];
        const sx = a.x + NODE_W - 24 - k * 14;
        const p0 = { x: sx, y: a.y + NODE_H };
        const chip = { x: a.x + NODE_W - 8, y: a.y + NODE_H + 22 + k * 22, text: '→ ' + stateName(t.to), key };
        edges.push(Object.assign(base, {
          d: `M ${p0.x} ${p0.y} L ${p0.x} ${chip.y}`, chip, lx: chip.x, ly: chip.y,
        }));
        return;
      }
      const i = pairIndex(it);
      if (it.kind === 'forward') {
        const p0 = { x: a.x + NODE_W, y: a.y + NODE_H * it.outF };
        const p1 = { x: b.x - 2, y: b.y + NODE_H * it.inF };
        const dx = Math.max(60, (p1.x - p0.x) * 0.45);
        const c0 = { x: p0.x + dx, y: p0.y + i * 18 };
        const c1 = { x: p1.x - dx, y: p1.y + i * 18 };
        const m = bez(p0, c0, c1, p1, 0.5);
        edges.push(Object.assign(base, { d: cubic(p0, c0, c1, p1), lx: m.x, ly: m.y - 5 }));
        return;
      }
      if (it.kind === 'side') {
        // same column: an arc on the right side
        const p0 = { x: a.x + NODE_W, y: cy(t.from) + 8 };
        const p1 = { x: b.x + NODE_W + 2, y: cy(t.to) - 8 };
        const out = 60 + Math.abs(p1.y - p0.y) * 0.12 + i * 22;
        const c0 = { x: p0.x + out, y: p0.y };
        const c1 = { x: p1.x + out, y: p1.y };
        const m = bez(p0, c0, c1, p1, 0.5);
        edges.push(Object.assign(base, { d: cubic(p0, c0, c1, p1), lx: m.x + 4, ly: m.y - 5 }));
        return;
      }
      // back: from the bottom of the source to the bottom of the target, as an arc under both
      const p0 = { x: a.x + NODE_W / 2 + 18, y: a.y + NODE_H };
      const p1 = { x: b.x + NODE_W / 2 - 18, y: b.y + NODE_H + 2 };
      const depth = 50 + Math.min(220, Math.abs(p1.x - p0.x) * 0.12) + i * 22;
      const low = Math.max(p0.y, p1.y) + depth;
      const c0 = { x: p0.x, y: low };
      const c1 = { x: p1.x, y: low };
      const m = bez(p0, c0, c1, p1, 0.5);
      edges.push(Object.assign(base, { d: cubic(p0, c0, c1, p1), lx: m.x, ly: m.y + 14 }));
    });
    spreadLabels(edges);
    return edges;
  }

  // Move labels that would cover each other (parallel arrows) up or down a little. Widths are estimated from the
  // text length (the drawing clips labels to 34 characters at 11px).
  function spreadLabels(edges) {
    const placed = [];
    const hit = (b) => placed.some((p) => Math.abs(p.x - b.x) < (p.w + b.w) / 2 + 4 && Math.abs(p.y - b.y) < 13);
    edges.forEach((e) => {
      if (!e.label || e.kind === 'stub') return;
      const w = Math.min(e.label.length, 34) * 6.2;
      const box = { x: e.lx, y: e.ly, w };
      for (let k = 1; k <= 8 && hit(box); k++) box.y = e.ly + (k % 2 ? 1 : -1) * Math.ceil(k / 2) * 14;
      e.ly = box.y;
      placed.push(box);
    });
  }

  function bounds(s) {
    const pts = Object.keys(s.layout || {}).map((id) => s.layout[id]).filter(validPos);
    if (!pts.length) return null;
    const minX = Math.min(...pts.map((p) => p.x)) - 60;
    const minY = Math.min(...pts.map((p) => p.y)) - 90;
    const maxX = Math.max(...pts.map((p) => p.x)) + NODE_W + 140;
    const maxY = Math.max(...pts.map((p) => p.y)) + NODE_H + 120;   // stubs and arcs under the lowest states
    return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
  }

  function diff(a, b) {
    const d = {};
    ['state', 'event', 'action', 'guard'].forEach((kind) => {
      const A = ids(a[LISTS[kind]]);
      const B = ids(b[LISTS[kind]]);
      d[kind + 'Added'] = B.filter((x) => A.indexOf(x) === -1);
      d[kind + 'Removed'] = A.filter((x) => B.indexOf(x) === -1);
    });
    const sig = (t) => [t.from, t.event, t.guard || '', t.to].join('>');
    const TA = (a.transitions || []).map(sig);
    const TB = (b.transitions || []).map(sig);
    d.transitionsAdded = TB.filter((x) => TA.indexOf(x) === -1).length;
    d.transitionsRemoved = TA.filter((x) => TB.indexOf(x) === -1).length;
    return d;
  }

  function describeDiff(d) {
    const parts = [];
    const add = (label, list) => { if (list.length) parts.push(label + ': ' + list.join(', ')); };
    add('Added states', d.stateAdded);
    add('Removed states', d.stateRemoved);
    add('Added events', d.eventAdded);
    add('Removed events', d.eventRemoved);
    add('Added actions', d.actionAdded);
    add('Removed actions', d.actionRemoved);
    add('Added guards', d.guardAdded);
    add('Removed guards', d.guardRemoved);
    if (d.transitionsAdded) parts.push('Added transitions: ' + d.transitionsAdded);
    if (d.transitionsRemoved) parts.push('Removed transitions: ' + d.transitionsRemoved);
    return parts.length ? parts.join('\n') : 'No structural changes.';
  }

  function History(limit) {
    this.limit = limit || 100;
    this.past = [];
    this.future = [];
  }
  History.prototype.recordJSON = function (json) {
    this.past.push(json);
    if (this.past.length > this.limit) this.past.shift();
    this.future = [];
  };
  History.prototype.record = function (s) { this.recordJSON(JSON.stringify(s)); };
  History.prototype.undo = function (current) {
    if (!this.past.length) return null;
    this.future.push(JSON.stringify(current));
    return JSON.parse(this.past.pop());
  };
  History.prototype.redo = function (current) {
    if (!this.future.length) return null;
    this.past.push(JSON.stringify(current));
    return JSON.parse(this.future.pop());
  };
  History.prototype.clear = function () { this.past = []; this.future = []; };

  return {
    NODE_W, NODE_H, LISTS, find, ids, slug, uniqueId, normalize, newScheme, isUsed, renameItem, removeItem, addItem,
    addState, addTransition, updateTransition, addTimer, autoLayout, hubStates, ensureLayout, computeEdges, bounds, diff,
    describeDiff, History,
  };
});
