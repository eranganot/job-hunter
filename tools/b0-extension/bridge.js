// B1.3 (2026-11-29): the bridge between job-hunter.work and the extension. It tells
// the app the extension is here (and paired), and passes the app's two requests on:
// connect (a one-time code the app fetched for the signed-in account) and Apply all.
// Only the page's own messages count: same window, same origin.
(() => {
  if (window.top !== window) return;
  const version = chrome.runtime.getManifest().version;
  const say = data => window.postMessage(Object.assign({__jhExt: true}, data), location.origin);
  const ask = msg => new Promise(res => { try { chrome.runtime.sendMessage(msg, res); } catch (e) { res(null); } });
  async function announce() {
    const r = await ask({type: 'paired?'});
    document.documentElement.dataset.jhExt = version;
    document.documentElement.dataset.jhExtPaired = r && r.paired ? '1' : '0';
    say({kind: 'ready', version, paired: !!(r && r.paired)});
  }
  window.addEventListener('message', async e => {
    const d = e.data;
    if (e.source !== window || e.origin !== location.origin || !d || !d.__jhApp) return;
    if (d.__jhApp === 'ping') return announce();
    if (d.__jhApp === 'pair' && /^\d{6}$/.test(String(d.code || ''))) {
      const r = await ask({type: 'pair', code: String(d.code), server: location.origin});
      say({kind: 'paired', ok: !!(r && r.ok), error: (r && r.error) || ''});
      return announce();
    }
    if (d.__jhApp === 'applyAll') {
      const ids = (Array.isArray(d.ids) ? d.ids : []).map(Number).filter(n => n > 0).slice(0, 200);
      const r = await ask({type: 'applyAll', jobIds: ids});
      say({kind: 'applyAll', result: r || {error: 'The extension did not answer.'}});
    }
  });
  announce();
})();
