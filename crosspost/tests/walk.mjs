// Walks through the whole program in a hidden browser, like a person with a mouse and a keyboard. test_browser.py starts it:
// node walk.mjs TREE OUT PORT PYTHON BROWSER FFMPEG      The pictures it takes stay in OUT.
// It ends with 0 when all is well, 1 when something is wrong and 2 when the clocks on the internet can't be reached.
import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
const [TREE, OUT, PORT, PY, CHROME, FF] = process.argv.slice(2), BASE = `http://127.0.0.1:${PORT}`;
const sleep = ms => new Promise(r => setTimeout(r, ms));
let bad = 0, t0 = Date.now();
const check = (ok, what, more = '') => { if (!ok) bad++; console.log(`${String(Math.round((Date.now() - t0) / 1000)).padStart(3)}s ${ok ? "ok  " : "FAIL"} ${what}${ok ? '' : `  -> ${String(more).replace(/\s+/g, ' ').slice(-260)}`}`); };
// the program asks these clocks before it schedules anything, so without them the walk would stop halfway
try { execFileSync(PY, ['-B', '-c', 'import sys\nfrom crosspost import clock\ntry: clock.check()\nexcept clock.NoClock: sys.exit(2)'], { cwd: TREE, stdio: ['ignore', 'inherit', 'inherit'] }); }
catch (e) {
  if (e.status !== 2) throw e;
  console.log("The clocks on the internet can't be reached, and scheduling needs them. The walk did not run."); process.exit(2);
}
fs.mkdirSync(OUT, { recursive: true });
const DATA = fs.mkdtempSync(path.join(OUT, 'data-')), PROFILE = fs.mkdtempSync(path.join(OUT, 'chrome-'));
const CLIP = path.join(OUT, 'Evening at the harbour.mp4');
execFileSync(FF, ['-v', 'error', '-y', '-f', 'lavfi', '-i', 'gradients=size=1080x1920:rate=25:duration=6:c0=#1b2a6b:c1=#ff8a5c:c2=#ffd27a:nb_colors=3:speed=0.02', '-pix_fmt', 'yuv420p', CLIP]);
fs.appendFileSync(CLIP, Buffer.alloc(20 * 1024 * 1024));   // three pieces
const before = fs.statSync(CLIP).mtimeMs;
const OTHER = path.join(OUT, 'Another evening.mp4');
fs.copyFileSync(CLIP, OTHER); fs.appendFileSync(OTHER, 'x');
// a moment a month ahead, as the date field has it and as the pages say it
const month = new Date(Date.now() + 30 * 864e5), two = n => String(n).padStart(2, '0');
const TIME = `${month.getFullYear()}-${two(month.getMonth() + 1)}-${two(month.getDate())}T18:00`;
const SAID = `18:00 on ${month.toLocaleDateString('en-GB', { dateStyle: 'full' }).replace(',', '')}`;

let server;
const startServer = async (env = process.env) => {
  server = spawn(PY, ['-B', '-m', 'crosspost', '--data', DATA, '--port', PORT, '--no-browser'], { cwd: TREE, env, stdio: ['ignore', 'inherit', 'inherit'] });
  for (let i = 0; i < 100; i++) { try { if ((await fetch(`${BASE}/__crosspost`)).ok) return; } catch {} await sleep(100); }
  throw new Error('the program did not start');
};
const stopServer = () => new Promise(r => { server.on('exit', r); server.kill(); });
const chrome = spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${PROFILE}`, '--no-first-run', '--mute-audio', '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows', '--disable-features=IntensiveWakeUpThrottling', '--disable-gpu', '--hide-scrollbars', 'about:blank'], { stdio: 'ignore' });

const asked = new Set(), sent = [], errors = [];
const times = end => sent.filter(u => u.endsWith(end)).length;
class Tab {
  static async open(port) {
    const t = new Tab(), info = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
    t.ws = new WebSocket(info.webSocketDebuggerUrl); t.n = 0; t.wait = new Map();
    await new Promise(r => { t.ws.onopen = r; });
    t.ws.onmessage = e => {
      const m = JSON.parse(e.data);
      if (m.id) { const [yes, no] = t.wait.get(m.id); t.wait.delete(m.id); m.error ? no(new Error(m.error.message)) : yes(m.result); }
      if (m.method === 'Network.requestWillBeSent') { asked.add(m.params.request.url); if (m.params.request.method === 'POST') sent.push(m.params.request.url); }
      if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
      if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') errors.push(`${m.params.entry.text} ${m.params.entry.url || ''}`);
    };
    for (const d of ['Page', 'Runtime', 'Network', 'Log', 'DOM']) await t.do(`${d}.enable`);
    await t.do('Emulation.setFocusEmulationEnabled', { enabled: true });   // both tabs count as the one in front
    await t.size(1280, 900);
    return t;
  }
  async do(method, params = {}) {
    const from = Date.now();
    try { return await this.ask(method, params); }
    finally { const ms = Date.now() - from; if (ms > 3000) console.log(`     slow: ${method} ${ms} ms ${params.url || (params.expression || '').slice(0, 80)}`); }
  }
  ask(method, params) { return new Promise((yes, no) => { this.wait.set(++this.n, [yes, no]); this.ws.send(JSON.stringify({ id: this.n, method, params })); }); }
  size(width, height) { return this.do('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false }); }
  async js(expression) {
    const r = await this.do('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true, userGesture: true });
    if (r.exceptionDetails) throw new Error(`${expression}: ${r.exceptionDetails.exception?.description}`);
    return r.result.value;
  }
  async until(expression, what, ms = 15000) {
    for (const end = Date.now() + ms; Date.now() < end;) { try { if (await this.js(`document.readyState === 'complete' && (${expression})`)) return true; } catch {} await sleep(50); }
    check(false, what || expression, await this.js('location.href + " | " + document.body.innerText.slice(0, 400) + " | " + (document.querySelector("#problem:not([hidden])")?.innerText || "")')); return false;
  }
  async go(address) { await this.do('Page.navigate', { url: address.startsWith('http') ? address : BASE + address }); await sleep(50); await this.until(`document.readyState === 'complete' && location.href.startsWith('${BASE}')`); }
  async key(key, code = key, number = 0, text = '') { await this.do('Input.dispatchKeyEvent', { type: 'keyDown', key, code, windowsVirtualKeyCode: number, text }); await this.do('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode: number }); }
  async type(selector, text) { await this.js(`(e => { e.focus(); e.select?.(); })(document.querySelector('${selector}'))`); await this.do('Input.insertText', { text }); }
  async spot(selector) { return this.js(`(e => { e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })(document.querySelector('${selector}'))`); }
  async click(selector, times = 1) {
    const [x, y] = await this.spot(selector);
    for (let i = 1; i <= times; i++) for (const type of ['mousePressed', 'mouseReleased']) await this.do('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: i });
  }
  async choose(selector, value) { await this.js(`(e => { e.value = '${value}'; e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); })(document.querySelector('${selector}'))`); }
  async file(name) { const { root } = await this.do('DOM.getDocument'); const { nodeId } = await this.do('DOM.querySelector', { nodeId: root.nodeId, selector: '#file' }); await this.do('DOM.setFileInputFiles', { nodeId, files: [name] }); }
  async picture(name) {
    await this.do('Page.bringToFront');   // a tab behind another one may never draw
    await this.js('document.fonts.ready.then(() => scrollTo(0, 0))'); await sleep(350);
    const h = await this.js('document.documentElement.scrollHeight'), w = await this.js('innerWidth');
    const { data } = await this.do('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { x: 0, y: 0, width: w, height: Math.max(h, 1), scale: 1 } });
    fs.writeFileSync(path.join(OUT, name), Buffer.from(data, 'base64'));
  }
}
const row = n => `#results > li:nth-child(${n})`;
const box = n => `.pfbox:nth-child(${n})`;
const states = `[...document.querySelectorAll('#results > li')].map(l => l.dataset.state).join()`;

const stop = setTimeout(() => { console.log('FAIL stopped after 10 minutes'); chrome.kill(); server?.kill(); process.exit(1); }, 600000);
try {
  let port;
  for (let i = 0; i < 100 && !port; i++) { try { port = fs.readFileSync(path.join(PROFILE, 'DevToolsActivePort'), 'utf8').split('\n')[0]; } catch { await sleep(100); } }
  await startServer();
  const a = await Tab.open(port), b = await Tab.open(port);
  const behave = async (n, how) => { await b.go('/settings'); await b.choose(`.results li:nth-child(${n}) select`, how); await b.click(`.results li:nth-child(${n}) button`); await sleep(200); await b.until(`document.querySelector('.results li:nth-child(${n}) select').value === '${how}'`, `set ${n} to ${how}`); };
  const write = async (title, ticks) => { await a.go('/'); await a.file(CLIP); await a.until(`document.getElementById('remove')`, 'the clip is there'); await a.type('[name=title]', title); for (const n of ticks) await a.click(`${box(n)} [data-pick]`); };

  // B1, B2 and the keyboard
  await a.go('/');
  check(await a.js(`document.getElementById('plan').hidden && document.getElementById('when').hidden`), 'an empty page shows no plan and no time');
  await a.click('#go'); await a.until(`!document.getElementById('problem').hidden`, 'an empty post says what is missing');
  check((await a.js(`document.getElementById('problem').innerText`)).includes('Choose a video first'), 'the sentence of the program is shown');
  await a.type('[name=title]', 'Evening at the harbour');
  await a.file(CLIP);
  await a.until(`document.getElementById('remove')`, 'the clip is copied and shown');
  check(await a.js(`document.querySelector('[name=title]').value`) === 'Evening at the harbour', 'the title written while copying is still there');
  check((await a.js(`document.querySelector('.clip').innerText`)).includes('0:06 · 1080 × 1920'), 'length and size of the clip', await a.js(`document.querySelector('.clip').innerText`));
  await a.until(`(i => !i.hidden && i.naturalWidth > 0)(document.querySelector('.frame img'))`, 'the picture of the clip comes by itself', 20000);
  check(fs.statSync(CLIP).mtimeMs === before, 'the original file is untouched');
  await a.js(`document.querySelector('[name=title]').focus()`); await a.key('Enter', 'Enter', 13, '\r'); await sleep(300);
  check(await a.js(`location.pathname === '/' && !!document.getElementById('remove')`), 'Enter in the title posts nothing');
  await a.type('[name=caption]', 'The last ferry, the first lights.\n\nFilmed on a phone.');
  await a.js(`document.querySelector('${box(1)} [data-pick]').focus()`); await a.key(' ', 'Space', 32, ' ');
  check(await a.js(`!document.querySelector('${box(1)} .opts').hidden && document.querySelector('${box(2)} .opts').hidden`), 'only the ticked platform shows its settings (by keyboard)');
  await a.choose(`${box(1)} select`, 'unlisted');
  check((await a.js(`document.getElementById('plan').innerText`)).includes('unlisted'), 'the plan shows who can see it', await a.js(`document.getElementById('plan').innerText`));
  await a.until(`document.getElementById('saved').textContent.startsWith('Saved')`, 'saved'); await sleep(500);
  await a.go('/');
  check(await a.js(`document.querySelector('[name=caption]').value`) === 'The last ferry, the first lights.\n\nFilmed on a phone.' && await a.js(`document.querySelector('${box(1)} select').value`) === 'unlisted', 'a reload loses nothing');

  // D5, D6
  await a.click('[name=moment][value=later]'); await sleep(50);
  await a.click('#go'); await sleep(400);
  check(await a.js(`location.pathname`) === '/' && await a.js(`document.querySelector('#time:invalid') !== null`), 'a chosen time without a time is not posted');
  await a.choose('#time', TIME);
  const plan = await a.js(`document.getElementById('plan').innerText`);
  check(plan.includes(`public at ${SAID}`) && plan.includes('may be off') && await a.js(`document.getElementById('go').innerText`) === 'Schedule', 'the plan says when it becomes public', plan);
  await a.picture('extra-schedule.png');
  // a year on its way to being typed
  await a.until(`document.getElementById('saved').textContent.startsWith('Saved')`, 'the time is saved');
  for (const year of ['0002', '0020', '0202', '20266']) {
    await a.choose('#time', year + TIME.slice(4)); await sleep(900);
    check((await a.js(`document.getElementById('plan').innerText`)).includes('at most two years ahead'), `the plan does not promise the year ${year}`);
    await a.click('#go'); await sleep(300); check(await a.js(`location.pathname`) === '/', `the year ${year} is not posted`);
  }
  await a.go('/'); check(await a.js(`document.getElementById('time').value`) === TIME, 'a half-typed year does no harm, the earlier time is kept', await a.js('document.body.innerText'));
  await a.click(`${box(2)} [data-pick]`);
  await a.click('#go'); await a.until(`!document.getElementById('problem').hidden`, 'a time that a platform can not do is refused');
  check(await a.js(`location.pathname`) === '/', 'and nothing is posted');
  await sleep(500); await a.go('/');
  check(await a.js(`document.getElementById('time').value`) === TIME, 'the time is the same after a reload', await a.js(`document.getElementById('time').value`));
  const pressed = Date.now(); await a.click('[name=moment][value=now]');
  await a.until(`document.getElementById('saved').textContent.startsWith('Saved')`, 'the change to Now is saved');
  console.log(`     saved after ${Date.now() - pressed} ms in a tab that is ${await a.js('document.visibilityState')}`);

  // B4, C1: two pretend platforms, one fails, from two tabs with a double click
  await behave(2, 'fail');
  await b.go('/'); await a.go('/');
  await a.picture('1-crosspost.png');
  for (const [name, t] of [['A', a], ['B', b]]) check(await t.js(`document.querySelector('[name=moment]:checked').value`) === 'now', `tab ${name} shows Now before posting`);
  const empty = times('/post');
  await Promise.all([a.click('#go', 2), b.click('#go', 2)]);
  await Promise.all([a.until(`location.pathname === '/post/1'`, 'tab A is on the post'), b.until(`location.pathname === '/post/1' || document.querySelector('#problem a')?.pathname === '/post/1'`, 'tab B leads to the same post')]);
  check(times('/post') === empty + 2, 'each tab sends its form once', times('/post') - empty);
  await a.js(`window.heard = []; new MutationObserver(() => heard.push(document.getElementById('news').textContent)).observe(document.getElementById('news'), { childList: true })`);
  await a.until(`document.querySelector('progress')?.value > 20`, 'progress'); await a.picture('extra-sending.png');
  await a.until(`${states} === 'done,stopped'`, 'one finishes, the other stops');
  const heard = await a.js('heard'); console.log('     read out:', JSON.stringify(heard));
  check(heard.join(' ').includes('Not posted') && heard.join(' ').includes(': Posted'), 'both results are read out', JSON.stringify(heard));
  check(await a.js(`document.getElementById('leave').hidden`), 'nothing is sending any more');
  check(await a.js(`document.querySelector('${row(1)} form') === null && document.querySelector('${row(2)} form') !== null`), 'only the one that failed can be tried again');
  await a.picture('2-post.png');
  await behave(2, 'succeed');
  // Chrome drops the second of two quick sends by itself, so this counts inside the page
  check(await b.js(`(() => { let n = 0; document.addEventListener('submit', e => { if (!e.defaultPrevented) n++; });
    const button = document.querySelector('.results li:nth-child(2) button'), form = button.form; button.click(); button.click(); form.requestSubmit(); return n; })()`) === 1, 'a form is sent once, however often it is pressed');
  await sleep(300);
  await a.click(`${row(2)} button`, 2); await a.until(`${states} === 'done,done'`, 'trying again finishes it');
  check(times('/again') === 1, 'trying again is sent once, also with a double click', times('/again'));
  await b.go('/history'); check(await b.js(`document.querySelectorAll('.postrow').length`) === 1, 'one post in the history');

  // C1: an old tab, after a new draft has begun
  await write('Draft for two tabs', [1]); await sleep(1600); await b.go('/');
  check(await b.js(`document.querySelector('[name=title]').value`) === 'Draft for two tabs', 'a second tab shows the same draft');
  await a.click('#go'); await a.until(`location.pathname === '/post/2'`, 'posted from the first tab');
  await a.go('/'); await a.type('[name=title]', 'The next one'); await sleep(1600);
  await b.type('[name=title]', 'Changed too late');
  const already = `document.querySelector('#problem:not([hidden])')?.innerText.includes('This clip has already been posted.') && document.querySelector('#problem a').pathname === '/post/2'`;
  await b.until(already, 'the old tab says it is posted already, with a link'); await b.picture('extra-already-posted.png');
  await b.click('#go'); await sleep(500); check(await b.js(`location.pathname === '/' && ${already}`), 'its button posts nothing');
  await b.click('#remove'); await b.until(`document.querySelector('#clip-says a')?.pathname === '/post/2'`, 'nor can it take the clip away');
  await a.go('/'); check(await a.js(`document.querySelector('[name=title]').value`) === 'The next one', 'the new draft is untouched');
  await b.click('#problem a'); await b.until(`location.pathname === '/post/2'`, 'the link leads to the post');

  // C1: two tabs with different texts, at the same moment
  const number = t => t.js(`location.pathname.startsWith('/post/') && location.pathname`);
  await a.file(CLIP); await a.until(`document.getElementById('remove')`); await a.click(`${box(1)} [data-pick]`); await sleep(900); await b.go('/');
  for (const [t, words] of [[a, 'From tab A'], [b, 'From tab B']]) { await t.type('[name=title]', words); await t.type('[name=caption]', words); }
  await Promise.all([a.click('#go'), b.click('#go')]);
  await Promise.all([a, b].map(t => t.until(`location.pathname.startsWith('/post/')`, 'both tabs lead to a post')));
  check(await number(a) === await number(b), 'and it is the same one', `${await number(a)} ${await number(b)}`);
  const texts = await a.js(`[document.querySelector('h1').innerText, document.querySelector('.caption').innerText]`);
  check(texts[0] === texts[1] && texts[0].startsWith('From tab'), 'the texts of two tabs never mix', texts.join(' | '));

  // C1: the clip was changed in another tab
  await write('Clip in two tabs', [1]); await sleep(900); await b.go('/');
  await a.click('#remove'); await a.until(`document.getElementById('file')`); await a.file(OTHER); await a.until(`document.querySelector('.clip')?.innerText.includes('Another evening')`, 'another clip is chosen');
  await b.click('#go'); await b.until(`document.querySelector('#problem:not([hidden])')?.innerText.includes('The clip was changed in another tab. Reload this page.')`, 'a tab with the earlier clip says so');
  check(await b.js(`location.pathname`) === '/', 'and posts nothing');
  await a.click('#go'); await a.until(`location.pathname.startsWith('/post/') && document.body.innerText.includes('Another evening')`, 'the tab with the new clip posts it');

  // C4: a time is picked before the clip
  await a.go('/'); await a.type('[name=title]', 'Time first'); await a.click(`${box(1)} [data-pick]`); await a.click('[name=moment][value=later]');
  await a.file(CLIP); await a.until(`document.getElementById('remove')`);
  check(await a.js(`document.querySelector('[name=moment]:checked').value`) === 'later', '"At a time I choose" stays chosen after choosing a clip');
  await a.click('#go'); await sleep(400); check(await a.js(`location.pathname`) === '/', 'and is never posted as Now');
  await a.click('#remove'); await a.until(`document.getElementById('file')`); await a.click('[name=moment][value=now]'); await a.click(`${box(1)} [data-pick]`); await sleep(900);

  // the program's own sentences
  await a.js(`HTMLFormElement.prototype.submit.call(document.getElementById('draft'))`);
  await a.until(`document.getElementById('notice')?.innerText.length > 10`, 'a sentence of the program is shown');
  check(await a.js(`location.pathname + location.search`) === '/', 'and is not in the address', await a.js('location.href'));
  await a.picture('extra-notice.png'); await a.go('/'); check(await a.js(`document.getElementById('notice') === null`), 'only once');

  // C2: the program is closed and started again in the middle
  await behave(2, 'lose'); await write('A walk in the rain', [1, 2]);
  await a.click('#go'); await a.until(`document.querySelector('progress')?.value >= 20`, 'sending');
  await stopServer();
  await a.until(`document.getElementById('problem').innerText.includes("doesn't answer")`, 'a closed program is said on the page');
  await startServer();
  await a.until(`${states} === 'done,done'`, 'it goes on after a restart', 30000);
  check(await a.js(`document.getElementById('problem').hidden`), 'the message is gone again');
  await b.click('.results li button'); await b.until(`document.body.innerText.includes('started again')`, 'an old page after a restart is explained');

  // C3
  await behave(2, 'unclear'); await write('Rooftop at noon', [1, 2]);
  await a.click('#go'); await a.until(`${states} === 'done,unsure'`, 'an unclear answer');
  await sleep(2500); check(await a.js(states) === 'done,unsure', 'it is not sent again by itself');
  await a.picture('extra-unclear.png');
  await a.click(`${row(2)} button`); await a.until(`document.getElementById('confirm').open`, 'a question comes first');
  check(await a.js(`document.activeElement.textContent`) === 'Cancel', 'the safe answer has the focus');
  await a.key('Escape', 'Escape', 27); await sleep(300);
  check(await a.js(`!document.getElementById('confirm').open && ${states} === 'done,unsure'`), 'no means no');
  await behave(2, 'succeed'); await b.go(await number(a));   // b keeps showing the old attempt
  check(await b.js(states) === 'done,unsure', 'a second tab shows the unclear answer too');
  await a.click(`${row(2)} button`); await a.click('#confirm [data-ok]'); await a.until(`${states} === 'done,done'`, 'yes sends it once more');
  // the same question, answered on an old page
  await b.click(`${row(2)} button`); await b.click('#confirm [data-ok]'); await b.until(`document.readyState === 'complete' && ${states} === 'done,done'`, 'an old page leads to the post as it is now');
  await sleep(1500); check(await b.js(states) === 'done,done', 'and sends nothing');

  // scheduled
  await write('New year, same sea', [1]); await a.click('[name=moment][value=later]'); await a.choose('#time', TIME);
  await a.click('#go'); await a.until(`${states} === 'scheduled'`, 'scheduled');
  check((await a.js(`document.getElementById('results').innerText`)).includes(`makes it public at ${SAID}`), 'the time on the result', await a.js(`document.getElementById('results').innerText`));
  // its time comes while the page is open
  const many = async () => { await b.go('/history'); return b.js(`document.querySelectorAll('.postrow').length`); }, posted = await many();
  await write('Almost there', [1]); await a.type('[name=caption]', 'Nearly home.'); await a.choose(`${box(1)} select`, 'unlisted'); await a.click('[name=moment][value=later]');
  const soon = new Date(Date.now() + 5 * 60000), SOON = `${soon.getFullYear()}-${two(soon.getMonth() + 1)}-${two(soon.getDate())}T${two(soon.getHours())}:${two(soon.getMinutes())}`;
  await a.choose('#time', SOON); await a.click('#go');
  await a.until(`document.querySelector('#problem:not([hidden])')?.innerText.includes('at least 10 minutes from now')`, 'five minutes ahead is refused, with the reason');
  const kept = `JSON.stringify([location.pathname, ...['[name=title]', '[name=caption]', '${box(1)} select', '[name=moment]:checked', '#time'].map(s => document.querySelector(s).value), document.querySelector('${box(1)} [data-pick]').checked])`;
  const wanted = JSON.stringify(['/', 'Almost there', 'Nearly home.', 'unlisted', 'later', SOON, true]);
  check(await a.js(kept) === wanted, 'the text and the choices stay', await a.js(kept));
  await sleep(900); await a.go('/'); check(await a.js(kept) === wanted, 'also after a reload', await a.js(kept));
  check(await many() === posted, 'and nothing is posted', await many());
  await a.choose('#time', TIME); await a.click('#go'); await a.until(`${states} === 'scheduled'`, 'a later time is accepted');
  // nobody can wait for that, so this one post is moved to a few seconds from now in the walk's own database
  execFileSync(PY, ['-c', 'import sqlite3, sys; c = sqlite3.connect(sys.argv[1], timeout=30); n = c.execute("UPDATE posts SET when_at = ? WHERE id = ?", sys.argv[2:]).rowcount; c.commit(); c.close(); sys.exit(n != 1)',
    path.join(DATA, 'pretend', 'app.db'), new Date(Date.now() + 8000).toISOString().replace('Z', '+00:00'), (await number(a)).split('/').pop()]);
  await a.go(await number(a));
  check((await a.js(`document.getElementById('results').innerText`)).includes('makes it public at'), 'before its time', await a.js(`document.getElementById('results').innerText`));
  await a.until(`document.getElementById('results').innerText.includes('It was set to go public at')`, 'after its time the open page says so by itself', 20000);
  check(await a.js(`document.querySelector('#results a') === null`), 'a pretend result has no link');
  await behave(1, 'fail'); await write('Morning coffee', [1, 2]); await a.click('#go'); await a.until(`${states} === 'stopped,done'`, 'the last one'); const last = await number(a);

  // removing a clip
  await a.go('/'); await a.file(CLIP); await a.until(`document.getElementById('remove')`); await a.click('#remove'); await a.until(`document.getElementById('file')`, 'a clip can be taken away');

  // pictures and sizes
  await a.go('/history'); await a.picture('3-history.png'); await behave(1, 'succeed'); await behave(2, 'fail'); await a.go('/settings'); await a.picture('4-settings.png');
  await write('A very long title '.repeat(8) + 'x'.repeat(90), [1, 2]);
  await sleep(1600);
  for (const address of ['/', last, '/history', '/settings']) {
    await a.go(address);
    for (const w of [320, 390, 767, 768, 1280]) { await a.size(w, 800); const wide = await a.js('document.documentElement.scrollWidth'); check(wide <= w, `${address} fits in ${w}`, wide); }
    await a.size(390, 800); await a.picture(`narrow-${address.split('/')[1] || 'crosspost'}.png`); await a.size(1280, 900);
  }
  await a.go('/'); await a.click('#themetoggle'); await a.picture('extra-other-theme.png'); await a.click('#themetoggle');

  // everything can be reached with the Tab key
  for (const address of ['/', '/settings']) {
    await a.go(address);
    const want = await a.js(`[...document.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea')].filter(e => e.checkVisibility() && !e.disabled && !(e.type === 'radio' && !e.checked)).length`);
    const seen = [];
    for (let i = 0; i < want; i++) { await a.key('Tab', 'Tab', 9); seen.push(await a.js(`(e => { window.seen = window.seen || new Set(); const fresh = !seen.has(e); seen.add(e); return [fresh, (e.innerText || e.name || e.type).trim().slice(0, 20), getComputedStyle(e).boxShadow !== 'none']; })(document.activeElement)`)); }
    check(seen[0][1] === 'Skip to the content', 'the first stop is the skip link', seen[0][1]);
    const last = await a.js(`[...document.querySelectorAll('a[href], button, input:not([type=hidden]), select, textarea')].filter(e => e.checkVisibility() && !e.disabled && !(e.type === 'radio' && !e.checked) && !seen.has(e)).map(e => e.outerHTML.slice(0, 80)).join(' | ')`);
    check(!last || /datetime/.test(last), `${address}: the Tab key reaches everything (${want})`, last);
    check(seen.every(s => s[2]), `${address}: one can see where one is`, seen.filter(s => !s[2]).map(s => s[1]).join());
  }

  // E4
  await a.go('/history'); const posts = `document.querySelectorAll('.postrow').length`, all = await a.js(posts);
  await a.go('/settings'); await a.click('button.danger'); await a.until(`document.getElementById('confirm').open`, 'deleting asks first');
  await a.picture('extra-question.png'); await a.click('#confirm [data-no]'); await a.go('/history'); check(all > 5 && await a.js(posts) === all, 'no deletes nothing', await a.js(posts));
  // another program holds one of the copies (only Windows refuses to delete it then)
  if (process.platform === 'win32') {
  const copy = fs.readdirSync(DATA, { recursive: true }).map(f => path.join(DATA, f)).find(f => f.endsWith('.mp4') && !f.endsWith('.preview.mp4'));
  const holder = spawn(PY, ['-c', 'import sys; f = open(sys.argv[1], "rb"); print("held", flush=True); sys.stdin.read()', copy], { stdio: ['pipe', 'pipe', 'inherit'] });
  await new Promise(r => holder.stdout.once('data', r));
  await a.go('/settings'); await a.click('button.danger'); await a.click('#confirm [data-ok]'); await a.until(`document.querySelector('h1').innerText === 'Not everything is deleted'`, 'what is left is said');
  check((await a.js('document.body.innerText')).includes('Still on this computer: the video copies.'), 'in plain words', await a.js(`document.querySelector('.sub').innerText`));
  await a.picture('extra-left.png');
  for (const address of ['/', '/history', '/settings']) { await a.go(address); check(await a.js(`document.querySelector('h1') !== null`), `${address} still opens after that`, await a.js('document.body.innerText')); }
  await a.go('/deleted?left=the+video+copies');
  holder.stdin.end(); await new Promise(r => holder.on('exit', r));
  await a.click('main button.danger'); await a.click('#confirm [data-ok]'); await a.until(`location.pathname === '/deleted' && document.querySelector('h1').innerText === 'Everything is deleted'`, 'trying again deletes the rest');
  } else {
  await a.go('/settings'); await a.click('button.danger'); await a.click('#confirm [data-ok]'); await a.until(`location.pathname === '/deleted'`, 'everything is deleted');
  }
  await a.go('/history'); check((await a.js('document.body.innerText')).includes('Nothing posted yet'), 'the history is empty');
  check(fs.existsSync(CLIP), 'the original file is still there');
  await a.go('/deleted?real=1&maybe_posted=1'); await a.picture('extra-deleted.png');
  fs.mkdirSync(path.join(DATA, 'real'), { recursive: true }); fs.writeFileSync(path.join(DATA, 'real', 'connection.json'), '{}');
  await a.go('/settings'); await a.click('button.danger'); await a.click('#confirm [data-ok]'); await a.until(`location.search === '?real=1'`, 'a deleted real connection is mentioned');
  check(!fs.existsSync(path.join(DATA, 'real', 'connection.json')), 'and it is gone');
  await stopServer(); await startServer(Object.fromEntries(Object.entries(process.env).filter(([k]) => !/^(path|ffprobe|ffmpeg_dir)$/i.test(k))));
  await write('Without FFmpeg', [1]); check(await a.js(`document.querySelector('#media-notice') !== null && document.querySelector('.frame').innerText === 'No preview'`), 'without FFmpeg the page says what is missing');
  await a.picture('extra-no-ffmpeg.png'); await a.click('#go'); await a.until(`${states} === 'done'`, 'and it still posts');
  const inside = [...asked].filter(u => u.startsWith('data:')).map(u => u.slice(0, 40));   // carried along in the page or the browser; nothing is fetched
  console.log('     embedded, not fetched:', inside.join(', ') || 'none');
  const outside = [...asked].filter(u => !u.startsWith(BASE) && !u.startsWith('about:') && !u.startsWith('data:')).map(u => u.slice(0, 80));
  check(!outside.length, `nothing from outside in ${asked.size} requests`, outside.join());
  // refusals and pictures that are not ready yet are part of the walk; a script that breaks or a rule that is broken is not
  const broken = [...new Set(errors)].filter(e => !e.startsWith('Failed to load resource'));
  check(!broken.length, 'no script broke and nothing was blocked', broken.join(' | '));
} catch (e) { bad++; console.log('FAIL', e.stack); }
finally {
  clearTimeout(stop);
  chrome.kill(); server?.kill(); await sleep(1600);
  for (const d of [DATA, PROFILE]) try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) { console.log('left behind', d); }
}
console.log(bad ? `${bad} problems` : 'walk done, no problems');
process.exit(bad ? 1 : 0);
