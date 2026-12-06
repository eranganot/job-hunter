"""
Plan B, test B0 (2026-11-22): applications sent from the owner's own device.

The server keeps preparing (the filled-in answers C already stores in
jobs.apply_prepared, the CV); a Chrome extension or a WebView test app on the
owner's device fills the employer's form, presses Submit from the owner's own
connection and reports what the site answered. Comeet, Lever and SmartRecruiters
refuse the server's browser (Comeet 423 every time since 2026-11-10, DataDome,
Lever's puzzle) but took the owner's own application by hand - B0 measures
whether they take one sent from his device.

Owner-only, like auto-apply (the owner, 2026-11-22): every token belongs to an
admin account and stops working if the account is no longer admin.

Auth is a bearer token, never the session cookie, so these calls cannot be
made by another site through the owner's browser: the cross-site check that
guards cookie requests does not apply to them.
"""
import hashlib
import json
import random
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import db as database

CODE_MINUTES = 10
OUTCOMES = ("sent", "blocked", "nothing_sent", "unknown")
PRESSED_BY = ("user", "extension")


def _h(s: str) -> str:
    return hashlib.sha256((s or "").encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def new_code(user_id: int) -> str:
    """A 6-digit pairing code for this user, valid CODE_MINUTES. Replaces any
    code the user had."""
    code = "%06d" % random.SystemRandom().randrange(0, 1_000_000)
    exp = (datetime.now(timezone.utc) + timedelta(minutes=CODE_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
    conn = database.get_db()
    try:
        conn.execute("DELETE FROM device_codes WHERE user_id=? OR expires_at < ?", (user_id, _now()))
        conn.execute("INSERT INTO device_codes (code_hash, user_id, expires_at) VALUES (?,?,?)",
                     (_h(code), user_id, exp))
        conn.commit()
    finally:
        conn.close()
    return code


def pair(code: str, label: str = "") -> str | None:
    """Swap a valid code for a device token (shown once, stored hashed).
    None when the code is wrong, used or expired."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != 6:
        return None
    conn = database.get_db()
    try:
        r = conn.execute("SELECT user_id FROM device_codes WHERE code_hash=? AND expires_at >= ?",
                         (_h(code), _now())).fetchone()
        if not r:
            return None
        conn.execute("DELETE FROM device_codes WHERE code_hash=?", (_h(code),))
        token = secrets.token_urlsafe(32)
        conn.execute("INSERT INTO device_tokens (user_id, token_hash, label, created_at) VALUES (?,?,?,?)",
                     (r["user_id"], _h(token), (label or "device")[:60], _now()))
        conn.commit()
        return token
    finally:
        conn.close()


def allowed(user) -> bool:
    """Who may pair a device: admins, plus the accounts the owner lists in the
    Railway variable DEVICE_USERS (comma-separated emails) - B1.0, 2026-11-29:
    the store reviewer's test account. Nobody else until the owner's Gate C."""
    if not user:
        return False
    u = dict(user)
    if (u.get("role") or "").strip().lower() == "admin":
        return True
    import os
    listed = {e.strip().lower() for e in os.environ.get("DEVICE_USERS", "").split(",") if e.strip()}
    return (u.get("email") or "").strip().lower() in listed


def user_for(headers) -> dict | None:
    """The allowed account behind 'Authorization: Bearer <device token>', or None."""
    auth = (headers.get("Authorization", "") if headers else "") or ""
    if not auth.lower().startswith("bearer "):
        return None
    token = auth[7:].strip()
    if not token:
        return None
    conn = database.get_db()
    try:
        r = conn.execute(
            "SELECT u.*, t.id AS device_token_id FROM device_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.token_hash=? AND COALESCE(t.revoked,0)=0", (_h(token),)).fetchone()
        if not r or not allowed(r):
            return None
        conn.execute("UPDATE device_tokens SET last_used_at=? WHERE id=?", (_now(), r["device_token_id"]))
        conn.commit()
        return dict(r)
    finally:
        conn.close()


_GH_BOARD = re.compile(r"^https?://(?:boards|job-boards(?:\.eu)?)\.greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)/jobs/(\d+)")


def open_url(url: str) -> str:
    """Where the extension opens a job. A Greenhouse board link goes straight to
    Greenhouse's own form (job-boards.greenhouse.io/embed/job_app): Rubrik's
    board link redirects to rubrik.com, which draws its own form and posts it to
    rubrik.com/bin/greenhouse/submitForm - no Greenhouse page, so the extension
    never ran there (2026-12-01). The embed form is the same application."""
    m = _GH_BOARD.match(url or "")
    if m:
        return "https://job-boards.greenhouse.io/embed/job_app?for=%s&token=%s" % (m.group(1), m.group(2))
    return url


def jobs(user_id: int) -> list:
    """The user's approved jobs, with what the server prepared for each."""
    import apply_engine as ae
    conn = database.get_db()
    try:
        rows = conn.execute(
            "SELECT id, title, company, url, apply_status, apply_error, apply_failure_type, apply_prepared "
            "FROM jobs WHERE user_id=? AND status='approved' ORDER BY id DESC", (user_id,)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            prepared = json.loads(r["apply_prepared"]) if r["apply_prepared"] else []
        except (TypeError, ValueError):
            prepared = []
        url = r["url"] or ""
        out.append({"id": r["id"], "title": r["title"], "company": r["company"], "url": url,
                    "open_url": open_url(url),
                    "system": ext_system(url), "route": ae.apply_route(url),
                    "apply_status": r["apply_status"] or "", "apply_error": r["apply_error"] or "",
                    "prepared": prepared if isinstance(prepared, list) else []})
    return out


def applicant(user) -> dict:
    """The contact details every form asks for, from the Profile page (the
    source of truth for who is applying, 2026-11-07) - for the extension to fill
    where no prepared answer covers a field. No model call: the job list is
    asked for every time the popup opens."""
    import apply_engine as ae
    uid = user["id"]
    conn = database.get_db()
    try:
        p = conn.execute("SELECT phone, linkedin_url, locations FROM user_profiles WHERE user_id=?", (uid,)).fetchone()
        u = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    finally:
        conn.close()
    u = dict(u) if u else {}
    name = (u.get("name") or user.get("name") or "").strip()
    parts = name.split()
    phone = ((p["phone"] if p else "") or u.get("phone") or "").strip()
    intl = ae.intl_phone(phone, "Israel") if phone else ""
    local = re.sub(r"^\+972[\s-]*", "0", intl) if intl.startswith("+972") else phone
    # user_profiles.locations is JSON text - '["Tel Aviv, Israel", "San Diego"]'.
    # 0.5.0 read it from users (no such column: always empty) and split it on
    # commas (the owner, 2026-11-23: "City is still missing"). The first place
    # that isn't remote/hybrid, its city part.
    city = ""
    try:
        locs = json.loads((p["locations"] if p else "") or "[]")
    except (TypeError, ValueError):
        locs = re.split(r"[;|]", (p["locations"] if p else "") or "")
    for c in (locs if isinstance(locs, list) else [str(locs)]):
        c = str(c).split(",")[0].strip()
        if c and not re.search(r"remote|hybrid|anywhere|^israel$", c, re.I):
            city = c
            break
    out = {"full_name": name, "first_name": parts[0] if parts else "",
           "last_name": " ".join(parts[1:]), "email": (u.get("email") or user.get("email") or "").strip(),
           "phone": intl, "phone_local": local, "linkedin_url": ((p["linkedin_url"] if p else "") or "").strip(),
           "city": city}
    try:
        import app as _app
        notes = _app._standing_answers(uid).get("standing_notes") or ""
        gh = re.search(r"https?://(?:www\.)?github\.com/[A-Za-z0-9_.-]+", notes)
        if gh:
            out["github_url"] = gh.group(0)
    except Exception as exc:  # noqa: BLE001 - GitHub is optional
        print("[device] standing notes for user %s: %s" % (uid, exc))
    return out


def record(user_id: int, data: dict) -> dict:
    """One attempt from a device. 'sent' also moves the job to applied, sent by
    the device (applied_via='device': the success-rate table counts it as sent,
    never as a hand-marked job). Other outcomes leave the job where it is."""
    outcome = str(data.get("outcome") or "unknown")
    if outcome not in OUTCOMES:
        outcome = "unknown"
    pressed = str(data.get("pressed_by") or "")
    pressed = pressed if pressed in PRESSED_BY else "user"
    try:
        job_id = int(data.get("job_id"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "job_id is required"}
    conn = database.get_db()
    try:
        job = conn.execute("SELECT id, url FROM jobs WHERE id=? AND user_id=?", (job_id, user_id)).fetchone()
        if not job:
            return {"ok": False, "error": "job not found"}
        import apply_engine as ae
        # The extension's own verdict on its fill (B1 trial, 2026-11-29).
        v = data.get("verdict") if isinstance(data.get("verdict"), dict) else None
        v_sure = (1 if v.get("sure") else 0) if v else None
        v_reasons = json.dumps([str(x)[:160] for x in (v.get("reasons") or [])][:12]) if v else None
        conn.execute(
            "INSERT INTO device_attempts (user_id, job_id, system, device, pressed_by, outcome, site_status, "
            "detail, url, created_at, verdict_sure, verdict_reasons) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, job_id, ext_system(job["url"] or ""), str(data.get("device") or "")[:40], pressed,
             outcome, str(data.get("site_status") or "")[:40], str(data.get("detail") or "")[:500],
             str(data.get("url") or "")[:500], _now(), v_sure, v_reasons))
        # Its turn in an Apply all batch is over, whatever the outcome (B1.1).
        conn.execute("UPDATE device_queue SET state='done', outcome=?, claim_until=NULL, updated_at=? "
                     "WHERE user_id=? AND job_id=?", (outcome, _now(), user_id, job_id))
        if outcome == "sent":
            now = datetime.now().isoformat()
            conn.execute(
                "UPDATE jobs SET status='applied', applied_date=?, apply_status=?, applied_via='device', "
                "apply_submitted_at=?, apply_error=NULL, apply_failure_type=NULL, apply_failure_detail=NULL, "
                "apply_confirmation=? WHERE id=? AND user_id=?",
                (now, "confirmed" if data.get("confirmed") else "submitted", now,
                 str(data.get("detail") or "Sent from the device")[:400], job_id, user_id))
        conn.commit()
    finally:
        conn.close()
    try:
        import analytics
        _ev = {"via": "device", "outcome": str(outcome)[:30], "ats": (ae.ats_name(job["url"] or "") or "other")[:30],
               "pressed_by": str(pressed)[:20]}
        analytics.track(user_id, "apply_attempted", _ev)
        if outcome == "sent":
            analytics.track(user_id, "job_applied", _ev)
    except Exception as _ae_exc:
        print("[device] analytics not sent: %s" % _ae_exc)
    if outcome == "sent":
        database.log_activity(user_id, "job_applied", "Sent from %s (%s pressed Submit): job %s"
                              % (str(data.get("device") or "device")[:40], pressed, job_id))
    return {"ok": True}


LINK_SYSTEMS = ("Comeet", "Lever", "SmartRecruiters", "Greenhouse")

# A company careers page that embeds Comeet's form ends in the Comeet position
# code: zenity.io/careers/.../senior-product-manager/57.47E (2026-12-06, the page
# loads comeet.co/jobs/19.000/57.47E/apply in a frame); also seen on Gett
# (/careers/C2.47D/), SuperPlay (/careers-position/04.47A/), Buildots (/careers/00.F6D/).
_COMEET_CODE = re.compile(r"/[0-9A-F]{2}\.[0-9A-F]{3}/?$")


def ext_system(url: str) -> str:
    """The form system the extension would meet at this link."""
    import apply_engine as ae
    system = ae.ats_name(url or "")
    if system == "Company site" and _COMEET_CODE.search(urlparse(url).path or ""):
        return "Comeet"
    return system


def is_ext_system(url: str) -> bool:
    return ext_system(url) in LINK_SYSTEMS


def _page_meta(url: str) -> dict:
    """Title / company / description from the job page itself (og: tags, then
    <title>). Best effort: a page that refuses the server (SmartRecruiters'
    DataDome) leaves these empty and the link's own path names the company."""
    import html as _html
    import re
    import urllib.request
    out = {"title": "", "company": "", "description": ""}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (JobHunter link import)"})
        with urllib.request.urlopen(req, timeout=10) as r:
            page = r.read(600_000).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - any failure leaves the fields empty
        print(f"[device] page meta for {url[:80]}: {type(exc).__name__}")
        return out

    def meta(prop):
        m = re.search(r'<meta[^>]+(?:property|name)=["\']%s["\'][^>]+content=["\']([^"\']*)' % re.escape(prop), page, re.I) \
            or re.search(r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']%s["\']' % re.escape(prop), page, re.I)
        return _html.unescape(m.group(1)).strip() if m else ""
    title = meta("og:title")
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        title = _html.unescape(m.group(1)).strip() if m else ""
    out["title"] = re.sub(r"\s+", " ", title)[:200]
    out["company"] = meta("og:site_name")[:120]
    out["description"] = meta("og:description")[:4000]
    return out


def _from_link(url: str) -> tuple:
    """(company, title) read from the link and the page: Lever "Company - Title",
    Comeet "Title at Company", SmartRecruiters' path."""
    import re
    from urllib.parse import urlparse, unquote
    path = [unquote(p) for p in urlparse(url).path.split("/") if p]
    slug_company = ""
    if "lever.co" in url and path:
        slug_company = path[0]
    elif "smartrecruiters.com" in url and path:
        slug_company = path[0]
    elif "comeet." in url and len(path) >= 2 and path[0] == "jobs":
        slug_company = path[1]
    m = _page_meta(url)
    title, company = m["title"], m["company"]
    if "lever.co" in url and " - " in title:
        company, title = title.split(" - ", 1)
    elif " at " in title and not company:
        title, company = title.rsplit(" at ", 1)
    if not company or company.lower() in ("lever", "comeet", "smartrecruiters"):
        company = re.sub(r"[-_]+", " ", slug_company).strip().title()
    return (company or "Unknown company")[:120], (title or "Job from a link")[:200], m["description"]


def add_by_link(user_id: int, url: str) -> dict:
    """B0 (the owner, 2026-11-22): a Comeet / Lever / SmartRecruiters job he
    wants to apply to, added to his queue as approved - his search had found
    no Lever or SmartRecruiters jobs to test with. Admin-only like the rest."""
    import apply_engine as ae
    url = (url or "").strip()
    if not url.lower().startswith("https://"):
        return {"ok": False, "error": "Paste the job's https:// link."}
    system = ext_system(url)
    if system not in LINK_SYSTEMS:
        return {"ok": False, "error": "Only Comeet, Lever, SmartRecruiters and Greenhouse links are part of this test (this one is %s)." % system}
    conn = database.get_db()
    try:
        old = conn.execute("SELECT id, title, company, status FROM jobs WHERE user_id=? AND url=?", (user_id, url)).fetchone()
        if old:
            if old["status"] not in ("approved", "applied"):
                conn.execute("UPDATE jobs SET status='approved' WHERE id=?", (old["id"],))
                conn.commit()
            return {"ok": True, "id": old["id"], "title": old["title"], "company": old["company"],
                    "system": system, "existing": True}
    finally:
        conn.close()
    company, title, desc = _from_link(url)
    import textclean
    j = textclean.clean_job({"title": title, "company": company, "description": desc})
    title, company, desc = j.get("title") or title, j.get("company") or company, j.get("description") or ""
    conn = database.get_db()
    try:
        conn.execute(
            "INSERT INTO jobs (user_id, title, company, location, url, description, why_relevant, source, "
            "found_date, status) VALUES (?,?,?,?,?,?,?,?,?, 'approved')",
            (user_id, title, company, "", url, desc, "Added by link (B0 test)", "link",
             datetime.now().isoformat()))
        jid = conn.execute("SELECT id FROM jobs WHERE user_id=? AND url=?", (user_id, url)).fetchone()["id"]
        conn.commit()
    finally:
        conn.close()
    database.log_activity(user_id, "job_added", "Added by link: %s at %s" % (title, company))
    return {"ok": True, "id": jid, "title": title, "company": company, "system": system, "existing": False}


def attempts(user_id: int) -> list:
    conn = database.get_db()
    try:
        rows = conn.execute(
            "SELECT a.*, j.title, j.company FROM device_attempts a LEFT JOIN jobs j ON j.id=a.job_id "
            "WHERE a.user_id=? ORDER BY a.id DESC LIMIT 200", (user_id,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


# ── B0 trace: what the extension did on a page, step by step (2026-11-23) ──
# In the database (device_traces, m0050): the in-memory version was emptied by
# every deploy, and Wix's run was lost that way. The newest 2000 rows are kept.


def add_trace(user_id: int, data: dict) -> None:
    head = (data.get("job_id"), str(data.get("url") or "")[:200], 1 if data.get("top") else 0,
            str(data.get("version") or "")[:12])
    conn = database.get_db()
    try:
        for ev in (data.get("events") or [])[:100]:
            if isinstance(ev, dict):
                conn.execute("INSERT INTO device_traces (user_id, job_id, url, top, version, step, data) VALUES (?,?,?,?,?,?,?)",
                             (user_id,) + head + (str(ev.get("step") or "")[:40],
                              json.dumps(ev.get("data"), default=str)[:4000] if ev.get("data") is not None else None))
        conn.execute("DELETE FROM device_traces WHERE user_id=? AND id NOT IN "
                     "(SELECT id FROM device_traces WHERE user_id=? ORDER BY id DESC LIMIT 2000)", (user_id, user_id))
        conn.commit()
    finally:
        conn.close()


def traces(user_id: int, limit: int = 300, job_id: int | None = None) -> list:
    """Newest trace events first. job_id narrows to one job, so a page that
    floods the log (Nagish, 2026-11-29) can't hide another job's events."""
    limit = max(1, min(int(limit or 300), 2000))
    conn = database.get_db()
    try:
        if job_id is not None:
            rows = conn.execute("SELECT job_id, url, top, version, step, data, created_at FROM device_traces "
                                "WHERE user_id=? AND job_id=? ORDER BY id DESC LIMIT ?",
                                (user_id, job_id, limit)).fetchall()
        else:
            rows = conn.execute("SELECT job_id, url, top, version, step, data, created_at FROM device_traces "
                                "WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["at"] = str(d.pop("created_at") or "")[11:19]
        d["top"] = bool(d["top"])
        try:
            d["data"] = json.loads(d["data"]) if d["data"] else None
        except (TypeError, ValueError):
            pass
        out.append(d)
    return out


# ── B1.1 Apply all (2026-11-29) ─────────────────────────────────────────────
# The owner presses Apply all; the extension takes the batch one job at a time
# and he reviews each form before it goes (review mode, Gate B not passed yet).

LEASE_MINUTES = 15
REPEAT_DAYS = 90


def _later(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def paused() -> bool:
    """The server's kill switch: DEVICE_APPLY_ENABLED=0 on Railway stops every
    batch at its next job (the extension asks before each one)."""
    import os
    return os.environ.get("DEVICE_APPLY_ENABLED", "1").strip() == "0"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _why_not(conn, user_id: int, job) -> str:
    """Why this job may not go out from the extension, or '' when it may."""
    import apply_engine as ae
    if job["status"] != "approved":
        return "not in your queue"
    if not is_ext_system(job["url"] or ""):
        return "the extension can't fill this system yet"
    if conn.execute("SELECT 1 FROM device_attempts WHERE user_id=? AND job_id=? AND outcome='sent'",
                    (user_id, job["id"])).fetchone():
        return "already sent"
    # The same role at the same company sent in the last 90 days (Wix and
    # ServiceNow each got the owner's application twice, 2026-11-23).
    since = (datetime.now() - timedelta(days=REPEAT_DAYS)).isoformat()
    for r in conn.execute("SELECT id, company, title FROM jobs WHERE user_id=? AND status='applied' AND applied_date >= ? "
                          "AND id<>?", (user_id, since, job["id"])).fetchall():
        if _norm(r["company"]) == _norm(job["company"]) and _norm(r["title"]) == _norm(job["title"]):
            return "you applied to this role already (job %s)" % r["id"]
    return ""


def queue_add(user_id: int, job_ids: list) -> dict:
    """Put the user's jobs in the extension's queue. Returns what was queued and
    what was left out, with the reason."""
    queued, skipped = [], []
    conn = database.get_db()
    try:
        for raw in job_ids or []:
            try:
                jid = int(raw)
            except (TypeError, ValueError):
                continue
            job = conn.execute("SELECT id, title, company, url, status FROM jobs WHERE id=? AND user_id=?",
                               (jid, user_id)).fetchone()
            if not job:
                skipped.append({"id": jid, "reason": "not found"}); continue
            why = _why_not(conn, user_id, job)
            if why:
                skipped.append({"id": jid, "reason": why}); continue
            row = conn.execute("SELECT state FROM device_queue WHERE user_id=? AND job_id=?", (user_id, jid)).fetchone()
            if row and row["state"] in ("queued", "claimed"):
                queued.append(jid); continue
            if row:
                conn.execute("UPDATE device_queue SET state='queued', claim_until=NULL, outcome=NULL, updated_at=? "
                             "WHERE user_id=? AND job_id=?", (_now(), user_id, jid))
            else:
                conn.execute("INSERT INTO device_queue (user_id, job_id, state, created_at) VALUES (?,?,'queued',?)",
                             (user_id, jid, _now()))
            queued.append(jid)
        conn.commit()
    finally:
        conn.close()
    return {"queued": queued, "skipped": skipped}


def next_job(user_id: int) -> dict:
    """Claim the next job of the batch for LEASE_MINUTES. {'job': {...}} or
    {'job': None, 'paused': bool, 'left': n}."""
    if paused():
        return {"job": None, "paused": True, "left": queue_status(user_id)["queued"]}
    conn = database.get_db()
    try:
        now = _now()
        rows = conn.execute("SELECT job_id FROM device_queue WHERE user_id=? AND (state='queued' OR "
                            "(state='claimed' AND claim_until < ?)) ORDER BY created_at, job_id", (user_id, now)).fetchall()
        for r in rows:
            job = conn.execute("SELECT id, title, company, url, status FROM jobs WHERE id=? AND user_id=?",
                               (r["job_id"], user_id)).fetchone()
            why = _why_not(conn, user_id, job) if job else "not found"
            if why:
                conn.execute("UPDATE device_queue SET state='done', outcome=?, updated_at=? WHERE user_id=? AND job_id=?",
                             ("skipped: " + why, now, user_id, r["job_id"]))
                continue
            conn.execute("UPDATE device_queue SET state='claimed', claim_until=?, updated_at=? WHERE user_id=? AND job_id=?",
                         (_later(LEASE_MINUTES), now, user_id, r["job_id"]))
            conn.commit()
            one = next((j for j in jobs(user_id) if j["id"] == r["job_id"]), None)
            return {"job": one, "paused": False, "left": len(rows) - 1}
        conn.commit()
        return {"job": None, "paused": False, "left": 0}
    finally:
        conn.close()


def queue_done(user_id: int, job_id: int, outcome: str) -> None:
    """The job's turn is over: reported (any outcome) or skipped by the user."""
    conn = database.get_db()
    try:
        conn.execute("UPDATE device_queue SET state='done', outcome=?, claim_until=NULL, updated_at=? "
                     "WHERE user_id=? AND job_id=?", (str(outcome)[:80], _now(), user_id, job_id))
        conn.commit()
    finally:
        conn.close()


def queue_clear(user_id: int) -> int:
    """Stop the batch: every job not yet done leaves the queue."""
    conn = database.get_db()
    try:
        n = conn.execute("UPDATE device_queue SET state='done', outcome='stopped', claim_until=NULL, updated_at=? "
                         "WHERE user_id=? AND state IN ('queued','claimed')", (_now(), user_id)).rowcount
        conn.commit()
        return n
    finally:
        conn.close()


def queue_status(user_id: int) -> dict:
    conn = database.get_db()
    try:
        rows = conn.execute("SELECT job_id, state, outcome FROM device_queue WHERE user_id=?", (user_id,)).fetchall()
    finally:
        conn.close()
    return {"queued": sum(1 for r in rows if r["state"] == "queued"),
            "claimed": [r["job_id"] for r in rows if r["state"] == "claimed"],
            "done": {str(r["job_id"]): r["outcome"] for r in rows if r["state"] == "done"}}


def in_batch(user_id: int) -> set:
    """Jobs the extension holds right now (queued or open in a tab). The server
    engine leaves them alone: two senders on one job would send it twice."""
    conn = database.get_db()
    try:
        return {r["job_id"] for r in conn.execute(
            "SELECT job_id FROM device_queue WHERE user_id=? AND state IN ('queued','claimed')", (user_id,)).fetchall()}
    except Exception as exc:  # noqa: BLE001 - no table yet (an old database): nothing is held
        import logging
        logging.getLogger("device").warning("in_batch for user %s: %s", user_id, exc)
        return set()
    finally:
        conn.close()


def sent_today(user_id: int) -> list:
    """Applications the extension sent today (confirmed by the site), for the
    owner's summaries - the engine's "auto-submitted" never counted them."""
    since = datetime.now(timezone.utc).strftime("%Y-%m-%d") + " 00:00:00"
    conn = database.get_db()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT a.job_id, j.title, j.company FROM device_attempts a JOIN jobs j ON j.id=a.job_id "
            "WHERE a.user_id=? AND a.outcome='sent' AND a.created_at >= ? ORDER BY a.id", (user_id, since)).fetchall()]
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger("device").warning("sent_today for user %s: %s", user_id, exc)
        return []
    finally:
        conn.close()


# ── B1 trial marks (2026-11-29) ──────────────────────────────────────────────
# Gate B (confident mode) is decided on this record: every application the
# extension filled, its own verdict, and the owner's mark of how it filled it.

MARKS = ("right", "wrong")


def trial(user_id: int) -> dict:
    conn = database.get_db()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT a.id, a.job_id, a.system, a.outcome, a.pressed_by, a.created_at, a.verdict_sure, a.verdict_reasons, "
            "a.mark, a.mark_note, j.title, j.company FROM device_attempts a LEFT JOIN jobs j ON j.id=a.job_id "
            "WHERE a.user_id=? AND a.verdict_sure IS NOT NULL ORDER BY a.id DESC LIMIT 300", (user_id,)).fetchall()]
    finally:
        conn.close()
    for r in rows:
        try:
            r["verdict_reasons"] = json.loads(r["verdict_reasons"] or "[]")
        except (TypeError, ValueError):
            r["verdict_reasons"] = []
    marked = [r for r in rows if r["mark"]]
    sure = [r for r in marked if r["verdict_sure"]]
    return {"items": rows,
            "summary": {"filled": len(rows), "marked": len(marked),
                        "sure_marked": len(sure), "sure_wrong": sum(1 for r in sure if r["mark"] == "wrong"),
                        "unsure_marked": len(marked) - len(sure),
                        "wrong": sum(1 for r in marked if r["mark"] == "wrong"),
                        "systems": sorted({r["system"] for r in rows if r["system"]})}}


def set_mark(user_id: int, attempt_id: int, mark: str, note: str = "") -> bool:
    if mark not in MARKS:
        return False
    conn = database.get_db()
    try:
        n = conn.execute("UPDATE device_attempts SET mark=?, mark_note=?, marked_at=? WHERE id=? AND user_id=?",
                         (mark, (note or "")[:500], _now(), attempt_id, user_id)).rowcount
        conn.commit()
        return n > 0
    finally:
        conn.close()
