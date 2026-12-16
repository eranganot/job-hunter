"""When Gemini can't score (credits out, 16 Dec 2026), keyword scoring keeps a
job only on a title match - never on keywords + location alone."""
import keywordscore

KW = ["SQL", "Jira", "API Automation", "Agile/Scrum"]
LOC = ["Tel Aviv"]
DESC = "We use SQL, Jira and API automation in an Agile/Scrum team."


def test_no_title_match_is_never_kept_whatever_the_keywords():
    # Hezi's "Tax Manager at Rapyd": 4 keywords + Tel Aviv used to make 30+.
    assert keywordscore.score(False, DESC, "Tel Aviv, Israel", KW, LOC) is None


def test_title_match_is_scored_as_before():
    assert keywordscore.score(True, "", "Tel Aviv, Israel", KW, LOC) == 60
    assert keywordscore.score(True, DESC, "Tel Aviv, Israel", KW, LOC) == 80   # 50 + 4x5 + 10, as before
    assert keywordscore.score(True, "", "Berlin", KW, LOC) == 50


def test_score_is_capped():
    assert keywordscore.score(True, DESC * 3, "Israel", KW * 10, LOC) <= keywordscore.MAX_SCORE
