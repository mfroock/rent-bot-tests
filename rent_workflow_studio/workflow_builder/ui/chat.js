/* Chat with the bot: you write as the guest, the bot follows the graph in the editor.
   Optional AI supervisor (Qwen) checks every turn and steps in when the bot goes wrong. */
(function () {
  'use strict';
  const E = window.Editor;
  const h = E.h;
  const $ = (id) => document.getElementById(id);

  let session = null;
  let position = null;
  let image = null;
  let busy = false;
  let factsOpen = false;
  let liveOpen = false;

  function pref(key, value) {
    try {
      if (value === undefined) return localStorage.getItem(key);
      localStorage.setItem(key, value);
    } catch (e) { /* storage unavailable */ }
    return null;
  }

  function add(kind, text, cls, img) {
    if (kind === 'assistant') {
      $('emuLog').append(h('div', { class: 'who' + (cls === 'ai' ? ' ai' : '') }, [cls === 'ai' ? 'AI (Qwen)' : 'Bot']));
    }
    const el = h('div', { class: (kind === 'note' ? 'note' : 'msg ' + kind) + (cls ? ' ' + cls : '') }, []);
    if (img) { const i = document.createElement('img'); i.src = img; el.append(i); }
    el.append(document.createTextNode(text));
    $('emuLog').append(el);
    $('emuLog').scrollTop = $('emuLog').scrollHeight;
    return el;
  }

  function setBusy(b) {
    busy = b;
    ['emuSend', 'emuPhoto', 'emuRestart'].forEach((id) => { $(id).disabled = b; });
    $('emuEvents').querySelectorAll('button').forEach((x) => { x.disabled = b; });
    showThinking(b);
  }

  // spinner with a seconds counter next to Send/Photo, so a slow AI answer does not look broken
  let thinkingTimer = null;
  function showThinking(on) {
    clearInterval(thinkingTimer);
    thinkingTimer = null;
    $('emuThinking').hidden = !on;
    if (!on) return;
    const started = Date.now();
    const ai = $('emuAI').value;
    const tick = () => {
      const sec = Math.floor((Date.now() - started) / 1000);
      let text = (ai ? 'AI is thinking' : 'Answering') + '... ' + sec + ' s';
      if (sec >= 20) text += ' (still working, big models are slow)';
      $('emuThinkingText').textContent = text;
    };
    tick();
    thinkingTimer = setInterval(tick, 1000);
  }

  function names() {
    const s = E.getScheme();
    const map = { state: {}, event: {} };
    s.states.forEach((x) => { map.state[x.id] = x.name || x.id; });
    s.events.forEach((x) => { map.event[x.id] = x.name || x.id; });
    return map;
  }

  function renderPosition() {
    const box = $('emuState');
    box.replaceChildren();
    const ev = $('emuEvents');
    ev.replaceChildren();
    if (!session || !position) {
      box.textContent = 'No conversation yet.';
      E.setActiveState(null);
      return;
    }
    const steps = position.path.length;
    box.append(h('div', {}, ['Phase ' + steps + (position.terminal ? ' · finished' : '')]));
    box.append(h('div', { id: 'emuPhase', title: position.state }, [position.state_name]));
    if (position.state_description) box.append(h('div', {}, [position.state_description]));
    if (steps > 1) {
      const path = h('div', { id: 'emuPath', title: 'Phases the bot has passed' }, []);
      const shown = position.path.slice(-5);
      if (position.path.length > shown.length) path.append('… → ');
      shown.forEach((p, i) => {
        if (i) path.append(' → ');
        path.append(i === shown.length - 1 ? h('b', {}, [p.name]) : p.name);
      });
      box.append(path);
    }
    if ((position.variables || []).length) {
      const liveBox = h('details', { id: 'emuLive' }, [h('summary', { class: 'cap', title: 'Data the bot knows without asking the guest. Change a value to test another variation.' },
        ['Live conditions (' + position.variables.length + ')'])]);
      liveBox.open = liveOpen;
      liveBox.addEventListener('toggle', () => { liveOpen = liveBox.open; });
      position.variables.forEach((v) => {
        let control;
        const apply = (val) => { session.data = session.data || {}; session.data[v.id] = val; refresh(); };
        if (v.type === 'choice') {
          control = h('select', { id: 'live_' + v.id, onchange: (e) => apply(e.target.value) }, v.options.map((o) => h('option', { value: o.value }, [o.label])));
          control.value = v.value;
        } else {
          const text = v.type === 'text';
          control = h('input', { type: text ? 'text' : 'number', id: 'live_' + v.id, value: String(v.value),
            onchange: (e) => apply(text ? e.target.value : (Number(e.target.value) || 0)) });
        }
        liveBox.append(h('div', { class: 'opt-row' }, [h('span', {}, [v.name + (v.auto ? ' (auto)' : '') + ':']), control]));
      });
      box.append(liveBox);
    }
    (position.start_options || []).forEach((opt) => {
      const sel = h('select', { title: 'Known before the chat starts. Changing it changes the facts now.',
        onchange: (e) => { opt.facts.forEach((f) => { session.facts[f.id] = f.id === e.target.value; }); renderPosition(); } },
        opt.facts.map((f) => h('option', { value: f.id }, [f.label])));
      const cur = opt.facts.filter((f) => session.facts[f.id] === true)[0];
      sel.value = cur ? cur.id : opt.facts[0].id;
      box.append(h('div', { class: 'opt-row' }, [h('span', {}, [(opt.name || 'Option') + ':']), sel]));
    });
    if (position.guards.length) {
      const facts = h('div', { id: 'emuFacts', title: 'Facts (guards). Click to switch one by hand.' }, []);
      const wrap = position.guards.length > 4 ? h('details', {}, [h('summary', {}, ['Facts: ' +
        position.guards.filter((g) => session.facts[g] === true).length + ' of ' + position.guards.length + ' are true'])]) : null;
      if (wrap) { wrap.open = factsOpen; wrap.addEventListener('toggle', () => { factsOpen = wrap.open; }); }
      position.guards.forEach((g) => {
        const on = session.facts[g] === true;
        const isLive = (position.live_guards || []).indexOf(g) !== -1;
        const chip = h('button', { class: 'chip' + (on ? ' on' : '') + (isLive ? ' live' : ''),
          onclick: () => { if (!isLive) { session.facts[g] = !on; renderPosition(); } } }, [(on ? '✓ ' : '✗ ') + g]);
        if (isLive) chip.title = 'Live condition: computed from the live data above';
        facts.append(chip);
      });
      if (wrap) { wrap.append(facts); box.append(wrap); } else box.append(facts);
    }
    if (position.allowed_events.length) {
      ev.append('Simulate:');
      const timerEvents = {};
      position.timers.forEach((t) => { timerEvents[t.event] = t.after_seconds; });
      position.allowed_events.forEach((e) => {
        const label = (e.id in timerEvents ? '⏱ ' : '') + e.name + (e.id in timerEvents ? ' (' + timerEvents[e.id] + 's)' : '');
        ev.append(h('button', { title: e.id + ' · source: ' + e.source + '. Fires the event directly.',
          onclick: () => turn({ event: e.id }) }, [label]));
      });
      const noRules = position.allowed_events.filter((e) => e.source === 'customer' && !e.has_rules).map((e) => e.name);
      if (noRules.length && !$('emuAI').value) {
        ev.append(h('div', { class: 'hint', style: 'width:100%' },
          ['The bot has no rules yet for: ' + noRules.join(', ') + '. Click the arrow on the graph and fill in "Guest says", or switch the AI on.']));
      }
    }
    E.setActiveState(position.state);
    if ($('emuFollow').checked) E.focusState(position.state);
  }

  function traceText(t) {
    const n = names();
    const evName = (id) => n.event[id] || id;
    const parts = [];
    if (t.rule_ambiguous) parts.push('Bot: several rules matched (' + t.rule_ambiguous.map(evName).join(', ') + '), no decision');
    else if ('rule' in t) parts.push(t.rule ? 'Bot rule matched: ' + evName(t.rule) : 'Bot: no rule matched');
    if (t.ai) {
      const why = t.ai.reason ? ' (' + t.ai.reason + ')' : '';
      if (t.ai.verdict === 'agreed') parts.push('AI checked: agrees');
      else if (t.ai.verdict === 'took_over' && t.to) parts.push('AI wrote the reply' + why);
      else if (t.ai.verdict === 'corrected') parts.push('AI corrected the bot → ' + evName(t.ai.event) + why);
      else if (t.ai.verdict === 'took_over') parts.push('AI took over' + why);
      else parts.push('AI: ' + t.ai.reason);
    }
    if (t.steps && t.steps.length) {
      parts.push((n.state[t.from] || t.from) + t.steps.map((s) => ' → ' + (s.auto ? '(auto) ' : '') + (n.state[s.to] || s.to)).join(''));
      if (t.auto_stopped) parts.push('Auto steps stopped: ' + t.auto_stopped);
    }
    else if (t.refused) parts.push('Refused: ' + t.refused);
    else if (t.event) parts.push('State unchanged');
    if (t.actions && t.actions.length) parts.push('Actions for your app: ' + t.actions.join(', '));
    if (t.silent) parts.push('No reply: ' + t.silent);
    return parts.join('\n');
  }

  async function call(body) {
    const data = await E.api('chat', { method: 'POST',
      body: JSON.stringify(Object.assign({ scheme: E.getScheme(), ai: $('emuAI').value || false }, body)) });
    session = data.session;
    position = data.position;
    $('emuEngine').textContent = data.engine === 'langgraph' ? 'LangGraph' : 'built-in';
    $('emuEngine').className = 'badge' + (data.engine === 'langgraph' ? ' ok' : '');
    return data;
  }

  let restartAgain = false;

  function autoData() {
    // values the clock can give; the server ignores ids the scheme does not have
    const now = new Date();
    const kinds = { hour: now.getHours(), minute: now.getMinutes(), day: now.getDate(), month: now.getMonth() + 1,
      weekday: ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'][now.getDay()] };
    const data = {};
    (E.getScheme().variables || []).forEach((v) => { if (v.auto && v.auto in kinds) data[v.id] = kinds[v.auto]; });
    return data;
  }

  async function refresh() {
    // live data changed: let the server recompute the live conditions
    if (busy || !session) return;
    setBusy(true);
    try { await call({ session }); } catch (err) { add('note', err.message, 'bad'); }
    setBusy(false);
    renderPosition();
  }

  async function restart() {
    if (busy) { restartAgain = true; return; }
    $('emuLog').replaceChildren();
    session = null; position = null; image = null; $('emuAttach').textContent = '';
    setBusy(true);
    try {
      await call({ data: autoData() });
      add('note', 'New conversation. Write as the guest. Simulate buttons are for things the guest does not do (system, manager, timer).');
    } catch (err) {
      add('note', err.message, 'bad');
    } finally {
      setBusy(false);
      renderPosition();
      if (restartAgain) { restartAgain = false; restart(); }
    }
  }

  async function turn(body) {
    if (busy) return;
    if (!session) { await restart(); if (!session) return; }
    setBusy(true);
    const wait = add('note', '...');
    try {
      const data = await call(Object.assign({ session }, body));
      wait.remove();
      const t = data.trace || {};
      const text = traceText(t);
      const bad = t.refused || t.rule_ambiguous || (t.ai && t.ai.verdict === 'error') || (t.silent && !t.to);
      if (text) add('note', text, bad ? 'bad' : (t.to ? 'ok' : ''));
      if (data.ai_error) add('note', data.ai_error, 'bad');
      const n = names();
      const from = t.from || (position && position.state) || '';
      const context = { by: t.reply_by === 'ai' ? 'ai' : 'bot', scheme: E.getScheme().name || '', state: from, state_name: n.state[from] || from,
        guest: body.message || (body.event ? '[step] ' + (n.event[body.event] || body.event) : (body.image ? '[photo]' : '')) };
      (data.messages && data.messages.length ? data.messages : (data.reply ? [data.reply] : []))
        .forEach((m) => {
          add('assistant', m, t.reply_by === 'ai' ? 'ai' : '');
          window.AnswerNotes.attach($('emuLog'), Object.assign({ answer: m }, context));
        });
      $('emuLog').scrollTop = $('emuLog').scrollHeight;
    } catch (err) {
      wait.remove();
      add('note', err.message, 'bad');
    } finally { setBusy(false); renderPosition(); }
  }

  function sendMessage() {
    const text = $('emuText').value.trim();
    if (busy || (!text && !image)) return;
    add('user', text, '', image);
    const body = { message: text };
    if (image) body.image = image;
    $('emuText').value = '';
    image = null; $('emuAttach').textContent = '';
    turn(body);
  }

  function attach(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const img = new Image();
      img.onload = () => {
        const k = Math.min(1, 1280 / Math.max(img.width, img.height));
        const c = document.createElement('canvas');
        c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
        c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
        image = c.toDataURL('image/jpeg', 0.85);
        $('emuAttach').textContent = 'Photo attached: ' + file.name + ' (sent with the next message)';
      };
      img.onerror = () => { $('emuAttach').textContent = 'That file is not an image.'; };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  }

  $('emuSend').addEventListener('click', sendMessage);
  $('emuText').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); }
    e.stopPropagation();
  });
  $('emuRestart').addEventListener('click', restart);
  $('emuPhoto').addEventListener('click', () => $('emuFile').click());
  $('emuFile').addEventListener('change', (e) => { attach(e.target.files[0]); e.target.value = ''; });
  $('btnEmu').addEventListener('click', () => { $('emulator').classList.toggle('hidden'); E.fit(); });
  $('btnChatView').addEventListener('click', () => {
    const on = document.body.classList.toggle('chatmode');
    $('emulator').classList.remove('hidden');
    pref('wf_chatmode', on ? '1' : '0');
    if (position) E.focusState(position.state); else E.fit();
  });
  $('emuAI').value = ['help', 'check'].indexOf(pref('wf_ai_mode')) !== -1 ? pref('wf_ai_mode') : '';
  $('emuAI').addEventListener('change', () => { pref('wf_ai_mode', $('emuAI').value); renderPosition(); });
  $('emuFollow').addEventListener('change', () => { if ($('emuFollow').checked && position) E.focusState(position.state); });
  if (pref('wf_chatmode') === '1') document.body.classList.add('chatmode');

  window.Emulator = { restart };
  renderPosition();
  restart();
})();
