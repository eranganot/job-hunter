"""
tests/test_b0_extension.py - the B0 Chrome extension end to end, in a real
Chrome: pair with a code, open an approved Lever-shaped job, fill the prepared
answers and the CV, press Submit (run B), follow the site to its thank-you page
and report "sent" - and the server moves the job to applied, sent by the device.

The job pages are stand-ins served by the test (same host and paths as Lever);
the app is the local test server. The extension is the one in
tools/b0-extension, with the local server added to its host permissions.
"""
import json
import os
import shutil
import tempfile
import time

import pytest

from tests.test_routes import stack, users, _user_id, _new_job  # noqa: F401

SYSTEM_CHROME = "/usr/bin/google-chrome" if os.path.exists("/usr/bin/google-chrome") else None
try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


def _bundled_chromium():
    """Playwright's own Chromium, where `playwright install chromium` has run
    (the Dockerfile, and CI since #174). Unlike branded Chrome 137+ it still
    honours --load-extension, so with it these tests run in CI instead of
    skipping (2026-11-22)."""
    if not sync_playwright:
        return None
    try:
        with sync_playwright() as pw:
            path = pw.chromium.executable_path
        return path if path and os.path.exists(path) else None
    except Exception:  # noqa: BLE001 - no driver, no browser: fall back
        return None


CHROME = _bundled_chromium() or SYSTEM_CHROME
pytestmark = pytest.mark.skipif(not (CHROME and sync_playwright), reason="needs Chrome + Playwright")

EXT = os.path.join(os.path.dirname(__file__), "..", "tools", "b0-extension")
JOB = "https://jobs.lever.co/acme-b0/1111"

POSTING = "<html><body><h2>Senior PM</h2></body></html>"
APPLY = """<html><body><form method="post" action="" enctype="multipart/form-data">
<ul>
<li class="application-question"><div class="application-label">Full name</div><input name="name" type="text"></li>
<li class="application-question"><div class="application-label">Email</div><input name="email" type="email"></li>
<li class="application-question"><div class="application-label">Resume/CV</div><input name="resume" type="file"></li>
<li class="application-question"><div class="application-label">Are you authorized to work in Israel?</div>
  <label><input type="radio" name="auth" value="Yes"> Yes</label><label><input type="radio" name="auth" value="No"> No</label></li>
</ul><button id="btn-submit" type="submit">Submit application</button></form></body></html>"""
THANKS = "<html><body><h3>Thank you for applying</h3></body></html>"


def _run(stack, users, tmp_path, job_url, pattern, handler, prepared, mode="B", as_eran=None, cover_letter=None,
         profile=None):
    """Pair the extension, open the job in run B, return (attempt row, job row)."""
    import ratelimit
    ratelimit.reset_all()          # every run pairs again; the pairing limit is per address
    db = stack["db"]
    uid = _user_id(db, "admin@example.test")
    jid = _new_job(db, uid, title="Senior PM", company="Acme B0")
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4\n% B0 test CV\n%%EOF\n")
    conn = db.get_db()
    conn.execute("UPDATE jobs SET status='approved', url=?, apply_prepared=? WHERE id=?",
                 (job_url, json.dumps(prepared), jid))
    if cover_letter is not None:
        conn.execute("UPDATE jobs SET cover_letter=? WHERE id=?", (cover_letter, jid))
    if not conn.execute("SELECT 1 FROM user_profiles WHERE user_id=?", (uid,)).fetchone():
        conn.execute("INSERT INTO user_profiles (user_id) VALUES (?)", (uid,))
    conn.execute("UPDATE user_profiles SET cv_path=? WHERE user_id=?", (str(cv), uid))
    for k, v in (profile or {}).items():
        conn.execute("UPDATE user_profiles SET %s=? WHERE user_id=?" % k, (v, uid))
    conn.commit()
    conn.close()
    code = json.loads(users["admin"].get("/api/admin/device-code")[2])["code"]
    server = "http://127.0.0.1:%d" % stack["port"]

    ext = tempfile.mkdtemp()
    shutil.copytree(EXT, ext, dirs_exist_ok=True)
    m = json.load(open(os.path.join(ext, "manifest.json")))
    m["host_permissions"].append("http://127.0.0.1/*")
    json.dump(m, open(os.path.join(ext, "manifest.json"), "w"))

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(), executable_path=CHROME, headless=False,
            args=["--headless=new", "--no-sandbox", f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
        try:
            for pat in ([pattern] if isinstance(pattern, str) else pattern):
                ctx.route(pat, handler)
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=10000)
            except Exception:
                # Branded Chrome 137+ ignores --load-extension (the fallback when
                # Playwright's Chromium is not installed); Chromium still loads it.
                pytest.skip("this Chrome does not load unpacked extensions")
            ext_id = sw.url.split("/")[2]
            popup = ctx.new_page()
            popup.goto(f"chrome-extension://{ext_id}/popup.html")
            popup.click("summary")
            popup.fill("#server", server)
            popup.fill("#code", code)
            popup.click("#pairBtn")
            popup.wait_for_selector("#main:not([hidden])")
            popup.check("input[name=mode][value=%s]" % mode)
            popup.wait_for_selector("text=Acme B0")
            popup.click(".job button")
            # A tab the extension opens is navigated by the browser itself, which
            # Playwright does not route: load the job again in that same tab
            # (same tab = same task) so the stand-in page is served.
            host = job_url.split("/")[2]
            tab = None
            for _ in range(160):          # the first load is the real site, unrouted: it can be slow
                tab = next((p for p in ctx.pages if host in p.url), None)
                if tab:
                    break
                ctx.pages[0].wait_for_timeout(250)
            assert tab, "the extension opened no tab for %s; tabs %s" % (job_url, sw.evaluate("chrome.tabs.query({}).then(t => t.map(x => x.url + ' | ' + x.pendingUrl + ' | ' + x.status))"))
            try:
                tab.goto(job_url)
            except Exception as exc:
                # The extension can move the tab on before this load finishes (Lever's
                # job page -> its /apply form): that is the extension working, not a
                # failure. CI, 2026-11-23: "interrupted by another navigation to .../apply".
                if "interrupted by another navigation" not in str(exc):
                    raise
            if not prepared and mode == "B" and not as_eran:
                tab.click("button:has-text('Submit for me')", timeout=30000)
            if as_eran:
                as_eran(tab)
            deadline = time.time() + 45
            row = None
            while time.time() < deadline and not row:
                c = db.get_db()
                row = c.execute("SELECT outcome, pressed_by, site_status, detail FROM device_attempts WHERE job_id=?",
                                (jid,)).fetchone()
                c.close()
                ctx.pages[0].wait_for_timeout(500)   # keeps Playwright serving the routed pages (time.sleep would not)
            if not row:
                raise AssertionError("no attempt reported; pages %s" % [(p.url, [f.url for f in p.frames]) for p in ctx.pages])
        finally:
            ctx.close()
    conn = db.get_db()
    job = conn.execute("SELECT status, applied_via FROM jobs WHERE id=?", (jid,)).fetchone()
    conn.close()
    return dict(row), dict(job)


def test_b0_extension_fills_submits_and_reports_sent(stack, users, tmp_path, monkeypatch):
    # Questions come from the current answerer, never the old sheet (0.7.5).
    import app as _app
    import apply_engine as _ae
    monkeypatch.setattr(_app, "GEMINI_KEY", "test")
    monkeypatch.setattr(_ae, "_claude_json", lambda prompt, **kw: [
        {"selector": q["selector"], "value": "Yes", "confidence": "high"}
        for q in (json.loads(prompt.split("Questions (JSON array): ", 1)[1].split("\n\nReturn ONLY", 1)[0])
                  if "ON BEHALF of the applicant" in prompt else []) if "authorized" in q["label"]])
    monkeypatch.setattr(_ae, "extract_applicant_data", lambda text, email, fallback_name="": {"email": email})
    posts = []

    def lever(route, request):
        u = request.url
        if request.method == "POST":
            posts.append(request.post_data_buffer or b"")
            return route.fulfill(status=302, headers={"Location": JOB + "/thanks"})
        body = THANKS if u.endswith("/thanks") else APPLY if u.endswith("/apply") else POSTING
        route.fulfill(status=200, content_type="text/html", body=body)

    prepared = [{"label": "Full name", "value": "Dana Levi"}, {"label": "Email", "value": "dana@example.test"},
                {"label": "Are you authorized to work in Israel?", "value": "Yes"}]
    row, job = _run(stack, users, tmp_path, JOB, "https://jobs.lever.co/**", lever, prepared)
    assert (row["outcome"], row["pressed_by"]) == ("sent", "extension"), row
    body = posts[0].decode("latin-1")
    assert "Dana Levi" in body and "dana@example.test" in body
    import datetime
    assert ' CV %d.pdf"' % datetime.date.today().year in body and "B0 test CV" in body   # never "cv.pdf"
    assert 'filename="cv.pdf"' not in body
    assert 'name="auth"' in body and "Yes" in body
    assert (job["status"], job["applied_via"]) == ("applied", "device")
    # The report comes from the /thanks page, which never saw the fill: the verdict
    # worked out on the form still travels with it (2026-12-07, Greenhouse/Lever).
    c = stack["db"].get_db()
    v = c.execute("SELECT verdict_sure FROM device_attempts ORDER BY id DESC LIMIT 1").fetchone()
    c.close()
    assert v["verdict_sure"] is not None, dict(v)


COMEET_JOB = "https://www.comeet.com/jobs/acme-b0/22.001/senior-pm/AB.123"
# Like comeet.com: the application frame appears only after "APPLY FOR THIS JOB" (the owner, 2026-11-22).
COMEET_PAGE = """<html><body><h2>Senior PM</h2><div id="slot"></div>
<button onclick="document.getElementById('slot').innerHTML = '<iframe src=&quot;https://www.comeet.co/jobs/acme-b0/22.001/apply?token=t&quot; style=&quot;width:600px;height:500px&quot;></iframe>'">APPLY FOR THIS JOB</button></body></html>"""
COMEET_FORM = """<html><body><form onsubmit="return false">
<label for="fn">First name</label><input id="fn" name="firstName" type="text">
<label for="cvf">Resume</label><input id="cvf" name="cv" type="file">
<button type="button" onclick="fetch('/careers-api/2.0/company/x/positions/y/apply', {method: 'POST', body: '{}'})">SUBMIT APPLICATION</button>
</form></body></html>"""


def test_b0_extension_reads_comeets_423_inside_its_form_frame(stack, users, tmp_path):
    """Comeet's form is in a comeet.co frame and its verdict is the HTTP code of
    its apply call: 423 = its bot check refused the browser (B0's question)."""
    def comeet(route, request):
        u = request.url
        if "careers-api" in u:
            return route.fulfill(status=423, content_type="application/json", body='{"status":423,"message":""}')
        if "comeet.co/" in u:
            return route.fulfill(status=200, content_type="text/html", body=COMEET_FORM)
        route.fulfill(status=200, content_type="text/html", body=COMEET_PAGE)

    row, job = _run(stack, users, tmp_path, COMEET_JOB, ["https://www.comeet.com/**", "https://www.comeet.co/**"], comeet,
                    [{"label": "First name", "value": "Dana"}])
    assert (row["outcome"], row["site_status"], row["pressed_by"]) == ("blocked", "423", "extension"), row
    assert job["status"] == "approved"            # a refusal leaves the job where it was


def test_b0_run_b_without_prepared_answers_submits_when_eran_asks(stack, users, tmp_path):
    """SmartRecruiters' check stops the server before its form, so nothing is
    prepared: Eran fills the form himself and the extension presses Submit
    ("Submit for me") - still run B."""
    def lever(route, request):
        u = request.url
        if request.method == "POST":
            return route.fulfill(status=302, headers={"Location": JOB + "/thanks"})
        body = THANKS if u.endswith("/thanks") else APPLY if u.endswith("/apply") else POSTING
        route.fulfill(status=200, content_type="text/html", body=body)

    row, job = _run(stack, users, tmp_path, JOB.replace("1111", "2222"), "https://jobs.lever.co/**", lever, [])
    assert (row["outcome"], row["pressed_by"]) == ("sent", "extension"), row


def test_b0_run_a_comeet_submit_eran_presses_is_reported_from_comeets_answer(stack, users, tmp_path):
    """Run A: Eran presses Submit. The click listener can miss it (a page may
    redraw its button), so Comeet's own apply call is what proves the press:
    the 2xx is reported as sent, pressed by the user."""
    def comeet(route, request):
        u = request.url
        if "careers-api" in u:
            return route.fulfill(status=200, content_type="application/json", body='{"status":200}')
        if "comeet.co/" in u:
            return route.fulfill(status=200, content_type="text/html", body=COMEET_FORM)
        route.fulfill(status=200, content_type="text/html", body=COMEET_PAGE)

    def eran_presses(tab):
        for _ in range(60):
            f = next((f for f in tab.frames if "://www.comeet.co/" in f.url), None)
            v = f.evaluate("document.querySelector('#fn') && document.querySelector('#fn').value") if f else None
            if v == "Dana":
                f.evaluate("fetch('/careers-api/2.0/company/x/positions/y/apply', {method: 'POST', body: '{}'})")
                return
            tab.wait_for_timeout(500)
        raise AssertionError("the form was never filled: %s" % [(f.url[:80], f.evaluate("document.body ? document.body.innerText.slice(0,200) : ''")) for f in tab.frames])

    row, job = _run(stack, users, tmp_path, COMEET_JOB.replace("AB.123", "AB.456"),
                    ["https://www.comeet.com/**", "https://www.comeet.co/**"], comeet,
                    [{"label": "First name", "value": "Dana"}], mode="A", as_eran=eran_presses)
    assert (row["outcome"], row["site_status"], row["pressed_by"]) == ("sent", "200", "user"), row
    assert job["applied_via"] == "device"


# Zenity, 2026-12-06: the company's own careers page, whose link ends in the Comeet
# position code, with Comeet's form already in a comeet.co frame. Job Hunter called it
# "Company site" and never offered it to the extension.
COMEET_EMBED_TOP = """<html><body><h1>Senior Product Manager at Acme</h1>
<iframe src="https://www.comeet.co/jobs/19.000/57.47E/apply?token=t&embedded=true" style="width:600px;height:500px"></iframe></body></html>"""


def test_b1_comeet_form_inside_a_company_careers_page_goes_through_the_extension(stack, users, tmp_path):
    import device
    url = "https://careers.acme-b1.com/careers/hybrid-tel-aviv/senior-product-manager/57.47E"
    assert device.ext_system(url) == "Comeet" and device.is_ext_system(url)
    assert device.ext_system("https://careers.acme-b1.com/careers/12345") == "Company site"

    loads = []

    def site(route, request):
        u = request.url
        loads.append(u[:60])
        if "careers-api" in u:
            return route.fulfill(status=200, content_type="application/json", body='{"status":200}')
        if "comeet.co/" in u:
            return route.fulfill(status=200, content_type="text/html", body=COMEET_FORM)
        route.fulfill(status=200, content_type="text/html", body=COMEET_EMBED_TOP)

    def eran_presses(tab):
        for _ in range(60):
            f = next((f for f in tab.frames if "://www.comeet.co/" in f.url), None)
            v = f.evaluate("document.querySelector('#fn') && document.querySelector('#fn').value") if f else None
            if v == "Dana":
                f.evaluate("fetch('/careers-api/2.0/company/x/positions/y/apply', {method: 'POST', body: '{}'})")
                return
            tab.wait_for_timeout(500)
        raise AssertionError("the form was never filled: loads %s" % loads)

    row, job = _run(stack, users, tmp_path, url, ["https://careers.acme-b1.com/**", "https://www.comeet.co/**"], site,
                    [{"label": "First name", "value": "Dana"}], mode="A", as_eran=eran_presses)
    assert (row["outcome"], row["site_status"], row["pressed_by"]) == ("sent", "200", "user"), row
    c = stack["db"].get_db()
    assert c.execute("SELECT system FROM device_attempts ORDER BY id DESC LIMIT 1").fetchone()["system"] == "Comeet"
    c.close()
    # The stand-in loads the page twice (the extension's own load, then the routed
    # one): the second form frame could only fill once the dead claim was released.
    assert loads.count(loads[1]) >= 2, loads


def test_the_popup_adds_a_job_by_its_link(stack, users, monkeypatch):
    """B0: Eran pastes a Lever link (or is on the page) and it lands in his
    queue, approved - Lever's /apply page and tracking query trimmed off."""
    import device
    monkeypatch.setattr(device, "_page_meta", lambda url: {"title": "Linkco - Head of Product", "company": "",
                                                           "description": ""})
    code = json.loads(users["admin"].get("/api/admin/device-code")[2])["code"]
    ext = tempfile.mkdtemp()
    shutil.copytree(EXT, ext, dirs_exist_ok=True)
    m = json.load(open(os.path.join(ext, "manifest.json")))
    m["host_permissions"].append("http://127.0.0.1/*")
    json.dump(m, open(os.path.join(ext, "manifest.json"), "w"))
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(), executable_path=CHROME, headless=False,
            args=["--headless=new", "--no-sandbox", f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
        try:
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=10000)
            except Exception:
                pytest.skip("this Chrome does not load unpacked extensions")
            popup = ctx.new_page()
            popup.goto(f"chrome-extension://{sw.url.split('/')[2]}/popup.html")
            popup.click("summary")
            popup.fill("#server", "http://127.0.0.1:%d" % stack["port"])
            popup.fill("#code", code)
            popup.click("#pairBtn")
            popup.wait_for_selector("#main:not([hidden])")
            popup.fill("#link", "https://jobs.lever.co/linkco/9f8e-77/apply?lever-source=LinkedIn")
            popup.click("#addLink")
            popup.wait_for_selector("text=Added: Linkco", timeout=15000)
            popup.wait_for_selector("text=Head of Product")
        finally:
            ctx.close()
    conn = stack["db"].get_db()
    row = conn.execute("SELECT status, company, title FROM jobs WHERE url='https://jobs.lever.co/linkco/9f8e-77'").fetchone()
    conn.close()
    assert dict(row) == {"status": "approved", "company": "Linkco", "title": "Head of Product"}


LETTER = ("Dear Hiring Team,\n\nI am applying for the Senior PM role at Acme because it sits where I have "
          "spent ten years: personalization products used by millions.\n\nAt DAZN I lead the team.\n\n"
          "Best regards,\nDana Levi")
COMEET_FORM_CL = """<html><body><form onsubmit="return false">
<label for="fn">First name</label><input id="fn" name="firstName" type="text">
<label for="cvf">Resume</label><input id="cvf" name="cv" type="file">
<label for="coverLetter">Attach Cover Letter</label><input id="coverLetter" name="coverLetter" type="file">
<label for="inputNote">Personal note</label><textarea id="inputNote" name="comment"></textarea>
<button type="button" onclick="fetch('/careers-api/2.0/company/x/positions/y/apply', {method: 'POST', body: JSON.stringify({
  cv: (document.getElementById('cvf').files[0] || {}).name, cl: (document.getElementById('coverLetter').files[0] || {}).name,
  cltype: (document.getElementById('coverLetter').files[0] || {}).type, note: document.getElementById('inputNote').value})})">SUBMIT APPLICATION</button>
</form></body></html>"""


def test_b0_comeet_gets_the_cover_letter_as_a_pdf_and_no_weak_note(stack, users, tmp_path):
    """The owner, 2026-11-22: the letter goes up as "<Name> Cover Letter <year>.pdf"
    in Comeet's cover-letter field, and the Personal note gets its opening -
    never the "how did you hear about us" sentence it used to get."""
    sent = []

    def comeet(route, request):
        u = request.url
        if "careers-api" in u:
            sent.append(json.loads(request.post_data or "{}"))
            return route.fulfill(status=200, content_type="application/json", body='{"status":200}')
        if "comeet.co/" in u:
            return route.fulfill(status=200, content_type="text/html", body=COMEET_FORM_CL)
        route.fulfill(status=200, content_type="text/html", body=COMEET_PAGE)

    row, job = _run(stack, users, tmp_path, COMEET_JOB.replace("AB.123", "AB.789"),
                    ["https://www.comeet.com/**", "https://www.comeet.co/**"], comeet,
                    [{"label": "First name", "value": "Dana"}], cover_letter=LETTER)
    assert (row["outcome"], row["pressed_by"]) == ("sent", "extension"), row
    import datetime
    got = sent[0]
    assert got["cl"].endswith(" Cover Letter %d.pdf" % datetime.date.today().year) and got["cltype"] == "application/pdf", got
    assert got["cv"].endswith(" CV %d.pdf" % datetime.date.today().year), got   # the CV stays in the CV field
    # No note could be written here (no model in tests): next to the PDF the note box
    # stays empty - never the letter's opening (the owner, 2026-11-23).
    assert got["note"] == "", got


# SmartRecruiters' real form (inspected 2026-11-23 on Wix's Base44 posting): every
# input inside a web component's shadow root, an "Easy Apply" dropzone at the top
# and the "Resume *" one below, a phone number next to a separate +972 picker.
SR_FORM = """<html><body>
<script>
customElements.define('spl-input', class extends HTMLElement {
  connectedCallback() {
    const r = this.attachShadow({mode: 'open'}), id = this.getAttribute('fid'), lab = this.getAttribute('label');
    r.innerHTML = (lab ? '<label for="' + id + '">' + lab + '*</label>' : '') +
      '<input id="' + id + '" type="' + (this.getAttribute('type') || 'text') + '"' +
      (lab ? '' : ' aria-label="Phone number"') + '>';
  }
});
customElements.define('spl-dropzone', class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: 'open'}).innerHTML = '<label for="f' + this.id + '">Choose a file or drop it here</label><input type="file" id="f' + this.id + '">'; }
});
customElements.define('spl-textarea', class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: 'open'}).innerHTML = '<label for="m">Let the company know about your interest</label><textarea id="m"></textarea>'; }
});
</script>
<section><h2>Easy Apply</h2><p>Choose an option to autocomplete your application.</p><spl-dropzone id="2"></spl-dropzone></section>
<section><h2>Personal information</h2>
<spl-input fid="first-name-input" label="First name"></spl-input>
<spl-input fid="last-name-input" label="Last name"></spl-input>
<spl-input fid="email-input" label="Email" type="email"></spl-input>
<spl-input fid="confirm-email-input" label="Confirm your email" type="email"></spl-input>
<span>+972</span><spl-input fid="phone" type="tel"></spl-input></section>
<section><h3>Resume *</h3><spl-dropzone id="1"></spl-dropzone></section>
<section><h3>Message to the Hiring Team</h3><spl-textarea></spl-textarea></section>
<button type="button" onclick="
  const v = id => document.querySelector('[fid=' + id + ']').shadowRoot.querySelector('input').value;
  const f = id => (document.getElementById(id).shadowRoot.querySelector('input').files[0] || {}).name || '';
  fetch('/sr-submit', {method: 'POST', body: JSON.stringify({first: v('first-name-input'), last: v('last-name-input'),
    email: v('email-input'), confirm: v('confirm-email-input'), phone: v('phone'), resume: f('1'), easy: f('2'),
    note: document.querySelector('spl-textarea').shadowRoot.querySelector('textarea').value})})
  .then(() => { document.body.innerHTML = '<h1>Thank you for applying</h1>'; });">Submit</button>
</body></html>"""


def test_b0_smartrecruiters_shadow_form_gets_contact_details_cv_and_note(stack, users, tmp_path):
    """The owner, 2026-11-23: on ServiceNow, Check Point and Wix the extension
    "doesn't do anything" - SmartRecruiters' inputs are all in shadow roots, so
    the extension saw no form and stopped without a word. And jobs added by link
    have no prepared answers, so even where it saw the form only the CV went in."""
    sent = []

    def sr(route, request):
        if request.method == "POST" and "sr-submit" in request.url:
            sent.append(json.loads(request.post_data or "{}"))
            return route.fulfill(status=200, body="{}")
        route.fulfill(status=200, content_type="text/html", body=SR_FORM)

    row, job = _run(stack, users, tmp_path, "https://jobs.smartrecruiters.com/oneclick-ui/company/Acme/publication/abc-123",
                    "https://jobs.smartrecruiters.com/**", sr, [], cover_letter=LETTER,
                    profile={"phone": "054-123-4567", "linkedin_url": "https://www.linkedin.com/in/dana"})
    assert row["outcome"] == "sent", row
    got = sent[0]
    import datetime
    assert got["first"] == "admin" and got["email"] == "admin@example.test" == got["confirm"], got   # one-word account name: no last name
    assert got["phone"] == "0541234567" or got["phone"].replace("-", "").replace(" ", "") == "0541234567", got
    assert got["resume"].endswith(" CV %d.pdf" % datetime.date.today().year) and got["easy"] == "", got
    # The owner, 2026-11-29: no personal note for now - the note box stays empty
    # even without a cover-letter file field (it used to get the whole letter).
    assert got["note"] == "", got


# SmartRecruiters in two steps, as the owner saw it on Wix and Check Point
# (2026-11-23): City is a suggestion list; "Next" opens "Preliminary questions"
# (a searchable dropdown, a Yes/No radio, the privacy declaration) without a page load.
SR_STEPS = """<html><body>
<script>
customElements.define('spl-input', class extends HTMLElement {
  connectedCallback() {
    const r = this.attachShadow({mode: 'open'}), id = this.getAttribute('fid'), lab = this.getAttribute('label');
    r.innerHTML = '<label for="' + id + '">' + lab + '*</label><input id="' + id + '" type="' + (this.getAttribute('type') || 'text') + '">';
  }
});
customElements.define('spl-dropdown', class extends HTMLElement {
  connectedCallback() {
    // As on the real form (2026-11-23 trace): the input's own label is only "*",
    // the question is text printed above it; an option selects only on a click
    // the page itself makes (window.__pageClick set by a page-world wrapper).
    const r = this.attachShadow({mode: 'open'}), opts = this.getAttribute('options').split('|');
    r.innerHTML = '<div class="q">' + this.getAttribute('label') + '</div><label for="d">*</label><input id="d" role="combobox"><div id="l"></div>';
    const i = r.getElementById('d'), l = r.getElementById('l');
    const show = () => { l.innerHTML = ''; for (const o of opts) if (o.toLowerCase().includes(i.value.toLowerCase())) {
      const e = document.createElement('spl-select-option'); e.textContent = o; e.setAttribute('role', 'option');
      e.onclick = () => { if (!window.__inPageClick) return; i.value = o; this.value = o; l.innerHTML = '';
        this.dispatchEvent(new CustomEvent('picked', {bubbles: true, detail: o})); }; l.appendChild(e); } };
    i.addEventListener('input', show); i.addEventListener('focus', show);
  }
});
customElements.define('spl-radio-group', class extends HTMLElement {
  // As SmartRecruiters builds it (its own component, inspected 2026-11-23): no
  // <input>; options are <spl-radio role="radio" label="Yes">, the question is the
  // group's label attribute, a choice is taken only on a page-world click.
  connectedCallback() {
    // The question is drawn in the shadow root only (no "label" attribute), as on
    // ServiceNow, where the text above the first option was the pinned header.
    const r = this.attachShadow({mode: 'open'});
    r.innerHTML = '<fieldset role="radiogroup"><slot></slot></fieldset>';
    this.setAttribute('required', '');
    for (const v of ['Yes', 'No']) {
      const o = document.createElement('spl-radio');
      o.setAttribute('role', 'radio'); o.setAttribute('label', v); o.setAttribute('aria-checked', 'false');
      o.textContent = v; o.style.display = 'block';
      o.addEventListener('click', () => { if (!window.__inPageClick) return;
        for (const x of this.querySelectorAll('spl-radio')) x.setAttribute('aria-checked', String(x === o)); this.value = v.toLowerCase(); });
      this.appendChild(o);
    }
  }
});
customElements.define('spl-button', class extends HTMLElement {
  // As on ServiceNow (2026-11-23): the text is slotted, so the inner button's innerText is empty.
  connectedCallback() {
    const r = this.attachShadow({mode: 'open'});
    r.innerHTML = '<button type="button" style="padding:10px 20px"><slot></slot></button>';
    r.querySelector('button').addEventListener('click', ev => {
      if (!ev.isTrusted && !window.__inPageClick) return;
      if (this.onSubmit) this.onSubmit();
    });
  }
});
customElements.define('spl-checkbox', class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: 'open'}).innerHTML = '<input type="checkbox" id="c" required><label for="c">' + this.getAttribute('label') + '*</label>'; }
});
// Page-world clicks only: a click from the extension's world does not see this flag.
const _origClick = HTMLElement.prototype.click;
HTMLElement.prototype.click = function () { window.__inPageClick = true; try { return _origClick.call(this); } finally { window.__inPageClick = false; } };
function next() {
  const v = id => document.querySelector('[fid=' + id + ']').shadowRoot.querySelector('input').value;
  window.step1 = {first: v('first-name-input'), city: document.querySelector('#city').value};
  document.getElementById('s1').remove();
  document.getElementById('s2').innerHTML = '<h2>Preliminary questions</h2>' +
    '<spl-dropdown id="years" label="How many years of experience do you have as a Product Manager in tech product companies?" options="0-2|3-5|6-9|10+"></spl-dropdown>' +
    '<div class="q">B. Are you eligible to work in Israel? ' + 'This question is long, like ServiceNow\\'s question B about U.S. Federal Government employment and the STOCK Act. '.repeat(5) + 'Answer YES if you are eligible to work in Israel <span>*</span></div>' +
    '<spl-radio-group id="elig"></spl-radio-group>' +
    '<div id="follow"></div>' +
    '<spl-checkbox id="priv" label="You declare that you have read and understand the privacy notice of Wix."></spl-checkbox>' +
    '<spl-button id="go" style="position:fixed;bottom:24px;right:40px">Submit</spl-button>';
  // A follow-up question shown only after an answer (ServiceNow: "If you selected Yes...").
  document.getElementById('years').addEventListener('picked', () => {
    document.getElementById('follow').innerHTML = '<div class="q">If you selected 10+, would you consider relocating at your own expense? <span>*</span></div><spl-radio-group id="own"></spl-radio-group>';
  });
  // Like ServiceNow's Submit (2026-11-23): a person's click or a page-world click
  // submits; the extension's own (isolated-world) click does nothing.
  document.getElementById('go').onSubmit = () => {
    const sr = id => document.getElementById(id).shadowRoot;
    fetch('/sr-submit', {method: 'POST', body: JSON.stringify(Object.assign({}, window.step1, {
      years: sr('years').getElementById('d').value, eligible: document.getElementById('elig').value === 'yes',
      own: !!document.getElementById('own') && document.getElementById('own').value === 'yes',
      privacy: sr('priv').getElementById('c').checked}))})
    .then(() => { document.body.innerHTML = '<h1>Thank you for applying</h1>'; });
  };
}
</script>
<div style="position:sticky;top:0;background:#fff">Hamerton House 18-20 Aharon Bart St., Petah Tikva, Israel</div>
<div id="s1"><h2>Personal information</h2>
<spl-input fid="first-name-input" label="First name"></spl-input>
<spl-dropdown id="city" label="City" options="Tel Aviv, Israel|Tel Mond, Israel|Haifa, Israel"></spl-dropdown>
<button type="submit" onclick="next()">Next</button></div>
<div id="s2"></div>
</body></html>"""


def test_b0_smartrecruiters_second_step_is_answered_and_city_picked(stack, users, tmp_path, monkeypatch):
    """The owner, 2026-11-23, run A and run B: "City is still missing", "the
    second page is completely empty"."""
    import app as _app
    import apply_engine as _ae
    import device as _dev
    monkeypatch.setattr(_app, "GEMINI_KEY", "test")

    def fake(prompt, **kw):
        if "ON BEHALF of the applicant" not in prompt:
            return {}
        qs = json.loads(prompt.split("Questions (JSON array): ", 1)[1].split("\n\nReturn ONLY", 1)[0])
        out = []
        for q in qs:
            if "years" in q["label"]:
                out.append({"selector": q["selector"], "value": "10+", "confidence": "high"})
            elif "eligible" in q["label"] or "own expense" in q["label"]:
                out.append({"selector": q["selector"], "value": "Yes", "confidence": "high"})
        return out
    monkeypatch.setattr(_ae, "_claude_json", fake)
    monkeypatch.setattr(_ae, "extract_applicant_data", lambda text, email, fallback_name="": {"email": email})
    conn = stack["db"].get_db()
    _uid = conn.execute("SELECT id FROM users WHERE email='admin@example.test'").fetchone()[0]
    if not conn.execute("SELECT 1 FROM user_profiles WHERE user_id=?", (_uid,)).fetchone():
        conn.execute("INSERT INTO user_profiles (user_id) VALUES (?)", (_uid,))
    conn.execute("UPDATE user_profiles SET locations=? WHERE user_id=?", ('["Tel Aviv, Israel", "San Diego"]', _uid))
    conn.commit()
    conn.close()
    sent = []

    def sr(route, request):
        if request.method == "POST" and "sr-submit" in request.url:
            sent.append(json.loads(request.post_data or "{}"))
            return route.fulfill(status=200, body="{}")
        route.fulfill(status=200, content_type="text/html", body=SR_STEPS)

    def eran(tab):                                     # run A: Eran presses Next, then Submit
        tab.wait_for_function("document.querySelector('#city') && document.querySelector('#city').value === 'Tel Aviv, Israel'", timeout=30000)
        # The extension presses "Next" itself (0.7.0).
        tab.wait_for_function("""(() => { const p = document.querySelector('#priv'); return p && p.shadowRoot.getElementById('c').checked
                                  && document.querySelector('#years').shadowRoot.getElementById('d').value === '10+'; })()""", timeout=40000)
        tab.wait_for_function("document.querySelector('#elig') && document.querySelector('#elig').value === 'yes'", timeout=30000)
        tab.wait_for_function("document.querySelector('#own') && document.querySelector('#own').value === 'yes'", timeout=20000)
        covered = tab.evaluate("""(() => { const b = document.getElementById('go').getBoundingClientRect();
            const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
            return top && top.id === 'go' ? '' : (top ? top.outerHTML.slice(0, 120) : 'nothing'); })()""")
        assert covered == "", "Submit is covered by: " + covered
        tab.click("#go")

    row, job = _run(stack, users, tmp_path, "https://jobs.smartrecruiters.com/oneclick-ui/company/Acme/publication/step-2",
                    "https://jobs.smartrecruiters.com/**", sr, [], mode="A", as_eran=eran)
    assert row["outcome"] == "sent", row
    got = sent[0]
    assert got["city"] == "Tel Aviv, Israel" and got["years"] == "10+" and got["eligible"] is True and got["privacy"] is True and got["own"] is True, got



def test_b0_run_b_extension_press_goes_through_on_a_page_world_only_submit(stack, users, tmp_path, monkeypatch):
    """The owner, 2026-11-23, ServiceNow run B: questions all answered, the extension
    "pressed" Submit and nothing happened; he had to press it himself."""
    import app as _app
    import apply_engine as _ae
    monkeypatch.setattr(_app, "GEMINI_KEY", "test")

    def fake(prompt, **kw):
        if "ON BEHALF of the applicant" not in prompt:
            return {}
        qs = json.loads(prompt.split("Questions (JSON array): ", 1)[1].split("\n\nReturn ONLY", 1)[0])
        return [{"selector": q["selector"], "value": "10+" if "years" in q["label"] else "Yes", "confidence": "high"}
                for q in qs if q["options"]]
    monkeypatch.setattr(_ae, "_claude_json", fake)
    monkeypatch.setattr(_ae, "extract_applicant_data", lambda text, email, fallback_name="": {"email": email})
    conn = stack["db"].get_db()
    _uid = conn.execute("SELECT id FROM users WHERE email='admin@example.test'").fetchone()[0]
    if not conn.execute("SELECT 1 FROM user_profiles WHERE user_id=?", (_uid,)).fetchone():
        conn.execute("INSERT INTO user_profiles (user_id) VALUES (?)", (_uid,))
    conn.execute("UPDATE user_profiles SET locations=? WHERE user_id=?", ('["Tel Aviv, Israel"]', _uid))
    conn.commit()
    conn.close()
    sent = []

    def sr(route, request):
        if request.method == "POST" and "sr-submit" in request.url:
            sent.append(json.loads(request.post_data or "{}"))
            return route.fulfill(status=200, body="{}")
        route.fulfill(status=200, content_type="text/html", body=SR_STEPS)

    def press_for_me(tab):                     # run B: once page 2 is filled, Eran clicks "Submit for me"
        tab.wait_for_function("document.querySelector('#own') && document.querySelector('#own').value === 'yes'", timeout=40000)
        tab.click("button:has-text('Submit for me')", timeout=20000)

    row, job = _run(stack, users, tmp_path, "https://jobs.smartrecruiters.com/oneclick-ui/company/Acme/publication/run-b",
                    "https://jobs.smartrecruiters.com/**", sr, [], mode="B", as_eran=press_for_me)
    assert sent, "the extension's press sent nothing"
    assert (row["outcome"], row["pressed_by"]) == ("sent", "extension"), row


# Nagish's Comeet form as the owner saw it on 2026-11-29: two Yes/No questions
# already on "No", the two text answers and the note already written from the old
# server engine's sheet ("1-3 Years", "I am highly motivated..."), nothing asked.
NAGISH_FORM = """<html><body><form onsubmit="return false">
<label for="fn">First name</label><input id="fn" name="firstName" type="text">
<label for="cvf">Resume</label><input id="cvf" name="cv" type="file">
<div class="form-group"><label class="control-label">Do you have direct experience building and launching B2C software products (consumer mobile, desktop, or subscription products)? *</label>
  <div class="radio"><label><input type="radio" id="b2y" name="b2c" value="y"> Yes</label></div>
  <div class="radio"><label><input type="radio" id="b2n" name="b2c" value="n" checked> No</label></div></div>
<div class="q"><label for="ex">Share an example of something you personally prototyped or built using AI, code, or other tools. *</label>
  <textarea id="ex" name="ex">I operationalized GenAI capabilities across discovery products at DAZN.</textarea></div>
<label for="inputNote">Personal note</label><textarea id="inputNote" name="comment"></textarea>
<button type="button" onclick="fetch('/careers-api/2.0/company/x/positions/y/apply', {method: 'POST', body: JSON.stringify({
  b2c: (document.querySelector('input[name=b2c]:checked') || {}).value, ex: document.getElementById('ex').value,
  note: document.getElementById('inputNote').value})})">SUBMIT APPLICATION</button>
</form></body></html>"""


def test_b0_prefilled_answers_are_asked_again_and_the_old_sheet_fills_contacts_only(stack, users, tmp_path, monkeypatch):
    """The owner, 2026-11-29 (Nagish): "your answers are still wrong" - B2C on "No",
    AI tools on "No", the old sheet's text and note. 0.7.4 asked nothing because the
    form was already filled, and re-checked every 2 s for 7 minutes."""
    import app as _app
    import apply_engine as _ae
    monkeypatch.setattr(_app, "GEMINI_KEY", "test")

    def fake(prompt, **kw):
        if "ON BEHALF of the applicant" not in prompt:
            return {}
        qs = json.loads(prompt.split("Questions (JSON array): ", 1)[1].split("\n\nReturn ONLY", 1)[0])
        out = []
        for q in qs:
            if "B2C" in q["label"]:
                out.append({"selector": q["selector"], "value": "Yes", "confidence": "high"})
            elif "prototyped" in q["label"]:
                out.append({"selector": q["selector"], "value": "I built Job Hunter from idea to launch.", "confidence": "high"})
        return out
    monkeypatch.setattr(_ae, "_claude_json", fake)
    monkeypatch.setattr(_ae, "extract_applicant_data", lambda text, email, fallback_name="": {"email": email})
    sent = []

    def comeet(route, request):
        u = request.url
        if "careers-api" in u:
            sent.append(json.loads(request.post_data or "{}"))
            return route.fulfill(status=200, content_type="application/json", body='{"status":200}')
        if "comeet.co/" in u:
            return route.fulfill(status=200, content_type="text/html", body=NAGISH_FORM)
        route.fulfill(status=200, content_type="text/html", body=COMEET_PAGE)

    def eran(tab):
        f = None
        for _ in range(80):
            f = next((x for x in tab.frames if "://www.comeet.co/" in x.url), None)
            if f and f.evaluate("document.getElementById('b2y') && document.getElementById('b2y').checked"):
                break
            tab.wait_for_timeout(500)
        if not (f and f.evaluate("document.getElementById('b2y').checked")):
            c = stack["db"].get_db()
            tr = [tuple(r) for r in c.execute("SELECT step, data FROM device_traces ORDER BY id DESC LIMIT 12").fetchall()]
            c.close()
            raise AssertionError("B2C stayed on No; trace %s" % tr)
        tab.wait_for_timeout(7000)                    # long enough for 0.7.4's endless re-check to show
        f.evaluate("document.querySelector('button').click()")

    old_sheet = [{"label": "First name", "value": "Dana"},
                 {"label": "Personal note", "value": "I am highly motivated to apply for the position."},
                 {"label": "Yes", "value": "[object Object]"}]
    row, job = _run(stack, users, tmp_path, COMEET_JOB.replace("AB.123", "AB.999"),
                    ["https://www.comeet.com/**", "https://www.comeet.co/**"], comeet, old_sheet, mode="A", as_eran=eran)
    assert row["outcome"] == "sent", row
    got = sent[0]
    assert got["b2c"] == "y" and got["ex"] == "I built Job Hunter from idea to launch.", got
    assert "highly motivated" not in got["note"], got
    c = stack["db"].get_db()
    steps = c.execute("SELECT COUNT(*) FROM device_traces WHERE step='new-step' AND url LIKE '%comeet.co%'").fetchone()[0]
    c.close()
    assert steps <= 1, "re-checked %d times" % steps


def test_b1_apply_all_opens_each_job_in_turn_and_each_waits_for_erans_submit(stack, users, tmp_path, monkeypatch):
    """B1.1 (2026-11-29): Apply all puts every fillable job in the batch; the
    extension opens them one at a time, fills each, waits for the owner's Submit
    (review mode), reports it and only then opens the next."""
    monkeypatch.setattr(_ae_mod(), "_claude_json", lambda prompt, **kw: [])
    db = stack["db"]
    uid = _user_id(db, "admin@example.test")
    urls = ["https://jobs.lever.co/acme-b1/%d" % n for n in (5101, 5102)]
    ids = []
    conn = db.get_db()
    conn.execute("UPDATE jobs SET status='passed' WHERE user_id=? AND status='approved'", (uid,))
    conn.commit(); conn.close()
    for n, u in enumerate(urls):
        jid = _new_job(db, uid, title="Batch PM %d" % n, company="Batch Co %d" % n)
        c = db.get_db()
        c.execute("UPDATE jobs SET status='approved', url=?, apply_prepared=? WHERE id=?",
                  (u, json.dumps([{"label": "Full name", "value": "Dana Levi"}]), jid))
        c.commit(); c.close()
        ids.append(jid)
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4\n% B1 test CV\n%%EOF\n")
    c = db.get_db()
    if not c.execute("SELECT 1 FROM user_profiles WHERE user_id=?", (uid,)).fetchone():
        c.execute("INSERT INTO user_profiles (user_id) VALUES (?)", (uid,))
    c.execute("UPDATE user_profiles SET cv_path=? WHERE user_id=?", (str(cv), uid))
    c.commit(); c.close()
    posts = []

    def lever(route, request):
        u = request.url
        if request.method == "POST":
            posts.append(u)
            return route.fulfill(status=302, headers={"Location": u.split("/apply")[0] + "/thanks"})
        body = THANKS if u.endswith("/thanks") else APPLY if u.endswith("/apply") else POSTING
        route.fulfill(status=200, content_type="text/html", body=body)

    import ratelimit
    ratelimit.reset_all()                               # this module pairs many times
    code = json.loads(users["admin"].get("/api/admin/device-code")[2])["code"]
    ext = tempfile.mkdtemp()
    shutil.copytree(EXT, ext, dirs_exist_ok=True)
    m = json.load(open(os.path.join(ext, "manifest.json")))
    m["host_permissions"].append("http://127.0.0.1/*")
    json.dump(m, open(os.path.join(ext, "manifest.json"), "w"))
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(), executable_path=CHROME, headless=False,
            args=["--headless=new", "--no-sandbox", f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
        try:
            ctx.route("https://jobs.lever.co/**", lever)
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=10000)
            except Exception:
                pytest.skip("this Chrome does not load unpacked extensions")
            ext_id = sw.url.split("/")[2]
            popup = ctx.new_page()
            popup.goto(f"chrome-extension://{ext_id}/popup.html")
            popup.click("summary")
            popup.fill("#server", "http://127.0.0.1:%d" % stack["port"])
            popup.fill("#code", code)
            popup.click("#pairBtn")
            try:
                popup.wait_for_selector("#applyAll:has-text('Apply all (2)')", timeout=20000)
            except Exception:
                raise AssertionError("popup shows: %r / %r" % (popup.inner_text("#applyAll"), popup.inner_text("#batchMsg")))
            popup.click("#applyAll")
            for u in urls:                                  # in turn: the second opens only after the first is sent
                tab = None
                for _ in range(120):
                    tab = next((p for p in ctx.pages if u.split("/")[-1] in p.url), None)
                    if tab:
                        break
                    ctx.pages[0].wait_for_timeout(250)
                assert tab, "the batch never opened %s; tabs %s" % (u, [p.url for p in ctx.pages])
                other = urls[1] if u == urls[0] else urls[0]
                if u == urls[0]:
                    assert not any(other.split("/")[-1] in p.url for p in ctx.pages), "both jobs opened at once"
                try:
                    tab.goto(u)
                except Exception as exc:
                    if "interrupted by another navigation" not in str(exc):
                        raise
                tab.wait_for_function("document.querySelector('input[name=name]') && document.querySelector('input[name=name]').value === 'Dana Levi'", timeout=30000)
                tab.wait_for_timeout(1500)
                assert len(posts) == ids.index(ids[urls.index(u)]), "something was sent before Eran pressed Submit"
                tab.click("#btn-submit")
                deadline = time.time() + 30
                while time.time() < deadline:
                    c = db.get_db()
                    done = c.execute("SELECT outcome FROM device_attempts WHERE job_id=?", (ids[urls.index(u)],)).fetchone()
                    c.close()
                    if done:
                        break
                    ctx.pages[0].wait_for_timeout(500)
                assert done and done["outcome"] == "sent", "job %s not reported" % u
        finally:
            ctx.close()
    c = db.get_db()
    st = [c.execute("SELECT status FROM jobs WHERE id=?", (j,)).fetchone()["status"] for j in ids]
    q = [r["outcome"] for r in c.execute("SELECT outcome FROM device_queue WHERE job_id IN (?,?) ORDER BY job_id", ids).fetchall()]
    c.close()
    assert st == ["applied", "applied"] and q == ["sent", "sent"], (st, q)


def _ae_mod():
    import apply_engine
    return apply_engine


# Greenhouse's new job board as read on Tenable's live form (2026-11-29): labelled
# inputs, a visually hidden CV input, and react-select dropdowns that open only on
# mouse UP over the control while its input has focus - a click, a key or typed text
# leaves them shut.
GH_JOB = "https://job-boards.greenhouse.io/acme-b1/jobs/777"
GH_FORM = """<html><body><h1>Senior PM</h1><form id="f" onsubmit="event.preventDefault(); fetch('/acme-b1/jobs/777/submit', {method: 'POST', body: JSON.stringify({
  first: document.getElementById('first_name').value, email: document.getElementById('email').value,
  cv: window.__uploaded || '',
  worked: document.querySelector('#c1').dataset.v || '', right: document.querySelector('#c2').dataset.v || '',
  city: document.querySelector('#c3').dataset.v || '', country: document.querySelector('#c4').dataset.v || '',
  nda: document.getElementById('nda').value})})
  .then(() => { document.body.innerHTML = '<h2>Thank you for applying.</h2>'; })">
<label for="first_name">First Name*</label><input id="first_name" type="text">
<label for="last_name">Last Name*</label><input id="last_name" type="text">
<label for="email">Email*</label><input id="email" type="text">
<div class="file-upload" data-allow-s3="true"><div class="upload-label">Resume/CV*</div>
<label for="resume">Attach</label><input id="resume" type="file" style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)">
<span id="cvname"></span><p class="helper-text--error" id="cverr"></p></div>
<div><label for="q1">Have you ever previously worked for Acme?*</label>
  <div class="select__control" id="c1"><div class="sv">Select...</div><input id="q1" role="combobox" aria-expanded="false" type="text"></div></div>
<div><label for="q2">Do you have the legal right to work in Israel?*</label>
  <div class="select__control" id="c2"><div class="sv">Select...</div><input id="q2" role="combobox" aria-expanded="false" type="text"></div></div>
<label for="addr">Address Line 1*</label><input id="addr" type="text">
<label for="nda">Please Review the NDA and indicate your agreement by typing your full name below*</label><input id="nda" type="text" aria-required="true">
<div><label for="q4">Country*</label>
  <div class="select__control" id="c4"><div class="sv">Select...</div><input id="q4" role="combobox" aria-expanded="false" type="text"></div></div>
<div><label for="q3">Location (City)</label>
  <div class="select__control" id="c3"><div class="sv">Select...</div><input id="q3" role="combobox" aria-expanded="false" type="text"></div></div>
<button type="submit">Submit application</button></form>
<script>
// Greenhouse uploads the CV with details fetched after the page opens (Rubrik,
// 2026-12-01): a file attached before they arrive fails with its own error, is not
// kept, and the error stays on screen even after a later upload works.
let uploader;
setTimeout(() => fetch('/uncacheable_attributes/presigned_fields?fields[]=resume').then(() => { uploader = {uploadFile: async () => {}}; }), 5000);
document.getElementById('resume').addEventListener('change', async e => {
  const f = e.target.files[0]; if (!f) return;
  try { await uploader.uploadFile(f); } catch (err) { document.getElementById('cverr').textContent = err.message; return; }
  window.__uploaded = f.name; document.getElementById('cvname').textContent = f.name;
});
// Location is a search box: no options until something is typed (BigID's live form:
// 0 options when read, "Tel Aviv, Israel" after typing).
const OPTS = {q1: () => ['Yes', 'No'], q2: () => ['Yes', 'No'],
              q3: () => document.getElementById('q3').value.trim() ? ['Tel Aviv, Israel'] : [],
              // Greenhouse's phone Country list (Rubrik's live form, 2026-12-07): 244
              // countries, United States first, Israel at index 107.
              q4: () => ['United States +1'].concat(Array.from({length: 106}, (_, i) => 'Country ' + i + ' +' + (100 + i)),
                         ['Israel +972'], Array.from({length: 136}, (_, i) => 'Land ' + i + ' +' + (300 + i)))};
document.getElementById('q3').addEventListener('input', () => {
  const lb = document.getElementById('react-select-q3-listbox'); if (!lb) return; lb.innerHTML = '';
  for (const t of OPTS.q3()) { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = t;
    o.onclick = () => { const c = document.getElementById('c3'); c.querySelector('.sv').textContent = t; c.dataset.v = t; lb.remove(); }; lb.appendChild(o); }
});
for (const id of ['q1', 'q2', 'q3', 'q4']) {
  const inp = document.getElementById(id), ctl = inp.closest('.select__control'); let down = false;
  ctl.addEventListener('mousedown', () => { down = true; });
  ctl.addEventListener('mouseup', () => {
    if (!down || document.activeElement !== inp) return; down = false;
    if (document.getElementById('react-select-' + id + '-listbox')) return;
    const lb = document.createElement('div'); lb.id = 'react-select-' + id + '-listbox'; lb.setAttribute('role', 'listbox');
    for (const t of OPTS[id]()) { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = t;
      o.onclick = () => { ctl.querySelector('.sv').textContent = t; ctl.dataset.v = t; lb.remove(); }; lb.appendChild(o); }
    ctl.parentElement.appendChild(lb); inp.setAttribute('aria-expanded', 'true');
  });
  document.addEventListener('mousedown', e => { const lb = document.getElementById('react-select-' + id + '-listbox');
    if (lb && !ctl.contains(e.target) && !lb.contains(e.target)) lb.remove(); });
}
</script></body></html>"""


def test_b1_greenhouse_form_is_filled_and_its_dropdowns_answered(stack, users, tmp_path, monkeypatch):
    """B1.2 (the owner, 2026-11-29: "yes, add greenhouse"): Greenhouse jobs go
    through the extension too. 0.9.1 had no Greenhouse host and could not open
    its dropdowns."""
    import app as _app
    import apply_engine as _ae
    monkeypatch.setattr(_app, "GEMINI_KEY", "test")

    def fake(prompt, **kw):
        if "ON BEHALF of the applicant" not in prompt:
            return {}
        qs = json.loads(prompt.split("Questions (JSON array): ", 1)[1].split("\n\nReturn ONLY", 1)[0])
        return [{"selector": q["selector"], "value": "No" if "previously" in q["label"] else
                 "Tel Aviv-Yafo" if "Location" in q["label"] else "Eran Ganot" if "NDA" in q["label"] else
                 "Israel +972" if "Country" in q["label"] else "Yes", "confidence": "high"}
                for q in qs if "previously" in q["label"] or "legal right" in q["label"] or "Location" in q["label"]
                or "NDA" in q["label"]
                # Like the live answerer (prompt: a list answer MUST be one of the options):
                # it marked Country unsure when Israel was not among the options it got.
                or ("Country" in q["label"] and (not q.get("options") or "Israel +972" in q["options"]))]
    monkeypatch.setattr(_ae, "_claude_json", fake)
    monkeypatch.setattr(_ae, "extract_applicant_data", lambda text, email, fallback_name="": {"email": email})
    import ratelimit
    ratelimit.reset_all()
    sent = []

    def gh(route, request):
        if request.method == "POST":
            sent.append(json.loads(request.post_data or "{}"))
            return route.fulfill(status=200, content_type="application/json", body="{}")
        route.fulfill(status=200, content_type="text/html", body=GH_FORM)

    def eran(tab):
        try:
            tab.wait_for_function("document.querySelector('#c1') && document.querySelector('#c1').dataset.v === 'No' && document.querySelector('#c2').dataset.v === 'Yes' && document.querySelector('#c3').dataset.v === 'Tel Aviv, Israel'", timeout=40000)
        except Exception:
            c = stack["db"].get_db()
            tr = [tuple(r) for r in c.execute("SELECT step, substr(data,1,300) FROM device_traces ORDER BY id DESC LIMIT 10").fetchall()]
            c.close()
            raise AssertionError("dropdowns not all answered: %s; trace %s" % (tab.evaluate("[...document.querySelectorAll('.select__control')].map(c => c.dataset.v || '')"), tr))
        tab.wait_for_function("!!window.__uploaded", timeout=30000)
        tab.click("button[type=submit]")

    row, job = _run(stack, users, tmp_path, GH_JOB, "https://job-boards.greenhouse.io/**", gh, [], mode="A", as_eran=eran)
    assert row["outcome"] == "sent", row
    got = sent[0]
    assert got["worked"] == "No" and got["right"] == "Yes" and got["city"] == "Tel Aviv, Israel" and got["cv"] and got["email"], got
    # Rubrik, 2026-12-01: a long question that mentions "full name" is a question, not
    # the name field - 0.11.1 never asked it and left the required NDA empty.
    assert got["nda"] == "Eran Ganot", got
    # 2026-12-07: the extension sent only the first 40 of 244 countries, Israel was not
    # among them, and the answer ("Israel +972") was dropped as not a listed option.
    assert got["country"] == "Israel +972", got
    # The CV diagnostic travels in the trace: which input took the file and that it held it.
    c = stack["db"].get_db()
    cvt = c.execute("SELECT data FROM device_traces WHERE step='cv' ORDER BY id DESC LIMIT 1").fetchone()
    c.close()
    assert cvt and json.loads(cvt["data"])["input"] == "resume" and json.loads(cvt["data"])["shown"] is True, cvt and cvt["data"]
    # B1 trial: its own verdict travels with the attempt - the address it could not
    # fill means "would have come back to you" (2026-11-29).
    c = stack["db"].get_db()
    v = c.execute("SELECT verdict_sure, verdict_reasons FROM device_attempts ORDER BY id DESC LIMIT 1").fetchone()
    c.close()
    assert v["verdict_sure"] == 0 and "Address Line 1" in v["verdict_reasons"], dict(v)
    assert "Country" not in v["verdict_reasons"], dict(v)
    assert "uploadFile" not in v["verdict_reasons"] and "no CV" not in v["verdict_reasons"], dict(v)


# BigID, 2026-11-29: Greenhouse's form inside the company's own careers page. The
# owner pressed Submit, the frame moved to its confirmation page, and nothing was
# reported - only the top page's own confirmation was ever read.
GH_EMBED_TOP = """<html><body><h1>Principal PM at Acme</h1>
<iframe src="https://job-boards.greenhouse.io/embed/job_app?for=acme&token=88" style="width:800px;height:900px"></iframe></body></html>"""
GH_EMBED_FORM = """<html><body><form method="post" action="/embed/job_app/confirmation?for=acme">
<label for="first_name">First Name*</label><input id="first_name" name="first_name" type="text">
<label for="email">Email*</label><input id="email" name="email" type="text">
<label for="resume">Attach</label><input id="resume" name="resume" type="file">
<button type="submit">Submit application</button></form></body></html>"""
GH_EMBED_DONE = "<html><body><h2>Thank you for applying.</h2></body></html>"


def test_b1_greenhouse_confirmation_inside_a_careers_page_frame_is_reported(stack, users, tmp_path):
    import ratelimit
    ratelimit.reset_all()

    def site(route, request):
        u = request.url
        if "greenhouse.io" in u:
            if request.method == "POST" or "/confirmation" in u:
                return route.fulfill(status=200, content_type="text/html", body=GH_EMBED_DONE)
            return route.fulfill(status=200, content_type="text/html", body=GH_EMBED_FORM)
        route.fulfill(status=200, content_type="text/html", body=GH_EMBED_TOP)

    def eran(tab):
        f = None
        for _ in range(80):
            f = next((x for x in tab.frames if "greenhouse.io" in x.url), None)
            if f and f.evaluate("document.getElementById('email') && document.getElementById('email').value.length > 0"):
                break
            tab.wait_for_timeout(500)
        f.evaluate("document.querySelector('form').submit()")     # the frame moves to its confirmation page

    row, job = _run(stack, users, tmp_path, "https://careers.acme-b1.com/job?gh_jid=88",
                    ["https://careers.acme-b1.com/**", "https://job-boards.greenhouse.io/**"], site,
                    [], mode="A", as_eran=eran, profile=None)
    assert row["outcome"] == "sent" and row["pressed_by"] == "user", row
    assert job["status"] == "applied"


def test_b1_3_the_app_page_sees_the_extension_and_starts_apply_all(stack, users, tmp_path):
    """B1.3 (2026-11-29): job-hunter.work/app knows the extension is installed and
    paired (bridge.js) and its Apply all button starts the extension's batch."""
    import ratelimit
    ratelimit.reset_all()
    db = stack["db"]
    uid = _user_id(db, "admin@example.test")
    conn = db.get_db()
    conn.execute("UPDATE jobs SET status='passed' WHERE user_id=? AND status='approved'", (uid,))
    conn.commit(); conn.close()
    url = "https://jobs.lever.co/acme-b13/6101"
    jid = _new_job(db, uid, title="Bridge PM", company="Bridge Co")
    c = db.get_db()
    c.execute("UPDATE jobs SET status='approved', url=? WHERE id=?", (url, jid))
    c.commit(); c.close()
    app_page = "<html><body><h1>Job Hunter</h1></body></html>"

    def routes(route, request):
        u = request.url
        if "job-hunter.work" in u:
            return route.fulfill(status=200, content_type="text/html", body=app_page)
        if request.method == "POST":
            return route.fulfill(status=302, headers={"Location": url + "/thanks"})
        body = THANKS if u.endswith("/thanks") else APPLY if u.endswith("/apply") else POSTING
        route.fulfill(status=200, content_type="text/html", body=body)

    code = json.loads(users["admin"].get("/api/admin/device-code")[2])["code"]
    ext = tempfile.mkdtemp()
    shutil.copytree(EXT, ext, dirs_exist_ok=True)
    m = json.load(open(os.path.join(ext, "manifest.json")))
    m["host_permissions"].append("http://127.0.0.1/*")
    json.dump(m, open(os.path.join(ext, "manifest.json"), "w"))
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(), executable_path=CHROME, headless=False,
            args=["--headless=new", "--no-sandbox", f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
        try:
            ctx.route("https://job-hunter.work/**", routes)
            ctx.route("https://jobs.lever.co/**", routes)
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=10000)
            except Exception:
                pytest.skip("this Chrome does not load unpacked extensions")
            ext_id = sw.url.split("/")[2]
            popup = ctx.new_page()
            popup.goto(f"chrome-extension://{ext_id}/popup.html")
            popup.click("summary")
            popup.fill("#server", "http://127.0.0.1:%d" % stack["port"])
            popup.fill("#code", code)
            popup.click("#pairBtn")
            popup.wait_for_selector("#main:not([hidden])")
            app = ctx.new_page()
            app.goto("https://job-hunter.work/app")
            app.wait_for_function("document.documentElement.dataset.jhExtPaired === '1'", timeout=15000)
            res = app.evaluate("""ids => new Promise(res => {
                window.addEventListener('message', e => { if (e.data && e.data.__jhExt && e.data.kind === 'applyAll') res(e.data.result); });
                window.postMessage({__jhApp: 'applyAll', ids}, location.origin); })""", [jid])
            assert res["queued"] == [jid], res
            tab = None
            for _ in range(120):
                tab = next((p for p in ctx.pages if "6101" in p.url), None)
                if tab:
                    break
                ctx.pages[0].wait_for_timeout(250)
            assert tab, "Apply all from the app opened no job"
            # A message from another origin is ignored.
            assert app.evaluate("""() => new Promise(res => { let got = false;
                window.addEventListener('message', e => { if (e.data && e.data.__jhExt && e.data.kind === 'applyAll') got = true; });
                const f = document.createElement('iframe'); f.srcdoc = "<script>parent.postMessage({__jhApp:'applyAll', ids:[1]}, '*')<\\/script>";
                document.body.appendChild(f); setTimeout(() => res(got), 1500); })""") is False
        finally:
            ctx.close()


def test_b1_a_page_with_no_known_form_does_not_hold_the_batch(stack, users, tmp_path):
    """Rubrik (2026-12-01): a careers page with its own form - the extension never
    ran there and the batch waited until the owner closed the tab. Now it leaves
    that job to him in its open tab and opens the next one."""
    import ratelimit
    ratelimit.reset_all()
    db = stack["db"]
    uid = _user_id(db, "admin@example.test")
    c = db.get_db()
    c.execute("UPDATE jobs SET status='passed' WHERE user_id=? AND status='approved'", (uid,))
    c.commit(); c.close()
    own = "https://careers.ownform-b1.com/job?gh_jid=91"
    lever = "https://jobs.lever.co/acme-b1w/7101"
    ids = []
    for n, u in enumerate((own, lever)):
        jid = _new_job(db, uid, title="Watch PM %d" % n, company="Watch Co %d" % n)
        c = db.get_db(); c.execute("UPDATE jobs SET status='approved', url=? WHERE id=?", (u, jid)); c.commit(); c.close()
        ids.append(jid)

    def routes(route, request):
        u = request.url
        if "ownform-b1" in u:
            return route.fulfill(status=200, content_type="text/html", body="<form><input name=x><button>Apply</button></form>")
        body = THANKS if u.endswith("/thanks") else APPLY if u.endswith("/apply") else POSTING
        route.fulfill(status=200, content_type="text/html", body=body)

    code = json.loads(users["admin"].get("/api/admin/device-code")[2])["code"]
    ext = tempfile.mkdtemp()
    shutil.copytree(EXT, ext, dirs_exist_ok=True)
    m = json.load(open(os.path.join(ext, "manifest.json")))
    m["host_permissions"].append("http://127.0.0.1/*")
    json.dump(m, open(os.path.join(ext, "manifest.json"), "w"))
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(), executable_path=CHROME, headless=False,
            args=["--headless=new", "--no-sandbox", f"--disable-extensions-except={ext}", f"--load-extension={ext}"])
        try:
            ctx.route("https://careers.ownform-b1.com/**", routes)
            ctx.route("https://jobs.lever.co/**", routes)
            try:
                sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=10000)
            except Exception:
                pytest.skip("this Chrome does not load unpacked extensions")
            popup = ctx.new_page()
            popup.goto(f"chrome-extension://{sw.url.split('/')[2]}/popup.html")
            popup.click("summary")
            popup.fill("#server", "http://127.0.0.1:%d" % stack["port"])
            popup.fill("#code", code)
            popup.click("#pairBtn")
            popup.wait_for_selector("#applyAll:has-text('Apply all (2)')", timeout=20000)
            popup.click("#applyAll")
            first = None
            for _ in range(60):
                first = next((p for p in ctx.pages if "ownform-b1" in p.url), None)
                if first:
                    break
                ctx.pages[0].wait_for_timeout(250)
            assert first, [p.url for p in ctx.pages]
            first.goto(own)                       # routed, like the other tests' first load
            second = None
            for _ in range(160):                  # 25 s after the page loaded, then the next job
                second = next((p for p in ctx.pages if "7101" in p.url), None)
                if second:
                    break
                ctx.pages[0].wait_for_timeout(250)
            assert second, "the batch waited on a page with no form it knows"
            assert not first.is_closed(), "the job left to Eran must stay open"
        finally:
            ctx.close()
    c = db.get_db()
    out = c.execute("SELECT outcome FROM device_queue WHERE job_id=?", (ids[0],)).fetchone()["outcome"]
    c.close()
    assert out.startswith("not filled"), out
