"""Neighbourhood → municipality gazetteer for Skopje.

Sellers often pick the wrong district in the form (a flat in Ченто filed under
"Скопје Центар"), which wrecks "below market" comparisons. When the title
names a neighbourhood, that wins.
"""
from __future__ import annotations

import re

from .text import KeywordSet, norm

SKOPJE = "Скопје"
CENTAR = "Скопје Центар"

# municipality (as Reklama5 names it) → neighbourhood words (Cyrillic + Latin, normalised at load)
NEIGHBOURHOODS = {
    # (not the bare word "центар": "10 min do centar" says nothing about the district)
    "Скопје Центар": ["дебар маало", "debar maalo", "буњаковец", "bunjakovec", "кеј", "kej", "капиштец", "kapistec",
                      "плоштад", "plostad", "стара железничка", "stara zeleznicka", "строг центар", "strog centar"],
    "Карпош": ["карпош", "karpos", "тафталиџе", "taftalidze", "влае", "vlae", "пржино", "przino", "злокуќани",
               "zlokukani", "козле", "kozle", "нерези", "nerezi", "буковиќ", "bukovik", "западен булевар"],
    "Аеродром": ["аеродром", "aerodrom", "мичурин", "micurin", "лисиче", "lisice", "ново лисиче", "jane sandanski",
                 "јане сандански"],
    "Кисела Вода": ["кисела вода", "kisela voda", "рампа", "rampa", "расадник", "rasadnik", "пинтија", "pintija",
                    "усје", "usje", "драчево", "dracevo", "припор", "pripor", "тефериче", "teferic"],
    "Гази Баба": ["гази баба", "gazi baba", "ченто", "cento", "автокоманда", "avtokomanda", "хиподром", "hipodrom",
                  "маџари", "madzari", "топанско поле", "topansko pole", "сингелиќ", "singelik", "железара", "zelezara",
                  "стајковци", "stajkovci", "идризово", "idrizovo", "јурумлери", "jurumleri", "трубарево", "trubarevo"],
    "Чаир": ["чаир", "cair", "топаана", "topaana", "бит пазар", "bit pazar"],
    "Бутел": ["бутел", "butel", "радишани", "radisani"],
    "Ѓорче Петров": ["ѓорче петров", "gorce petrov", "хром", "hrom", "кучково", "kuckovo", "волково", "volkovo",
                     "никиштане"],
    "Сарај": ["сарај", "saraj"],
    "Шуто Оризари": ["шуто оризари", "suto orizari", "шутка", "sutka"],
    # Outside the city proper — compare separately, never with Centar.
    "Илинден": ["илинден", "ilinden"],
    "Петровец": ["петровец", "petrovec"],
    "Сопиште": ["сопиште", "sopiste", "соње", "sonje"],
    "Студеничани": ["студеничани", "studenicani"],
    "Арачиново": ["арачиново", "aracinovo"],
    "Зелениково": ["зелениково", "zelenikovo"],
    "Чучер Сандево": ["чучер", "cucer", "бањане", "banjane"],
}
_SETS = {d: KeywordSet(words, whole_word=True) for d, words in NEIGHBOURHOODS.items()}
# Words that show an ad really is central (otherwise "Центар" is often the form default).
CENTRAL_HINTS = KeywordSet(NEIGHBOURHOODS[CENTAR] + ["во центар", "vo centar", "градски парк", "gradski park",
                                                      "универзална сала", "мала станица", "mala stanica"])
# Other towns / resorts: a "Skopje" ad naming one of these is filed in the wrong city.
_OTHER_PLACES = KeywordSet(["охрид", "ohrid", "струга", "struga", "маврово", "mavrovo", "битола", "bitola",
                            "куманово", "kumanovo", "тетово", "tetovo", "прилеп", "prilep", "велес", "veles",
                            "штип", "stip", "струмица", "strumica", "гевгелија", "gevgelija", "дојран", "dojran",
                            "крушево", "krusevo", "берово", "berovo", "попова шапка", "popova sapka", "кичево",
                            "kicevo", "гостивар", "gostivar", "кавадарци", "kavadarci", "кочани", "kocani"],
                           whole_word=True)


def infer_district(title: str | None, city: str | None) -> str | None:
    """The Skopje municipality named in the title, if exactly one is named."""
    if city != SKOPJE or not title:
        return None
    t = norm(title)
    hits = {d for d, ks in _SETS.items() if ks.any(t)}
    return hits.pop() if len(hits) == 1 else None


def other_town(listing: dict) -> bool:
    """A Skopje ad whose title names another town (filed in the wrong city)."""
    return listing.get("city") == SKOPJE and _OTHER_PLACES.any(norm(listing.get("title")))


# Town centres (lat, lng) for the GPS sanity check.
CITY_CENTRES = {
    "Скопје": (41.9961, 21.4317), "Битола": (41.0297, 21.3292), "Куманово": (42.1322, 21.7144), "Прилеп": (41.3464, 21.5542),
    "Тетово": (42.0106, 20.9714), "Велес": (41.7156, 21.7756), "Штип": (41.7362, 22.1958), "Охрид": (41.1172, 20.8016),
    "Гостивар": (41.7964, 20.9083), "Струмица": (41.4375, 22.6431), "Кавадарци": (41.4331, 22.0119), "Кочани": (41.9164, 22.4125),
    "Кичево": (41.5128, 20.9631), "Струга": (41.1778, 20.6783), "Радовиш": (41.6383, 22.4647), "Гевгелија": (41.1392, 22.5025),
    "Дебар": (41.5250, 20.5272), "Крива Паланка": (42.2019, 22.3319), "Свети Николе": (41.8653, 21.9428), "Неготино": (41.4836, 22.0906),
    "Делчево": (41.9661, 22.7747), "Виница": (41.8828, 22.5092), "Ресен": (41.0894, 21.0122), "Пробиштип": (42.0031, 22.1783),
    "Берово": (41.7072, 22.8567), "Кратово": (42.0789, 22.1811), "Крушево": (41.3697, 21.2483), "Македонски Брод": (41.5136, 21.2153),
    "Валандово": (41.3172, 22.5614), "Демир Хисар": (41.2211, 21.2031),
}


# ---------------------------------------------------------------- curated gazetteer
# Weekend settlements, mountain / lake villages and town quarters the free geocoder can't
# find (Голиево, Нерези in Skopje, Мал Париз, Пониква) or gets wrong (Козјак → a village
# near Resen; Матка → the hill village, not the canyon). A hit here beats the geocoder.
#
# kind: village / settlement (weekend settlement) / quarter (part of a town) / resort /
#       high_town (small mountain town: "in town" is a fair altitude) → altitude "~" + drive times;
#       region (a lake, a mountain, a valley) → rough drive times only, NO altitude.
# cities: filed towns where a bare mention counts (None = anywhere — a unique name).
# Coordinates: GeoNames via the Open-Meteo geocoder where it knows the place ("g"), else
# public maps / the ads' own pins ("m"); elevation: Open-Meteo elevation API at that point.
GAZETTEER = [
    # name,              variants (any script; matched as whole words),             lat,      lng,  elev, kind,        cities
    # Skopje — Skopska Crna Gora (Čučer-Sandevo)
    ("Голиево", ["golievo"], 42.1200, 21.4070, 705, "settlement", None),   # m: in КО Мирковци (ads), above Mirkovci; ±2 km
    ("Кучевиште", ["kuceviste", "kucevishte"], 42.0995, 21.3690, 680, "village", None),  # m
    ("Скопска Црна Гора", ["skopska crna gora", "crna gora skopska"], 42.1300, 21.4200, None, "region", ("Скопје",)),
    # Skopje — Vodno and Nerezi (the geocoder only knows the "Водно" quarter at the foot, 278 m)
    ("Средно Водно", ["sredno vodno"], 41.9767, 21.4006, 578, "resort", ("Скопје",)),                        # m
    ("Долно Водно", ["dolno vodno"], 41.9850, 21.4080, 359, "quarter", ("Скопје",)),                         # m
    ("Горно Нерези", ["gorno nerezi", "nerezi gore", "gorni nerezi"], 41.97889, 21.37333, 571, "village", ("Скопје",)),  # g
    ("Долно Нерези", ["dolno nerezi"], 41.9960, 21.3850, 271, "quarter", ("Скопје",)),                       # m
    ("Нерези", ["nerezi", "sredno nerezi"], 41.9900, 21.3790, 358, "village", ("Скопје",)),                  # m: Средно Нерези
    ("Јаболци", ["jabolci", "jabolce"], 41.89527, 21.33113, 700, "settlement", None),                         # g
    ("Матка", ["matka", "dolna matka", "kanjon matka"], 41.96616, 21.30372, 323, "settlement", ("Скопје",)),  # g: Долна Матка
    # Kozjak lake (Skopje / Makedonski Brod side) — not Kozjak village near Resen or the peaks
    ("Близанско", ["blizansko"], 41.75966, 21.16104, 482, "settlement", None),                               # g
    ("Здуње", ["zdunje"], 41.81145, 21.16032, 464, "village", ("Скопје", "Македонски Брод", "Кичево")),      # g
    ("Козјак (езеро)", ["kozjak", "ezero kozjak", "kozjak ezero"], 41.7850, 21.1600, None, "region",
     ("Скопје", "Македонски Брод", "Кичево")),
    # Mavrovo / Šar
    ("Маврово", ["mavrovo"], 41.66422, 20.73336, 1235, "resort", None),     # g (a named village beside it wins)
    ("Леуново", ["leunovo", "leuonovo"], 41.69500, 20.79778, 1242, "village", None),                         # g
    ("Никифорово", ["nikiforovo"], 41.67636, 20.77521, 1250, "village", None),                               # g
    ("Попова Шапка", ["popova sapka", "popova shapka"], 42.01318, 20.88870, 1756, "resort", None),           # g
    # Pelister (Bitola side) and Brajčino (Prespa side)
    ("Нижеполе", ["nizepole", "nize pole", "nizopole", "nizo pole", "nizepolje"], 41.01057, 21.24548, 1044, "village", None),  # g
    ("Магарево", ["magarevo"], 41.04215, 21.23612, 1065, "village", None),                                   # g
    ("Трново", ["trnovo"], 41.04398, 21.24828, 962, "village", ("Битола",)),                                 # g
    ("Дихово", ["dihovo"], 41.03028, 21.26389, 844, "village", ("Битола",)),                                 # g
    ("Брајчино", ["brajcino"], 40.90639, 21.15917, 1008, "village", None),                                   # g
    ("Пелистер", ["pelister"], 41.0300, 21.2400, None, "region", ("Битола", "Ресен")),
    # Prespa shore
    ("Стење", ["stenje"], 40.94134, 20.90847, 853, "village", ("Ресен", "Охрид", "Битола", "Скопје")),       # g
    ("Отешево", ["otesevo", "otesovo"], 40.98965, 20.91518, 913, "village", None),                           # g
    ("Претор", ["pretor"], 40.97972, 21.06167, 897, "village", None),                                        # g
    ("Крани", ["krani"], 40.93934, 21.10911, 965, "village", ("Ресен", "Битола")),                           # g
    ("Асамати", ["asamati"], 40.98451, 21.05132, 861, "village", None),                                      # g
    ("Покрвеник", ["pokrvenik"], 41.0166, 20.9560, 857, "village", None),                                    # m: an ad's own pin
    ("Преспа", ["prespa", "prespansko ezero"], 40.9800, 21.0300, None, "region", None),
    # Ohrid — Galičica side
    ("Велестово", ["velestovo"], 41.08361, 20.82778, 1058, "village", None),                                 # g
    ("Елшани", ["elsani", "elshani"], 41.02699, 20.81592, 891, "village", None),                             # g
    ("Пештани", ["pestani", "peshtani"], 41.01697, 20.81014, 695, "village", None),                          # g
    ("Трпејца", ["trpejca", "trpeica"], 40.95968, 20.78098, 751, "village", None),                           # g
    ("Љубаништа", ["ljubanista", "lubanista", "ljubaniste"], 40.91792, 20.77163, 778, "village", None),     # g
    ("Лагадин", ["lagadin"], 41.0438, 20.8042, 698, "settlement", ("Охрид",)),                               # m
    # East and centre: Maleševo, Osogovo, Kruševo
    ("Берово", ["berovo"], 41.7072, 22.8567, 847, "high_town", None),
    ("Пехчево", ["pehcevo"], 41.7625, 22.8898, 1009, "high_town", None),
    ("Малешево", ["malesevo", "malesevija"], 41.7300, 22.8700, None, "region", None),
    ("Пониква", ["ponikva"], 42.0500, 22.3250, 1583, "resort", None),                                        # m: ski centre
    ("Крушево", ["krusevo"], 41.3697, 21.2483, 1232, "high_town", None),
    # Town quarters
    ("Мал Париз", ["mal pariz"], 41.0311, 21.3559, 589, "quarter", ("Битола",)),                             # m: ul. Dame Gruev
]
POINT_KINDS = {"village", "settlement", "quarter", "resort", "high_town"}


class Place(tuple):
    """(lat, lng, elevation, name) like a geocoder hit, plus .kind / .cities."""
    kind: str = "village"
    cities: tuple | None = None


def _place(row) -> Place:
    name, _, la, lo, el, kind, cities = row
    p = Place((la, lo, el, name))
    p.kind, p.cities = kind, cities
    return p


_GAZ_BY_WORD = {norm(v).strip(): _place(row) for row in GAZETTEER for v in [row[0], *row[1]]}
# Longest names first, so "Горно Нерези" wins over "Нерези" and "Средно Водно" over nothing.
_GAZ_RE = re.compile(r"(?<![a-z0-9])(" + "|".join(sorted(map(re.escape, _GAZ_BY_WORD), key=len, reverse=True))
                     + r")(?![a-z0-9])")


def gazetteer(name: str | None) -> Place | None:
    """The curated place for an exact name ('Nerezi', 'Голиево'), else None."""
    return _GAZ_BY_WORD.get(norm(name).strip()) if name else None


# Words right before a place that say the property is there ("во Пештани", "с. Трново", "К.О. Нерези",
# "кај Матка", "4 km пред Отешево") — not an SEO list ("Gjorce, Hrom, Vlae, nerezi, Taftalidze").
_AT = set("""vo na s selo seloto naselba naselbata nas ko o kaj zona pred do blizina blizu pokraj atar atarot nad pod
             kon okolina mesnost lokalitet lokacija vikend kp""".split())


def gazetteer_hits(text: str | None, city: str | None = None, marked: bool = False) -> list[Place]:
    """Curated places named in a text, in text order; a bare name that is ambiguous
    ('Trnovo', 'Kozjak', 'Nerezi') counts only for the towns listed with it. marked=True:
    only names with a location word just before them."""
    t = norm(text)
    out = []
    for m in _GAZ_RE.finditer(t):
        p = _GAZ_BY_WORD[m.group(1)]
        if marked and not _AT & set(t[max(0, m.start() - 25):m.start()].replace(".", " ").split()[-3:]):
            continue
        if (p.cities is None or city is None or city in p.cities) and p not in out:
            out.append(p)
    # "Nerezi / Gorno Nerezi": the more specific name wins.
    return [p for p in out if not any(q is not p and f" {norm(p[3]).strip()} " in f" {norm(q[3]).strip()} " for q in out)]


def _km(a, b, c, d) -> float:
    import math
    p1, p2 = math.radians(a), math.radians(c)
    x = math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(math.radians(d - b))
    return 6371 * math.acos(max(-1.0, min(1.0, x)))


def refile_by_gps(listing: dict, max_km: float = 40) -> bool:
    """If the ad's pin is far from the filed town, re-file it under the nearest
    town (within 25 km) or mark the town unknown. Returns True when changed."""
    lat = listing.get("lat") or listing.get("approx_lat")
    lng = listing.get("lng") or listing.get("approx_lng")
    city = listing.get("city")
    if not (lat and lng) or city not in CITY_CENTRES:
        return False
    if _km(lat, lng, *CITY_CENTRES[city]) <= max_km:
        return False
    nearest = min(CITY_CENTRES, key=lambda c: _km(lat, lng, *CITY_CENTRES[c]))
    listing["city_form"] = city
    listing["city"] = nearest if _km(lat, lng, *CITY_CENTRES[nearest]) <= 25 else None
    listing["district"] = None
    return True


def fix_districts(listings: list[dict]) -> int:
    """Override seller-picked districts the title contradicts; returns how many changed."""
    changed = 0
    for l in listings:
        d = infer_district(l.get("title"), l.get("city"))
        if d and d != l.get("district"):
            l["district_form"] = l.get("district")
            l["district"] = d
            changed += 1
    return changed


def centar_unconfirmed(listing: dict) -> bool:
    """Filed under Centar but nothing in the ad says central — likely the form default."""
    if listing.get("district") != CENTAR:
        return False
    text = norm(" ".join(filter(None, [listing.get("title"), listing.get("description"), listing.get("address")])))
    return not CENTRAL_HINTS.any(text)
