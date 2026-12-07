"""
jobtype.py - full-time / part-time / temporary (2026-12-07, asked for by users).

The user picks any of the three under Job preferences or in setup; nothing
picked = any type, and the search behaves exactly as before. The owner's rules:

  * a job that states a type the user did not pick is left out of new searches;
  * a job that states none counts as full-time;
  * contract, freelance and maternity cover count as temporary.

A job's types come from its title, the source's own field, and its text, in that
order of trust. Employers leave "Full-time" as the default on a maternity cover,
so anything that says temporary wins over full-time. In free text only phrases
about THIS job count: "contract" and "temporary" are ordinary words in postings.
"""
import html
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import log as _log
print = _log.make_print(__name__)  # noqa: A001 - see log.py

FULL, PART, TEMP = "full_time", "part_time", "temporary"
ALL = (FULL, PART, TEMP)

# What a source calls the field (Comeet, Lever, Ashby, SmartRecruiters, the paid pool).
_FIELDS = ("employment_type", "employmentType", "typeOfEmployment", "commitment",
           "employment_statuses", "job_type", "jobType")


def clean(value) -> list:
    """The stored or posted choice as an ordered list of known types."""
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except ValueError:
            return []
    if not isinstance(value, (list, tuple)):
        return []
    return [t for t in ALL if t in value]


def declared_in(raw: dict) -> str:
    """The source's own job-type field as text, '' when it has none."""
    for k in _FIELDS:
        v = (raw or {}).get(k)
        if isinstance(v, dict):
            v = v.get("label") or v.get("id")
        if isinstance(v, (list, tuple)):
            v = ", ".join(str(x) for x in v if x)
        if isinstance(v, str) and v.strip():
            return v.strip()[:120]
    return ""


def from_declared(value) -> set:
    s = re.sub(r"[\s_\-]+", "", str(value or "").lower())
    if not s:
        return set()
    out = set()
    if re.search(r"fulltime|permanent|משרהמלאה", s):
        out.add(FULL)
    if re.search(r"parttime|משרהחלקית", s):
        out.add(PART)
    if "hourly" in s:                  # Comeet's "Hourly" says nothing about how many hours
        out |= {FULL, PART}
    if re.search(r"temporary|\btemp\b|contractor|freelanc|fixedterm|seasonal|זמני", s) \
            or ("contract" in s and "permanent" not in s):
        out.add(TEMP)
    return out


_I = re.I
_PT, _FT = r"part[\s\-‑]?time", r"full[\s\-‑]?time"
_MONTHS = r"\b\d{1,2}[\s\-‑]?months?[\s\-‑]+(?:[\w\-]+\s+){0,2}"
_LEAVE_HE = r"(?:חל[\"״”'’׳]{1,2}ד|חופשת\s+לידה)"

_T_FULL = re.compile(_FT + r"|משרה\s+מלאה", _I)
_T_PART = re.compile(_PT + r"|משרה\s+חלקית|חצי\s+משרה|\b[1-9][05]\s?%", _I)
_T_TEMP = re.compile(
    r"\btemporary\b|\btemp\b|fixed[\s\-]term|\bfreelance\b|פרילנס|זמני|" + _LEAVE_HE
    + r"|\bmaternity\s+(?:leave|cover|replacement|substitut|position)|(?:maternity|parental)\s+leave\s+(?:cover|replacement)"
    + "|" + _MONTHS + r"(?:contract|maternity|cover|replacement)"
    # "Contract" only when it stands alone: not Contract Manager, not Smart Contract Engineer
    + r"|(?:^|[(\[\-–|,/])\s*contract(?:or)?(?:\s+(?:role|position|basis|to\s+hire))?\s*(?:$|[)\]\-–|,/])", _I)

_X_FULL = re.compile(_FT + r"|משרה\s+מלאה", _I)
_X_PART = re.compile(
    _PT + r"\s+(?:[\w\-]+\s+){0,2}(?:position|role|job|basis|opportunity)\b"
    + r"|(?:type|status|scope|position|employment|job)\s*[:\-–]\s*" + _PT
    + r"|\(\s*" + _PT + r"|\bthis\s+is\s+(?:a\s+)?" + _PT
    + r"|\b[1-9][05]\s?%\s*(?:position|role|fte)\b"
    + r"|משרה\s+חלקית|חצי\s+משרה|\b[1-9][05]\s?%\s*משרה|משרה\s*(?:של|:)?\s*[1-9][05]\s?%", _I)
_X_TEMP = re.compile(
    r"\b(?:temporary|fixed[\s\-]term|freelance|contract)\s+(?:position|role|assignment|engagement|job|basis|contract)\b"
    + r"|\btemporary\s+" + _FT + r"|(?:type|status)\s*[:\-–]\s*(?:temporary|contract|freelance|fixed[\s\-]term)\b"
    + "|" + _MONTHS + r"(?:contract|assignment|cover|replacement|position|role)\b"
    + r"|\b(?:maternity|parental)(?:\s+leave)?\s+(?:cover|replacement|substitut)"
    + r"|(?:החלפ\S*|מחלי\S*|מילוי\s+מקום)[^.\n]{0,25}" + _LEAVE_HE
    + r"|(?:משרה|עבודה|תקופה)\s+זמנית|(?:משרת|כ)פרילנס", _I)


def _says(rx, text) -> bool:
    """A match that is not negated ("this is not a contract position")."""
    for m in rx.finditer(text):
        if not re.search(r"\b(?:not|no|isn't)\s+(?:an?\s+)?$|(?:לא|אינה)\s+$", text[max(0, m.start() - 12):m.start()], _I):
            return True
    return False


def types_of(job: dict) -> set:
    """The types a job states; empty when it states none."""
    title = job.get("job_title") or job.get("title") or ""
    text = "%s\n%s" % (job.get("full_description") or "", job.get("description") or "")
    in_title = {t for t, rx in ((FULL, _T_FULL), (PART, _T_PART), (TEMP, _T_TEMP)) if rx.search(title)}
    out = set(in_title)
    said = from_declared(declared_in(job))
    if in_title == {PART}:             # the title beats a field left on its default
        said -= {FULL}
    out |= said
    if not out and _says(_X_PART, text):
        out.add(PART)
        if _X_FULL.search(text):
            out.add(FULL)
    if _says(_X_TEMP, text):
        out.add(TEMP)
    if TEMP in out:
        out.discard(FULL)
    return out


def fits(job: dict, wanted) -> bool:
    return not wanted or bool((types_of(job) or {FULL}) & set(wanted))


def keep(jobs, wanted) -> list:
    """The jobs that fit. One unreadable job is kept, never the whole search lost."""
    if not wanted:
        return list(jobs)
    out, failed = [], 0
    for j in jobs:
        try:
            ok = fits(j, wanted)
        except Exception as exc:
            failed, ok = failed + 1, True
            last = exc
        if ok:
            out.append(j)
    if failed:
        print("[jobtype] ERROR %d job(s) kept unchecked: %s" % (failed, last))
    return out


# ── search words ───────────────────────────────────────────────────────────

_WORDS = {PART: "part time", TEMP: "temporary"}


def queries(titles, wanted, limit: int = 5) -> list:
    """Titles as search phrases. LinkedIn's guest search ignores its job-type
    filter (f_JT: same list with and without it, 2026-12-07) but does follow the
    words "part time", so the wanted types go into the phrase."""
    titles = list(titles or [])[:limit]
    if not wanted or set(wanted) == set(ALL):
        return titles
    extra = ["%s %s" % (_WORDS[t], title) for title in titles[:3] for t in wanted if t in _WORDS]
    return (titles if FULL in wanted else []) + extra


# ── LinkedIn: the list has no type, the posting's own page does ─────────────

LI_MAX, LI_BUDGET_S, LI_WORKERS = 40, 40, 4
_LI_CRITERIA = re.compile(r'description__job-criteria-subheader">\s*Employment type\s*</h3>\s*<span[^>]*>\s*([^<]+?)\s*</span>', _I)


def linkedin_type(page: str) -> str:
    m = _LI_CRITERIA.search(page or "")
    return html.unescape(m.group(1)).strip() if m else ""


def fill_linkedin(jobs, fetch, skip_urls=(), budget_s: float = LI_BUDGET_S) -> tuple:
    """Set employment_type on LinkedIn jobs that state none. Returns (asked, found).
    Bounded in number and time; a page that does not answer leaves the job as it was."""
    todo = []
    for j in jobs:
        url = j.get("url") or ""
        m = re.search(r"linkedin\.com/jobs/view/(?:[^/?#]*-)?(\d{6,})", url)
        if m and url not in skip_urls and not types_of(j):
            todo.append((j, m.group(1)))
    todo = todo[:LI_MAX]
    end = time.monotonic() + budget_s
    missed = []

    def one(item):
        job, jid = item
        if time.monotonic() >= end:
            return 0
        try:
            got = linkedin_type(fetch("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/" + jid))
        except Exception as exc:       # usually a 429; counted, one line for all of them
            missed.append(getattr(exc, "code", None) or type(exc).__name__)
            return 0
        if got:
            job["employment_type"] = got
        return 1 if got else 0

    if not todo:
        return 0, 0
    with ThreadPoolExecutor(max_workers=LI_WORKERS) as ex:
        found = sum(ex.map(one, todo))
    if missed:
        print("[jobtype] WARNING %d of %d LinkedIn pages gave no answer (%s); those jobs count as full-time"
              % (len(missed), len(todo), ", ".join(sorted({str(m) for m in missed}))))
    return len(todo), found
