"""
Israeli places, in English, for the relevance gate (8 Dec 2026).

Launch week: six new users got 0 picks because their town (Dimona, Ganei
Tikva, Kibbutz Mishmar HaEmek, Yokneam, the Krayot...) was not in the gate's
short list of Israeli places, so every "Tel Aviv, Israel" job failed their
location check. The owner's decision: recognise any Israeli city, town or
region written in English; Hebrew input is turned back in the app with a
request to write it in English.

Matching is on whole words, never substrings: "Lod" must not match "London".
Spellings vary (Herzliya / Herzelia / Hertzelia), so common variants are listed,
and the comparison ignores case, hyphens, apostrophes and dots.
"""
from __future__ import annotations

import re

# Cities, local councils, regional councils and well-known areas. Not every
# kibbutz and moshav - the prefixes below cover those.
PLACES = """
israel
tel aviv; tel aviv yafo; tel aviv jaffa; jaffa; yafo; tlv
jerusalem; west jerusalem
haifa; haifa bay
rishon lezion; rishon le zion; rishon letzion
petah tikva; petach tikva; petah tiqva; petach tikvah
ashdod; ashkelon; netanya; beersheba; beer sheva; beer sheba; be er sheva
holon; bnei brak; bney brak; bene beraq; ramat gan; rehovot; bat yam
herzliya; herzlia; herzelia; hertzelia; herzliyya; herzliya pituach
kfar saba; kfar sava; raanana; ra anana; hod hasharon; ramat hasharon
modiin; modi in; modiin maccabim reut; modiin illit
lod; ramla; ramle; ness ziona; nes ziona; yavne; yavneh; gedera; kiryat ekron
rosh haayin; rosh ha ayin; yehud; yehud monosson; or yehuda; kiryat ono; givatayim; givat shmuel
ganei tikva; ganey tikva; savyon; elad; shoham; airport city
caesarea; hadera; pardes hanna; pardes hana karkur; binyamina; zichron yaakov; zikhron yaakov; or akiva
netivot; sderot; ofakim; dimona; arad; yeruham; mitzpe ramon; eilat; kiryat gat; kiryat malachi; omer; meitar; lehavim
nazareth; nof hagalil; nazareth illit; afula; beit shean; tiberias; safed; tzfat; zefat; karmiel; carmiel; maalot tarshiha
nahariya; akko; acre; kiryat shmona; katzrin; qatzrin; yokneam; yokneam illit; migdal haemek; nesher; tirat carmel
kiryat ata; kiryat bialik; kiryat motzkin; kiryat yam; krayot; kiryat tivon; ramat yishai
umm al fahm; sakhnin; shefaram; shfaram; tamra; tayibe; tira; kafr qasim; rahat; baqa al gharbiyye
beit shemesh; mevaseret zion; mevaseret tzion; maale adumim; ariel; efrat; gush etzion
kfar yona; even yehuda; tel mond; kadima; kadima zoran; tzur yigal; kochav yair
mazkeret batya; beer yaakov; be er yaakov; gan yavne; kiryat shmuel
givat ada; atlit; daliyat al karmel; isfiya
emek hefer; hefer valley; jezreel valley; emek yizrael; emek izrael; mishmar haemek
galilee; upper galilee; lower galilee; western galilee; golan; golan heights
negev; arava; dead sea; jordan valley; sharon; hasharon; shfela; shephelah; gush dan; coastal plain
north israel; northern israel; south israel; southern israel; central israel; center israel
the north; the south; the center; the centre; north district; south district; center district; central district; haifa district; jerusalem district; tel aviv district
matam; tefen; omer industrial park; park hamada
"""

# Prefixes that mark an Israeli community whatever its name.
PREFIXES = ("kibbutz", "kibutz", "moshav", "moshava", "kfar", "kefar", "kiryat", "qiryat",
            "givat", "mitzpe", "neve", "beit", "yishuv")

# Names that are also places abroad (Sharon, MA; Arad, Romania; Acre...). They
# count for a USER's own location (an Israeli user typing "Sharon" means the
# Sharon), but a JOB's location must not pass on them alone.
AMBIGUOUS = {"sharon", "hasharon", "arad", "acre", "omer", "ariel", "golan", "carmel", "the north",
             "the south", "the center", "the centre", "negev", "eilat"}


def _norm(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"['’`\".]", "", text)
    text = re.sub(r"[-_/,()|]+", " ", text)
    return " ".join(text.split())


_NAMES = sorted({_norm(p) for line in PLACES.splitlines() for p in line.split(";") if _norm(p)},
                key=len, reverse=True)
_NAME_RE = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in _NAMES))
_PREFIX_RE = re.compile(r"\b(?:%s) [a-z]" % "|".join(sorted(set(PREFIXES))))


def is_israeli_place(text: str) -> bool:
    """True when `text` names a place in Israel (English, whole words)."""
    t = _norm(text)
    if not t:
        return False
    return bool(_NAME_RE.search(t) or _PREFIX_RE.search(t))


def is_israeli_job_location(text: str) -> bool:
    """For a JOB's location: the same, minus names shared with places abroad."""
    t = _norm(text)
    if not t:
        return False
    if _PREFIX_RE.search(t):
        return True
    return any(m.group(0) not in AMBIGUOUS for m in _NAME_RE.finditer(t))


_HEBREW = re.compile(r"[֐-׿]")


def has_hebrew(text: str) -> bool:
    return bool(_HEBREW.search(text or ""))


# ── City-only locations (owner, 2026-12-17) ──────────────────────────────────
# "If a user says Tel Aviv, for now it should be only this city" (until the
# backlog item on areas lands). A user whose Israeli locations name CITIES gets
# only jobs in those cities; one who wrote the country, a district or a region
# keeps the broad match. A job that names no city ("Israel", "Tel Aviv District",
# "Remote, Israel") is kept: it may be in the user's city.

# Names that are not one city: the country, districts, regions, valleys, parks.
REGIONS = {_norm(p) for p in """
israel; west jerusalem area; haifa bay; krayot; gush etzion; gush dan; coastal plain
emek hefer; hefer valley; jezreel valley; emek yizrael; emek izrael
galilee; upper galilee; lower galilee; western galilee; golan; golan heights
negev; arava; dead sea; jordan valley; sharon; hasharon; shfela; shephelah
north israel; northern israel; south israel; southern israel; central israel; center israel
the north; the south; the center; the centre; north district; south district; center district; central district
haifa district; jerusalem district; tel aviv district; matam; tefen; omer industrial park; park hamada
""".replace("\n", ";").split(";") if _norm(p)}

# Spellings of one city -> one name.
_SAME_CITY = [
    "tel aviv; tel aviv yafo; tel aviv jaffa; jaffa; yafo; tlv; telaviv",
    "jerusalem; west jerusalem",
    "rishon lezion; rishon le zion; rishon letzion",
    "petah tikva; petach tikva; petah tiqva; petach tikvah",
    "beersheba; beer sheva; beer sheba; be er sheva",
    "bnei brak; bney brak; bene beraq",
    "herzliya; herzlia; herzelia; hertzelia; herzliyya; herzliya pituach",
    "kfar saba; kfar sava", "raanana; ra anana", "modiin; modi in; modiin maccabim reut",
    "ness ziona; nes ziona", "yavne; yavneh", "rosh haayin; rosh ha ayin", "yehud; yehud monosson",
    "ramla; ramle", "zichron yaakov; zikhron yaakov", "pardes hanna; pardes hana karkur",
    "nazareth illit; nof hagalil", "safed; tzfat; zefat", "karmiel; carmiel", "akko; acre",
    "yokneam; yokneam illit", "shefaram; shfaram", "mevaseret zion; mevaseret tzion",
    "beer yaakov; be er yaakov", "kadima; kadima zoran", "katzrin; qatzrin",
]
_CANON = {}
for _line in _SAME_CITY:
    _names = [_norm(x) for x in _line.split(";") if _norm(x)]
    for _n in _names:
        _CANON[_n] = _names[0]

# Hebrew names of the cities jobs are most often posted in (job boards in Hebrew).
_HEBREW_CITIES = {
    "תל אביב": "tel aviv", "תל-אביב": "tel aviv", "יפו": "tel aviv", "רמת גן": "ramat gan",
    "פתח תקווה": "petah tikva", "פתח תקוה": "petah tikva", "הרצליה": "herzliya", "חולון": "holon",
    "בני ברק": "bnei brak", "גבעתיים": "givatayim", "ראשון לציון": "rishon lezion", "חיפה": "haifa",
    "ירושלים": "jerusalem", "נתניה": "netanya", "רעננה": "raanana", "כפר סבא": "kfar saba",
    "הוד השרון": "hod hasharon", "בת ים": "bat yam", "רחובות": "rehovot", "באר שבע": "beersheba",
    "ראש העין": "rosh haayin", "יקנעם": "yokneam", "אשדוד": "ashdod", "נס ציונה": "ness ziona",
    "מודיעין": "modiin", "רמת השרון": "ramat hasharon", "אור יהודה": "or yehuda", "קריית אונו": "kiryat ono",
}


def _cities_in(text: str, *, job: bool) -> tuple:
    """(cities, broad) named in `text`: canonical city names, and whether it also names
    the country/a region. For a job, names shared with places abroad do not count."""
    cities, broad = set(), False
    raw = text or ""
    # "מחוז תל אביב" is the Tel Aviv DISTRICT (Ramat Gan, Bnei Brak...), not the city.
    raw, n_district = re.subn(r"מחוז\s+[^,;|()]*", " ", raw)
    if n_district:
        broad = True
    for heb, canon in _HEBREW_CITIES.items():
        if heb in raw:
            cities.add(canon)
    if "ישראל" in raw:
        broad = True
    t = _norm(raw)
    for m in _NAME_RE.finditer(t):
        name = m.group(0)
        if job and name in AMBIGUOUS:
            continue
        if name in REGIONS:
            broad = True
        else:
            cities.add(_CANON.get(name, name))
    return cities, broad


# Cities with a real job market. A user who names at least one gets city-only;
# one who names only smaller places keeps the broad match (see wanted_cities).
JOB_CITIES = {
    "tel aviv", "jerusalem", "haifa", "herzliya", "ramat gan", "petah tikva", "rishon lezion",
    "netanya", "raanana", "kfar saba", "hod hasharon", "ramat hasharon", "rehovot", "ness ziona",
    "modiin", "holon", "bat yam", "bnei brak", "givatayim", "givat shmuel", "or yehuda", "yehud",
    "kiryat ono", "rosh haayin", "airport city", "shoham", "lod", "ramla", "ashdod", "ashkelon",
    "beersheba", "yokneam", "caesarea", "hadera", "kfar yona",
}

# Words that say how, not where ("Remote", "Flexible to relocate"): not a place.
_NOT_A_PLACE = {"remote", "fully", "global", "anywhere", "flexible", "to", "relocate", "relocation",
                "freelance", "wfh", "hybrid", "work", "from", "home", "open", "any", "worldwide"}
# Short forms people type for a city.
_SHORT = {"rishon": "rishon lezion", "airport": "airport city", "petah": "petah tikva", "tlv": "tel aviv"}
_CITY_NAMES = [n for n in _NAMES if n not in REGIONS and len(n) > 3]


def _fuzzy_city(norm_text: str) -> str:
    """A misspelt Israeli city (PETAH TIQWA, Rematch Gan, Natanya, Beer asheva...) ->
    its canonical name, or ''. Checked on the real entries of 205 users, 17 Dec 2026."""
    if norm_text in _SHORT:
        return _SHORT[norm_text]
    try:
        from rapidfuzz import process, fuzz
    except ImportError:                      # no fuzzy matching: the exact names still work
        return ""
    m = process.extractOne(norm_text, _CITY_NAMES, scorer=fuzz.ratio, score_cutoff=78)
    return _CANON.get(m[0], m[0]) if m else ""


def wanted_cities(user_locations) -> "set | None":
    """The Israeli cities a user asked for, or None for the broad match (any place in
    Israel, as before 17 Dec 2026): when an entry is the country, a district or a region,
    or a place this module cannot read - better the old behaviour than silently
    dropping a city the user asked for."""
    out = set()
    for ul in user_locations or []:
        text = ul or ""
        norm = _norm(text)
        if not norm:
            continue
        if set(norm.split()) <= _NOT_A_PLACE:
            continue                         # "Remote", "Flexible to relocate"
        cities, broad = _cities_in(text, job=False)
        if cities:
            out |= cities                    # "Tel Aviv", "Kfar Saba, Israel"
            continue
        if broad or has_hebrew(text):
            return None                      # "Israel", "Center District", "קריות"
        guess = _fuzzy_city(norm)
        if guess:
            out.add(guess)
            continue
        return None                          # an unknown place (or one abroad)
    if out and not (out & JOB_CITIES):
        # Only small places (Dimona, Ganei Tikva, Kibbutz Mishmar HaEmek): city-only
        # would leave them with almost no jobs - the zero-picks problem of 8 Dec. On
        # 17 Dec it would have cut 17 of 19, 20 of 24 and 11 of 15 of those users' jobs.
        return None
    return out or None


def job_cities(location: str) -> set:
    """The Israeli cities a job's location names (empty when it names none)."""
    return _cities_in(location, job=True)[0]
