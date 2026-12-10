// Video page: custom timeline with revision marks.
(function () {
  const ed = document.getElementById('editor');
  if (!ed) return;
  const vid = document.getElementById('vid');
  const bar = document.getElementById('bar');
  const fill = document.getElementById('fill');
  const head = document.getElementById('head');
  const ghost = document.getElementById('ghost');
  const ghostTime = document.getElementById('ghosttime');
  const clock = document.getElementById('clock');
  const playBtn = document.getElementById('play');
  const muteBtn = document.getElementById('mute');
  const list = document.getElementById('marklist');
  const none = document.getElementById('nomarks');
  const count = document.getElementById('markcount');
  const csrf = ed.dataset.csrf;
  const marksUrl = ed.dataset.marksUrl;
  const markUrl = id => ed.dataset.markUrl.replace(/0$/, String(id));

  let marks = JSON.parse(document.getElementById('marks-data').textContent);
  let openId = null;       // mark whose text box is open
  let hoverT = null;       // time under the mouse on the timeline, or null

  const dur = () => (isFinite(vid.duration) && vid.duration > 0) ? vid.duration : (parseFloat(ed.dataset.duration) || 0);
  const fmt = t => {
    t = Math.max(0, t || 0);
    const m = Math.floor(t / 60), s = t - m * 60;
    return `${m}:${s < 10 ? '0' : ''}${s.toFixed(1)}`;
  };
  const pct = t => dur() ? Math.min(100, Math.max(0, (t / dur()) * 100)) : 0;
  const timeAt = e => {
    const r = bar.getBoundingClientRect();
    return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * dur();
  };

  async function api(url, body) {
    const res = await fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF': csrf }, body: JSON.stringify(body)
    });
    if (!res.ok) { alert('Could not save. Reload the page and try again.'); throw new Error(res.status); }
    return (await res.json()).marks;
  }

  // ---------- playback ----------
  function tick() {
    const t = vid.currentTime;
    fill.style.width = pct(t) + '%';
    head.style.left = pct(t) + '%';
    clock.textContent = `${fmt(t)} / ${fmt(dur())}`;
  }
  vid.addEventListener('timeupdate', tick);
  vid.addEventListener('loadedmetadata', () => { tick(); drawMarks(); });
  vid.addEventListener('play', () => playBtn.textContent = '❚❚');
  vid.addEventListener('pause', () => playBtn.textContent = '▶');
  const toggle = () => vid.paused ? vid.play() : vid.pause();
  playBtn.addEventListener('click', toggle);
  vid.addEventListener('click', toggle);
  muteBtn.addEventListener('click', () => { vid.muted = !vid.muted; muteBtn.textContent = vid.muted ? '🔇' : '🔊'; });
  const seek = t => { vid.currentTime = t; tick(); };

  // ---------- timeline: hover, click and drag to seek ----------
  let dragging = false;
  bar.addEventListener('mousemove', e => {
    hoverT = timeAt(e);
    ghost.style.display = 'block';
    ghost.style.left = pct(hoverT) + '%';
    ghostTime.textContent = fmt(hoverT);
    if (dragging) seek(hoverT);
  });
  bar.addEventListener('mouseleave', () => { hoverT = null; ghost.style.display = 'none'; });
  bar.addEventListener('mousedown', e => { if (e.target.classList.contains('mk')) return; dragging = true; seek(timeAt(e)); });
  window.addEventListener('mouseup', () => dragging = false);

  // ---------- marks ----------
  async function addMark(t) {
    vid.pause();
    const before = new Set(marks.map(m => m.id));
    marks = await api(marksUrl, { t });
    const added = marks.find(m => !before.has(m.id));
    render();
    if (added) openMark(added.id, false);
  }
  document.getElementById('mark').addEventListener('click', () => addMark(vid.currentTime));

  document.addEventListener('keydown', e => {
    if (e.target.matches('input, textarea, select')) return;
    if (e.key === 'm' || e.key === 'M') { e.preventDefault(); addMark(hoverT !== null ? hoverT : vid.currentTime); }
    if (e.key === ' ') { e.preventDefault(); toggle(); }
  });

  function drawMarks() {
    bar.querySelectorAll('.mk').forEach(n => n.remove());
    marks.forEach((m, i) => {
      const line = document.createElement('div');
      line.className = 'mk' + (m.id === openId ? ' on' : '');
      line.style.left = pct(m.t) + '%';
      line.title = `#${i + 1} at ${fmt(m.t)}${m.note ? ': ' + m.note : ''}`;
      line.addEventListener('mousedown', e => { e.stopPropagation(); openMark(m.id, true); });
      bar.appendChild(line);
    });
  }

  function openMark(id, scroll) {
    openId = id;
    const m = marks.find(x => x.id === id);
    if (m) seek(m.t);
    render();
    const box = list.querySelector(`li[data-id="${id}"] textarea`);
    if (box) {
      if (scroll) box.closest('li').scrollIntoView({ behavior: 'smooth', block: 'center' });
      box.focus();
    }
  }

  function render() {
    drawMarks();
    count.textContent = marks.length ? marks.length : '';
    none.style.display = marks.length ? 'none' : 'block';
    list.innerHTML = '';
    marks.forEach((m, i) => {
      const li = document.createElement('li');
      li.dataset.id = m.id;
      li.className = m.id === openId ? 'open' : '';
      const headRow = document.createElement('div');
      headRow.className = 'mhead';
      headRow.innerHTML = `<span class="mnum">#${i + 1}</span><span class="mtime">${fmt(m.t)}</span>`;
      const preview = document.createElement('span');
      preview.className = 'mprev' + (m.note ? '' : ' muted');
      preview.textContent = m.note || 'No revision note yet. Click to add one.';
      headRow.appendChild(preview);
      headRow.addEventListener('click', () => { if (openId === m.id) { openId = null; render(); } else openMark(m.id, false); });
      li.appendChild(headRow);
      if (m.id === openId) {
        const box = document.createElement('div');
        box.className = 'mbox';
        const ta = document.createElement('textarea');
        ta.rows = 3; ta.value = m.note; ta.placeholder = 'What should change here?';
        const save = document.createElement('button'); save.type = 'button'; save.textContent = 'Save';
        const del = document.createElement('button'); del.type = 'button'; del.textContent = 'Delete mark';
        del.className = 'link danger';
        const status = document.createElement('span'); status.className = 'muted small';
        const doSave = async () => {
          if (ta.value === m.note) return;
          marks = await api(markUrl(m.id), { note: ta.value });
          m.note = ta.value; status.textContent = 'Saved';
          preview.textContent = ta.value || 'No revision note yet. Click to add one.';
          drawMarks();
        };
        save.addEventListener('click', doSave);
        ta.addEventListener('blur', doSave);
        ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) doSave(); });
        del.addEventListener('click', async () => {
          if (!confirm(`Delete mark #${i + 1} at ${fmt(m.t)}?`)) return;
          marks = await api(markUrl(m.id), { delete: true });
          openId = null; render();
        });
        box.append(ta, save, del, status);
        li.appendChild(box);
      }
      list.appendChild(li);
    });
  }

  render();
  tick();
})();
