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
