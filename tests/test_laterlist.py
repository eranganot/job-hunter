"""tests/test_laterlist.py - the weekly "you saved N jobs for later" email (8 Dec 2026)."""
import sqlite3
from datetime import datetime, timedelta, timezone

import laterlist

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)          # Wed 12:00 Israel time


def t(days_ago):
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")


def _db():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, role TEXT, is_active INTEGER DEFAULT 1,"
              " delete_after TEXT, lifecycle_opt_out INTEGER DEFAULT 0, last_seen_at TEXT, created_date TEXT)")
    c.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, company TEXT, status TEXT,"
              " match_score INTEGER, feedback_penalty INTEGER, setup_penalty INTEGER)")
    c.execute("CREATE TABLE lifecycle_emails (user_id INTEGER, step TEXT, variant TEXT, sent_at TEXT, UNIQUE(user_id, step))")
    users = [(1, "Dana Levi", "dana@x", "user", 0, t(5)),      # away 5 days, 4 saved -> email
             (2, "Back", "back@x", "user", 0, t(1)),           # seen yesterday -> no
             (3, "Empty", "empty@x", "user", 0, t(9)),         # nothing saved -> no
             (4, "Stop", "stop@x", "user", 1, t(9)),           # opted out -> recorded, not sent
             (5, "Owner", "owner@x", "admin", 0, t(9))]
    for i, n, e, r, opt, seen in users:
        c.execute("INSERT INTO users (id,name,email,role,lifecycle_opt_out,last_seen_at,created_date) VALUES (?,?,?,?,?,?,?)",
                  (i, n, e, r, opt, seen, t(20)))
    for uid, k in ((1, 4), (2, 2), (4, 1), (5, 2)):
        for j in range(k):
            c.execute("INSERT INTO jobs (user_id,title,company,status,match_score) VALUES (?,?,?,?,?)",
                      (uid, "Role %d" % j, "Co %d" % j, "deferred", 90 - j))
    c.execute("INSERT INTO jobs (user_id,title,company,status,match_score) VALUES (3,'Passed','X','rejected',80)")
    return c


class _Keep:
    def __init__(self, c): self.c = c
    def execute(self, *a): return self.c.execute(*a)
    def commit(self): self.c.commit()
    def close(self): pass


def test_who_gets_it_and_only_once_a_week():
    c = _db()
    sent = []
    send = lambda to, subj, body, sender, unsub: sent.append((to, subj, body, sender))
    out = laterlist.run(lambda: _Keep(c), send, "https://x.test", now=NOW)
    assert [s[0] for s in sent] == ["dana@x"] and out == {"sent": 1, "skipped": 1, "failed": 0}
    to, subj, body, sender = sent[0]
    assert subj == "You saved 4 jobs for later" and sender == "noa"
    assert "Role 0 at Co 0" in body and "and 1 more" in body and "https://x.test/app#deferred" in body
    laterlist.run(lambda: _Keep(c), send, "https://x.test", now=NOW + timedelta(days=2))
    dana = lambda: [s for s in sent if s[0] == "dana@x"]
    assert len(dana()) == 1                                         # same week: not again
    assert [s[0] for s in sent] == ["dana@x", "back@x"]             # "Back" is now 3 days away
    laterlist.run(lambda: _Keep(c), send, "https://x.test", now=NOW + timedelta(days=7))
    assert len(dana()) == 2                                         # next week, still away and still saved


def test_nothing_before_1130_israel_time():
    c = _db()
    sent = []
    laterlist.run(lambda: _Keep(c), lambda *a: sent.append(a), "https://x.test",
                  now=datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc))
    assert sent == []
