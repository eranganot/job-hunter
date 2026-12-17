"""
Geography + title relevance gate.

Models the real user case: targets Israel (Tel Aviv) + 'Hybrid' work mode,
did NOT opt into remote. So Israel-office jobs (incl. hybrid-in-Israel) pass;
'Hybrid - London' and 'Remote - US' are dropped.
"""
import pytest
pytest.importorskip("pydantic")

from ingestion.relevance import passes, passes_location, passes_title

TITLES = ["Head of Product", "Senior Product Manager", "Director of Product"]
# user listed an Israeli city + a work-mode word, NOT remote
LOCS = ["Tel Aviv", "Hybrid"]
KW = ["AI", "personalization", "product"]


# ---- geography ----------------------------------------------------------

def test_israel_office_jobs_pass():
    # City-only since 17 Dec 2026: a Tel Aviv user gets Tel Aviv, and jobs naming no city
    assert not passes("Senior Product Manager", "Herzliya, Israel", TITLES, LOCS, KW)
    assert passes("Group Product Manager", "Tel Aviv-Yafo, Israel", TITLES, LOCS, KW)
    assert passes("Head of Product", "Israel (Hybrid)", TITLES, LOCS, KW)


def test_hybrid_abroad_is_dropped():
    # 'hybrid' is a work mode, NOT a location — a London hybrid job must NOT match
    assert not passes("Senior Product Manager", "Hybrid - London, UK", TITLES, LOCS, KW)


def test_remote_anywhere_dropped_when_user_didnt_opt_in():
    # user listed 'Hybrid', never 'Remote' → remote-anywhere jobs are dropped
    assert not passes("Head of Product", "Remote - United States", TITLES, LOCS, KW)
    assert not passes("Head of Product", "Remote - EMEA", TITLES, LOCS, KW)


def test_foreign_office_dropped():
    assert not passes("Senior Product Manager", "Seattle, WA, United States",
                      TITLES, LOCS, KW)


def test_remote_passes_only_if_user_lists_remote():
    locs_remote = ["Tel Aviv", "Remote"]
    assert passes("Head of Product", "Remote - Europe", TITLES, locs_remote, KW)


def test_unknown_location_strict_drops_by_default(monkeypatch):
    monkeypatch.delenv("INGEST_STRICT_LOCATION", raising=False)
    # blank location + concrete non-remote target → dropped (strict default on).
    # Blank-location postings are the main wrong-geo leak.
    assert not passes_location("", LOCS)


def test_unknown_location_kept_when_strict_off(monkeypatch):
    monkeypatch.setenv("INGEST_STRICT_LOCATION", "0")
    assert passes_location("", LOCS)          # permissive mode → let the scorer decide


def test_unknown_location_kept_for_remote_user():
    # a user who opted into remote-anywhere still receives unknown-location roles
    assert passes_location("", ["Remote"])


def test_unknown_location_kept_when_no_prefs():
    assert passes_location("", [])


# ---- title --------------------------------------------------------------

def test_wrong_role_in_israel_is_dropped():
    assert not passes("Senior Software Engineer", "Tel Aviv, Israel", TITLES, LOCS, KW)
    assert not passes("Warehouse Associate", "Haifa, Israel", TITLES, LOCS, KW)


def test_product_variants_pass():
    assert passes("VP Product", "Tel Aviv, Israel", TITLES, LOCS, KW)
    assert passes("Sr. Product Manager", "Tel Aviv, Israel", TITLES, LOCS, KW)


def test_no_prefs_passes_everything():
    assert passes("Anything", "Anywhere", [], [], [])


# ---- 16 Dec 2026: a shared generic word is not a title match ------------
# Hezi's QA titles let through every "<X> Manager" and "Senior <X> Engineer"
# (token_set_ratio 82-91 on "manager" / "senior engineer") the day Gemini was out
# of credits. Real titles from his list that day and from the jobs he approved.
QA = ["Senior QA Engineer", "QA Team Leader", "QA Manager", "Automation QA Engineer",
      "Software QA Engineer", "Release Manager", "Data QA Engineer"]


@pytest.mark.parametrize("job", ["Program Manager", "Tax Manager", "Client Manager",
                                 "Senior Product Manager", "Senior Backend Engineer",
                                 "Senior Full Stack Engineer", "AI Software Engineer",
                                 "Senior Hardware Engineer", "Senior Cyber Security Engineer",
                                 "Customer Operations Manager", "Senior Product Marketing Manager"])
def test_qa_titles_drop_roles_that_only_share_a_generic_word(job):
    # strict = the keyword scoring used when Gemini is down
    assert not passes_title(job, QA, [], strict=True)


@pytest.mark.parametrize("job", ["QA Manager", "QM / QA Manager", "SQA Engineer", "QA Engineer",
                                 "QA Automation Engineer", "QA & Automation Engineer",
                                 "Test Development Manager", "DataPath Test Team Leader",
                                 "Senior Automation Engineer", "Software QA Manager - Embedded",
                                 "Test Automation and Security Team Leader"])
def test_qa_titles_keep_qa_and_test_roles(job):
    assert passes_title(job, QA, [], strict=True)
    assert passes_title(job, QA, [])


def test_other_roles_keep_their_matches_in_strict_mode():
    assert passes_title("VP Product", TITLES, KW, strict=True)
    assert passes_title("Group Product Manager", TITLES, KW, strict=True)
    assert not passes_title("Program Manager", TITLES, KW, strict=True)
    assert passes_title("Business Intelligence Analyst", ["Data Analyst", "BI Analyst"], [], strict=True)
    assert passes_title("Software Engineering Manager", ["Engineering Manager", "Team Lead"], [], strict=True)
    # a broader title of the user's own role, and a role word from another of their titles
    assert passes_title("Senior Software Engineer", ["AI / LLM Software Engineer"], [], strict=True)
    assert passes_title("Data Engineer", ["AI Engineer", "Data Scientist"], [], strict=True)


def test_the_normal_gate_is_unchanged():
    # Replayed on every user's jobs: the default gate decides exactly as before.
    assert passes_title("Tax Manager", QA, [])
    assert passes_title("Agentic Software Engineer", ["AI Engineer", "LLM Engineer"], [])
