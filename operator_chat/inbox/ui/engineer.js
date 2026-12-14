/* Engineer mode: the editor, the scheme choice and test chats are hidden from everyday users.
   Ctrl+Shift+E (Cmd+Shift+E on a Mac) opens a small window: with an engineer password set (INBOX_ENGINEER_PASSWORD in
   settings.bat, or "engineer" in config.json) it asks for it and the server unlocks this browser; without one it just
   shows the tools. The same keys lock them again. Elements marked data-engineer are shown only while body has the
   class "engineer"; app.js and shell.js listen for the "engineer-change" event. Server side: inbox/engineer.py. */
(function () {
  'use strict';
  const HINT = 'engineer_on';
  let configured = false;

  function setOn(on) {
    const was = document.body.classList.contains('engineer');
    document.body.classList.toggle('engineer', on);
    try { if (on) sessionStorage.setItem(HINT, '1'); else sessionStorage.removeItem(HINT); } catch (e) { /* storage off */ }
    if (was !== on) window.dispatchEvent(new Event('engineer-change'));
  }

  async function call(path, body) {
    const res = await fetch(path, body === undefined ? { cache: 'no-store' }
      : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    if (!res.ok) throw new Error((data && data.error) || 'HTTP ' + res.status);
    return data;
  }

  // the last state of this tab first (no flash of the tools on reload), then what the server says
  try { if (sessionStorage.getItem(HINT) === '1') document.body.classList.add('engineer'); } catch (e) { /* storage off */ }
  call('/api/engineer').then((s) => {
    configured = !!s.configured;
    if (configured) setOn(!!s.unlocked);
  }).catch(() => { /* the inbox is down: keep the hint */ });

  function el(tag, attrs, kids) {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => { if (k === 'text') e.textContent = v; else e.setAttribute(k, v); });
    (kids || []).forEach((k) => e.append(k));
    return e;
  }

  function dialog() {
    let d = document.getElementById('dlgEngineer');
    if (d) return d;
    d = el('dialog', { id: 'dlgEngineer', 'aria-labelledby': 'engTitle' });
    document.body.append(d);
    return d;
  }

  function openWindow() {
    const d = dialog();
    const on = document.body.classList.contains('engineer');
    const error = el('p', { class: 'error', role: 'alert' });
    const form = el('form', { method: 'dialog' });
    const cancel = el('button', { value: 'cancel', class: 'text-btn', type: 'button', text: 'Cancel' });
    cancel.addEventListener('click', () => d.close());
    if (on) {
      form.append(el('h2', { id: 'engTitle', text: 'Engineer mode is on' }),
        el('p', { class: 'hint', text: 'The editor, the scheme choice and test chats are shown. Lock them before you leave this computer to an everyday user.' }),
        error, el('div', { class: 'dlg-btns' }, [cancel, el('button', { class: 'primary', type: 'submit', text: 'Lock' })]));
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        try { if (configured) await call('/api/engineer/lock', {}); } catch (e) { error.textContent = e.message; return; }
        setOn(false);
        d.close();
      });
    } else if (configured) {
      const pw = el('input', { type: 'password', autocomplete: 'current-password', required: '' });
      form.append(el('h2', { id: 'engTitle', text: 'Engineer mode' }),
        el('label', {}, ['Engineer password', pw]), error,
        el('div', { class: 'dlg-btns' }, [cancel, el('button', { class: 'primary', type: 'submit', text: 'Unlock' })]));
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        try {
          const s = await call('/api/engineer/unlock', { password: pw.value });
          if (!s.unlocked) throw new Error('not unlocked');
        } catch (e) { error.textContent = e.message; pw.select(); return; }
        setOn(true);
        d.close();
      });
      setTimeout(() => pw.focus(), 0);
    } else {
      form.append(el('h2', { id: 'engTitle', text: 'Engineer mode' }),
        el('p', { class: 'hint', text: 'No engineer password is set, so anyone who knows these keys can open the editor, the scheme choice and test chats. To protect them, set INBOX_ENGINEER_PASSWORD in settings.bat and restart the app.' }),
        error, el('div', { class: 'dlg-btns' }, [cancel, el('button', { class: 'primary', type: 'submit', text: 'Show the tools' })]));
      form.addEventListener('submit', (ev) => { ev.preventDefault(); setOn(true); d.close(); });
    }
    d.replaceChildren(form);
    if (!d.open) d.showModal();
  }

  window.addEventListener('engineer-open', openWindow);      // the "Show test chats" button of the empty chat page
  document.addEventListener('keydown', (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.shiftKey && !ev.altKey && (ev.key === 'E' || ev.key === 'e' || ev.code === 'KeyE')) {
      ev.preventDefault();
      openWindow();
    }
  });
})();
