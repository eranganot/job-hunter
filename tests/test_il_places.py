"""
tests/test_il_places.py - any Israeli place in English counts as Israel (8 Dec 2026).

Six launch-week users (Dimona, Ganei Tikva, Kibbutz Mishmar HaEmek, Yokneam,
the Krayot, Jerusalem in Hebrew) got 0 picks: their town was not recognised
as Israel, so every "Tel Aviv, Israel" job failed their location check.
"""
import pytest

pytest.importorskip("pydantic")

from ingestion.il_places import is_israeli_place, is_israeli_job_location, has_hebrew
from ingestion.relevance import passes, passes_location

TA_JOB = "Tel Aviv-Yafo, Israel"


@pytest.mark.parametrize("town", ["Dimona", "Ganei Tikva", "Kibbutz Mishmar HaEmek",
                                  "Krayot", "Kiryat Shmona", "Moshav Nahalal",
                                  "Jezreel Valley", "Northern Israel"])
def test_a_user_anywhere_in_israel_gets_israeli_jobs(town):
    """A region, or only small places: any Israeli job (8 Dec 2026). A user who names a
    city with a job market gets only that city since 17 Dec - see the next test."""
    assert is_israeli_place(town)
    assert passes_location(TA_JOB, [town])
    assert passes_location("Haifa, Israel", [town])


@pytest.mark.parametrize("town, own_job", [("Yokneam", "Yokneam, Israel"), ("Jerusalem", "Jerusalem, Israel"),
                                           ("Beer-Sheva", "Beer Sheva, Israel"), ("Ra'anana", "Raanana, Israel"),
                                           ("Herzelia", "Herzliya, Israel"), ("Modi'in", "Modiin, Israel")])
def test_a_city_user_gets_that_city(town, own_job):
    """City-only (owner, 17 Dec 2026)."""
    assert is_israeli_place(town)
    assert passes_location(own_job, [town])
    assert not passes_location(TA_JOB, [town])


def test_whole_words_only():
    assert not is_israeli_place("London")          # "Lod"
    assert not is_israeli_place("Boston Metro Area")
    assert not is_israeli_place("Bethesda, MD")


def test_a_user_abroad_still_does_not_get_israeli_jobs():
    assert not passes_location(TA_JOB, ["Boston Metro Area"])


def test_foreign_namesakes_do_not_let_a_job_through():
    for loc in ("Sharon, MA", "Arad, Romania", "Acre, Brazil"):
        assert not is_israeli_job_location(loc)
        assert not passes_location(loc, ["Dimona"])
    assert is_israeli_job_location("Kfar Saba") and passes_location("Kfar Saba", ["Dimona"])


def test_the_tel_aviv_user_is_unchanged():
    assert passes("Senior Product Manager", TA_JOB, ["Senior Product Manager"], ["Tel Aviv", "Hybrid"], [])
    assert not passes("Senior Product Manager", "Hybrid - London, UK", ["Senior Product Manager"],
                      ["Tel Aviv", "Hybrid"], [])


def test_hebrew_is_spotted():
    assert has_hebrew("מנהל מכירות B2B") and not has_hebrew("B2B Sales Manager")


def test_the_cv_reader_is_told_to_write_titles_and_places_in_english():
    import inspect
    import ai_analysis
    src = inspect.getsource(ai_analysis.analyze_cv)
    assert "in ENGLISH even when the CV is in Hebrew" in src
