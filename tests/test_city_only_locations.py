"""
City-only locations (owner, 2026-12-17): "if a user says Tel Aviv, for now it should be
only this city" - Shay (Tel Aviv) got Haifa, Petah Tikva, Holon and Herzliya jobs.
"""
import pytest

from ingestion.il_places import wanted_cities, job_cities
from ingestion.relevance import passes_location


@pytest.mark.parametrize("loc, ok", [
    ("Tel Aviv", True), ("Tel Aviv-Yafo, Tel Aviv District, Israel", True), ("Tel-Aviv, Israel", True),
    ("Jaffa", True), ("TLV", True), ("תל אביב-יפו", True),
    ("Herzliya", False), ("Herzliya, Tel Aviv District, Israel", False), ("Ramat Gan, Tel Aviv District", False),
    ("Haifa", False), ("Petah Tikva, Israel", False), ("רמת גן, מחוז תל אביב", False),
    ("Champion tower, Sheshet Hayamim RD. Bnei-Brak, Israel", False),
    # no city named: may be in Tel Aviv, kept
    ("Israel", True), ("Tel Aviv District, Israel", True), ("Remote, Israel", True), ("ישראל", True),
    ("Amsterdam, Netherlands; London, United Kingdom; Tel Aviv, Israel", True),
    ("London, UK", False), ("", False),
])
def test_tel_aviv_means_the_city(loc, ok):
    assert passes_location(loc, ["Tel Aviv"]) is ok


def test_several_cities_each_count():
    assert passes_location("Herzliya", ["Tel Aviv", "Herzliya"])
    assert passes_location("Ramat Gan, Israel", ["Tel Aviv", "Rematch Gan"])      # misspelt
    assert not passes_location("Haifa", ["Tel Aviv", "Herzliya"])


@pytest.mark.parametrize("locs, broad", [
    (["Israel"], True), (["Tel Aviv", "Israel"], True), (["Center District"], True), (["Tel Aviv District"], True),
    (["Tel Aviv", "Gush-Dan"], True), (["קריות", "צפון"], True),
    (["Tel Aviv", "New York"], True),            # a place this cannot read: old behaviour
    (["Dimona"], True), (["Kibbutz Mishmar HaEmek"], True), (["Ganei Tikva"], True),   # small places only
])
def test_who_keeps_the_broad_match(locs, broad):
    assert (wanted_cities(locs) is None) is broad


def test_spellings_users_really_typed():
    got = wanted_cities(["Tel Aviv", "PETAH TIQWA", "rosh hayain", "Kryiat ono", "Beni brak", "Natanya",
                         "Givataim", "Rishon lesion", "Herzeliya", "תל אביב", "Remote"])
    assert got == {"tel aviv", "petah tikva", "rosh haayin", "kiryat ono", "bnei brak", "netanya",
                   "givatayim", "rishon lezion", "herzliya"}


def test_hebrew_district_is_not_the_city():
    assert job_cities("רמת גן, מחוז תל אביב") == {"ramat gan"}
    assert job_cities("Herzliya, Tel Aviv District, Israel") == {"herzliya"}


def test_the_rule_is_for_israel_users_only():
    assert passes_location("New York, NY", ["New York"])
    assert not passes_location("Tel Aviv", ["New York"])


@pytest.mark.parametrize("town", ["Dimona", "Ganei Tikva", "Kibbutz Mishmar HaEmek"])
def test_a_small_place_only_user_keeps_all_of_israel(town):
    """Safety net: city-only would leave them with almost no jobs (8 Dec zero picks)."""
    assert passes_location("Tel Aviv-Yafo, Israel", [town])
    assert passes_location("Haifa, Israel", [town])
