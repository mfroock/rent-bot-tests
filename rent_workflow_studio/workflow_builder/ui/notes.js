/* Notes about the bot's and the AI's answers: "✎ Note" under every answer in the chat, and the list of all notes.
   Server side: answer_notes.py. Loaded before chat.js, which calls AnswerNotes.attach() for each answer. */
(function () {
  'use strict';
  const E = window.Editor;
  const h = E.h;
  const $ = (id) => document.getElementById(id);
  const who = (n) => (n.by === 'ai' ? 'AI (Qwen)' : 'Bot');
  let notes = [];
  const listeners = {};           // note id -> redraw the note under its answer in the chat

  const post = (path, body) => E.api(path, { method: 'POST', body: JSON.stringify(body) });

  function count() { $('btnNotes').textContent = 'Notes (' + notes.length + ')'; }

  async function load() {
    notes = (await E.api('notes')).notes;
    count();
  }

  function put(note) {
    const i = notes.findIndex((n) => n.id === note.id);
    if (i === -1) notes.push(note); else notes[i] = note;
    count();
    if (listeners[note.id]) listeners[note.id](note);
  }

  // the two fields; onSave gets {better, comment} and may throw
  function form(note, onSave, onCancel) {
    const better = h('textarea', { rows: '3', placeholder: 'What I would say instead' }, []);
    const comment = h('textarea', { rows: '2', placeholder: 'Comment (optional): what is wrong, when to say it' }, []);
    better.value = (note && note.better) || '';
    comment.value = (note && note.comment) || '';
    const error = h('div', { class: 'note bad', role: 'alert' }, []);
    const saveBtn = h('button', { class: 'primary', onclick: submit }, ['Save note']);
    async function submit() {
      if (!better.value.trim() && !comment.value.trim()) { error.textContent = 'Write what you would say, or a comment.'; better.focus(); return; }
      saveBtn.disabled = true;
      error.textContent = '';
      try { await onSave({ better: better.value, comment: comment.value }); } catch (e) { error.textContent = 'Not saved: ' + e.message; saveBtn.disabled = false; }
    }
    const box = h('div', { class: 'note-form', onkeydown: (e) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submit(); }
      if (e.key === 'Escape') { e.preventDefault(); onCancel(); }
      e.stopPropagation();
    } }, [h('label', {}, ['I would say', better]), h('label', {}, ['Comment', comment]), error,
      h('div', { class: 'btn-row' }, [saveBtn, h('button', { onclick: onCancel }, ['Cancel'])])]);
    box.start = () => better.focus();
    return box;
  }

  function texts(note) {
    return [note.better ? h('div', { class: 'note-better' }, [h('b', {}, ['I would say: ']), note.better]) : null,
      note.comment ? h('div', { class: 'note-comment' }, [h('b', {}, ['Comment: ']), note.comment]) : null];
  }

  /* context: {answer, by, guest, scheme, state, state_name} of the answer shown just above */
  function attach(log, context) {
    const slot = h('div', { class: 'answer-note' }, []);
    let note = null;
    function show() {
      slot.replaceChildren();
      if (note) slot.append(h('div', { class: 'note-saved' }, texts(note)));
      slot.append(h('button', { class: 'chip', title: 'Write what you would say instead of this answer', onclick: edit }, [note ? '✎ Edit note' : '✎ Note']));
    }
    function edit() {
      const f = form(note, async (t) => {
        const saved = (await post('notes', Object.assign(note ? { id: note.id } : {}, note ? {} : context, t))).note;
        listeners[saved.id] = (n) => { note = n; show(); };
        put(saved);
      }, show);
      slot.replaceChildren(f);
      f.start();
      f.scrollIntoView({ block: 'end' });
    }
    show();
    log.append(slot);
  }

  function asText() {
    return notes.map((n, i) => [
      (i + 1) + '. ' + n.created + ' · ' + n.scheme + ' · ' + (n.state_name || n.state),
      n.guest ? 'Guest: ' + n.guest : '', who(n) + ': ' + n.answer,
      n.better ? 'I would say: ' + n.better : '', n.comment ? 'Comment: ' + n.comment : ''].filter(Boolean).join('\n')).join('\n\n') + '\n';
  }

  function download() {
    const url = URL.createObjectURL(new Blob(['﻿' + asText()], { type: 'text/plain;charset=utf-8' }));
    h('a', { href: url, download: 'answer_notes.txt' }, []).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function renderList() {
    const box = $('notesList');
    box.replaceChildren();
    $('notesDownload').disabled = !notes.length;
    if (!notes.length) box.append(h('p', { class: 'hint' }, ['No notes yet. Press "✎ Note" under an answer in the chat.']));
    notes.slice().reverse().forEach((n) => {
      const item = h('article', { class: 'note-item' }, []);
      const view = () => item.replaceChildren(
        h('div', { class: 'hint' }, [n.created + ' · ' + n.scheme + ' · ' + (n.state_name || n.state)]),
        n.guest ? h('div', {}, [h('b', {}, ['Guest: ']), n.guest]) : '',
        h('div', {}, [h('b', {}, [who(n) + ': ']), n.answer]),
        h('div', { class: 'note-saved' }, texts(n)),
        h('div', { class: 'btn-row' }, [
          h('button', { onclick: () => {
            const f = form(n, async (t) => { n = (await post('notes', Object.assign({ id: n.id }, t))).note; put(n); view(); }, view);
            item.replaceChildren(f); f.start();
          } }, ['Edit']),
          h('button', { class: 'danger', onclick: async () => {
            if (!confirm('Delete this note?')) return;
            try { await post('notes/delete', { id: n.id }); } catch (e) { alert('Not deleted: ' + e.message); return; }
            notes = notes.filter((x) => x.id !== n.id);
            if (listeners[n.id]) { listeners[n.id](null); delete listeners[n.id]; }
            count(); renderList();
          } }, ['Delete'])]));
      view();
      box.append(item);
    });
  }

  $('btnNotes').addEventListener('click', async () => {
    try { await load(); } catch (e) { alert('Could not read the notes: ' + e.message); return; }
    renderList();
    $('dlgNotes').showModal();
  });
  $('notesClose').addEventListener('click', () => $('dlgNotes').close());
  $('notesDownload').addEventListener('click', download);
  $('dlgNotes').addEventListener('keydown', (e) => e.stopPropagation());
  load().catch(() => { /* shown when the list is opened */ });

  window.AnswerNotes = { attach };
})();
