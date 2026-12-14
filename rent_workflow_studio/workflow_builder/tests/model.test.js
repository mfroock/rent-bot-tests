const assert = require('assert');
const M = require('../ui/model.js');
const fs = require('fs');
const ex = JSON.parse(fs.readFileSync(__dirname + '/../templates/apartment_checkin.json', 'utf8'));

const s = M.normalize(JSON.parse(JSON.stringify(ex)));
const laid = M.ensureLayout(s);
assert.ok(s.states.every((st) => laid.layout[st.id] && Number.isFinite(laid.layout[st.id].x)), 'layout for every state');
const edges = M.computeEdges(laid);
assert.strictEqual(edges.length, ex.transitions.length);

assert.ok(edges.every((e) => !/NaN|undefined/.test(e.d)), 'every edge has a path');

// layered layout: no two states on top of each other, the initial state in the first column
const auto = M.autoLayout(laid);
const pts = Object.values(auto);
assert.strictEqual(pts.length, ex.states.length);
pts.forEach((a, i) => pts.forEach((b, j) => {
  if (j > i) assert.ok(Math.abs(a.x - b.x) >= M.NODE_W || Math.abs(a.y - b.y) >= M.NODE_H, 'states overlap');
}));
assert.strictEqual(auto[ex.initial_state].x, Math.min(...pts.map((p) => p.x)));

// a state entered from many states is a hub: its arrows are drawn as stubs unless all lines are asked for
const hub = M.normalize(JSON.parse(JSON.stringify(ex)));
const sink = hub.states.find((st) => st.terminal).id;
const others = hub.states.filter((st) => st.id !== sink).map((st) => st.id);
hub.events.push({ id: 'give_up', name: 'give up', source: 'customer' });
others.forEach((id, i) => hub.transitions.push({ id: 'gu' + i, from: id, event: 'give_up', to: sink }));
M.ensureLayout(hub);
assert.ok(M.hubStates(hub)[sink], 'sink is a hub');
assert.ok(M.computeEdges(hub).some((e) => e.kind === 'stub' && e.chip));
assert.ok(!M.computeEdges(hub, { showAll: true }).some((e) => e.kind === 'stub'));

const n = M.newScheme('X');
assert.strictEqual(n.states.length, 2);

const h = new M.History();
const a = M.newScheme('A');
h.record(a);
assert.ok(h.undo(M.newScheme('B')));
console.log('model.js ok');
