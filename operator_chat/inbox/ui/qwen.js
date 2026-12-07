/* Owner page: "✦ Qwen" window (change apartments with a prompt, rollback points) and the delete confirmation.
   A delete from Qwen or from the MCP server never happens by itself: it waits here for Confirm / Deny. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const { api, h, reload } = window.owner;
  const LABELS = { name: 'Name', address: 'Address', aliases: 'Aliases', avito_item_ids: 'Avito items', intercom: 'Intercom', floor: 'Floor', flat_number: 'Flat number', capacity: 'Max guests', amenities: 'Amenities', directions: 'Directions',
    parking: 'Parking', rules: 'Rules', before_notes: 'Notes (before)', checkin: 'Check-in', wifi: 'Wi-Fi', codes: 'Codes',
    after_notes: 'Notes (after)', private_notes: 'Private notes', active: 'Active', general: 'General (before)',
    general_after: 'General (after)' };
  const shown = new Set();          // pending deletes already asked about in this tab
  let asking = false;

  const fmt = (v) => (Array.isArray(v) ? v.join(', ') : v === true ? 'yes' : v === false ? 'no' : (v || ''));

  function changeBox(c) {
    const what = c.op === 'create' ? 'Added' : 'Changed';
    const rows = Object.entries(c.changes || {}).filter(([, v]) => (c.op === 'create' ? fmt(v.new) !== '' : fmt(v.old) !== fmt(v.new)))
      .map(([k, v]) => h('div', { class: 'qw-field' }, [h('span', { class: 'k' }, [LABELS[k] || k]),
        h('span', {}, [fmt(v.old) && c.op !== 'create' ? h('div', { class: 'qw-old' }, [fmt(v.old)]) : null,
          h('div', { class: 'qw-new' }, [fmt(v.new) || '(empty)'])])]));
    return h('div', { class: 'qw-change' }, [h('b', {}, [what + ': ' + (c.name || '')]), ...rows]);
  }

  async function run() {
    const prompt = $('qwenPrompt').value.trim();
    if (!prompt) return;
    const out = $('qwenOut');
    $('qwenRun').disabled = true;
    out.replaceChildren(h('p', { class: 'muted' }, ['Qwen is working… (a local model can take a minute)']));
    try {
      const d = await api('/api/assistant/apartments', 'POST', { prompt });
      const parts = [];
      if (d.answer) parts.push(h('div', { class: 'qw-answer' }, [d.answer]));
      if (d.applied && d.applied.length) {
        parts.push(h('p', { class: 'ow-msg ok' }, [`Saved ${d.applied.length} change(s). Roll back below if something is wrong.`]));
        (d.warnings || []).forEach((w) => parts.push(h('p', { class: 'ow-msg bad' }, ['⚠ ' + w])));
        d.applied.forEach((c) => parts.push(changeBox(c)));
      } else if (!d.pending) parts.push(h('p', { class: 'muted' }, ['Nothing was changed.']));
      out.replaceChildren(...parts);
      if (d.applied && d.applied.length) { $('qwenPrompt').value = ''; reload(); }
      history();
      if (d.pending) confirmDelete(d.pending, 'After your prompt «' + prompt.slice(0, 200) + '» this will delete:');
    } catch (err) {
      out.replaceChildren(h('p', { class: 'ow-msg bad' }, ['Nothing was changed: ' + err.message]));
    } finally {
      $('qwenRun').disabled = false;
    }
  }

  async function history() {
    const box = $('qwenHistory');
    try {
      const d = await api('/api/assistant/history');
      if (!d.history.length) { box.replaceChildren(h('p', { class: 'muted' }, ['No changes by Qwen yet.'])); return; }
      box.replaceChildren(...d.history.map((s) => h('div', { class: 'qw-snap' }, [
        h('span', { class: 'muted' }, [s.time.replace('T', ' ')]),
        h('span', { class: 'lbl', title: s.label }, ['before: ' + s.label]),
        h('span', { class: 'muted' }, [s.count + ' apt.']),
        h('button', { class: 'ghost small', onclick: () => rollback(s) }, ['Roll back']),
      ])));
    } catch (err) { box.replaceChildren(h('p', { class: 'ow-msg bad' }, [err.message])); }
  }

  async function rollback(s) {
    if (!confirm(`Put the apartments back as they were on ${s.time.replace('T', ' ')} (before «${s.label}»)?\n\n` +
      'Every change made after that, also by hand, is undone. The current state is kept, so this can be undone too.')) return;
    try {
      let d;
      try {
        d = await api('/api/assistant/rollback', 'POST', { snapshot: s.id });
      } catch (err) {
        if (!err.removes) throw err;
        if (!confirm('This rollback DELETES apartments added later:\n\n' + err.removes.map((a) => '• ' + a.name).join('\n') +
          '\n\nDelete them and roll back?')) return;
        d = await api('/api/assistant/rollback', 'POST', { snapshot: s.id, confirm_removes: true });
      }
      $('qwenOut').replaceChildren(h('p', { class: 'ow-msg ok' }, [`Rolled back: ${d.count} apartment(s) as on ${d.time.replace('T', ' ')}.`]));
      reload();
      history();
    } catch (err) { $('qwenOut').replaceChildren(h('p', { class: 'ow-msg bad' }, ['Not rolled back: ' + err.message])); }
  }

  // ---------- delete: only after the owner says yes ----------
  function confirmDelete(p, why) {
    if (asking || shown.has(p.id)) return;
    shown.add(p.id);
    asking = true;
    const dlg = $('dlgDelete');
    $('delWhy').textContent = why || (p.source === 'mcp' ? 'Qwen (MCP) asks to delete:' : 'A prompt asks to delete:') +
      (p.label && !why ? ' «' + p.label.slice(0, 200) + '»' : '');
    $('delList').replaceChildren(...p.apartments.map((a) => h('li', {}, [h('b', {}, [a.name]), ' ', h('span', { class: 'muted' }, [a.id])])));
    dlg.returnValue = '';
    dlg.addEventListener('close', async () => {
      asking = false;
      const approve = dlg.returnValue === 'confirm';           // Esc or anything else = deny
      try {
        const d = await api('/api/assistant/pending/' + p.id, 'POST', { approve });
        $('qwenOut').append(h('p', { class: 'ow-msg ' + (approve ? 'ok' : '') }, [approve
          ? 'Deleted: ' + d.deleted.map((a) => a.name).join(', ') + '. Roll back below if it was a mistake.'
          : 'Delete denied: nothing was deleted.']));
        if (approve) { reload(); history(); }
      } catch (err) { $('qwenOut').append(h('p', { class: 'ow-msg bad' }, [err.message])); }
      poll();
    }, { once: true });
    dlg.showModal();
    $('delDeny').focus();                                          // the safe button first
  }

  async function poll() {                                          // deletes asked by the MCP server
    if (asking || document.hidden) return;
    try {
      const d = await api('/api/assistant/pending', 'GET', undefined, true);
      const next = d.pending.find((p) => !shown.has(p.id));
      if (next) confirmDelete(next);
    } catch (e) { /* locked or offline: try later */ }
  }

  $('owQwen').addEventListener('click', () => { $('dlgQwen').showModal(); history(); $('qwenPrompt').focus(); });
  $('qwenClose').addEventListener('click', () => $('dlgQwen').close());
  $('qwenRun').addEventListener('click', run);
  $('qwenPrompt').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) run(); });
  setInterval(poll, 5000);
  poll();
})();
