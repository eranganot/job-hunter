"""
laterlist.py - a weekly reminder about the jobs a user saved for later (8 Dec 2026).

Launch-week review: of 19 users who got picks and never approved one, 12 only
passed or chose "later" (one had 20 jobs there), and they rarely came back.
Owner-approved plan:
  - Who: users with 1 or more jobs in Later (status 'deferred') who have not
    opened the app for 3 days (users.last_seen_at; sign-up time if never seen).
  - How often: at most once a week (lifecycle_emails step later_<ISO week>);
    nothing when the list is empty.
  - From Noa, after 11:30 Israel time, up to 3 jobs named, a link that opens the
    Later list; respects "stop these emails" (lifecycle_opt_out) and the
    lifecycle switch (LIFECYCLE_EMAILS).
"""
from datetime import datetime, timedelta, timezone

import lifecycle

AWAY_DAYS = 3
FMT = "%Y-%m-%d %H:%M:%S"


def _parse(s):
    s = str(s or "").replace("T", " ")[:19]
    for fmt, n in ((FMT, 19), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(s[:n], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def week_step(local: datetime) -> str:
    y, w, _d = local.isocalendar()
    return "later_%d-W%02d" % (y, w)


def compose(first: str, n: int, top: list, link: str) -> tuple:
    """(subject, body) from Noa. top = [(title, company)], best first."""
    hi = "Hi %s," % first if first else "Hi,"
    jobs = "1 job" if n == 1 else "%d jobs" % n
    subject = "You saved %s for later" % jobs
    named = "\n".join("  %s%s" % (t, (" at %s" % c) if c else "") for t, c in top[:3])
    more = n - len(top[:3])
    body = ("%s\n\nYou saved %s for later, and they're still waiting for a yes or no:\n\n%s%s\n\n"
            "Postings close without warning, so it's worth a quick look. Swipe right on the ones you "
            "want, and I'll prepare the application:\n\n%s\n\n%s"
            % (hi, jobs, named, ("\n  and %d more" % more) if more > 0 else "", link, lifecycle.NOA_SIG))
    return subject, body


def run(get_db, send, base_url, now=None, is_test=lambda e: False, can_email=True, track=None) -> dict:
    now = now or datetime.now(timezone.utc)
    out = {"sent": 0, "skipped": 0, "failed": 0}
    local = now.astimezone(lifecycle._tz())
    if (local.hour, local.minute) < lifecycle.SEND_AT:
        return out
    step = week_step(local)
    link = base_url.rstrip("/") + "/app#deferred"
    conn = get_db()
    try:
        users = conn.execute(
            "SELECT u.id, u.name, u.email, COALESCE(u.lifecycle_opt_out, 0), u.last_seen_at, u.created_date, "
            "COUNT(j.id) FROM users u JOIN jobs j ON j.user_id = u.id AND j.status = 'deferred' "
            "WHERE COALESCE(u.is_active, 1)=1 AND LOWER(COALESCE(u.role,'user'))!='admin' "
            "AND u.delete_after IS NULL "
            "GROUP BY u.id, u.name, u.email, u.lifecycle_opt_out, u.last_seen_at, u.created_date").fetchall()
        for u in users:
            uid, email, n = int(u[0]), u[2] or "", int(u[6] or 0)
            if not email or is_test(email) or n <= 0:
                continue
            seen = _parse(u[4]) or _parse(u[5])
            if seen and now - seen < timedelta(days=AWAY_DAYS):
                continue                      # came back recently: not this time
            if conn.execute("SELECT 1 FROM lifecycle_emails WHERE user_id=? AND step=?", (uid, step)).fetchone():
                continue
            variant = "sent"
            if u[3] or not can_email:
                variant = "opted_out" if u[3] else "no_sender"
            else:
                top = [(r[0], r[1]) for r in conn.execute(
                    "SELECT title, company FROM jobs WHERE user_id=? AND status='deferred' ORDER BY "
                    + lifecycle._RANK + " DESC LIMIT 3", (uid,)).fetchall()]
                first = (u[1] or "").strip().split()[0] if (u[1] or "").strip() else ""
                subject, body = compose(first, n, top, link)
                unsub = lifecycle.unsubscribe_url(base_url, uid)
                try:
                    send(email, subject, body + lifecycle.footer("noa", unsub), "noa", unsub)
                except Exception as exc:
                    print("[later] email for user %s not sent: %s" % (uid, exc))
                    variant = "failed"
            if variant == "sent":
                out["sent"] += 1
                if track:
                    track(uid, "later_reminder_emailed", {"saved": n})
            elif variant == "failed":
                out["failed"] += 1
            else:
                out["skipped"] += 1
            conn.execute("INSERT INTO lifecycle_emails (user_id, step, variant, sent_at) VALUES (?,?,?,?)",
                         (uid, step, variant, now.strftime(FMT)))
            conn.commit()
    finally:
        conn.close()
    return out
