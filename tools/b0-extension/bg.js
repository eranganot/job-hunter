// B0 background: holds the device token, opens each job in its own tab, hands
// the tab its prepared answers and CV, and reports each attempt to Job Hunter.
// Calls go from here (not from the job page), so the employer's page never sees
// the token and the browser's cross-site rules don't apply.
const DEFAULT_SERVER = 'https://job-hunter.work';

const cfg = async () => Object.assign({server: DEFAULT_SERVER, token: '', mode: 'A'},
  await chrome.storage.local.get(['server', 'token', 'mode']));
const tasks = async () => (await chrome.storage.session.get('tasks')).tasks || {};
const saveTasks = t => chrome.storage.session.set({tasks: t});

async function api(path, opts) {
  const c = await cfg();
  const r = await fetch(c.server.replace(/\/$/, '') + path, Object.assign({
    headers: Object.assign({'Content-Type': 'application/json'}, c.token ? {Authorization: 'Bearer ' + c.token} : {}),
  }, opts || {}));
  return r;
}

const b64 = buf => {
  let s = ''; const a = new Uint8Array(buf);
  for (let i = 0; i < a.length; i += 0x8000) s += String.fromCharCode.apply(null, a.subarray(i, i + 0x8000));
  return btoa(s);
};

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    const tabId = sender.tab && sender.tab.id;
    if (msg.type === 'pair') {
      await chrome.storage.local.set({server: msg.server || DEFAULT_SERVER});
      const r = await api('/api/device/pair', {method: 'POST', body: JSON.stringify({code: msg.code, label: 'Job Hunter extension'})});
      const d = await r.json().catch(() => ({}));
      if (r.ok && d.token) { await chrome.storage.local.set({token: d.token}); return reply({ok: true}); }
      return reply({ok: false, error: d.error || ('HTTP ' + r.status)});
    }
    if (msg.type === 'add') {
      const r = await api('/api/device/jobs/add', {method: 'POST', body: JSON.stringify({url: msg.url})});
      if (r.status === 401) { await chrome.storage.local.remove('token'); return reply({error: 'unpaired'}); }
      return reply(await r.json().catch(() => ({error: 'HTTP ' + r.status})));
    }
    if (msg.type === 'jobs') {
      const r = await api('/api/device/jobs');
      if (r.status === 401) { await chrome.storage.local.remove('token'); return reply({error: 'unpaired'}); }
      return reply(await r.json());
    }
    if (msg.type === 'start') {
      const c = await cfg();
      const tab = await chrome.tabs.create({url: msg.job.open_url || msg.job.url, active: true});
      await addTask(tab.id, msg.job, msg.applicant, c.mode, false);
      return reply({ok: true});
    }
    if (msg.type === 'paired?') return reply({paired: !!(await cfg()).token});
    if (msg.type === 'applyAll') {
      const r = await api('/api/device/queue', {method: 'POST', body: JSON.stringify({job_ids: msg.jobIds || []})});
      if (r.status === 401) { await chrome.storage.local.remove('token'); return reply({error: 'unpaired'}); }
      const d = await r.json().catch(() => ({}));
      if (!r.ok) return reply({error: d.error || ('HTTP ' + r.status)});
      if ((d.queued || []).length) {
        const b = (await batchGet()) || {};
        await batchSet({active: true, windowId: b.active ? b.windowId : null, tabId: b.active ? b.tabId : null,
                        done: b.active ? (b.done || 0) : 0, total: (b.active ? (b.done || 0) : 0) + d.queued.length});
        runNext();
      }
      return reply(d);
    }
    if (msg.type === 'batch') { if (msg.tick) await runNext(); return reply(await batchGet()); }
    if (msg.type === 'stopAll') {
      await api('/api/device/queue/stop', {method: 'POST', body: '{}'}).catch(() => null);
      const b = (await batchGet()) || {};
      await batchSet(Object.assign(b, {active: false, end: 'stopped'}));
      return reply(true);
    }
    const t = await tasks();
    const task = tabId != null ? t[tabId] : null;
    if (msg.type === 'task?') {
      if (!task || task.reported) return reply(null);
      const copy = Object.assign({}, task);
      // A new page in the tab before Submit (a reload, Comeet opening its form,
      // a redirect) fills again: the frame that filled the old page is gone.
      if (sender.frameId === 0 && !task.submittedAt && task.claimed) { task.claimed = false; await saveTasks(t); }
      return reply(copy);
    }
    if (!task) return reply(null);
    if (msg.type === 'claim') {                       // the first frame with a form does the work
      // A claim held by a frame that is gone is released. On a company careers page
      // that embeds Comeet (Zenity, 2026-12-06) only the form frame runs this script,
      // so a reload never reached the top-frame reset in 'task?' and the new form
      // frame could not claim: the form stayed empty.
      if (task.claimed && task.claimDoc && task.claimDoc !== sender.documentId) {
        const alive = await chrome.tabs.sendMessage(tabId, {type: 'alive?'}, {documentId: task.claimDoc}).then(r => r === true, () => false);
        if (!alive) task.claimed = false;
      }
      if (task.claimed) return reply(false);
      task.claimed = true; task.claimDoc = sender.documentId || null; await saveTasks(t); return reply(true);
    }
    if (msg.type === 'trace') {
      await api('/api/device/trace', {method: 'POST', body: JSON.stringify({job_id: msg.jobId, url: msg.url, top: msg.top,
                                       version: msg.version, events: msg.events})}).catch(() => null);
      return reply({ok: true});
    }
    if (msg.type === 'answers') {
      const r = await api('/api/device/jobs/' + encodeURIComponent(msg.jobId) + '/answers',
                          {method: 'POST', body: JSON.stringify({questions: msg.questions, page_text: msg.page_text})});
      return reply(await r.json().catch(() => ({error: 'HTTP ' + r.status})));
    }
    if (msg.type === 'cover') {
      const r = await api('/api/device/jobs/' + encodeURIComponent(msg.jobId) + '/cover-letter');
      return reply(await r.json().catch(() => ({error: 'HTTP ' + r.status})));
    }
    if (msg.type === 'coverpdf') {
      const r = await api('/api/device/jobs/' + encodeURIComponent(msg.jobId) + '/cover-letter?format=pdf');
      if (!r.ok) return reply(null);
      const cd = r.headers.get('Content-Disposition') || '';
      const star = (cd.match(/filename\*=UTF-8''([^;]+)/i) || [])[1];
      const name = star ? decodeURIComponent(star) : ((cd.match(/filename="([^"]+)"/) || [])[1] || 'Cover Letter.pdf');
      return reply({b64: b64(await r.arrayBuffer()), name, mime: 'application/pdf'});
    }
    if (msg.type === 'cv') {
      const r = await api('/api/device/cv?job=' + encodeURIComponent(msg.jobId));
      if (!r.ok) return reply(null);
      const cd = r.headers.get('Content-Disposition') || '';
      const star = (cd.match(/filename\*=UTF-8''([^;]+)/i) || [])[1];
      const name = star ? decodeURIComponent(star) : ((cd.match(/filename="([^"]+)"/) || [])[1] || 'CV.pdf');
      return reply({b64: b64(await r.arrayBuffer()), name, mime: r.headers.get('Content-Type') || 'application/pdf'});
    }
    if (msg.type === 'submitted') {
      task.submittedAt = Date.now(); task.pressedBy = msg.pressedBy; await saveTasks(t); return reply(true);
    }
    // The verdict is worked out in the page that filled the form. Greenhouse and Lever
    // report from their confirmation page - a new page that never had it - so their
    // sends came in without one and never counted for Gate B (2026-12-07: 7 of 11
    // trial sends, all Greenhouse/Lever). bg keeps the latest and adds it to the report.
    if (msg.type === 'verdict') { task.verdict = msg.verdict; await saveTasks(t); return reply(true); }
    if (msg.type === 'report') {
      if (task.reported) return reply(false);
      task.reported = true; await saveTasks(t);
      if (!msg.attempt.verdict && task.verdict) msg.attempt.verdict = task.verdict;
      const r = await api('/api/device/attempt', {method: 'POST', body: JSON.stringify(msg.attempt)});
      const log = (await chrome.storage.local.get('log')).log || [];
      log.unshift(Object.assign({at: new Date().toISOString(), http: r.status}, msg.attempt));
      await chrome.storage.local.set({log: log.slice(0, 100)});
      // Apply all: this job's turn is over - close its tab after a moment and open the next.
      const b = await batchGet();
      if (b && b.active && b.tabId === tabId) {
        b.tabId = null; b.done = (b.done || 0) + 1; await batchSet(b);
        setTimeout(async () => { try { await chrome.tabs.remove(tabId); } catch (e) {} runNext(); }, 4000);
      }
      return reply(r.ok);
    }
    reply(null);
  })();
  return true;
});

// Apply all: a job page the extension can't work on (no form it knows - Rubrik's own
// form on rubrik.com, 2026-12-01) used to hold the whole batch until the tab was
// closed. 25 s after that page finished loading with no form claimed, the job is
// left to Eran in its open tab and the next one opens.
chrome.tabs.onUpdated.addListener(async (tabId, info) => {
  if (info.status !== 'complete') return;
  const b = await batchGet();
  if (!b || !b.active || b.tabId !== tabId) return;
  setTimeout(async () => {
    const b2 = await batchGet();
    const t = await tasks();
    if (!b2 || !b2.active || b2.tabId !== tabId || !t[tabId] || t[tabId].claimed) return;
    await api('/api/device/queue/done', {method: 'POST', body: JSON.stringify({job_id: t[tabId].jobId, outcome: 'not filled: no form the extension knows on this page'})}).catch(() => null);
    delete t[tabId]; await saveTasks(t);
    b2.tabId = null; b2.done = (b2.done || 0) + 1; b2.leftOpen = (b2.leftOpen || 0) + 1; await batchSet(b2);
    runNext();
  }, 25000);
});

chrome.tabs.onRemoved.addListener(async tabId => {
  const t = await tasks();
  const task = t[tabId];
  if (task) { delete t[tabId]; await saveTasks(t); }
  // Apply all: closing the current job's tab before it was reported skips that job.
  const b = await batchGet();
  if (b && b.active && b.tabId === tabId) {
    if (task && !task.reported) {
      await api('/api/device/queue/done', {method: 'POST', body: JSON.stringify({job_id: task.jobId, outcome: 'skipped by you'})}).catch(() => null);
    }
    b.tabId = null; b.done = (b.done || 0) + 1; await batchSet(b);
    runNext();
  }
});

// ── Apply all (B1.1, 2026-11-29) ──
// One job at a time in the batch's own window. Review mode: every form is filled
// and waits for Eran's Submit (Gate B, "confident mode", is not passed yet). The
// batch state lives in storage: Chrome stops an idle service worker, and the next
// event (a report, a closed tab, the popup) carries the batch on.
const batchGet = async () => (await chrome.storage.local.get('batch')).batch || null;
const batchSet = b => chrome.storage.local.set({batch: b});

async function addTask(tabId, job, applicant, mode, batch) {
  const t = await tasks();
  t[tabId] = {jobId: job.id, prepared: job.prepared || [], system: job.system, applicant: applicant || {},
              mode, batch, claimed: false, submittedAt: 0, reported: false};
  await saveTasks(t);
}

let running = false;
async function runNext() {
  if (running) return;
  running = true;
  try {
    const b = await batchGet();
    if (!b || !b.active) return;
    if (b.tabId) { try { await chrome.tabs.get(b.tabId); return; } catch (e) { b.tabId = null; } }
    const r = await api('/api/device/next');
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d.job) {
      await batchSet(Object.assign(b, {active: false, tabId: null, end: d.paused ? 'paused' : (r.ok ? 'done' : 'error')}));
      return;
    }
    let windowId = b.windowId;
    if (windowId) { try { await chrome.windows.get(windowId); } catch (e) { windowId = null; } }
    let tab;
    const to = d.job.open_url || d.job.url;
    if (windowId) tab = await chrome.tabs.create({windowId, url: to, active: true});
    else { const w = await chrome.windows.create({url: to, focused: true}); windowId = w.id; tab = w.tabs[0]; }
    await addTask(tab.id, d.job, d.applicant, 'A', {n: (b.done || 0) + 1, total: Math.max(b.total || 0, (b.done || 0) + 1 + (d.left || 0))});
    await batchSet(Object.assign(b, {windowId, tabId: tab.id, jobId: d.job.id, current: d.job.company + ' · ' + d.job.title}));
  } finally {
    running = false;
  }
}
