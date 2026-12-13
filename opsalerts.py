"""Owner alerts for launch (2026-11-24, launch items C4 + C7).

Checked by the scheduler every ~10 minutes; each alert fires once (per day,
or once ever for a milestone), remembered in app_flags:
  - AI calls today reach 50% / 80% of JH_LLM_GLOBAL_CALLS (the hard stop
    itself already alerts, in gemini.py) - the early warning;
  - real users reach 50: time to move Resend off the free plan (100 a day);
  - emails sent today reach 80 of Resend's 100 a day (free plan only: skipped
    once Resend's own headers show the account has no daily cap);
  - the sign-up brake turned someone away today.
Nothing here can fail a request or the scheduler: every check logs and moves on.
"""
import os
from datetime import datetime, timezone

AI_STEPS = (50, 80)
USERS_MILESTONE = 50
EMAILS_WARN = 80
TEST_DOMAIN = "@job-hunter.test"
# Gemini 2.5 Flash list price for input tokens (most of our tokens are prompt):
# a floor for the estimate in the message, never used for any decision.
USD_PER_M_TOKENS = 0.30
# Today's USAGE cost - Gemini tokens + Google queries, the part that can run
# away - above this alerts the owner once a day. Monthly services (Railway,
# ads ~$20/day while they run...) are in the total and the evening report but
# not in this test: they would trip it every day without anything going wrong.
# Owner's number to set: JH_COST_ALERT_USD_DAY (Railway env); 0 turns it off.
COST_ALERT_USD_DAY = 20.0


def cost_alert_usd_day():
    raw = (os.environ.get("JH_COST_ALERT_USD_DAY") or "").strip()
    try:
        return float(raw) if raw else COST_ALERT_USD_DAY
    except ValueError:
        return COST_ALERT_USD_DAY


def _day_cost(conn, day):
    try:
        import costreport
        return costreport.day_cost(conn, day)
    except Exception as exc:
        print("[opsalerts] WARNING day cost unavailable: %s" % exc)
        return None


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _seen(conn, key):
    return conn.execute("SELECT 1 FROM app_flags WHERE key=?", (key,)).fetchone() is not None


def _mark(conn, key):
    conn.execute("INSERT OR REPLACE INTO app_flags (key, value) VALUES (?, ?)", (key, _today()))
    conn.commit()


def count_email(conn):
    """+1 to today's sent-email count (called after Resend accepts a message)."""
    key = "emails_sent:" + _today()
    row = conn.execute("SELECT value FROM app_flags WHERE key=?", (key,)).fetchone()
    n = int(row[0]) + 1 if row and str(row[0]).isdigit() else 1
    conn.execute("INSERT OR REPLACE INTO app_flags (key, value) VALUES (?, ?)", (key, str(n)))
    conn.commit()
    return n


def note_quota(conn, headers):
    """Remember what Resend said about the daily quota on today's last send.
    Resend sends `x-resend-daily-quota` (emails used today) ONLY to free-plan
    accounts (docs, api-reference/rate-limit), so a send whose headers lack it
    means the account has no daily cap. Stored per UTC day: the number, or
    "none" for a paid plan. No headers at all (an older SDK) stores nothing."""
    h = {str(k).lower(): v for k, v in (headers or {}).items()}
    if not h:
        return None
    v = str(h.get("x-resend-daily-quota") or "").strip()
    val = v if v.isdigit() else "none"
    conn.execute("INSERT OR REPLACE INTO app_flags (key, value) VALUES (?, ?)",
                 ("resend_daily_quota:" + _today(), val))
    conn.commit()
    return val


def resend_daily_quota(conn):
    """Today's signal: an int (free plan, used today), "none" (paid, no daily
    cap) or None (no send has reported headers yet today)."""
    row = conn.execute("SELECT value FROM app_flags WHERE key=?",
                       ("resend_daily_quota:" + _today(),)).fetchone()
    if not row:
        return None
    return int(row[0]) if str(row[0]).isdigit() else "none"


def emails_today(conn):
    row = conn.execute("SELECT value FROM app_flags WHERE key=?", ("emails_sent:" + _today(),)).fetchone()
    return int(row[0]) if row and str(row[0]).isdigit() else 0


def real_users(conn):
    row = conn.execute("SELECT COUNT(*) FROM users WHERE role != 'admin' AND is_active=1 "
                       "AND lower(email) NOT LIKE ?", ("%" + TEST_DOMAIN,)).fetchone()
    return int(row[0] or 0)


def waitlisted_today(conn):
    try:
        row = conn.execute("SELECT COUNT(*) FROM signup_waitlist WHERE created_at >= ?",
                           (_today(),)).fetchone()
        return int(row[0] or 0)
    except Exception as e:
        print("[ops-alerts] WARNING waitlist count failed: %s" % e)
        return 0


def due(conn, ai_usage):
    """[(flag key, message)] for every alert that should go out now."""
    out = []
    day = _today()
    g = (ai_usage or {}).get("global") or {}
    cap = ((ai_usage or {}).get("limits") or {}).get("global_calls") or 0
    calls, tokens = int(g.get("calls") or 0), int(g.get("tokens") or 0)
    if cap:
        for step in AI_STEPS:
            if calls * 100 >= cap * step and not _seen(conn, "ai_%d:%s" % (step, day)):
                out.append(("ai_%d:%s" % (step, day),
                            "AI use today is at %d%%: %s of %s calls (about $%.0f or more so far). "
                            "At 100%% every search stops until midnight UTC. To raise it: Railway -> web -> "
                            "Variables -> JH_LLM_GLOBAL_CALLS." % (calls * 100 // cap, f"{calls:,}", f"{cap:,}",
                                                                   tokens * USD_PER_M_TOKENS / 1e6)))
    limit = cost_alert_usd_day()
    if limit > 0 and not _seen(conn, "cost_day:%s" % day):
        dc = _day_cost(conn, day)
        usage = round(dc["gemini_usd"] + dc["grounding_usd"], 2) if dc else 0.0
        if dc and usage >= limit:
            out.append(("cost_day:%s" % day,
                        "Job Hunter's AI cost today is $%.2f so far (UTC day), over your $%.0f alert: Gemini $%.2f, "
                        "Google searches $%.2f (%s queries). Monthly services add $%.2f a day on top. Admin -> "
                        "Today -> Running cost has the breakdown. To change the alert: Railway -> web -> Variables "
                        "-> JH_COST_ALERT_USD_DAY." % (usage, limit, dc["gemini_usd"], dc["grounding_usd"],
                                                       f"{dc['queries']:,}", dc["services_usd"])))
    quota = resend_daily_quota(conn)
    paid = quota == "none"          # Resend itself says: no daily cap on this account
    n = real_users(conn)
    if not paid and n >= USERS_MILESTONE and not _seen(conn, "users_%d" % USERS_MILESTONE):
        out.append(("users_%d" % USERS_MILESTONE,
                    "Job Hunter has %d users. Time to move Resend off the free plan (100 emails a day): "
                    "resend.com -> Settings -> Billing -> Pro." % n))
    # Resend's own count includes received mail; ours counts only what the app sent.
    sent = max(emails_today(conn), quota if isinstance(quota, int) else 0)
    if not paid and sent >= EMAILS_WARN and not _seen(conn, "emails_%d:%s" % (EMAILS_WARN, day)):
        out.append(("emails_%d:%s" % (EMAILS_WARN, day),
                    "%d emails sent today; Resend's free plan stops at 100 a day. "
                    "Upgrade: resend.com -> Settings -> Billing -> Pro." % sent))
    w = waitlisted_today(conn)
    if w and not _seen(conn, "waitlist:" + day):
        out.append(("waitlist:" + day,
                    "The sign-up brake turned someone away today (%d on the waitlist so far today). "
                    "Check JH_SIGNUP_DAILY_CAP / JH_SIGNUPS in Railway." % w))
    return out


def run(conn, ai_usage, send):
    """Send what is due; mark each one only after send() returns."""
    sent = []
    for key, msg in due(conn, ai_usage):
        try:
            send(msg)
        except Exception as e:
            print("[ops-alerts] ERROR could not send %s: %s" % (key, e))
            continue
        _mark(conn, key)
        sent.append(key)
    return sent


# ── Disk (C6) ─────────────────────────────────────────────────────────────────
DISK_WARN_PCT = 70


def disk_due(conn, disk):
    """Alerts for any disk at or above DISK_WARN_PCT, once a day per disk."""
    out, day = [], _today()
    for name, d in (disk or {}).items():
        pct = (d or {}).get("pct")
        if pct is not None and pct >= DISK_WARN_PCT and not _seen(conn, "disk_%s:%s" % (name, day)):
            out.append(("disk_%s:%s" % (name, day),
                        "Disk '%s' is %d%% full (%s of %s MB). Railway -> the service -> Settings -> "
                        "Volume -> grow it before it fills." % (name, pct, d.get("used_mb"), d.get("cap_mb"))))
    return out


# ── Evening report (C6) ───────────────────────────────────────────────────────

def _signed_up_today(conn):
    row = conn.execute("SELECT COUNT(*) FROM users WHERE role != 'admin' AND lower(email) NOT LIKE ? "
                       "AND created_date >= ?", ("%" + TEST_DOMAIN, _today())).fetchone()
    return int(row[0] or 0)


def evening_report(conn, ai_usage, kpi=None, disk=None):
    """One plain-text summary of the day for the owner."""
    g = (ai_usage or {}).get("global") or {}
    cap = ((ai_usage or {}).get("limits") or {}).get("global_calls") or 0
    calls, tokens = int(g.get("calls") or 0), int(g.get("tokens") or 0)
    lines = ["Job Hunter today (%s UTC day):" % _today(),
             "- New sign-ups: %d (total real users %d); turned away by the cap: %d"
             % (_signed_up_today(conn), real_users(conn), waitlisted_today(conn)),
             "- AI calls: %s%s" % (f"{calls:,}", (" of %s" % f"{cap:,}") if cap else ""),
             "- Emails sent: %d%s" % (emails_today(conn),
                                      "" if resend_daily_quota(conn) == "none" else " of Resend's 100 a day")]
    dc = _day_cost(conn, _today())
    if dc:
        lines.insert(3, "- Cost today: $%.2f (Gemini $%.2f, Google searches $%.2f for %s queries, monthly "
                        "services $%.2f)%s" % (dc["usd"], dc["gemini_usd"], dc["grounding_usd"], f"{dc['queries']:,}",
                                               dc["services_usd"],
                                               "; not set yet: " + ", ".join(dc["missing"]) if dc["missing"] else ""))
    k = (kpi or {}).get("kpis") or {}
    if k:
        a = k.get("activation_48h") or {}
        # Activation counts only sign-ups at least 48 hours old. With none yet the report
        # said "activation None% (0 of 0)" (owner's screenshot, 24 Nov evening report).
        if a.get("of"):
            act = "activation %s%% (%s of %s signed up 2+ days ago)" % (a.get("value"), a.get("n", 0), a.get("of"))
        else:
            act = "activation - (no sign-ups 2+ days old yet)"
        lines.append("- Last 7 days: %s, active swipers %s, first applications %s"
                     % (act, (k.get("weekly_active_swipers") or {}).get("value", "-"),
                        (k.get("first_applications") or {}).get("value", "-")))
    for name, d in (disk or {}).items():
        if d and d.get("pct") is not None:
            lines.append("- Disk %s: %d%% full" % (name, d["pct"]))
    return "\n".join(lines)


def evening_due(conn, hour_il, at_hour=21):
    key = "evening:" + _today()
    return hour_il >= at_hour and not _seen(conn, key), key
