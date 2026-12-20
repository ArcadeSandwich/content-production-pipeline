// The pages' behaviour, in plain JavaScript (no libraries). Cut down from prototype 3.2.
(function () {
  const root = document.documentElement, byId = id => document.getElementById(id);
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const CLOSED = "Crosspost doesn't answer. Is the program still open?";

  // ----- light or dark, and the wide or narrow menu (kept in this browser) -----
  byId('themetoggle').addEventListener('click', () => {
    root.dataset.theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
    localStorage.setItem('theme', root.dataset.theme);
  });
  const side = byId('sidetoggle');
  side.setAttribute('aria-expanded', String(!root.classList.contains('side-collapsed')));
  side.addEventListener('click', () => {
    const narrow = root.classList.toggle('side-collapsed');
    localStorage.setItem('side-collapsed', narrow ? '1' : '');
    side.setAttribute('aria-expanded', String(!narrow));
  });

  const hidden = (form, name, value) => {
    const field = document.createElement('input');
    field.type = 'hidden'; field.name = name; field.value = value; form.append(field);
  };
  // Sends something to the program. Gives its answer, or throws a sentence for the person.
  // The program refuses a draft that is not open any more (409), and says which post it became.
  const tell = async (address, body, more = {}) => {
    let r;
    try {
      r = await fetch(address, { method: 'POST', body: body instanceof Blob ? body : JSON.stringify(body), ...more, headers: {
        'X-Form-Key': document.querySelector('[name=form_key]').value, Accept: 'application/json',
        'Content-Type': body instanceof Blob ? 'application/octet-stream' : 'application/json' } });
    } catch { throw new Error(CLOSED); }
    if (r.ok) return r;
    const answer = await r.json().catch(() => ({}));
    if (r.status === 409 && 'have' in answer) return answer;   // a piece of the clip; see there
    if (r.status === 409) throw Object.assign(new Error(answer.changed ? 'The clip was changed in another tab. Reload this page.'
      : answer.post ? 'This clip has already been posted.' : 'This page is out of date. Reload it.'), { final: true, post: answer.post });
    if (r.status === 403) throw new Error('Crosspost was started again. Reload this page.');
    throw new Error(answer.problem || `The program answered with error ${r.status}.`);
  };
  // Shows a sentence, and the way to the post when there is one already.
  const say = (place, text, post) => {
    place.textContent = text;
    if (!post) return;
    const link = document.createElement('a');
    link.href = `/post/${post}`; link.textContent = 'Open the post';
    place.append(' ', link);
  };
  const problem = (text, post) => { const box = byId('problem'); box.hidden = !text; say(box.lastElementChild, text, post); };

  // ----- one clear question before something that can't be undone: <form data-confirm="..."> -----
  // Only a yes adds sure=1, and the program refuses without it.
  const dialog = byId('confirm');
  document.addEventListener('submit', e => {
    const form = e.target, ask = form.dataset;
    if (!('confirm' in ask) || ask.sure || e.defaultPrevented) return;
    e.preventDefault();
    const yes = dialog.querySelector('[data-ok]'), no = dialog.querySelector('[data-no]');
    dialog.querySelector('h2').textContent = ask.confirm;
    dialog.querySelector('p').textContent = ask.confirmText;
    yes.textContent = ask.confirmOk;
    yes.className = 'confirmDanger' in ask ? 'danger' : '';
    no.onclick = () => dialog.close();
    yes.onclick = () => { dialog.close(); ask.sure = '1'; hidden(form, 'sure', '1'); form.requestSubmit(); };
    dialog.showModal();
    no.focus();
  });

  // ----- a form is sent once, however often its button is pressed -----
  document.addEventListener('submit', e => {
    if (e.defaultPrevented) return;
    if (e.target.dataset.sent) { e.preventDefault(); return; }
    e.target.dataset.sent = '1';
    e.target.querySelectorAll('button').forEach(b => { b.disabled = true; });
  });
  addEventListener('pageshow', e => { if (e.persisted) location.reload(); });   // "back" shows the page as it is now

  // ----- pictures that are not ready yet: the film sign stays until they are -----
  document.querySelectorAll('.frame img').forEach(img => {
    const address = img.src;
    let tries = 0;
    const missing = async () => {
      img.hidden = true;
      if (++tries > 10) { img.parentNode.textContent = 'No preview'; return; }
      await wait(1500);
      img.src = `${address}${address.includes('?') ? '&' : '?'}try=${tries}`;
    };
    img.addEventListener('error', missing);
    img.addEventListener('load', () => { img.hidden = false; });
    if (img.complete && !img.naturalWidth) missing();
  });

  // ----- the draft: kept by the program while it is written, so a reload loses nothing -----
  const draft = byId('draft');
  let save = async () => {}, copying = false;
  if (draft) {
    const field = draft.elements, saved = byId('saved'), time = byId('time'), plan = byId('plan'), go = byId('go');
    const boxes = [...draft.querySelectorAll('[data-platform]')];
    const options = box => [...box.querySelectorAll('[data-option]')];
    const ticked = () => boxes.filter(box => box.querySelector('[data-pick]').checked);
    const canWait = box => 'canSchedule' in box.dataset;
    const picked = () => field.moment.value === 'later';
    const later = () => picked() && ticked().some(canWait);
    // A year that is still being typed (2, 20, 202) is a time too, so only one within the limits counts.
    const local = at => new Date(at - new Date(at).getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    const limits = () => {
      const last = new Date(); last.setFullYear(last.getFullYear() + 2);
      time.min = local(Date.now()); time.max = local(last.getTime());
    };
    const allowed = () => { limits(); return time.value && !time.validity.rangeUnderflow && !time.validity.rangeOverflow; };
    const moment = () => allowed() ? new Date(time.value).toISOString() : '';

    const content = () => ({
      draft: field.draft.value, title: field.title.value, caption: field.caption.value,
      later: picked(),
      // Half a time is not saved: the program keeps the one it had.
      ...(picked() && !moment() && (time.value || time.validity.badInput) ? {} : { when: picked() ? moment() : '' }),
      platforms: Object.fromEntries(ticked().map(box => [box.dataset.platform,
        Object.fromEntries(options(box).map(o => [o.dataset.option, o.type === 'checkbox' ? o.checked : o.value]))])),
    });
    const written = () => JSON.stringify(content());

    // What is shown follows what is ticked, and the plan says in words what the button does.
    const sentence = (box, at) => {
      const name = box.dataset.label;
      const set = options(box).filter(o => o.type === 'checkbox' ? o.checked : o.value.trim())
        .map(o => o.type === 'checkbox' ? o.dataset.says : `${o.dataset.says}: ${o.value}`).join(', ');
      if (!later()) return `${name}: posts it now. ${set}`;
      if (!canWait(box)) return `${name} can't post at a chosen time. Untick it, or choose "Now".`;
      if (!at) return `${name}: choose a date and a time that is still to come, at most two years ahead.`;
      return `${name}: gets it now as private, and makes it public at ${at}. This computer may be off once it is sent.`;
    };
    const show = () => {
      const chosen = ticked(), timed = later();
      boxes.forEach(box => { const opts = box.querySelector('.opts'); if (opts) opts.hidden = !chosen.includes(box); });
      byId('when').hidden = !chosen.some(canWait);
      time.hidden = !timed;
      time.required = timed;
      const day = allowed() && new Date(time.value).toLocaleDateString('en-GB', { dateStyle: 'full' }).replace(',', '');
      const at = day && `${time.value.slice(11, 16)} on ${day}`;   // the same words as on the post afterwards
      plan.hidden = !chosen.length;
      plan.querySelector('ul').replaceChildren(...chosen.map(box => {
        const line = document.createElement('li'); line.textContent = sentence(box, at); return line;
      }));
      go.querySelector('span').textContent = timed ? 'Schedule' : 'Post';
    };

    // Saves go one after another, so an old one never lands on top of a new one.
    let last = written(), line = Promise.resolve(), soon;
    const send = async () => {
      const now = written();
      if (now === last) return;
      try {
        await tell('/draft', JSON.parse(now), { keepalive: true });
        last = now;
        saved.textContent = 'Saved on this computer.';
      } catch (e) {
        saved.textContent = 'Not saved.';
        problem(e.message, e.post);
        throw e;
      }
    };
    save = () => { clearTimeout(soon); line = line.catch(() => {}).then(send); return line; };
    const changed = () => { show(); problem(''); clearTimeout(soon); soon = setTimeout(() => save().catch(() => {}), 400); };
    draft.addEventListener('input', changed);
    draft.addEventListener('change', changed);
    document.addEventListener('visibilitychange', () => { if (document.hidden) save().catch(() => {}); });
    // Enter in a text field would press the button, and post something half written.
    draft.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.matches('input')) e.preventDefault(); });
    draft.addEventListener('submit', async e => {
      e.preventDefault();
      if (go.disabled) return;
      if (copying) { problem('The clip is still being copied. Wait until it is ready.'); return; }
      go.disabled = true;
      clearTimeout(soon);
      try {
        await line.catch(() => {});   // a save that is under way must not land after this
        // What this page shows is what gets posted, whatever another tab saved meanwhile.
        const r = await tell('/post', { ...content(), clip: field.clip.value, later: later(), when: later() ? moment() : '' });
        location.assign(r.url);   // the program led us to the post
      } catch (e) {
        problem(e.message, e.post);
        go.disabled = false;
        if (!e.final) save().catch(() => {});
      }
    });
    show();
  }

  // ----- the clip goes to the program in small pieces (pieces.py), as soon as it is chosen -----
  const input = byId('file'), remove = byId('remove'), says = byId('clip-says');
  if (remove) remove.addEventListener('click', async () => {
    remove.disabled = true;
    try { await save(); await tell('/clip/remove', { draft: draft.elements.draft.value }); location.reload(); }
    catch (e) { say(says, e.message, e.post); remove.disabled = false; }
  });
  if (input) {
    const PIECE = 8 * 1024 * 1024, bar = byId('clip-bar'), mine = draft.elements.draft.value;
    const send = async (file, id) => {
      let at = 0, tries = 0;
      while (at < file.size) {
        let trouble;
        try {
          const r = await tell(`/clip/piece?draft=${mine}&id=${id}&at=${at}`, file.slice(at, at + PIECE));
          const have = r.have ?? (await r.json()).have;   // when refused: the program has more or less than we thought
          const moved = have > at;
          at = have;
          bar.value = at / file.size * 100;
          says.textContent = `Copying ${file.name}… ${Math.floor(bar.value)}%`;
          if (moved) { tries = 0; continue; }
          trouble = new Error('A piece of the clip did not arrive.');
        } catch (e) { trouble = e; }
        if (trouble.final || ++tries > 6) throw trouble;
        says.textContent = `${trouble.message} Trying again…`;
        await wait(250 * 2 ** tries);
      }
    };
    const start = async () => {
      const file = input.files[0];
      if (!file || copying) return;
      if (!file.size) { says.textContent = 'This file is empty. Choose another one.'; input.value = ''; return; }
      copying = input.disabled = true;
      bar.hidden = false; bar.value = 0;
      says.textContent = `Copying ${file.name}… 0%`;
      const id = [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('');
      try {
        await send(file, id);
        says.textContent = 'Copied. Looking at the clip…';
        await tell('/clip/done', { draft: mine, id, name: file.name, size: file.size });
        await save();
        copying = false;
        location.reload();
      } catch (e) {
        copying = input.disabled = false;
        bar.hidden = true; input.value = '';
        say(says, `The clip was not copied. ${e.message}`, e.post);
      }
    };
    input.addEventListener('change', start);
    addEventListener('beforeunload', e => { if (copying) e.preventDefault(); });
    // A clip dropped next to the field would open in the browser instead.
    addEventListener('dragover', e => e.preventDefault());
    addEventListener('drop', e => {
      e.preventDefault();
      if (!copying && e.dataTransfer.files.length) { input.files = e.dataTransfer.files; start(); }
    });
  }

  // ----- one post: each platform's own progress, until none is sending any more -----
  const results = byId('results');
  if (results) {
    const sending = () => results.querySelector('[data-state=sending]');
    const row = id => [...results.children].find(li => li.dataset.platform === id);
    // The program draws a result, so it looks the same here and after a reload.
    const redraw = async () => {
      const r = await fetch(location.pathname, { headers: { 'X-Only-Results': '1' } });
      if (!r.ok) throw new Error();
      const fresh = [...new DOMParser().parseFromString(await r.text(), 'text/html').getElementById('results').children];
      const news = fresh.filter(li => li.dataset.state !== row(li.dataset.platform)?.dataset.state);
      const focus = results.contains(document.activeElement) && document.activeElement.id;
      results.replaceChildren(...fresh);
      if (focus) byId(focus)?.focus();
      if (news.length) byId('news').textContent = news.map(li => li.dataset.says).join('. ');
      byId('leave').hidden = !sending();
    };
    const look = async () => {
      while (sending()) {
        try {
          const r = await fetch(results.dataset.address);
          if (!r.ok) throw new Error();
          const now = (await r.json()).platforms;
          if (now.some(p => row(p.id)?.dataset.state !== p.state)) await redraw();
          else now.filter(p => p.state === 'sending').forEach(p => {
            const li = row(p.id), message = li.querySelector('[data-message]');
            li.querySelector('progress').value = p.percent || 0;
            li.querySelector('[data-percent]').textContent = `${p.percent || 0}% sent`;
            message.textContent = p.message || '';
            message.hidden = !p.message;
          });
          problem('');
        } catch { problem(`${CLOSED} Trying again…`); }
        await wait(1000);
      }
    };
    look();
    // A scheduled post gets other words once its time has come, also when the page is already open.
    setInterval(() => {
      if ([...results.querySelectorAll('[data-due]')].some(li => Date.now() >= li.dataset.due * 1000)) redraw().catch(() => {});
    }, 3000);
  }
})();
