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
    assert st == {"asked": 1, "corrected": 1, "dropped": 1, "failed": 0}
    kept, _ = webverify.verify([dict(jobs[0])], _api, ["Barcelona"])
    assert kept[0]["location"] == "Barcelona, Spain"


def test_a_posting_that_does_not_answer_keeps_the_job():
    def down(url):
        raise OSError("timeout")
    kept, st = webverify.verify([{"title": "QA", "location": "Tel Aviv", "url": NUVOLAR}], down, ["Tel Aviv"])
    assert len(kept) == 1 and st["failed"] == 1 and kept[0]["location"] == "Tel Aviv"
