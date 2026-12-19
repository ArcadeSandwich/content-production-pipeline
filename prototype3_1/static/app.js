// Prototype 3.1: small interface helpers in plain JavaScript (no libraries).
// Behaviour follows the WAI-ARIA patterns that Radix UI and Headless UI implement; written from scratch.
(function () {
  const root = document.documentElement;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;

  // ----- light / dark theme (saved per browser) -----
  document.querySelectorAll('[data-theme-toggle]').forEach(btn => btn.addEventListener('click', () => {
    const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
    root.dataset.theme = next;
    localStorage.setItem('theme', next);
  }));

  // ----- collapsible sidebar (desktop) -----
  const sideBtn = document.getElementById('sidetoggle');
  if (sideBtn) sideBtn.addEventListener('click', () => {
    const on = root.classList.toggle('side-collapsed');
    localStorage.setItem('side-collapsed', on ? '1' : '');
    sideBtn.setAttribute('aria-expanded', String(!on));
  });

  // ----- dropdown menus (native popover): place under the button that opens them -----
  document.querySelectorAll('[popover].menu').forEach(m => m.addEventListener('beforetoggle', e => {
    if (e.newState !== 'open') return;
    const b = document.querySelector(`[popovertarget="${m.id}"]`);
    if (!b) return;
    const r = b.getBoundingClientRect(), w = Math.min(288, innerWidth - 16);
    m.style.top = (r.bottom + 6) + 'px';
    m.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 8)) + 'px';
  }));

  // ----- open / close native dialogs: data-open="id", data-close -----
  document.addEventListener('click', e => {
    const opener = e.target.closest('[data-open]');
    if (opener) {
      const d = document.getElementById(opener.dataset.open);
      if (d) { e.preventDefault(); d.showModal(); const f = d.querySelector('[autofocus], textarea, input:not([type=hidden])'); if (f) f.focus(); }
      return;
    }
    if (e.target.closest('[data-close]')) { const d = e.target.closest('dialog'); if (d) d.close(); return; }
    // click on the backdrop closes the dialog
    if (e.target.tagName === 'DIALOG' && e.target.open) {
      const r = e.target.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) e.target.close();
    }
  });

  // ----- confirm before an action that can't be undone: <form data-confirm="..."> -----
  const confirmDlg = document.getElementById('confirm');
  document.querySelectorAll('form[data-confirm]').forEach(form => form.addEventListener('submit', e => {
    if (form.dataset.confirmed === '1' || !confirmDlg) return;
    e.preventDefault();
    confirmDlg.querySelector('h2').textContent = form.dataset.confirm;
    confirmDlg.querySelector('p').textContent = form.dataset.confirmText || '';
    const ok = confirmDlg.querySelector('[data-ok]');
    ok.textContent = form.dataset.confirmOk || 'Continue';
    ok.className = form.dataset.confirmDanger ? 'danger' : '';
    const submitter = e.submitter;
    ok.onclick = () => {
      confirmDlg.close(); form.dataset.confirmed = '1';
      if (submitter && submitter.name) {   // keep the clicked button's name/value
        const h = document.createElement('input'); h.type = 'hidden'; h.name = submitter.name; h.value = submitter.value; form.appendChild(h);
      }
      form.submit();
    };
    confirmDlg.showModal(); ok.focus();
  }));

  // ----- toasts: server messages appear top-right (bottom on phones) -----
  document.querySelectorAll('.flash').forEach((t, i) => {
    const close = () => { t.classList.add('out'); setTimeout(() => t.remove(), 220); };
    t.querySelector('.x')?.addEventListener('click', close);
    const text = t.querySelector('.body').textContent;
    const url = text.match(/https?:\/\/\S+/);
    if (url) {   // a link to send to someone: offer a copy button and keep the toast until closed
      const b = document.createElement('button'); b.type = 'button'; b.className = 'outline sm copybtn';
      b.textContent = 'Copy link';
      b.onclick = () => navigator.clipboard.writeText(url[0].replace(/[.,]$/, '')).then(() => { b.textContent = 'Copied'; });
      t.querySelector('.body').appendChild(b);
    } else if (text.length < 90) {
      setTimeout(close, 6000 + i * 400);
    }
  });

  // ----- copy buttons: data-copy="text" or data-copy-from="#id" -----
  document.querySelectorAll('[data-copy], [data-copy-from]').forEach(b => b.addEventListener('click', () => {
    const src = b.dataset.copyFrom ? document.querySelector(b.dataset.copyFrom) : null;
    const text = b.dataset.copy || (src && (src.value || src.textContent)) || '';
    navigator.clipboard.writeText(text.trim()).then(() => {
      const old = b.innerHTML; b.textContent = 'Copied';
      setTimeout(() => { b.innerHTML = old; }, 1500);
    });
  }));

  // ----- number ticker on the dashboard (idea from Magic UI; written from scratch) -----
  const fmt = new Intl.NumberFormat('en-GB');
  const tick = el => {
    const to = Number(el.dataset.count) || 0;
    if (reduce || to === 0) { el.textContent = fmt.format(to); return; }
    const start = performance.now(), dur = 700;
    const step = now => {
      const p = Math.min(1, (now - start) / dur), eased = 1 - Math.pow(1 - p, 3);
      el.textContent = fmt.format(Math.round(to * eased));
      if (p < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  };
  const io = 'IntersectionObserver' in window ? new IntersectionObserver(es => es.forEach(e => {
    if (e.isIntersecting) { tick(e.target); io.unobserve(e.target); }
  })) : null;
  document.querySelectorAll('[data-count]').forEach(el => io ? io.observe(el) : tick(el));

  // ----- videos: show the picture and the light copy as soon as the website has made them -----
  document.querySelectorAll('[data-video], [data-picture]').forEach(el => {
    const thumb = 'picture' in el.dataset, msg = el.parentNode.querySelector('.vmsg');
    const say = text => { msg.textContent = text; msg.hidden = !text; };
    const play = url => {
      el.addEventListener('loadeddata', () => say(''), { once: true });
      el.addEventListener('error', () => say("This browser can't show this video. The file itself is saved."), { once: true });
      el.src = url;
    };
    const look = async () => {
      let s;
      try {
        const r = await fetch(el.dataset.video || el.dataset.picture, { headers: { 'X-CSRF': '1' } });
        if (!r.ok) { say('Could not load this video. Reload the page.'); return; }
        s = await r.json();
      } catch { say('No connection to the website. Trying again…'); setTimeout(look, 5000); return; }
      if (thumb) {
        if (s.picture) { el.onload = () => { el.hidden = false; say(''); }; el.src = s.picture; return; }
        if (!s.working) { say('No preview'); return; }
      } else {
        if (s.picture && !el.poster) el.poster = s.picture;
        if (s.video || !s.working) { play(s.video || s.original); return; }
        say(`Uploaded. Preparing it for watching… ${s.percent}%`);
      }
      setTimeout(look, 1000);
    };
    look();
  });

  // ----- a moving bar under a progress text. null takes it away -----
  const bar = (text, percent) => {
    let b = text.nextElementSibling;
    if (!b || !b.classList.contains('progress')) {
      if (percent === null) return;
      b = document.createElement('div'); b.className = 'progress'; b.setAttribute('aria-hidden', 'true');
      b.appendChild(document.createElement('span')); text.after(b);
    }
    if (percent === null) b.remove(); else b.firstChild.style.width = `${Math.max(2, percent)}%`;
  };

  // ----- posting to YouTube: say how far it is, and show the result when it is finished -----
  document.querySelectorAll('[data-posting]').forEach(el => {
    bar(el, parseInt(el.dataset.percent, 10) || 0);
    const look = async () => {
      try {
        const r = await fetch(el.dataset.posting, { headers: { 'X-CSRF': '1' } });
        if (r.status === 401) { el.textContent = 'You are logged out. Log in to see how it went.'; bar(el, null); return; }
        if (r.ok) {
          const s = await r.json();
          if (s.status !== 'sending') { location.reload(); return; }
          bar(el, s.percent >= 99 ? 100 : s.percent);
          el.textContent = s.percent >= 99 ? 'Sent. Waiting for YouTube to finish…' : `Sending to YouTube… ${s.percent}%`;
        } else el.textContent = `The website answered with error ${r.status}. Trying again…`;
      } catch { el.textContent = 'No connection to the website. Trying again…'; }
      setTimeout(look, 2000);
    };
    look();
  });

  // ----- uploads: files go in small pieces (see pieces.py), then the form itself is sent -----
  const PIECE = 8 * 1024 * 1024;
  document.querySelectorAll('form[data-pieces]').forEach(form => {
    const input = form.querySelector('input[type=file]'), msg = document.getElementById(form.dataset.msg);
    let busy = false;
    addEventListener('beforeunload', e => { if (busy) e.preventDefault(); });
    const wait = ms => new Promise(r => setTimeout(r, ms));
    const send = async (file, id, report) => {
      let at = 0, tries = 0;
      while (at < file.size) {
        let problem = 'The connection to the website was lost.';
        try {
          const r = await fetch(`${form.dataset.pieces}?id=${id}&at=${at}`, {
            method: 'POST', body: file.slice(at, at + PIECE),
            headers: { 'X-CSRF': form.elements.csrf.value, 'Content-Type': 'application/octet-stream' } });
          if (r.status === 401) throw Object.assign(new Error('You are logged out. Log in and upload again.'), { stop: true });
          if (r.ok || r.status === 409) {   // 409: the website has more or less than we thought
            const have = (await r.json()).have;
            if (have > at) tries = 0;
            if (r.ok || have !== at) { at = have; report(at); if (r.ok) continue; }
          }
          problem = `The website answered with error ${r.status}.`;
        } catch (e) { if (e.stop) throw e; }
        if (++tries > 6) throw new Error(`${problem} Try again.`);
        msg.textContent = `${problem} Trying again…`;
        await wait(1000 * 2 ** (tries - 1));
      }
    };
    form.addEventListener('submit', async e => {
      const files = [...input.files];
      if (!files.length) return;
      e.preventDefault();
      if (busy) return;
      busy = true;
      const total = files.reduce((n, f) => n + f.size, 0) || 1;
      let before = 0;
      const label = files.length > 1 ? `${files.length} videos` : files[0].name;
      const report = at => { bar(msg, (before + at) / total * 100); msg.textContent = `Uploading ${label}… ${Math.floor((before + at) / total * 100)}%. Keep this page open.`; };
      const sent = [];
      try {
        for (const f of files) {
          report(0);
          const id = [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('');
          await send(f, id, report);
          before += f.size;
          sent.push({ id, name: f.name, size: f.size });
        }
      } catch (problem) { busy = false; bar(msg, null); input.value = ''; msg.textContent = `Not uploaded. ${problem.message}`; return; }
      sent.forEach(s => { const h = document.createElement('input'); h.type = 'hidden'; h.name = 'piece'; h.value = JSON.stringify(s); form.appendChild(h); });
      input.disabled = true; busy = false;
      msg.textContent = 'Uploaded. Saving…';
      form.submit();
    });
  });

  // ----- "Request changes" needs a reason before it can be sent -----
  document.querySelectorAll('textarea[data-required-msg]').forEach(ta => {
    const form = ta.form;
    form.addEventListener('submit', e => {
      if (!ta.value.trim()) { e.preventDefault(); ta.setCustomValidity(ta.dataset.requiredMsg); ta.reportValidity(); }
    });
    ta.addEventListener('input', () => ta.setCustomValidity(''));
  });
})();
