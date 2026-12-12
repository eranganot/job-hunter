"""Work setup - on-site, hybrid, remote (owner, 2026-12-12).

Users asked to see whether a job is hybrid or remote and to filter by it (Shira,
Avital, 10-12 Dec). The owner's rules:
- The user picks any of on-site / hybrid / remote in their preferences; none
  picked = any setup (where every existing user stays).
- A job that STATES a setup the user did not pick is dropped.
- A job that states none is kept but ranked lower (SETUP_PENALTY) when the user
  did not pick on-site - most Israeli posts that say nothing are on-site.
- Every card shows the job's setup, or "not stated".

Detection reads the job's title, location and description. Remote is the
strongest claim, then hybrid, then on-site. Phrases that only mention the word
("remote sensing", "hybrid cloud", "remote teams") are not a work setup.
"""
import json
import re

ONSITE, HYBRID, REMOTE = "onsite", "hybrid", "remote"
ALL = (ONSITE, HYBRID, REMOTE)
LABELS = {ONSITE: "On-site", HYBRID: "Hybrid", REMOTE: "Remote"}
SETUP_PENALTY = 10   # rank points; demotes, never hides

# Location or title: the word alone is the claim ("Tel Aviv (Remote)", "Remote - Israel").
_SHORT_REMOTE = re.compile(r"\bremote\b|\bwfh\b|עבודה מהבית|מרחוק", re.I)
_SHORT_HYBRID = re.compile(r"\bhybrid\b|היברידי", re.I)
_SHORT_ONSITE = re.compile(r"\bon[- ]?site\b|\bin[- ]office\b", re.I)

# Description: only phrases that describe how THIS job is worked.
_TEXT_REMOTE = re.compile(
    r"\b(?:fully|100%|completely)\s+remote\b|\bremote[- ](?:first|only|position|role|job|work(?:ing)?)\b"
    r"|\bwork(?:ing)?\s+(?:from|at)\s+home\b|\bwork\s+remotely\b|\bthis\s+is\s+a\s+remote\b"
    r"|עבודה מהבית|עבודה מרחוק", re.I)
_TEXT_HYBRID = re.compile(
    r"\bhybrid\s+(?:position|role|job|work(?:ing)?|model|schedule|setup|mode|arrangement|format)\b"
    r"|\b(?:a|this\s+is\s+a)\s+hybrid\b(?!\s+(?:cloud|app|infrastructure|environment|system|architecture|solution))"
    r"|\bhybrid\s*[-–(:]\s*\d|\bhybrid\b(?=[^.]{0,40}\b(?:days?|office|home)\b)"
    r"|\b\d\s*(?:days?)\s+(?:a|per)\s+week\s+(?:from|in|at)\s+(?:the\s+)?(?:home|office)\b|היברידי", re.I)
_TEXT_ONSITE = re.compile(
    r"\b(?:fully\s+)?on[- ]?site\s+(?:position|role|job|work)\b|\b(?:5|five)\s+days\s+(?:a|per)\s+week\s+(?:in|at|from)\s+(?:the\s+)?office\b"
    r"|\bthis\s+(?:position|role|job)\s+is\s+(?:fully\s+)?on[- ]?site\b|\bwork\s+from\s+(?:our|the)\s+office\b", re.I)


def declared(value) -> str:
    """What an ATS field says ('On-site', 'Hybrid', 'Remote', 'onsite'...) -> a setup or ''."""
    v = re.sub(r"[^a-z]", "", str(value or "").lower())
    return {"onsite": ONSITE, "inoffice": ONSITE, "office": ONSITE, "hybrid": HYBRID,
            "remote": REMOTE, "fullyremote": REMOTE}.get(v, "")


def detect(job: dict) -> str:
    """'remote' | 'hybrid' | 'onsite' | '' (not stated).

    The employer's own field (Comeet `workplace_type`, kept as `workplace_type` on
    the job) wins - except an "On-site" field over a description that says hybrid
    or remote: on 12 Dec 2026 three real Comeet jobs had the field left at On-site
    while the text said "This position is hybrid to our office" / "a hybrid role,
    2-3 days per week in our London office"; a flexible job is never dropped for it."""
    said = declared(job.get("workplace_type"))
    text_says = _from_text(job)
    if said == ONSITE and text_says in (HYBRID, REMOTE):
        return text_says
    return said or text_says


def _from_text(job: dict) -> str:
    short = " ".join(str(job.get(k) or "") for k in ("title", "job_title", "location"))
    text = " ".join(str(job.get(k) or "") for k in ("full_description", "description"))
    if _SHORT_REMOTE.search(short):
        return REMOTE
    if _SHORT_HYBRID.search(short):
        return HYBRID
    if _SHORT_ONSITE.search(short):
        return ONSITE
    if _TEXT_REMOTE.search(text):
        # "Hybrid, with 2 days working from home" is hybrid, not remote.
        return HYBRID if _TEXT_HYBRID.search(text) else REMOTE
    if _TEXT_HYBRID.search(text):
        return HYBRID
    if _TEXT_ONSITE.search(text):
        return ONSITE
    return ""


def clean(value) -> list:
    """The user's stored choice -> a list of known setups ([] = any)."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except ValueError:
            value = []
    if not isinstance(value, list):
        return []
    out = [v for v in ALL if v in value]
    return [] if len(out) == len(ALL) else out


def fits(job: dict, wanted: list) -> bool:
    """False only when the job states a setup the user did not pick."""
    if not wanted:
        return True
    setup = job.get("work_setup")
    if setup is None:
        setup = detect(job)
    return not setup or setup in wanted


def keep(jobs: list, wanted: list) -> list:
    """Drops jobs that state an unwanted setup; sets work_setup on the rest."""
    out = []
    for j in jobs:
        j["work_setup"] = detect(j)
        if fits(j, wanted):
            out.append(j)
    return out


def penalty(job: dict, wanted: list) -> int:
    """Rank points taken from a job that states no setup, when the user did not
    pick on-site (an unstated job is usually on-site)."""
    if not wanted or ONSITE in wanted:
        return 0
    setup = job.get("work_setup")
    if setup is None:
        setup = detect(job)
    return SETUP_PENALTY if not setup else 0
