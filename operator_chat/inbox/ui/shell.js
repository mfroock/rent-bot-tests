/* One window: the left rail (Chats, Editor, Owner, API, Receipts, Passports). The chat page itself is app.js; this file only switches
   views and loads the Editor and Owner frames the first time they are opened. */
(function () {
  'use strict';
  const VIEWS = ['chats', 'editor', 'owner', 'api', 'receipts', 'passports'];
  const KEY = 'inbox_view';
  const $ = (id) => document.getElementById(id);
  const loaded = {};
  let current = null;

  function remembered() {
    const h = (location.hash || '').slice(1);
    if (VIEWS.includes(h)) return h;
    try { const v = localStorage.getItem(KEY); if (VIEWS.includes(v)) return v; } catch (e) { /* storage off */ }
    return 'chats';
  }

  // engineer-only views (engineer.js): an everyday user who lands on one (old link, saved view) gets the chats
  const ENGINEER_VIEWS = ['editor'];
  const allowed = (view) => !ENGINEER_VIEWS.includes(view) || document.body.classList.contains('engineer');

  function show(view) {
    if (!VIEWS.includes(view) || !allowed(view)) view = 'chats';
    if (view === current) return;
    current = view;
    document.body.dataset.view = view;
    document.querySelectorAll('#rail .rail-btn[data-view]').forEach((b) => {
      const on = b.dataset.view === view;
      b.classList.toggle('on', on);
      if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
    document.querySelectorAll('.view').forEach((v) => v.classList.toggle('on', v.dataset.view === view));
    try { localStorage.setItem(KEY, view); } catch (e) { /* storage off */ }
    if (location.hash !== '#' + view) history.replaceState(null, '', '#' + view);
    if (!loaded[view]) { loaded[view] = true; open(view); }
  }

  function open(view) {
    if (view === 'editor') frame($('viewEditor'), '/editor/', 'Blueprint editor');
    if (view === 'api') frame($('viewApi'), '/api-docs', 'API keys');
    if (view === 'receipts') frame($('viewReceipts'), '/receipts/', 'Receipt checker');
    if (view === 'passports') frame($('viewPassports'), '/passports/', 'Passport checker');
    if (view === 'owner') {
      // the Owner page comes with its own update; until then /owner is 404
      fetch('/owner', { cache: 'no-store' }).then((r) => {
        if (r.status === 404) return missing($('viewOwner'), 'Owner page not installed');
        frame($('viewOwner'), '/owner', 'Owner');
      }).catch(() => { loaded.owner = false; missing($('viewOwner'), 'The inbox is not reachable. Open this view again later.'); });
    }
  }

  function frame(box, src, title) {
    const f = document.createElement('iframe');
    f.src = src;
    f.title = title;
    box.replaceChildren(f);
  }

  function missing(box, text) {
    const d = document.createElement('div');
    d.className = 'view-empty';
    const p = document.createElement('div');
    p.className = 'pill';
    p.textContent = text;
    d.appendChild(p);
    box.replaceChildren(d);
  }

  document.querySelectorAll('#rail .rail-btn[data-view]').forEach((b) => b.addEventListener('click', () => show(b.dataset.view)));
  window.addEventListener('hashchange', () => show((location.hash || '').slice(1)));
  window.addEventListener('engineer-change', () => {           // locked again: leave the editor, drop its frame
    if (!allowed(current)) show('chats');
    ENGINEER_VIEWS.forEach((v) => { if (!allowed(v) && loaded[v]) { loaded[v] = false; document.querySelector('.view[data-view="' + v + '"]').replaceChildren(); } });
  });
  show(remembered());
})();
