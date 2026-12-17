"""Web-search jobs get the posting's own location (2026-12-13). A user targeting Tel
Aviv was shown Nuvolar's QA Engineer as "Tel Aviv, Israel"; Greenhouse says Barcelona,
Spain. Fixtures are the real Greenhouse and Lever answers captured that day."""
import json
import os

import webverify

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "webverify")
GH = json.load(open(os.path.join(FIX, "greenhouse_nuvolar_5058608101.json")))
LV = json.load(open(os.path.join(FIX, "lever_palantir_one.json")))
NUVOLAR = "https://job-boards.greenhouse.io/nuvolar/jobs/5058608101"


def _api(url):
    if "greenhouse" in url and url.endswith("/jobs/5058608101"):
        return GH
    if "api.lever.co" in url and url.endswith(LV["id"]):
        return LV
    raise AssertionError("unexpected request " + url)


def test_the_reported_job_is_in_barcelona():
    assert webverify.real_location(NUVOLAR, _api) == "Barcelona, Spain"


def test_lever_posting_location():
    assert webverify.real_location(LV["hostedUrl"], _api) == "; ".join(LV["categories"]["allLocations"])


def test_the_reported_job_is_dropped_for_a_tel_aviv_user_and_kept_elsewhere():
    jobs = [{"title": "QA Engineer", "location": "Tel Aviv, Israel", "url": NUVOLAR},
            {"title": "QA Engineer", "location": "Tel Aviv, Israel", "url": "https://www.example.co.il/careers/1"}]
    kept, st = webverify.verify([dict(j) for j in jobs], _api, ["Tel Aviv"])
    assert [j["url"] for j in kept] == ["https://www.example.co.il/careers/1"]     # unreadable link: kept as is
    assert st == {"asked": 1, "corrected": 1, "dropped": 1, "failed": 0, "closed": 0}
    kept, _ = webverify.verify([dict(jobs[0])], _api, ["Barcelona"])
    assert kept[0]["location"] == "Barcelona, Spain"


def test_a_posting_that_does_not_answer_drops_the_job():
    # Until 17 Dec this kept the job with the model's location - which is how a
    # Warsaw job reached users as "Tel Aviv". Without the posting, it is a guess.
    def down(url):
        raise OSError("timeout")
    kept, st = webverify.verify([{"title": "QA", "location": "Tel Aviv", "url": NUVOLAR}], down, ["Tel Aviv"])
    assert kept == [] and st["failed"] == 1


# ---- 17 Dec 2026: Sensor Tower, "Tel Aviv" in Noa, Warsaw on the posting --------
# Real Ashby board answer (the Technical Product Manager postings, 11 cities, none in
# Israel). The lookup that day gave no answer; the old code kept the model's location.
ASHBY = json.load(open(os.path.join(FIX, "ashby_sensor_tower_tpm.json")))
ST = "https://jobs.ashbyhq.com/sensor-tower/ec65b463-dfab-479c-80f5-280faed74faa"
ST_JOB = {"title": "Technical Product Manager", "location": "Tel Aviv", "url": ST}


def test_the_sensor_tower_job_is_in_warsaw():
    assert webverify.real_location(ST, lambda u: ASHBY) == "Warsaw, Poland"


def test_a_lookup_that_gives_no_answer_drops_the_job_instead_of_keeping_tel_aviv():
    kept, st = webverify.verify([dict(ST_JOB)], lambda u: None, ["Tel Aviv"])
    assert kept == [] and st["failed"] == 1


def test_a_posting_no_longer_on_the_board_is_dropped():
    gone = dict(ST_JOB, url="https://jobs.ashbyhq.com/sensor-tower/00000000-0000-0000-0000-000000000000")
    kept, st = webverify.verify([gone], lambda u: ASHBY, ["Tel Aviv"])
    assert kept == [] and st["closed"] == 1


def test_one_board_download_for_many_jobs_from_the_same_company():
    calls = []
    jobs = [dict(ST_JOB, url="https://jobs.ashbyhq.com/sensor-tower/" + j["id"]) for j in ASHBY["jobs"]]
    kept, st = webverify.verify(jobs, lambda u: calls.append(u) or ASHBY, ["Warsaw"])
    assert len(calls) == 1
    assert [j["location"] for j in kept] == ["Warsaw, Poland"]


def test_recheck_passes_the_stored_job_and_corrects_its_location(tmp_path):
    import sqlite3
    db = str(tmp_path / "t.db")
    c = sqlite3.connect(db)
    c.executescript(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, user_id INT, url TEXT, location TEXT, source TEXT,"
        " status TEXT, rejected_by TEXT, notes TEXT);"
        "CREATE TABLE user_profiles (user_id INT, locations TEXT);")
    c.execute("INSERT INTO user_profiles VALUES (1, '[\"Tel Aviv\"]')")
    c.execute("INSERT INTO jobs VALUES (1, 1, ?, 'Tel Aviv', 'web_search', 'new', NULL, NULL)", (ST,))
    c.execute("INSERT INTO jobs VALUES (2, 1, ?, 'Tel Aviv', 'web_search', 'applied', NULL, NULL)", (ST,))
    c.commit()

    def get_db():
        k = sqlite3.connect(db)
        k.row_factory = sqlite3.Row
        return k
    st = webverify.recheck(get_db, lambda u: ASHBY)
    assert st["checked"] == 1 and st["passed"] == 1 and st["corrected"] == 1
    row = c.execute("SELECT status, rejected_by, location, notes FROM jobs WHERE id=1").fetchone()
    assert row[:3] == ("rejected", "system", "Warsaw, Poland") and "Warsaw" in row[3]
    assert c.execute("SELECT status FROM jobs WHERE id=2").fetchone()[0] == "applied"   # not open: untouched
