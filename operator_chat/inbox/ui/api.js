/* The API tab: Swagger UI of /api/openapi.json, and "Ask Qwen about my app" (POST /api/assistant/ask-api).
   Without internet (Swagger UI comes from a CDN) a plain list of the methods is shown instead. */
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const PW_KEY = 'owner_pw';
  const HINTS = ['Есть ли метод, чтобы отправить сообщение гостю?', 'Как добавить квартиру через API?',
    'Как откатить изменения Qwen?', 'Can I change all apartments at once?'];

  function ownerPw() { try { return sessionStorage.getItem(PW_KEY) || ''; } catch (e) { return ''; } }

  // ---------- Swagger ----------
  async function docs() {
    const box = $('swagger');
    if (window.SwaggerUIBundle) {
      window.SwaggerUIBundle({
        url: '/api/openapi.json', dom_id: '#swagger', deepLinking: true, docExpansion: 'none',
        tryItOutEnabled: false, persistAuthorization: true, displayRequestDuration: true,
        requestInterceptor: (req) => {                   // the Owner page's password, when it was typed there
          const pw = ownerPw();
          if (pw && !req.headers['X-Owner-Password']) req.headers['X-Owner-Password'] = encodeURIComponent(pw);
          return req;
        },
      });
      return;
    }
    try {
      const spec = await (await fetch('/api/openapi.json', { cache: 'no-store' })).json();
      box.replaceChildren(fallback(spec));
    } catch (e) {
      box.textContent = 'Could not load the API description: ' + e.message;
    }
  }

  function fallback(spec) {
    const root = document.createElement('div');
    root.className = 'api-fallback';
    const note = document.createElement('p');
    note.className = 'muted';
    note.textContent = 'Swagger UI could not load (no internet?). Here is the plain list; the full description is at /api/openapi.json.';
    root.append(note);
    const tags = {};
    Object.entries(spec.paths).forEach(([path, ms]) => Object.entries(ms).forEach(([m, op]) => {
      (tags[op.tags[0]] = tags[op.tags[0]] || []).push([m, path, op]);
    }));
    Object.entries(tags).forEach(([tag, ops]) => {
      const h = document.createElement('h3');
      h.textContent = tag;
      root.append(h);
      ops.forEach(([m, path, op]) => {
        const d = document.createElement('div');
        const b = document.createElement('span');
        b.className = 'm';
        b.textContent = m.toUpperCase();
        const c = document.createElement('code');
        c.textContent = path + (op.security ? '  🔒' : '');
        d.append(b, c, document.createTextNode(' — ' + op.summary));
        root.append(d);
      });
    });
    return root;
  }

  // ---------- Ask Qwen ----------
  function render(text) {                       // ``` blocks as code, the rest as plain text (never as HTML)
    const out = $('apiAnswer');
    out.replaceChildren();
    String(text).split(/```[a-zA-Z]*\n?/).forEach((part, i) => {
      if (!part) return;
      if (i % 2) { const pre = document.createElement('pre'); pre.textContent = part.replace(/\n$/, ''); out.append(pre); }
      else out.append(document.createTextNode(part));
    });
  }

  async function ask() {
    const q = $('apiQ').value.trim();
    if (!q) return;
    $('apiAsk').disabled = true;
    render('Qwen is thinking…');
    try {
      const res = await fetch('/api/assistant/ask-api', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q }) });
      const d = await res.json().catch(() => ({}));
      render(res.ok ? d.answer : 'Error: ' + (d.error || 'HTTP ' + res.status));
    } catch (e) {
      render('Error: ' + e.message);
    } finally {
      $('apiAsk').disabled = false;
    }
  }

  HINTS.forEach((t) => {
    const b = document.createElement('button');
    b.textContent = t;
    b.addEventListener('click', () => { $('apiQ').value = t; ask(); });
    $('apiHints').append(b);
  });
  $('apiAsk').addEventListener('click', ask);
  $('apiQ').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) ask(); });
  docs();
})();
