"""
migrations.py - ordered, recorded, idempotent schema migrations.

Replaces the old db._migrate() try/except ALTER TABLE list. Three differences
that matter:

  * ordered    - migrations run in version order, not list-definition order
  * recorded   - schema_migrations says what ran and when, so a boot no longer
                 re-attempts every historical ALTER and swallows the errors
  * idempotent - each migration checks before it acts, so running the whole set
                 against an existing production database is a no-op

Every migration takes an open connection. The DDL in m0001 is the schema
db.init_db() has always created - moved here verbatim, not rewritten.

Phase 2b adds the Postgres dialect; the two introspection helpers below are the
only place that needs to know which engine it is talking to.
"""
import json
import re

import dbdriver

# Route this module's print() calls through the logging module: timestamps,
# levels, the module name, and the request id of the request in flight.
import log as _log
print = _log.make_print(__name__)  # noqa: A001 - see log.py


SCHEMA_MIGRATIONS_DDL = """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version    INTEGER PRIMARY KEY,
        name       TEXT NOT NULL,
        applied_at TEXT DEFAULT (datetime('now'))
    )
"""



# Column additions carried over from the original init_db() migration list.
# (table, column definition) - applied only when the column is absent.
_BASELINE_ADDITIONS = [
    ('jobs', 'stage TEXT DEFAULT NULL'),
    ('user_profiles', 'weekdays_only INTEGER DEFAULT 0'),
    ('jobs', 'url_verified INTEGER DEFAULT NULL'),
    ('jobs', 'url_check_date TEXT DEFAULT NULL'),
    ('jobs', 'apply_status TEXT DEFAULT NULL'),
    ('jobs', 'apply_confirmation TEXT DEFAULT NULL'),
    ('jobs', 'apply_attempts INTEGER DEFAULT 0'),
    ('jobs', 'apply_error TEXT DEFAULT NULL'),
    ('user_profiles', "email_address TEXT DEFAULT ''"),
    ('user_profiles', "email_smtp_host TEXT DEFAULT 'smtp.gmail.com'"),
    ('user_profiles', 'email_smtp_port INTEGER DEFAULT 587'),
    ('user_profiles', "email_smtp_user TEXT DEFAULT ''"),
    ('user_profiles', "email_smtp_pass TEXT DEFAULT ''"),
    ('jobs', 'publish_date TEXT DEFAULT NULL'),
    ('jobs', 'full_description TEXT DEFAULT NULL'),
    ('jobs', 'apply_failure_type TEXT DEFAULT NULL'),
    ('jobs', 'apply_failure_detail TEXT DEFAULT NULL'),
    ('user_profiles', 'auto_apply_enabled INTEGER DEFAULT 0'),
    ('user_profiles', 'applications_sent_today INTEGER DEFAULT 0'),
    ('user_profiles', 'applications_reset_date TEXT DEFAULT NULL'),
    ('user_profiles', "onboarding_progress TEXT DEFAULT '{}'"),
    ('user_profiles', 'onboarding_dismissed INTEGER DEFAULT 0'),
    ('jobs', 'cover_letter TEXT DEFAULT NULL'),
    ('user_profiles', 'cv_optimizer_result TEXT DEFAULT NULL'),
    ('user_profiles', 'cv_optimizer_date TEXT DEFAULT NULL'),
    ('user_profiles', 'cv_filename TEXT DEFAULT NULL'),
    ('user_profiles', 'cv_uploaded_date TEXT DEFAULT NULL'),
    ('users', 'google_sub TEXT DEFAULT NULL'),
    ('users', "auth_provider TEXT DEFAULT 'password'"),
    ('users', 'avatar_url TEXT DEFAULT NULL'),
    ('jobs', 'apply_strategy TEXT DEFAULT NULL'),
    ('jobs', 'apply_next_attempt_at TEXT DEFAULT NULL'),
    ('jobs', 'apply_evidence_path TEXT DEFAULT NULL'),
    ('jobs', 'apply_resolved_url TEXT DEFAULT NULL'),
    ('jobs', 'apply_submitted_at TEXT DEFAULT NULL'),
    ('user_profiles', 'applications_per_run INTEGER DEFAULT 10'),
    ('user_profiles', 'passed_archived_count INTEGER DEFAULT 0'),
    ('jobs', 'feedback_penalty INTEGER DEFAULT 0'),
    ('jobs', "feedback_reason TEXT DEFAULT ''"),
]

# Non-ALTER statements from that same list. Every one is IF NOT EXISTS,
# so they are safe to execute unconditionally on both engines.
_BASELINE_EXTRA_DDL = [
    "CREATE TABLE IF NOT EXISTS user_blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, company_name TEXT NOT NULL, reason TEXT DEFAULT '', date_added TEXT DEFAULT (datetime('now')), UNIQUE(user_id, company_name))",
    "CREATE TABLE IF NOT EXISTS pass_reason_stats (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, reason TEXT NOT NULL, count INTEGER DEFAULT 1, last_hit_date TEXT DEFAULT (datetime('now')), UNIQUE(user_id, reason))",
    'CREATE UNIQUE INDEX IF NOT EXISTS idx_users_google_sub ON users(google_sub) WHERE google_sub IS NOT NULL',
    "CREATE TABLE IF NOT EXISTS career_url_cache (id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, job_title TEXT NOT NULL, resolved_url TEXT NOT NULL, created_date TEXT DEFAULT (datetime('now')), UNIQUE(company, job_title))",
    "CREATE TABLE IF NOT EXISTS application_answers (\n  user_id INTEGER PRIMARY KEY,\n  first_name TEXT, last_name TEXT, preferred_name TEXT,\n  phone_country_code TEXT, phone TEXT, email TEXT,\n  city TEXT, state_region TEXT, country TEXT, postal_code TEXT, address_line TEXT,\n  work_auth_il INTEGER, work_auth_us INTEGER, work_auth_eu INTEGER,\n  visa_required INTEGER, willing_to_relocate INTEGER,\n  current_title TEXT, current_company TEXT, years_experience INTEGER,\n  salary_expectation_min INTEGER, salary_expectation_currency TEXT,\n  notice_period_days INTEGER, available_start_date TEXT,\n  linkedin_url TEXT, github_url TEXT, portfolio_url TEXT, twitter_url TEXT,\n  eeo_race TEXT, eeo_gender TEXT, eeo_veteran TEXT, eeo_disability TEXT,\n  how_heard TEXT DEFAULT 'Company website',\n  cover_letter_default TEXT, why_company_default TEXT,\n  updated_date TEXT,\n  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE\n)",
]


def _dialect(conn):
    return dbdriver.dialect_of(conn)


def _has_table(conn, table):
    """True if the table exists, on either engine."""
    try:
        if _dialect(conn) == dbdriver.POSTGRES:
            row = conn.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema=current_schema() AND table_name=?", (table,)).fetchone()
            return row is not None
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None
    except Exception:
        return False


def _has_column(conn, table, column):
    """True if table.column exists, on either engine."""
    try:
        if _dialect(conn) == dbdriver.POSTGRES:
            row = conn.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema=current_schema() AND table_name=? AND column_name=?",
                (table, column)).fetchone()
            return row is not None
        return any(r[1] == column for r in conn.execute("PRAGMA table_info(" + table + ")"))
    except Exception:
        return False


def _table_exists(conn, table):
    try:
        if _dialect(conn) == dbdriver.POSTGRES:
            row = conn.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema=current_schema() AND table_name=?", (table,)).fetchone()
            return row is not None
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        return row is not None
    except Exception:
        return False


def ddl_for(sql, conn):
    """
    Render SQLite DDL for the connection's engine.

    Only two constructs in this schema are not portable:
      * INTEGER PRIMARY KEY AUTOINCREMENT -> BIGSERIAL PRIMARY KEY
      * TEXT DEFAULT (datetime('now'))    -> the same TEXT format via to_char
      * BLOB                              -> BYTEA

    Everything else - TEXT, INTEGER, UNIQUE(...), FOREIGN KEY ... ON DELETE
    CASCADE, partial unique indexes - is valid on both. A test builds the schema
    on both engines and diffs the tables and columns, so drift shows up as a
    failure rather than a surprise during a migration.
    """
    if _dialect(conn) == dbdriver.SQLITE:
        return sql
    out = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    out = dbdriver._DATETIME_NOW.sub(dbdriver.PG_NOW, out)
    # Whole word only: a column merely *named* something containing "blob" must
    # not have its name rewritten.
    out = re.sub(r"\bBLOB\b", "BYTEA", out)
    return out


def m0001_baseline(conn):
    """The full schema. Every statement is CREATE TABLE IF NOT EXISTS."""

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            name          TEXT NOT NULL,
            email         TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            salt          TEXT NOT NULL,
            created_date  TEXT DEFAULT (datetime('now')),
            is_active     INTEGER DEFAULT 1,
            role          TEXT DEFAULT 'user'
        )
    """, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS sessions (
            token        TEXT PRIMARY KEY,
            user_id      INTEGER NOT NULL,
            created_date TEXT DEFAULT (datetime('now')),
            expires_date TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS user_profiles (
            user_id              INTEGER PRIMARY KEY,
            cv_path              TEXT,
            cv_analyzed          INTEGER DEFAULT 0,
            cv_summary           TEXT,
            job_titles           TEXT DEFAULT '[]',
            keywords             TEXT DEFAULT '[]',
            locations            TEXT DEFAULT '["Tel Aviv"]',
            salary_min           INTEGER DEFAULT 0,
            salary_max           INTEGER DEFAULT 0,
            experience_years     INTEGER DEFAULT 0,
            seniority            TEXT DEFAULT '',
            linkedin_url         TEXT DEFAULT '',
            phone                TEXT DEFAULT '',
            notification_channel TEXT DEFAULT 'none',
            telegram_token       TEXT DEFAULT '',
            telegram_chat_id     TEXT DEFAULT '',
            twilio_account_sid   TEXT DEFAULT '',
            twilio_auth_token    TEXT DEFAULT '',
            whatsapp_number      TEXT DEFAULT '',
            email_address        TEXT DEFAULT '',
            email_smtp_host      TEXT DEFAULT 'smtp.gmail.com',
            email_smtp_port      INTEGER DEFAULT 587,
            email_smtp_user      TEXT DEFAULT '',
            email_smtp_pass      TEXT DEFAULT '',
            schedule_frequency   TEXT DEFAULT 'weekly',
            search_hour          INTEGER DEFAULT 11,
            search_day_of_week   INTEGER DEFAULT 1,
            apply_hour           INTEGER DEFAULT 14,
            apply_day_of_week    INTEGER DEFAULT 1,
            onboarding_complete  INTEGER DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS jobs (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL,
            title        TEXT NOT NULL,
            company      TEXT NOT NULL,
            location     TEXT DEFAULT 'Tel Aviv',
            url          TEXT,
            description  TEXT,
            why_relevant TEXT,
            company_info TEXT,
            source       TEXT,
            found_date   TEXT,
            status       TEXT DEFAULT 'new',
            applied_date TEXT,
            notes        TEXT,
            UNIQUE(user_id, url),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))

    # Migrations — safe to re-run on every start
    # Columns and tables added after the original schema shipped.
    #
    # This used to be `try: conn.execute(...) except: pass`, which hid every
    # failure. That is survivable on SQLite; on Postgres a failed statement
    # aborts the whole transaction, so the first already-applied ALTER would
    # take every statement after it down with it. Check first, then act.
    for _table, _coldef in _BASELINE_ADDITIONS:
        if not _table_exists(conn, _table):
            continue
        if _has_column(conn, _table, _coldef.split()[0]):
            continue
        conn.execute("ALTER TABLE " + _table + " ADD COLUMN " + _coldef)
        print("[db] baseline: added " + _coldef.split()[0] + " to " + _table)
    for _stmt in _BASELINE_EXTRA_DDL:
        conn.execute(ddl_for(_stmt, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS rejected_patterns (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL,
            company      TEXT,
            title        TEXT,
            notes        TEXT,
            created_date TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS user_blocklist (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL,
            company_name TEXT NOT NULL,
            reason       TEXT DEFAULT '',
            date_added   TEXT DEFAULT (datetime('now')),
            UNIQUE(user_id, company_name)
        )
    """, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS pass_reason_stats (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL,
            reason        TEXT NOT NULL,
            count         INTEGER DEFAULT 1,
            last_hit_date TEXT DEFAULT (datetime('now')),
            UNIQUE(user_id, reason)
        )
    """, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS activity_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL,
            event_type   TEXT NOT NULL,
            details      TEXT DEFAULT '',
            created_date TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))

    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL,
            endpoint     TEXT NOT NULL,
            subscription TEXT NOT NULL,
            created_date TEXT DEFAULT (datetime('now')),
            UNIQUE(user_id, endpoint),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))
    conn.commit()


def m0002_column_additions(conn):
    """Columns added to tables that already existed in earlier deployments."""
    additions = [
        ("users",         "role TEXT DEFAULT 'user'"),
        ("user_profiles", "schedule_frequency TEXT DEFAULT 'weekly'"),
        ("user_profiles", "search_day_of_week INTEGER DEFAULT 1"),
        ("user_profiles", "apply_day_of_week INTEGER DEFAULT 1"),
        ("jobs",          "match_score INTEGER DEFAULT NULL"),
        ("jobs",          "candidate_score INTEGER DEFAULT NULL"),
        ("jobs",          "status_check TEXT DEFAULT NULL"),
        ("jobs",          "status_checked_date TEXT DEFAULT NULL"),
        ("rejected_patterns", "location TEXT DEFAULT NULL"),
    ]
    for table, col_def in additions:
        col_name = col_def.split()[0]
        if not _table_exists(conn, table):
            continue
        if _has_column(conn, table, col_name):
            continue
        conn.execute("ALTER TABLE " + table + " ADD COLUMN " + col_def)
        print("[db] migration: added " + col_name + " to " + table)
    conn.commit()


def m0003_backfill_queued_apply_status(conn):
    """Approved jobs with no apply_status get 'queued' so the scheduler sees them."""
    if not _table_exists(conn, "jobs"):
        return
    result = conn.execute(
        "UPDATE jobs SET apply_status='queued' "
        "WHERE status='approved' AND apply_status IS NULL"
    )
    if result.rowcount and result.rowcount > 0:
        print("[db] backfill: " + str(result.rowcount) + " approved job(s) -> apply_status='queued'")
    conn.commit()


def m0004_app_flags(conn):
    """
    app_flags: created ad-hoc by app.py's one-time cleanup blocks (app.py:7429,
    7458) and therefore absent from the managed schema. Production's SQLite has
    it; a fresh Postgres would not - the Phase 2c dry run caught exactly that.
    Bringing it under migrations makes the two engines agree.
    """
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS app_flags (
            key      TEXT PRIMARY KEY,
            value    TEXT,
            set_date TEXT DEFAULT (datetime('now'))
        )
    """, conn))
    conn.commit()


def m0005_user_files(conn):
    """
    Phase 2d: the CV bytes move into the database.

    Until now a CV lived only at UPLOADS_DIR/<user_id>/cv.pdf on a Railway
    volume, with the path recorded in user_profiles.cv_path. A volume belongs
    to one service in one environment: it is not in the database dump, it does
    not follow a rollback, and a redeploy without it silently starts empty -
    which is exactly what happened to production on 2026-06-23. So the data
    could move to Postgres while the files stayed behind, and production would
    still have been pinned to one machine's disk.

    Storing the bytes here makes the database the system of record and the
    volume a cache (see storage.py). `sha256` is what makes that claim
    checkable rather than assumed - the backfill verifies a byte-for-byte
    round trip against it, and so does the test suite.

    A table rather than a column on user_profiles: `kind` leaves room for the
    cover letters and optimised CVs the app already generates, without another
    migration and another special case.
    """
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS user_files (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL,
            kind          TEXT NOT NULL,
            filename      TEXT,
            content_type  TEXT DEFAULT 'application/pdf',
            content       BLOB NOT NULL,
            size          INTEGER NOT NULL,
            sha256        TEXT NOT NULL,
            uploaded_date TEXT DEFAULT (datetime('now')),
            UNIQUE(user_id, kind),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))
    conn.commit()


def m0006_job_runs(conn):
    """
    Phase 3: the work queue.

    Today a search is an unbounded `threading.Thread` started inside the web
    process and forgotten. Nothing bounds how many run, nothing survives a
    redeploy mid-run, and nothing stops two instances firing the same user's
    daily search twice. A row per run fixes all three, and it is the
    prerequisite for un-parking auto-apply later.

    `locked_by` / `locked_at` are the claim; a worker that dies leaves them set,
    which is exactly what makes the stuck-run sweeper possible - a run whose
    heartbeat has gone stale is requeued rather than lost.

    Dates are TEXT 'YYYY-MM-DD HH:MM:SS' like every other date in this schema,
    so string comparison keeps working on both engines.
    """
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS job_runs (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL,
            kind         TEXT NOT NULL,
            status       TEXT NOT NULL DEFAULT 'queued',
            payload      TEXT,
            attempts     INTEGER NOT NULL DEFAULT 0,
            locked_by    TEXT,
            locked_at    TEXT,
            run_after    TEXT DEFAULT (datetime('now')),
            created_date TEXT DEFAULT (datetime('now')),
            started_date TEXT,
            finished_date TEXT,
            detail       TEXT,
            error        TEXT,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """, conn))
    # The claim query's access path: pending work, oldest first.
    conn.execute(ddl_for(
        "CREATE INDEX IF NOT EXISTS idx_job_runs_claim "
        "ON job_runs (status, run_after, id)", conn))
    # "One run per user at a time" asks this question on every claim.
    conn.execute(ddl_for(
        "CREATE INDEX IF NOT EXISTS idx_job_runs_user_status "
        "ON job_runs (user_id, status)", conn))
    conn.commit()


def m0007_llm_usage(conn):
    """One row per Gemini call - the ledger the daily spend ceiling reads.

    Deliberately NOT foreign-keyed to users with ON DELETE CASCADE: deleting a
    user would then erase their spend from the day's global total, which is the
    one number a ceiling must not be able to lose. user_id is a plain nullable
    column; system calls (no user attached) store NULL.
    """
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS llm_usage (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            day           TEXT NOT NULL,
            user_id       INTEGER,
            purpose       TEXT NOT NULL,
            model         TEXT NOT NULL,
            calls         INTEGER NOT NULL DEFAULT 1,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens  INTEGER NOT NULL DEFAULT 0,
            ok            INTEGER NOT NULL DEFAULT 1,
            error         TEXT,
            created_date  TEXT DEFAULT (datetime('now'))
        )
    """, conn))
    # The two questions the ceiling asks on every sync.
    conn.execute(ddl_for(
        "CREATE INDEX IF NOT EXISTS idx_llm_usage_day "
        "ON llm_usage (day)", conn))
    conn.execute(ddl_for(
        "CREATE INDEX IF NOT EXISTS idx_llm_usage_day_user "
        "ON llm_usage (day, user_id)", conn))
    conn.commit()


def m0008_session_expiry_format(conn):
    """Rewrite session expiry stamps into the format the comparison can read.

    auth.create_session used to write datetime.now().isoformat() -
    "2026-10-15T05:48:31.558130": a "T" separator, local time, microseconds.
    Every check compares it against SQL datetime('now') - "2026-09-15 05:48:31":
    a space, UTC. The comparison is lexicographic on TEXT and "T" (0x54) sorts
    after " " (0x20), so on the expiry date itself an ALREADY EXPIRED token
    compared greater than the current time and was accepted for the remainder
    of that day. Proven by observation, 2026-09-15.

    Existing rows are converted rather than deleted: signing everyone out to fix
    a formatting bug is a worse outcome than the bug. The local-vs-UTC skew on
    converted rows cannot be recovered - the stored string carries no offset -
    so those sessions keep up to a few hours of extra life and then expire
    normally. New sessions are written in UTC from the start.
    """
    conn.execute(
        "UPDATE sessions SET expires_date = REPLACE(SUBSTR(expires_date, 1, 19), 'T', ' ') "
        "WHERE expires_date LIKE '%T%'")
    conn.commit()


def m0009_decision_provenance(conn):
    """Record WHO put a job in its final state, because the number could not be
    trusted without it.

    "Applied" was four different things sharing one status:
      - the apply engine really submitted a form         (notes 'Applied via Job Hunter - <status>')
      - the user pressed "Mark applied"                  (notes 'Marked applied manually', apply_status 'submitted')
      - a bulk cleanup marked the whole queue applied    (apply_status 'manual')  <- never reviewed, never applied
      - a job with no URL was recorded as "submitted"    (notes 'Applied via Job Hunter (no URL)')
    and "Passed" mixed the user's own decisions with the system auto-rejecting
    dead links, expired postings and already-attempted jobs. Nothing in the
    schema could separate them, so every rate computed from these columns was
    measuring something nobody had defined.

    The backfill reads the only evidence the old rows carry - apply_status and
    the marker strings each writer appended to notes. ORDER MATTERS: the bulk
    cleanup's note ("Marked applied manually (one-time queue cleanup)") CONTAINS
    the user's ("Marked applied manually"), so bulk is claimed first, on
    apply_status='manual', which only the two bulk writers ever set.

    Rows that match nothing are left NULL rather than guessed into a bucket: an
    unknown origin is a fact about the data, and inventing one would put the
    number right back where it started. passed_archived_count is likewise
    unknowable - those rows were deleted - so it is reported separately rather
    than folded in.
    """
    for col in ("applied_via", "rejected_by"):
        if not _has_column(conn, "jobs", col):
            conn.execute("ALTER TABLE jobs ADD COLUMN %s TEXT" % col)
    conn.commit()

    # Everything below READS columns this migration did not create, so each
    # read is guarded. A database old enough to predate `notes`, or one whose
    # jobs table was created by hand, must still upgrade: a migration that
    # raises leaves the schema half-applied and the app down, and the cost of
    # skipping a backfill is only that those rows read as "origin unknown" -
    # which is exactly what they are.
    if _has_column(conn, "jobs", "apply_status"):
        conn.execute(
            "UPDATE jobs SET applied_via='bulk' "
            "WHERE status='applied' AND applied_via IS NULL AND COALESCE(apply_status,'')='manual'")

    if _has_column(conn, "jobs", "notes"):
        # Most specific first: the bulk note CONTAINS the hand-marked one.
        conn.execute(
            "UPDATE jobs SET applied_via='no_url' "
            "WHERE status='applied' AND applied_via IS NULL AND notes LIKE 'Applied via Job Hunter (no URL)%'")
        conn.execute(
            "UPDATE jobs SET applied_via='engine' "
            "WHERE status='applied' AND applied_via IS NULL AND notes LIKE 'Applied via Job Hunter%'")
        conn.execute(
            "UPDATE jobs SET applied_via='manual' "
            "WHERE status='applied' AND applied_via IS NULL AND notes LIKE 'Marked applied manually%'")
        # Every system writer appends its own bracketed marker.
        conn.execute(
            "UPDATE jobs SET rejected_by='system' "
            "WHERE status='rejected' AND rejected_by IS NULL AND ("
            "notes LIKE '%[auto-removed:%' OR notes LIKE '%[admin:%' OR notes LIKE '%[expired]%')")

    # A pass the user made records a rejected_patterns row - that table has no
    # other writer - so a rejected job whose company+title is in it was theirs.
    if _has_table(conn, "rejected_patterns") and _has_column(conn, "jobs", "company"):
        conn.execute(
            "UPDATE jobs SET rejected_by='user' "
            "WHERE status='rejected' AND rejected_by IS NULL AND EXISTS ("
            "  SELECT 1 FROM rejected_patterns rp WHERE rp.user_id = jobs.user_id"
            "    AND LOWER(TRIM(rp.company)) = LOWER(TRIM(jobs.company))"
            "    AND LOWER(TRIM(rp.title))   = LOWER(TRIM(jobs.title)))")
    conn.commit()


def m0010_user_plan(conn):
    """users.plan - the first entitlement the app has ever had.

    Auto-apply is the feature that costs money to run and the one the owner wants
    behind the paywall, so it is the one that needs a plan to check against.
    Everyone starts on 'free', including him: the admin path is a separate
    check on role, so nothing depends on a hand-edited row being right.

    Deliberately a column and not a table. Plans, prices and billing periods
    belong to the payments phase; inventing that schema now, before the
    provider is even chosen, would be guessing at a shape and then living with
    it. One column is enough to gate a feature, and a column is easy to grow
    out of.
    """
    if not _has_column(conn, "users", "plan"):
        conn.execute("ALTER TABLE users ADD COLUMN plan TEXT DEFAULT 'free'")
    conn.execute("UPDATE users SET plan='free' WHERE plan IS NULL OR TRIM(plan)=''")
    conn.commit()


def m0011_undo_expiry(conn):
    """Put back the jobs the 3-day expiry rule threw away.

    expire_old_jobs() moved any un-swiped job to status='expired' once it was
    three days old, and it ran on every /api/stats and /api/jobs load - so
    simply opening the app discarded anything the user had not got to over a
    long weekend. A startup step then turned those into system-passes. Nothing
    on any screen said so.

    The rule is gone (db.expire_old_jobs, 2026-09-15). These rows were never
    the user's decision, so they go back to 'new' for a real one. Two shapes:

      status='expired'                     - aged out, not yet converted
      status='rejected' + ' [expired]'     - aged out and converted at a restart

    The second is matched on rejected_by='system' AND the marker, so a job the
    user genuinely passed on can never be dragged back: a user pass writes
    rejected_by='user' (migration 9), and nothing else appends '[expired]'.

    Dead links among them are not a problem - the link checker tests the URL
    rather than guessing from age, which is the whole argument for removing the
    rule in the first place.
    """
    if not _has_column(conn, "jobs", "status"):
        return
    conn.execute("UPDATE jobs SET status='new' WHERE status='expired'")
    if _has_column(conn, "jobs", "rejected_by") and _has_column(conn, "jobs", "notes"):
        conn.execute(
            "UPDATE jobs SET status='new', rejected_by=NULL, "
            "notes=REPLACE(REPLACE(COALESCE(notes,''), ' [expired]', ''), '[expired]', '') "
            "WHERE status='rejected' AND rejected_by='system' AND notes LIKE '%[expired]%'")
    conn.commit()


def m0012_reconcile_owner_backlog(conn):
    """One-time correction of two mis-filed sets for user 1 (The owner's account), 2026-10-12.

    Both were reviewed row by row with him and he approved the outcome. Rows
    are named by primary key AND re-checked against the exact state they were
    reviewed in, so this can touch nothing else - not another user's rows, and
    not these rows if anything changed them since.

    1. Twenty real hand applications. Each carries his own note ("Manually
       applied by user" / "Marked applied manually") and an applied_date, but
       the old apply engine had stamped them apply_status='failed', so the
       prune_attempted_v1 boot step retired them as system passes
       ("[auto-removed: already attempted]"). They go back to status='applied',
       applied_via='manual', keeping the original applied_date.

    2. Seventy-six bulk-marked rows (applied_via='bulk': a queue cleanup marked
       them applied, nobody applied). Every link was fetched on 2026-10-12: all
       are dead, a careers home page, off-function, outside Israel, or a role
       he already applied to under another row. Retired as system passes. The
       eight live, relevant ones were already moved to Approved by hand.
    """
    if not all(_has_column(conn, "jobs", c) for c in
               ("applied_via", "rejected_by", "notes", "applied_date", "apply_status", "status", "user_id")):
        return
    real_apps = (1757, 1758, 1688, 1687, 1689, 1634, 1628, 1627, 1630, 1615,
                 1591, 1592, 1590, 1459, 1462, 1383, 1374, 1322, 1377, 1247)
    bulk_dead = (601, 729, 747, 748, 763, 765, 770, 771, 774, 777, 873, 875, 900, 905,
                 1027, 1187, 1188, 1248, 1259, 1276, 1278, 1279, 1280, 1282, 1283, 1285,
                 1286, 1287, 1288, 1289, 1318, 1320, 1321, 1323, 1324, 1325, 1326, 1327,
                 1328, 1329, 1330, 1331, 1332, 1333, 1334, 1335, 1336, 1337, 1338, 1339,
                 1340, 1341, 1342, 1343, 1344, 1345, 1346, 1347, 1349, 1350, 1351, 1352,
                 1353, 1354, 1355, 1356, 1357, 1358, 1359, 1360, 1361, 1363, 1365, 1366,
                 1367, 1368)
    for jid in real_apps:
        conn.execute(
            "UPDATE jobs SET status='applied', applied_via='manual', apply_status='submitted', "
            "rejected_by=NULL, "
            "notes=TRIM(REPLACE(COALESCE(notes,''), ' [auto-removed: already attempted]', '')) "
            "WHERE id=? AND user_id=1 AND status='rejected' AND rejected_by='system' "
            "AND applied_date IS NOT NULL "
            "AND notes LIKE '%[auto-removed: already attempted]%' "
            "AND (notes LIKE 'Manually applied by user%' OR notes LIKE 'Marked applied manually%')",
            (jid,))
    for jid in bulk_dead:
        conn.execute(
            "UPDATE jobs SET status='rejected', rejected_by='system', "
            "notes=TRIM(COALESCE(notes,'') || ' [auto-removed: bulk-marked, never applied; dead or not relevant 2026-10-12]') "
            "WHERE id=? AND user_id=1 AND status='applied' AND applied_via='bulk'",
            (jid,))
    conn.commit()


def m0013_job_links(conn):
    """Where a job's link came from, and whether it is the company's own posting.

    Step 1 of EXECUTION_PLAN_NEXT.md: jobs found on LinkedIn/Indeed get their
    `url` replaced by the posting on the company's ATS when one is found. The
    original is kept in `source_url`, so nothing is lost and the search's
    known-URL set can still recognise it.

      source_url        the board/aggregator URL the job was found at (NULL
                        until a resolve replaced it)
      link_type         links.classify() of the current url, or 'direct_ats'
                        after a resolve; NULL = never examined
      link_resolved_at  UTC 'YYYY-MM-DD HH:MM:SS' of the last attempt
      link_attempts     resolve attempts that found nothing
      link_note         why a found link was not used (e.g. already on another row)
    """
    for col, ddl in (("source_url", "TEXT"), ("link_type", "TEXT"), ("link_resolved_at", "TEXT"),
                     ("link_attempts", "INTEGER DEFAULT 0"), ("link_note", "TEXT")):
        if not _has_column(conn, "jobs", col):
            conn.execute("ALTER TABLE jobs ADD COLUMN %s %s" % (col, ddl))
    conn.commit()


def m0014_recheck_unresolved_links(conn):
    """Re-check the open jobs Step 1b recorded as "no direct link".

    Between 2026-10-25 (Step 1b) and 2026-10-26 a job board that timed out
    looked exactly like a company with no board (apply_engine._ats_get returned
    None for both), so some of those verdicts are timeouts, not misses -
    observed: api.lever.co took 6.3 s once, 0.9 s the next time, and Parallel
    Wireless's live posting was missed. Clearing the verdict makes the next
    link run re-examine them with the fixed lookup; until then they carry no
    penalty. Link fields of open jobs only - url, status and history untouched.
    """
    conn.execute(
        "UPDATE jobs SET link_resolved_at=NULL, link_attempts=0 "
        "WHERE status IN ('new','approved') "
        "AND link_type IN ('board','aggregator','redirect','none') "
        "AND link_resolved_at IS NOT NULL")
    conn.commit()


def m0015_plans_and_promotions(conn):
    """Phase 5 (Step 4): plans with end dates, usage counters, and the empty
    billing tables Step 11 fills - created now so payments add no schema.

      users.plan_until   UTC 'YYYY-MM-DD HH:MM:SS' a promotion ends; NULL = permanent
      users.plan_after   the plan a promotion falls back to (normally 'free')
      users.plan_source  'promotion' | 'admin' | 'promotion_ended' | 'paid' | NULL
      usage_counters     uses per (user, meter, period) - entitlements.try_consume
      plan_events        every plan change: who, from, to, why, until
      plan_notices       promotion-end pushes already sent (one per window per end date)
      subscriptions      Step 11: one row per provider subscription
      billing_events     Step 11: provider webhooks, unique per event id (idempotency)

    No row is changed here. Existing users get their 30-day Premium promotion
    in the migration that ships enforcement (Step 4b), so their 30 days start
    when the plan limits do, not before.
    """
    for col in ("plan_until", "plan_after", "plan_source"):
        if not _has_column(conn, "users", col):
            conn.execute("ALTER TABLE users ADD COLUMN %s TEXT" % col)
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS usage_counters (
            user_id       INTEGER NOT NULL,
            meter         TEXT NOT NULL,
            period        TEXT NOT NULL,
            uses          INTEGER NOT NULL DEFAULT 0,
            updated_date  TEXT,
            PRIMARY KEY (user_id, meter, period)
        )
    """, conn))
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS plan_events (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL,
            from_plan     TEXT,
            to_plan       TEXT NOT NULL,
            plan_until    TEXT,
            reason        TEXT NOT NULL,
            by_user_id    INTEGER,
            created_date  TEXT DEFAULT (datetime('now'))
        )
    """, conn))
    conn.execute(ddl_for(
        "CREATE INDEX IF NOT EXISTS idx_plan_events_user ON plan_events (user_id)", conn))
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS plan_notices (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL,
            kind          TEXT NOT NULL,
            plan_until    TEXT NOT NULL,
            sent_date     TEXT,
            UNIQUE (user_id, kind, plan_until)
        )
    """, conn))
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id                        INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id                   INTEGER NOT NULL,
            provider                  TEXT NOT NULL,
            provider_subscription_id  TEXT NOT NULL,
            plan                      TEXT NOT NULL,
            status                    TEXT NOT NULL,
            billing_cycle             TEXT,
            current_period_end        TEXT,
            created_date              TEXT DEFAULT (datetime('now')),
            updated_date              TEXT,
            UNIQUE (provider, provider_subscription_id)
        )
    """, conn))
    conn.execute(ddl_for("""
        CREATE TABLE IF NOT EXISTS billing_events (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            provider        TEXT NOT NULL,
            event_id        TEXT NOT NULL,
            event_type      TEXT NOT NULL,
            payload         TEXT,
            received_date   TEXT DEFAULT (datetime('now')),
            processed_date  TEXT,
            UNIQUE (provider, event_id)
        )
    """, conn))
    conn.commit()


def m0016_enforcement_launch(conn):
    """Phase 5b (Step 4): plan limits are enforced from this deploy.

      jobs.search_batch  groups one search's new jobs, so the matches beyond the
                         plan's per-search limit (status 'locked') can be
                         unlocked search by search after an upgrade

    The launch promotion (The owner, 2026-11-05): every existing account that is not
    admin and has never had a plan decision (plan_source IS NULL) gets Premium
    free for 30 days from now, then Free - the same deal new signups have had
    since 4a. Accounts that signed up after 4a already carry their promotion and
    are left alone. Admin is a role and gets none. Each grant is logged in
    plan_events (reason 'launch_promotion'). Idempotent: a re-run finds no
    account with plan_source NULL.
    """
    if not _has_column(conn, "jobs", "search_batch"):
        conn.execute("ALTER TABLE jobs ADD COLUMN search_batch INTEGER")
    conn.commit()
    import entitlements
    import plans
    rows = conn.execute(
        "SELECT id FROM users WHERE plan_source IS NULL "
        "AND LOWER(COALESCE(role, 'user')) != 'admin'").fetchall()
    for r in rows:
        entitlements.grant_plan(conn, r[0], plans.PROMOTION_PLAN, days=plans.PROMOTION_DAYS,
                                after="free", reason="launch_promotion")
    if rows:
        print("[db] launch promotion: %d account(s) on Premium for %d days"
              % (len(rows), plans.PROMOTION_DAYS))
    conn.commit()


def m0017_account_deletion(conn):
    """Step 6: users.delete_after - UTC 'YYYY-MM-DD HH:MM:SS' when a requested
    account deletion happens (accountdata.GRACE_DAYS after the request);
    signing in before then clears it. NULL = no deletion pending."""
    if not _has_column(conn, "users", "delete_after"):
        conn.execute("ALTER TABLE users ADD COLUMN delete_after TEXT")
    conn.commit()


def m0018_sponsorship(conn):
    """Profile: does the applicant need visa sponsorship at home (Israel) and
    abroad? '' = not answered, read as 'no' (The owner, 2026-11-07: "for now assume
    I don't need sponsorship"); 'no' / 'yes' once set on the Profile page."""
    for col in ("sponsorship_local", "sponsorship_abroad"):
        if not _has_column(conn, "user_profiles", col):
            conn.execute("ALTER TABLE user_profiles ADD COLUMN %s TEXT DEFAULT ''" % col)
    conn.commit()


def m0019_application_answers(conn):
    """Answering form questions on the applicant's behalf (2026-11-07).
    application_qa: answers the user gave (or corrected), reused for the same
    question next time - qkey is questions.key(label). jobs.apply_questions: the
    required questions an application is held on (apply_status 'needs_answers')."""
    if not _has_column(conn, "jobs", "apply_questions"):
        conn.execute("ALTER TABLE jobs ADD COLUMN apply_questions TEXT")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS application_qa ("
        " user_id INTEGER NOT NULL, qkey TEXT NOT NULL, question TEXT, answer TEXT NOT NULL,"
        " updated_at TEXT, PRIMARY KEY (user_id, qkey))")
    conn.commit()


def m0020_salary_at_pass(conn):
    """Step 13: the job's salary, when its text states one, kept with a "Salary
    too low" pass - monthly, top of the range, in the stated currency."""
    for col, typ in (("salary_monthly", "REAL"), ("salary_currency", "TEXT")):
        if not _has_column(conn, "rejected_patterns", col):
            conn.execute("ALTER TABLE rejected_patterns ADD COLUMN %s %s" % (col, typ))
    conn.commit()


def m0021_standing_notes(conn):
    """Standing instructions for application forms (2026-11-08): one block of
    plain English the question answerer follows on every form ("willing to
    relocate: yes", "current salary: do not answer"). Kept on the account, not
    as profile questions (The owner, 2026-11-07)."""
    if not _has_column(conn, "application_answers", "standing_notes"):
        conn.execute("ALTER TABLE application_answers ADD COLUMN standing_notes TEXT")
    conn.commit()


def m0022_auto_apply_fresh_choice(conn):
    """Auto-apply opens to every plan (The owner, 2026-11-08: the users decide).
    Flags left on from before the paywall (m0010 kept them) would otherwise
    start applying for people who never chose it now - so every non-admin
    account starts from off and decides in Settings."""
    conn.execute(
        "UPDATE user_profiles SET auto_apply_enabled=0 WHERE COALESCE(auto_apply_enabled,0)<>0 "
        "AND user_id NOT IN (SELECT id FROM users WHERE role='admin')")
    conn.commit()


def m0039_auto_apply_owner_only(conn):
    """Auto-apply is the owner's only again (2026-11-16). Any user who switched
    it on since 2026-11-08 is switched off, so the flag matches a screen that
    no longer shows the control."""
    m0022_auto_apply_fresh_choice(conn)


def m0023_tailored_cvs(conn):
    """Step 14: a CV rewritten for one job, kept per (user, job) - the checked
    JSON, plus what the check removed or flagged, shown with it. edited: the
    user changed the draft; use_for_apply: the user chose it over the original
    for this job's application (The owner, 2026-11-08) - 0 until they do."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tailored_cvs ("
        " user_id INTEGER NOT NULL, job_id INTEGER NOT NULL, content TEXT NOT NULL,"
        " created_at TEXT, edited INTEGER DEFAULT 0, use_for_apply INTEGER DEFAULT 0,"
        " PRIMARY KEY (user_id, job_id))")
    conn.commit()


def m0024_company_boards(conn):
    """Step 1c, careers-map: the job board a company's own careers page embeds
    (Comeet / Greenhouse / Lever / Ashby / SmartRecruiters / Workday), found
    once and kept - boards JSON '[]' means looked and found none. Public data,
    not any user's."""
    conn.execute("CREATE TABLE IF NOT EXISTS company_boards ("
                 " company_key TEXT PRIMARY KEY, boards TEXT NOT NULL, page TEXT, checked_at TEXT)")
    conn.commit()


def m0025_beta_plan(conn):
    """Beta (The owner, 2026-11-09): every new account joins on the Beta plan
    (Premium's limits, no end date), and the accounts on a running 30-day
    Premium promotion move to Beta now - so nobody gets the "your Premium ends
    in 7 days" push. Ended promotions, admin-set plans and admins are untouched.
    No schema change; idempotent (a moved account has no running promotion)."""
    import entitlements
    moved = entitlements.move_promotions_to_beta(conn)
    if moved:
        print("[db] beta: %d account(s) moved from the Premium promotion to Beta" % len(moved))
    conn.commit()


def m0026_paid_pool(conn):
    """The paid-source pool (2026-11-09, paidpool.py). paid_source_spend: units
    billed per provider per Israel month - the free-tier guard; it must survive
    redeploys, which the old /tmp ledger did not. paid_pool_jobs: what each
    provider returned, shared by every user's search. paid_pool_runs: one row
    per provider per day, so a source is asked once a day across restarts."""
    conn.execute("CREATE TABLE IF NOT EXISTS paid_source_spend ("
                 " provider TEXT NOT NULL, month TEXT NOT NULL, units INTEGER NOT NULL DEFAULT 0,"
                 " PRIMARY KEY (provider, month))")
    conn.execute("CREATE TABLE IF NOT EXISTS paid_pool_jobs ("
                 " provider TEXT NOT NULL, provider_job_id TEXT NOT NULL, title TEXT NOT NULL,"
                 " company TEXT, location TEXT, url TEXT NOT NULL, description TEXT,"
                 " posted_at TEXT, fetched_at TEXT NOT NULL,"
                 " PRIMARY KEY (provider, provider_job_id))")
    conn.execute("CREATE TABLE IF NOT EXISTS paid_pool_runs ("
                 " provider TEXT NOT NULL, day TEXT NOT NULL, status TEXT, fetched INTEGER,"
                 " detail TEXT, ran_at TEXT, PRIMARY KEY (provider, day))")
    conn.commit()


def m0027_unconfirmed_applies(conn):
    """Jobs already marked for an automatic retry although the application may
    have gone out (2026-11-09): the overall-deadline result ("Apply exceeded
    150s deadline" - the browser was not stopped) and "no confirmation after
    submit". From now on these are "unconfirmed" and never retried; this moves
    the ones already waiting for a retry to the same place, so the next run does
    not send them again."""
    conn.execute(
        "UPDATE jobs SET apply_status='manual_required', apply_failure_type='unconfirmed', "
        "apply_next_attempt_at=NULL "
        "WHERE status='approved' AND apply_status='failed' AND ("
        " apply_error LIKE 'Apply exceeded %deadline%' OR LOWER(apply_error) LIKE '%after submit%' "
        " OR LOWER(apply_error) LIKE '%needs manual review%')")
    conn.commit()


def m0028_apply_prepared(conn):
    """jobs.apply_prepared: what the app filled into a form it could not send
    (Lever's human check, 2026-11-09) - [{label, value}] - so the user finishes
    it with a ready-to-paste sheet (The owner chose the sheet over a browser extension)."""
    if not _has_column(conn, "jobs", "apply_prepared"):
        conn.execute("ALTER TABLE jobs ADD COLUMN apply_prepared TEXT")
    conn.commit()


def m0029_email_verification(conn):
    """Step 5 (2026-11-09, unblocked by job-hunter.work + Resend): users.
    email_verified_at, and auth_tokens - single-use, expiring, stored hashed -
    for "confirm your email" and "reset your password". Accounts that existed
    before verification are treated as verified (created_date): they have been
    receiving the app's mail and applying with that address."""
    if not _has_column(conn, "users", "email_verified_at"):
        conn.execute("ALTER TABLE users ADD COLUMN email_verified_at TEXT")
        conn.execute("UPDATE users SET email_verified_at = COALESCE(created_date, 'before-step-5')")
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS auth_tokens (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        purpose     TEXT NOT NULL,
        token_hash  TEXT NOT NULL UNIQUE,
        created_at  TEXT NOT NULL,
        expires_at  TEXT NOT NULL,
        used_at     TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE)""", conn))
    conn.commit()


def m0030_funnel_events(conn):
    """Step 10's funnel: the first time each user reaches signup, verified, cv,
    first_search, first_approve, paywall - one row per (user, step)."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS funnel_events (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER NOT NULL,
        step       TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (user_id, step),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE)""", conn))
    conn.commit()


def m0031_beta_shows_all_matches(conn):
    """Beta now shows every match per search (The owner, 2026-11-11). Jobs the
    old 6-per-search cap locked for a Beta account go back to 'new'. Other
    plans are untouched; idempotent (a second run finds nothing locked)."""
    import entitlements
    opened = 0
    for row in conn.execute("SELECT * FROM users").fetchall():
        u = dict(row)
        if entitlements.tier_of(u) == "beta":
            opened += entitlements.unlock_matches(conn, u["id"], "beta")
    if opened:
        print("[db] beta: unlocked %d held-back match(es)" % opened)
    conn.commit()


def m0032_unescape_job_text(conn):
    """LinkedIn guest results were stored with HTML entities still in them
    ("Head of Customer Experience &amp; Success", "AT&amp;T"). Decode title,
    company and location on rows that carry an entity. Idempotent: a decoded
    row no longer matches."""
    import html as _h
    cols = [c for c in ("title", "company", "location") if _has_column(conn, "jobs", c)]
    if not cols:
        return
    fixed = 0
    rows = conn.execute(
        "SELECT id, %s FROM jobs WHERE %s" % (", ".join(cols), " OR ".join("%s LIKE '%%&%%;%%'" % c for c in cols))
    ).fetchall()
    for r in rows:
        old_vals = [r[i + 1] for i in range(len(cols))]
        new_vals = [_h.unescape(v) if v else v for v in old_vals]
        if new_vals != old_vals:
            conn.execute("UPDATE jobs SET %s WHERE id=?" % ", ".join("%s=?" % c for c in cols), new_vals + [r[0]])
            fixed += 1
    if fixed:
        print("[db] jobs: decoded HTML entities in %d row(s)" % fixed)
    conn.commit()


def m0033_job_text_from_html(conn):
    """Job descriptions were stored as raw HTML (Ashby), escaped HTML (Greenhouse:
    "&lt;p&gt;"), or half-stripped ("div class=&quot;content-intro&quot; p"), and
    the app shows them as text (2026-11-12, the owner's screenshot: "<h2>Role
    Overview</h2><p>..." under About the role). Rows holding a tag or an entity
    get textclean.html_to_text on title/company/location/description/
    full_description. Idempotent: clean text has nothing left to match."""
    import textclean
    cols = [c for c in ("title", "company", "location", "description", "full_description")
            if _has_column(conn, "jobs", c)]
    if not cols:
        return
    where = " OR ".join("%s LIKE '%%<%%' OR %s LIKE '%%&%%;%%'" % (c, c) for c in cols)
    rows = conn.execute("SELECT id, %s FROM jobs WHERE %s" % (", ".join(cols), where)).fetchall()
    fixed = 0
    for r in rows:
        old = [r[i + 1] for i in range(len(cols))]
        new = [(textclean.html_to_text(v, keep_lines=c in ("description", "full_description")) if v else v)
               for c, v in zip(cols, old)]
        if new != old:
            conn.execute("UPDATE jobs SET %s WHERE id=?" % ", ".join("%s=?" % c for c in cols), new + [r[0]])
            fixed += 1
    if fixed:
        print("[db] jobs: converted HTML to text in %d row(s)" % fixed)
    conn.commit()


def m0034_job_text_leftovers(conn):
    """What migration 33 could not reach (2026-11-12, observed on prod after it ran):
    rows cut at 5,000 characters in the middle of a tag ("We<span c"), and rows the
    old board-first Greenhouse reader had already stripped of angle brackets
    ("p strong Who We Are: /strong ... /p"). Descriptions only; idempotent."""
    import textclean
    cols = [c for c in ("description", "full_description") if _has_column(conn, "jobs", c)]
    if not cols:
        return
    where = " OR ".join("%s LIKE '%%<%%' OR %s LIKE '%% /p%%' OR %s LIKE '%%/strong%%' OR %s LIKE '%%div class=%%' "
                        "OR %s LIKE '%% /li%%' OR %s LIKE '%%/span%%'" % ((c,) * 6) for c in cols)
    rows = conn.execute("SELECT id, %s FROM jobs WHERE %s" % (", ".join(cols), where)).fetchall()
    fixed = 0
    for r in rows:
        old = [r[i + 1] for i in range(len(cols))]
        new = [textclean.html_to_text(textclean.repair_stripped_tags(v)) if v else v for v in old]
        if new != old:
            conn.execute("UPDATE jobs SET %s WHERE id=?" % ", ".join("%s=?" % c for c in cols), new + [r[0]])
            fixed += 1
    if fixed:
        print("[db] jobs: repaired leftover markup in %d row(s)" % fixed)
    conn.commit()


def m0035_why_fits_says_you(conn):
    """"Why this fits" was written about "the candidate" (503 of 527 stored for the
    admin, 0 saying "you"; the owner, 2026-11-12). Rewrite why_relevant to the
    second person with voice.second_person; text that never mentions the
    candidate is left as it is. Idempotent."""
    import voice
    if not _has_column(conn, "jobs", "why_relevant"):
        return
    rows = conn.execute("SELECT id, why_relevant FROM jobs WHERE lower(why_relevant) LIKE '%candidate%' "
                        "OR lower(why_relevant) LIKE '%applicant%'").fetchall()
    fixed = 0
    for r in rows:
        new = voice.second_person(r[1])
        if new != r[1]:
            conn.execute("UPDATE jobs SET why_relevant=? WHERE id=?", (new, r[0]))
            fixed += 1
    if fixed:
        print("[db] jobs: 'why this fits' rewritten to 'you' in %d row(s)" % fixed)
    conn.commit()


def m0036_daily_picks(conn):
    """Daily picks (the owner, 2026-11-12): jobs.released_on = the Israel day a job
    left Noa's reserve (status 'held') for the queue; at most the plan's
    matches_per_day per user per day. Existing jobs keep NULL - they never
    count against a day. Idempotent."""
    if not _has_column(conn, "jobs", "released_on"):
        conn.execute("ALTER TABLE jobs ADD COLUMN released_on TEXT")
    conn.commit()


def m0037_lifecycle_emails(conn):
    """Lifecycle emails (launch Stage 2 item 7, the owner 2026-11-12): one row per
    (user, step) sent or skipped; users.lifecycle_opt_out = "stop these emails";
    app_flags 'lifecycle_since' = now, so only accounts created from this deploy
    get the sequence (the owner: only new signups). Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS lifecycle_emails (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id  INTEGER NOT NULL,
        step     TEXT NOT NULL,
        variant  TEXT,
        sent_at  TEXT NOT NULL,
        UNIQUE (user_id, step),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE)""", conn))
    if not _has_column(conn, "users", "lifecycle_opt_out"):
        conn.execute("ALTER TABLE users ADD COLUMN lifecycle_opt_out INTEGER DEFAULT 0")
    if not conn.execute("SELECT 1 FROM app_flags WHERE key='lifecycle_since'").fetchone():
        from datetime import datetime, timezone
        conn.execute("INSERT INTO app_flags (key, value) VALUES ('lifecycle_since', ?)",
                     (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),))
    conn.commit()


def m0038_signup_attr(conn):
    """Where each sign-up came from (GTM row 10a part 2, 2026-11-16): the
    utm_* / ref / Noa-variant attribution the sign-up already carries, kept on
    the account as JSON so Admin -> Growth can break sign-ups, activation and
    applicants down by channel without asking PostHog. NULL for accounts from
    before this migration. Idempotent."""
    if not _has_column(conn, "users", "signup_attr"):
        conn.execute("ALTER TABLE users ADD COLUMN signup_attr TEXT")
    conn.commit()


def m0040_release_kind(conn):
    """A search the user starts brings its own picks (the owner, 2026-11-16):
    jobs.release_kind = 'search' for a job a user-started search released, on
    top of the day's picks; NULL for the daily picks (and every older row), so
    only those count toward the day's 7. Idempotent."""
    if not _has_column(conn, "jobs", "release_kind"):
        conn.execute("ALTER TABLE jobs ADD COLUMN release_kind TEXT")
    conn.commit()


def m0041_meta_ids(conn):
    """Meta's own cookie values (_fbp, _fbc) kept on the account at sign-up, ONLY for
    someone who accepted the landing page's cookie banner (GTM row 16), so the
    first-approve event can be reported to Meta even from another device. NULL for
    everyone else. Deleted with the account. Idempotent."""
    if not _has_column(conn, "users", "meta_ids"):
        conn.execute("ALTER TABLE users ADD COLUMN meta_ids TEXT")
    conn.commit()


def m0042_search_paused(conn):
    """Inactive users (inactive.py, GTM row 26): when the daily search was paused
    for a user who stopped coming back. NULL = searching. Idempotent."""
    if not _has_column(conn, "users", "search_paused_at"):
        conn.execute("ALTER TABLE users ADD COLUMN search_paused_at TEXT")
    conn.commit()


def m0043_marketing_consent(conn):
    """Offers and news by email (marketing.py, GTM row 20): every change of a
    user's answer with its date, source and the words shown; the current yes on
    users.marketing_opt_in_at (NULL = no). Everyone starts at no. Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS marketing_consent (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id  INTEGER NOT NULL,
        granted  INTEGER NOT NULL,
        source   TEXT NOT NULL,
        wording  TEXT,
        at       TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE)""", conn))
    if not _has_column(conn, "users", "marketing_opt_in_at"):
        conn.execute("ALTER TABLE users ADD COLUMN marketing_opt_in_at TEXT")
    conn.commit()


def m0044_last_seen(conn):
    """When the user last opened the app (users.last_seen_at, UTC, written at most
    once per Israel day from /api/me). Email timing (GTM row 22): day 1's "your
    picks are waiting" is skipped for someone who already opened the app that
    day. NULL = not since this migration. Idempotent."""
    if not _has_column(conn, "users", "last_seen_at"):
        conn.execute("ALTER TABLE users ADD COLUMN last_seen_at TEXT")
    conn.commit()


def m0045_application_outcome(conn):
    """What happened after an application (followup.py, GTM row 12): the user's
    answer to "Did they get back to you?" (jobs.outcome: interview / rejected /
    no_reply, and when), and when that question was asked (jobs.followup_at,
    once per job). NULL for every job before. Idempotent."""
    for col in ("outcome", "outcome_at", "followup_at"):
        if not _has_column(conn, "jobs", col):
            conn.execute("ALTER TABLE jobs ADD COLUMN %s TEXT" % col)
    conn.commit()


def m0046_fit_survey(conn):
    """The product-fit question (fitsurvey.py, GTM row 21): one answer per user per
    round (d14 / d30) - very / somewhat / not / no_longer, or skipped - with an
    optional comment, where it came from (app / email) and when. Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS fit_survey (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id  INTEGER NOT NULL,
        round    TEXT NOT NULL,
        answer   TEXT NOT NULL,
        comment  TEXT,
        source   TEXT NOT NULL,
        at       TEXT NOT NULL,
        UNIQUE (user_id, round),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE)""", conn))
    conn.commit()


def m0047_device_spike(conn):
    """Plan B, test B0 (2026-11-22): applications sent from the owner's own
    Chrome (an extension) or phone (a WebView test app). device_codes = the
    6-digit pairing codes (hashed, 10 minutes); device_tokens = one hashed token
    per paired device; device_attempts = what each attempt met, for the go/no-go.
    Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS device_codes (
        code_hash  TEXT PRIMARY KEY,
        user_id    INTEGER NOT NULL,
        expires_at TEXT NOT NULL)""", conn))
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS device_tokens (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id      INTEGER NOT NULL,
        token_hash   TEXT NOT NULL UNIQUE,
        label        TEXT,
        created_at   TEXT NOT NULL,
        last_used_at TEXT,
        revoked      INTEGER DEFAULT 0)""", conn))
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS device_attempts (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER NOT NULL,
        job_id     INTEGER,
        system     TEXT,
        device     TEXT,
        pressed_by TEXT,
        outcome    TEXT,
        site_status TEXT,
        detail     TEXT,
        url        TEXT,
        created_at TEXT NOT NULL)""", conn))
    conn.commit()


def m0048_telegram_connect_codes(conn):
    """Job Hunter's own Telegram bot (2026-11-23, telegrambot.py): one-time
    connect codes behind t.me/<bot>?start=<code>. Only the hash is stored; a
    code lives 15 minutes and is deleted when used. Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS telegram_connect_codes (
        code_hash  TEXT PRIMARY KEY,
        user_id    INTEGER NOT NULL,
        expires_at TEXT NOT NULL)""", conn))
    conn.commit()


def m0049_cover_note(conn):
    """The short personal note for an application form's note box, written next
    to the cover letter (jobs.cover_note; the owner, 2026-11-23). Idempotent."""
    if not _has_column(conn, "jobs", "cover_note"):
        conn.execute("ALTER TABLE jobs ADD COLUMN cover_note TEXT")
    conn.commit()


def m0050_device_traces(conn):
    """What the B0 extension did on each page, kept across deploys (2026-11-23)."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS device_traces (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER NOT NULL,
        job_id     INTEGER,
        url        TEXT,
        top        INTEGER,
        version    TEXT,
        step       TEXT,
        data       TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""", conn))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_device_traces_user ON device_traces (user_id, id)")
    conn.commit()


def m0051_search_speed(conn):
    """Search pile-up fix (2026-11-24, searchcache.py): jobs a user's profile
    scored below the bar are remembered for a while instead of being scored
    again every day; and a run can jump the queue (a new user's first search,
    a search the user pressed) ahead of the scheduled batch. Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS score_skips (
        user_id    INTEGER NOT NULL,
        url        TEXT NOT NULL,
        sig        TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (user_id, url, sig))""", conn))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_score_skips_user ON score_skips (user_id, sig, created_at)")
    if not _has_column(conn, "job_runs", "priority"):
        conn.execute("ALTER TABLE job_runs ADD COLUMN priority INTEGER DEFAULT 0")
    conn.commit()


def m0052_signup_waitlist(conn):
    """Sign-up brake (2026-11-24, launch item C5): who tried to join while
    sign-ups were paused or the day's cap was reached, so they can be invited
    when a place opens. Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS signup_waitlist (
        email      TEXT NOT NULL UNIQUE,
        name       TEXT,
        provider   TEXT,
        reason     TEXT,
        created_at TEXT NOT NULL)""", conn))
    conn.commit()


def m0053_pick_links(conn):
    """Noa's picks tracked links (2026-11-25, launch item S3, row 17h): each role in a
    post links through /r/<id>, which counts the click and sends the reader on to the
    employer's page. Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS pick_links (
        id            TEXT PRIMARY KEY,
        url           TEXT NOT NULL,
        title         TEXT,
        company       TEXT,
        family        TEXT,
        source        TEXT,
        medium        TEXT,
        created_at    TEXT NOT NULL,
        clicks        INTEGER NOT NULL DEFAULT 0,
        last_click_at TEXT)""", conn))
    conn.commit()


def m0054_device_queue(conn):
    """B1.1 Apply all (2026-11-29): the jobs a user sent to the extension in one
    batch. The extension takes one at a time with a lease; a lease that runs out
    puts the job back; a reported job is done. Idempotent."""
    conn.execute(ddl_for("""CREATE TABLE IF NOT EXISTS device_queue (
        user_id     INTEGER NOT NULL,
        job_id      INTEGER NOT NULL,
        state       TEXT NOT NULL DEFAULT 'queued',
        claim_until TEXT,
        outcome     TEXT,
        created_at  TEXT NOT NULL,
        updated_at  TEXT,
        PRIMARY KEY (user_id, job_id))""", conn))
    conn.commit()


def m0055_trial_marks(conn):
    """B1 trial (2026-11-29): for every application the extension filled, its own
    verdict ("would have sent" when every check passed, else the reasons) and the
    owner's mark (right = nothing to fix, wrong = he fixed something) - the record
    Gate B is decided on. Idempotent."""
    for name, typ in (("verdict_sure", "INTEGER"), ("verdict_reasons", "TEXT"), ("mark", "TEXT"),
                      ("mark_note", "TEXT"), ("marked_at", "TEXT")):
        if not _has_column(conn, "device_attempts", name):
            conn.execute("ALTER TABLE device_attempts ADD COLUMN %s %s" % (name, typ))
    conn.commit()


def m0056_job_types(conn):
    """Full-time / part-time / temporary (2026-12-07, jobtype.py): the user's choice
    ('[]' = any type, which is where every existing user stays), and what a paid
    source says about a pooled job. Idempotent."""
    if not _has_column(conn, "user_profiles", "job_types"):
        conn.execute("ALTER TABLE user_profiles ADD COLUMN job_types TEXT DEFAULT '[]'")
    if not _has_column(conn, "paid_pool_jobs", "employment_type"):
        conn.execute("ALTER TABLE paid_pool_jobs ADD COLUMN employment_type TEXT")
    conn.commit()


def m0057_trial_verdict_backfill(conn):
    """Gate B count (2026-12-07): Greenhouse and Lever sends before extension 0.11.5
    came in without the extension's verdict - it was worked out on the form page and
    lost when the site moved to its confirmation page. Each such attempt takes the
    last verdict the extension traced for that job before the attempt was recorded.
    Owner approved the backfill 2026-12-07. Only fills empty verdicts; idempotent."""
    rows = conn.execute(
        "SELECT id, user_id, job_id, created_at FROM device_attempts "
        "WHERE verdict_sure IS NULL AND job_id IS NOT NULL").fetchall()
    for r in rows:
        aid, uid, jid, at = r[0], r[1], r[2], r[3]
        t = conn.execute(
            "SELECT data FROM device_traces WHERE user_id=? AND job_id=? AND step='verdict' "
            "AND created_at <= ? ORDER BY id DESC LIMIT 1", (uid, jid, at)).fetchone()
        if not t:
            continue
        try:
            v = json.loads(t[0] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict) or "sure" not in v:
            continue
        reasons = [str(x)[:160] for x in (v.get("reasons") or [])][:12]
        conn.execute("UPDATE device_attempts SET verdict_sure=?, verdict_reasons=? WHERE id=? AND verdict_sure IS NULL",
                     (1 if v.get("sure") else 0, json.dumps(reasons), aid))
    conn.commit()


def m0058_beta_searches_daily(conn):
    """Every Beta account searches daily (the owner, 8 Dec 2026: "YES!!! ASAP").
    Sign-up stored 'weekly' (Tuesday) for everyone but the admin, so on 7 Dec only 9
    of 79 users had any search. A weekly choice made on purpose cannot be told from
    the default, so those move too; Settings can set it back. Other plans are left
    alone. Idempotent."""
    conn.execute("UPDATE user_profiles SET schedule_frequency='daily' "
                 "WHERE COALESCE(schedule_frequency, 'weekly') = 'weekly' "
                 "AND user_id IN (SELECT id FROM users WHERE plan='beta')")


def m0059_daily_letter_by_email(conn):
    """Noa's daily letter goes by email to every account that never chose a channel
    (9 Dec 2026). The default was 'none', so the letter reached only web push, which
    5 of ~100 users turned on: users had their search every morning and heard nothing
    (a user's email that day: "Noa is supposed to send jobs every morning?").
    A 'none' chosen on purpose cannot be told from the default (same as m0058), so
    those move too; Settings turns it off. With no notification address set the
    letter goes to the sign-up address (app._email_target). Accounts that opted out of Noa's emails
    (lifecycle_opt_out), the test account and accounts being deleted are left alone.
    Channels already chosen (email, Telegram) are left as they are.
    Idempotent."""
    conn.execute(
        "UPDATE user_profiles SET notification_channel='email' "
        "WHERE TRIM(COALESCE(notification_channel, 'none')) IN ('', 'none') "
        "AND user_id IN (SELECT id FROM users WHERE COALESCE(lifecycle_opt_out, 0)=0 "
        "AND delete_after IS NULL AND email NOT LIKE '%@job-hunter.test' "
        "AND COALESCE(email, '') <> '')")


def m0060_work_setup(conn):
    """Work setup - on-site / hybrid / remote (owner, 2026-12-12, worksetup.py): the
    user's choice ('[]' = any, where every existing user stays), each job's setup
    ('' = not stated) and the rank points a job that states none loses when the
    user did not pick on-site. Idempotent."""
    if not _has_column(conn, "user_profiles", "work_setups"):
        conn.execute("ALTER TABLE user_profiles ADD COLUMN work_setups TEXT DEFAULT '[]'")
    if not _has_column(conn, "jobs", "work_setup"):
        conn.execute("ALTER TABLE jobs ADD COLUMN work_setup TEXT")
    if not _has_column(conn, "jobs", "setup_penalty"):
        conn.execute("ALTER TABLE jobs ADD COLUMN setup_penalty INTEGER DEFAULT 0")
    conn.commit()


def m0061_llm_search_queries(conn):
    """Google Search queries per Gemini call (2026-12-13). Gemini 3.x bills
    grounding per query; the ledger counted tokens only, so ~70% of the bill was
    invisible to the running cost. Existing rows: 0 (not counted then)."""
    if not _has_column(conn, "llm_usage", "search_queries"):
        conn.execute("ALTER TABLE llm_usage ADD COLUMN search_queries INTEGER DEFAULT 0")
    conn.commit()


MIGRATIONS = [
    (1, "baseline_schema",              m0001_baseline),
    (2, "column_additions",             m0002_column_additions),
    (3, "backfill_queued_apply_status", m0003_backfill_queued_apply_status),
    (4, "app_flags",                    m0004_app_flags),
    (5, "user_files",                   m0005_user_files),
    (6, "job_runs",                     m0006_job_runs),
    (7, "llm_usage",                    m0007_llm_usage),
    (8, "session_expiry_format",        m0008_session_expiry_format),
    (9, "decision_provenance",          m0009_decision_provenance),
    (10, "user_plan",                   m0010_user_plan),
    (11, "undo_expiry",                 m0011_undo_expiry),
    (12, "reconcile_owner_backlog",      m0012_reconcile_owner_backlog),
    (13, "job_links",                   m0013_job_links),
    (14, "recheck_unresolved_links",    m0014_recheck_unresolved_links),
    (15, "plans_and_promotions",        m0015_plans_and_promotions),
    (16, "enforcement_launch",          m0016_enforcement_launch),
    (17, "account_deletion",            m0017_account_deletion),
    (18, "sponsorship",                 m0018_sponsorship),
    (19, "application_answers",         m0019_application_answers),
    (20, "salary_at_pass",              m0020_salary_at_pass),
    (21, "standing_notes",              m0021_standing_notes),
    (22, "auto_apply_fresh_choice",     m0022_auto_apply_fresh_choice),
    (23, "tailored_cvs",                m0023_tailored_cvs),
    (24, "company_boards",              m0024_company_boards),
    (25, "beta_plan",                   m0025_beta_plan),
    (26, "paid_pool",                   m0026_paid_pool),
    (27, "unconfirmed_applies",         m0027_unconfirmed_applies),
    (28, "apply_prepared",              m0028_apply_prepared),
    (29, "email_verification",          m0029_email_verification),
    (30, "funnel_events",               m0030_funnel_events),
    (31, "beta_shows_all_matches",      m0031_beta_shows_all_matches),
    (32, "unescape_job_text",           m0032_unescape_job_text),
    (33, "job_text_from_html",          m0033_job_text_from_html),
    (34, "job_text_leftovers",          m0034_job_text_leftovers),
    (35, "why_fits_says_you",           m0035_why_fits_says_you),
    (36, "daily_picks",                 m0036_daily_picks),
    (37, "lifecycle_emails",            m0037_lifecycle_emails),
    (38, "signup_attr",                 m0038_signup_attr),
    (39, "auto_apply_owner_only",       m0039_auto_apply_owner_only),
    (40, "release_kind",                m0040_release_kind),
    (41, "meta_ids",                    m0041_meta_ids),
    (42, "search_paused",               m0042_search_paused),
    (43, "marketing_consent",           m0043_marketing_consent),
    (44, "last_seen",                   m0044_last_seen),
    (45, "application_outcome",         m0045_application_outcome),
    (46, "fit_survey",                  m0046_fit_survey),
    (47, "device_spike",                m0047_device_spike),
    (48, "telegram_connect_codes",      m0048_telegram_connect_codes),
    (49, "cover_note",                  m0049_cover_note),
    (50, "device_traces",               m0050_device_traces),
    (51, "search_speed",                m0051_search_speed),
    (52, "signup_waitlist",             m0052_signup_waitlist),
    (53, "pick_links",                  m0053_pick_links),
    (54, "device_queue",                m0054_device_queue),
    (55, "trial_marks",                 m0055_trial_marks),
    (56, "job_types",                   m0056_job_types),
    (57, "trial_verdict_backfill",      m0057_trial_verdict_backfill),
    (58, "beta_searches_daily",         m0058_beta_searches_daily),
    (59, "daily_letter_by_email",       m0059_daily_letter_by_email),
    (60, "work_setup",                  m0060_work_setup),
    (61, "llm_search_queries",          m0061_llm_search_queries),
]


def applied_versions(conn):
    conn.execute(ddl_for(SCHEMA_MIGRATIONS_DDL, conn))
    conn.commit()
    return set(r[0] for r in conn.execute("SELECT version FROM schema_migrations"))


def run(conn):
    """Apply every pending migration in order. Returns the list of versions applied."""
    done = applied_versions(conn)
    ran = []
    for version, name, fn in MIGRATIONS:
        if version in done:
            continue
        fn(conn)
        conn.execute("INSERT INTO schema_migrations (version, name) VALUES (?,?)", (version, name))
        conn.commit()
        ran.append(version)
    if ran:
        print("[db] migrations applied: " + ", ".join(str(v) for v in ran))
    return ran
