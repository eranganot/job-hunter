const B0_SYSTEMS = ['Comeet', 'Lever', 'SmartRecruiters', 'Greenhouse'];
const $ = id => document.getElementById(id);
const send = msg => new Promise(res => chrome.runtime.sendMessage(msg, res));

async function show() {
  const c = Object.assign({server: 'https://job-hunter.work', token: '', mode: 'A'},
    await chrome.storage.local.get(['server', 'token', 'mode']));
  $('server').value = c.server;
  $('codeLink').href = c.server.replace(/\/$/, '') + '/api/device/code';
  $('pair').hidden = !!c.token; $('main').hidden = !c.token;
  if (!c.token) return;
  for (const r of document.querySelectorAll('input[name=mode]')) {
    r.checked = r.value === c.mode;
    r.onchange = () => chrome.storage.local.set({mode: r.value});
  }
  const log = (await chrome.storage.local.get('log')).log || [];
  const n = o => log.filter(x => x.outcome === o).length;
  $('tally').textContent = `${n('sent')} sent, ${n('blocked')} blocked, ${n('nothing_sent')} nothing sent, ${n('unknown')} unclear`;
  const d = await send({type: 'jobs'});
  if (!d || d.error) { if (d && d.error === 'unpaired') return show(); $('jobs').innerHTML = '<span class="err">Could not load your jobs.</span>'; return; }
  // Apply all (B1.1): every job the extension can fill.
  const ready = (d.jobs || []).filter(j => B0_SYSTEMS.includes(j.system));
  const b = await send({type: 'batch', tick: true});
  if (b && b.active) {
    $('applyAll').textContent = 'Stop';
    $('applyAll').onclick = async () => { await send({type: 'stopAll'}); show(); };
    $('batchMsg').textContent = 'Running: ' + (b.done || 0) + ' of ' + (b.total || 0) + ' done' + (b.current ? ' · now ' + b.current : '');
  } else {
    $('applyAll').textContent = 'Apply all (' + ready.length + ')';
    $('applyAll').disabled = !ready.length;
    $('batchMsg').textContent = b && b.end === 'done' ? 'Last batch: ' + (b.done || 0) + ' done' +
                                (b.leftOpen ? ', ' + b.leftOpen + ' left for you in their open tabs (no form the extension knows there)' : '') + '.' :
                                b && b.end === 'paused' ? 'Paused by Job Hunter.' : '';
    $('applyAll').onclick = async () => {
      const r = await send({type: 'applyAll', jobIds: ready.map(j => j.id)});
      if (r && r.error) { $('batchMsg').textContent = r.error; return; }
      const sk = (r && r.skipped) || [];
      $('batchMsg').textContent = (r.queued || []).length + ' queued' + (sk.length ? ', ' + sk.length + ' left out (' +
        [...new Set(sk.map(x => x.reason))].join('; ') + ')' : '') + '.';
      setTimeout(show, 1500);
    };
  }
  const list = (d.jobs || []).filter(j => $('all').checked || B0_SYSTEMS.includes(j.system));
  $('jobs').innerHTML = list.length ? '' : '<span class="muted">No approved Comeet, Lever or SmartRecruiters jobs. Approve some in the app, then press Apply now on each so Noa prepares the answers (SmartRecruiters cannot be prepared: its check stops the server first).</span>';
  for (const j of list) {
    const row = document.createElement('div'); row.className = 'job';
    const info = document.createElement('div');
    const t = document.createElement('b'); t.textContent = `${j.company} · ${j.title}`;
    const m = document.createElement('span'); m.className = 'muted';
    m.textContent = `${j.system} · ${j.prepared.length ? j.prepared.length + ' answers prepared' : 'contact details + CV + cover letter; you answer the rest'}`;
    info.append(t, m);
    const inTest = B0_SYSTEMS.includes(j.system);
    if (!inTest) m.textContent = `${j.system} · not in this test: the extension can't fill it`;
    const b = document.createElement('button'); b.textContent = 'Open';
    if (!j.prepared.length || !inTest) b.className = 'quiet';
    if (!inTest) b.disabled = true;
    b.onclick = async () => { await send({type: 'start', job: j, applicant: d.applicant || {}}); window.close(); };
    row.append(info, b);
    $('jobs').appendChild(row);
  }
}

// A job page's own link: Lever's form lives at <posting>/apply, query strings are tracking.
function jobLink(u) {
  try {
    const x = new URL(u);
    if (!/comeet\.com$|lever\.co$|smartrecruiters\.com$|greenhouse\.io$/.test(x.hostname)) return '';
    let p = x.pathname.replace(/\/(apply|thanks)\/?$/, '');
    // SmartRecruiters' form page: oneclick-ui/company/<C>/publication/<id> -> the posting.
    const sr = p.match(/oneclick-ui\/company\/([^/]+)\/publication\/([^/]+)/);
    if (sr) p = '/' + sr[1] + '/' + sr[2];
    return x.origin + p;
  } catch (e) { return ''; }
}

async function add(url) {
  $('addMsg').textContent = 'Adding…';
  const r = await send({type: 'add', url});
  if (r && r.ok) {
    $('addMsg').textContent = (r.existing ? 'Already there: ' : 'Added: ') + r.company + ' · ' + r.title +
      (r.system !== 'SmartRecruiters' ? '. Press Apply now on it in the app so Noa prepares the answers.' : '.');
    show().then(() => chrome.storage.local.get('token').then(c => c.token && offerTab()));
  } else $('addMsg').textContent = (r && r.error) || 'Could not add it.';
}

async function offerTab() {
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  const u = tab && tab.url ? jobLink(tab.url) : '';
  if (!u) return;
  $('addTab').hidden = false;
  $('addTab').textContent = 'Add this page to Job Hunter';
  $('addTab').onclick = () => add(u);
}

$('addLink').onclick = () => {
  const u = jobLink($('link').value.trim());
  if (!u) { $('addMsg').textContent = 'That is not a Comeet, Lever or SmartRecruiters job link.'; return; }
  add(u);
};

$('pairBtn').onclick = async () => {
  $('pairMsg').textContent = '';
  const r = await send({type: 'pair', code: $('code').value.trim(), server: $('server').value.trim()});
  if (r && r.ok) show(); else $('pairMsg').textContent = (r && r.error) || 'Could not connect.';
};
$('all').onchange = show;
$('unpair').onclick = async e => { e.preventDefault(); await chrome.storage.local.remove('token'); show(); };
show().then(() => chrome.storage.local.get('token').then(c => c.token && offerTab()));
