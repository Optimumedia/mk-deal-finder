"""Location, altitude and distance honesty (scraper/geo.py, scraper/maps.py). No network, temp DBs only."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scraper import geo, maps
from scraper.db import DB

CFG = {"geo": {"enabled": True, "max_lookups_per_run": 50, "place_vs_city_km": 40},
       "land": {"mountain_keywords": ["маврово", "mavrovo"]}, "scraper": {"stale_after_days": 10}}


def levels(listing):
    return geo.ranked_candidates({"extra": {}} | listing)


class CandidateTests(unittest.TestCase):
    def test_village_named_in_description(self):
        c = levels({"title": "Se prodavaat plac i Nivi", "city": "Велес",
                    "description": "SE PRODAVAAT NIVI I SUMI VO S. NEZILOVO (VELESKO)"})
        self.assertEqual(c[0], ("Незилово", "village"))
        self.assertEqual(c[-1], ("Велес", "city"))

    def test_two_word_villages(self):
        self.assertEqual(levels({"title": "Продавам две ниви во Долно Оризари - Битола", "city": "Битола"})[0],
                         ("Долно Оризари", "village"))
        self.assertEqual(levels({"title": "Dve parceli vo Nov Dojran", "city": "Гевгелија"})[0],
                         ("Нов Дојран", "village"))

    def test_weekend_settlement_and_all_title_markers(self):
        c = levels({"title": "Prodavam Plac Vikend Naselba Golievo Skopska Crna Gora", "city": "Скопје",
                    "district": "Чучер Сандево"})
        self.assertEqual(c[0], ("Голиево", "village"))
        # Not just the first "vo …": "vo okolina" is skipped, "na lisolaj" is found.
        self.assertEqual(levels({"title": "Se prodava niva vo okolina na lisolaj", "city": "Битола"})[0][0], "Лисолај")

    def test_towns_districts_and_noise_are_not_villages(self):
        c = dict(levels({"title": "Атрактивна нива веднаш до автопат Велес-Скопје", "city": "Скопје",
                         "district": "Ѓорче Петров"}))
        self.assertEqual(c["Велес"], "town")
        self.assertEqual(c["Ѓорче Петров"], "area")
        c = dict(levels({"title": "Se prodava plac vo Gorce Petrov na glavna ulica", "city": "Скопје",
                         "district": "Ѓорче Петров"}))
        self.assertNotIn("Петров", c)                   # never "Petrovec"
        self.assertNotIn("Главна", c)
        self.assertEqual(levels({"title": "Plac vo Centar", "city": "Скопје", "district": "Скопје Центар"})[0],
                         ("Центар", "area"))
        c = dict(levels({"title": "SE PRODAVAAT DVA PLACEVI VO OPSTINA ILINDEN AJVATOVCI", "city": "Скопје"}))
        self.assertEqual((c["Илинден"], c["Ајватовци"]), ("area", "village"))

    def test_same_name(self):
        self.assertTrue(geo._same_name("Мрзенци", "Mrzenci"))
        self.assertTrue(geo._same_name("Мирковци", "Mirkovce"))
        self.assertTrue(geo._same_name("Волково", "Vuči Dol"))        # geocoder's name for it
        self.assertFalse(geo._same_name("Долно", "Долно Соње"))
        self.assertFalse(geo._same_name("Петров", "Петровец"))


class GeoDBTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "t.db")
        self.g = geo.Geo(self.db, delay=0)

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def add(self, i, title, city="Скопје", district=None, desc="", **kw):
        now = datetime.now(timezone.utc).isoformat()
        cols = {"id": f"t:{i}", "source": "t", "source_id": str(i), "url": "u", "kind": "land", "deal": "sale",
                "title": title, "description": desc, "city": city, "district": district, "abroad": 0,
                "first_seen": now, "last_seen": now} | kw
        self.db.conn.execute(f"INSERT INTO listings ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                             list(cols.values()))

    def row(self, i):
        return self.db.conn.execute("SELECT * FROM listings WHERE id=?", (f"t:{i}",)).fetchone()


class NearestNamesakeTests(GeoDBTest):
    def test_namesake_nearest_the_ads_town_wins(self):
        two = {"results": [{"name": "Волково", "feature_code": "PPL", "elevation": 776, "latitude": 41.30, "longitude": 21.57},
                           {"name": "Vuči Dol", "feature_code": "PPL", "elevation": 286, "latitude": 42.045,
                            "longitude": 21.346}]}
        self.g._get = lambda url, params: two
        self.assertEqual(self.g.place("Волково", near=(41.9961, 21.4317))[2], 286)
        self.assertEqual(self.g.place("Волково", near=(41.3464, 21.5542))[2], 776)     # Prilep's Volkovo
        self.assertIs(geo.Geo(self.db).place("Нешто", fetch=False), geo._MISSING)

    def test_far_old_answer_is_looked_up_again_once(self):
        self.db.conn.execute("INSERT INTO geo_cache VALUES ('place:рибарци', 41.02, 21.47, 577, 'Ribarci', 'x')")
        calls = []

        def answer(url, params):
            calls.append(params["name"])
            return {"results": [{"name": "Ribarci", "feature_code": "PPL", "elevation": 577, "latitude": 41.02, "longitude": 21.47},
                                {"name": "Ribarci", "feature_code": "PPL", "elevation": 146, "latitude": 41.509,
                                 "longitude": 21.962}]}
        self.g._get = answer
        kavadarci = (41.4331, 22.0119)
        self.assertEqual(self.g.place("Рибарци", near=kavadarci)[2], 146)
        self.assertEqual(self.g.place("Рибарци", near=kavadarci)[2], 146)
        self.assertEqual(len(calls), 1)


class EnrichHonestyTests(GeoDBTest):
    def run_enrich(self, answers):
        geo_get = lambda self_, url, params: answers.get(params.get("name"), {"results": []})
        orig_get, orig_routes = geo.Geo._get, geo.routes
        geo.Geo._get, geo.routes = geo_get, lambda db, cfg, g=None: 0
        try:
            geo.enrich(self.db, CFG)
        finally:
            geo.Geo._get, geo.routes = orig_get, orig_routes

    def test_city_fallback_claims_no_altitude_and_no_drive_time(self):
        self.add(1, "Prodavam Plac Vikend Naselba Ljubotenski Livadi")      # not in the geocoder, nor curated
        self.add(2, "Plac vo Patishka Reka", district="Сопиште")
        self.add(3, "Prodavam plac", district="Сопиште")
        sk = {"results": [{"name": "Скопје", "feature_code": "PPLC", "elevation": 247, "latitude": 41.996, "longitude": 21.431}]}
        pr = {"results": [{"name": "Патишка Река", "feature_code": "PPL", "elevation": 957, "latitude": 41.85, "longitude": 21.27}]}
        so = {"results": [{"name": "Сопиште", "feature_code": "PPLA", "elevation": 333, "latitude": 41.95, "longitude": 21.43}]}
        self.run_enrich({"Скопје": sk, "Патишка Река": pr, "Сопиште": so})
        r = self.row(1)
        self.assertEqual((r["elevation"], r["elevation_src"], r["approx_lat"]), (None, "city:Скопје", None))
        r = self.row(2)
        self.assertEqual((r["elevation"], r["elevation_src"]), (957, "place:Патишка Река"))
        r = self.row(3)                                  # municipality only: rough distance, no altitude
        self.assertEqual((r["elevation"], r["elevation_src"], r["approx_lat"]), (None, "area:Сопиште", 41.95))

    def test_lost_pin_altitude_is_forgotten(self):
        self.add(1, "Плац", city="Охрид", elevation=700, elevation_src="gps", skopje_min=170)
        self.add(2, "Плац", city="Охрид", lat=41.1, lng=20.8, elevation=720, elevation_src="gps")
        self.assertEqual(geo.forget_lost_pins(self.db), 1)
        self.assertEqual((self.row(1)["elevation"], self.row(1)["skopje_min"]), (None, None))
        self.assertEqual(self.row(2)["elevation"], 720)

    def test_old_fallbacks_are_redone_once(self):
        self.add(1, "Plac", elevation=247, elevation_src="place:Скопје", approx_lat=41.99, approx_lng=21.43, skopje_min=0)
        self.assertEqual(geo.reset_fallbacks_once(self.db), 1)
        self.assertIsNone(self.row(1)["skopje_min"])
        self.add(2, "Plac", elevation=247, elevation_src="place:Скопје")
        self.assertEqual(geo.reset_fallbacks_once(self.db), 0)


class GazetteerTests(GeoDBTest):
    """Curated places (scraper/places.py GAZETTEER) beat the free geocoder."""

    def run_enrich(self, answers=None):
        answers = answers or {}
        calls = []
        orig_get, orig_routes = geo.Geo._get, geo.routes
        geo.Geo._get = lambda self_, url, params: calls.append(params) or answers.get(params.get("name"), {"results": []})
        geo.routes = lambda db, cfg, g=None: 0
        try:
            geo.enrich(self.db, CFG)
        finally:
            geo.Geo._get, geo.routes = orig_get, orig_routes
        return calls

    def test_known_problem_places_get_a_village_location(self):
        self.add(1, "Prodavam Plac 590 m2 Vikend Naselba Golievo Skopska Crna Gora", district="Чучер Сандево")
        self.add(2, "Се продава Земјиште/Плац во Нерези", district="Карпош")
        self.add(3, "СЕ ПРОДАВА ПЛАЦ ВО МАЛ ПАРИЗ", city="Битола")
        self.add(4, "Vikendica na Ponikva", city="Кочани", kind="weekend_house")
        self.add(5, "NEREZI gore plac za kuka ili vikendica", district="Карпош")
        self.run_enrich()
        got = {i: (self.row(i)["elevation_src"], self.row(i)["elevation"]) for i in range(1, 6)}
        self.assertEqual(got[1], ("place:Голиево", 705))
        self.assertEqual(got[2], ("place:Нерези", 358))           # not "area:Карпош"
        self.assertEqual(got[3], ("place:Мал Париз", 589))        # not Pariz village near Resen
        self.assertEqual(got[4], ("place:Пониква", 1583))         # not Kočani's 350 m
        self.assertEqual(got[5][0], "place:Горно Нерези")

    def test_ambiguous_names_only_count_in_their_towns(self):
        # Struga has its own Nerezi; Kozjak is also a village near Resen and in Karbinci.
        self.assertIsNone(geo.curated({"title": "Plac Niva vo Nerezi", "city": "Струга"}, 40))
        self.assertIsNone(geo.curated({"title": "Kuka vo Kozjak", "city": "Карбинци"}, 40))
        self.assertEqual(geo.curated({"title": "Vila na Kozjak na samo ezero", "city": "Скопје"}, 40)[:2][0], "area")
        self.assertIsNone(geo.curated({"title": "PLAC VO OHRID 4 NASELBA TRNOVO", "city": "Охрид"}, 40))

    def test_description_mentions_need_a_location_word_and_to_be_near(self):
        seo = {"title": "Prodavam kukja vo Hrom", "city": "Скопје",
               "description": "Za polesno prebaruvanje: Gjorce, Hrom, Vlae, nerezi, Taftalidze"}
        self.assertIsNone(geo.curated(seo, 40))
        ko = {"title": "Se prodava plac 271m2", "city": "Скопје", "description": "K. O. Nerezi k. p. 1982/2"}
        self.assertEqual(geo.curated(ko, 40)[1][3], "Нерези")
        far = {"title": "Kuka so dvor", "city": "Скопје", "description": "na 1 cas vo Mavrovo"}
        self.assertIsNone(geo.curated(far, 40))                   # Mavrovo is 70 km from Skopje

    def test_the_more_specific_name_and_the_village_win(self):
        self.assertEqual(geo.curated({"title": "Plac vo Nerezi / Gorno Nerezi", "city": "Скопје"}, 40)[1][3], "Горно Нерези")
        self.assertEqual(geo.curated({"title": "Plac 752m2 Mavrovo Leunovo", "city": "Гостивар"}, 40)[1][3], "Леуново")

    def test_filed_mountain_town_alone_claims_no_altitude(self):
        self.add(1, "Obrabotlivi zemjodelski povrsini", city="Берово")        # anywhere in the municipality
        self.add(2, "НИВА ВО БЕРОВО", city="Берово")
        self.run_enrich()
        self.assertEqual(self.row(1)["elevation_src"], "city:Берово")
        self.assertEqual((self.row(2)["elevation_src"], self.row(2)["elevation"]), ("place:Берово", 847))

    def test_region_gives_drive_times_but_no_altitude(self):
        self.add(1, "СЕ ПРОДАВА ГРАДЕЖНА ПАРЦЕЛА НА ПРЕСПАНСКО ЕЗЕРО", city="Битола")
        self.run_enrich()
        r = self.row(1)
        self.assertEqual((r["elevation"], r["elevation_src"]), (None, "area:Преспа"))
        self.assertIsNotNone(r["approx_lat"])

    def test_town_default_pin_gives_way_to_the_named_village(self):
        # Bitola's default pin (625 m, town centre) on a Nižepole plot; a real pin in Trnovo stays.
        self.add(1, "Se prodava zemjiste vo Nizepole 2200m2", city="Битола", lat=41.03173, lng=21.32936)
        self.add(2, "Plac vo Trnovo", city="Битола", lat=41.04275, lng=21.24724)
        self.add(3, "ATRAKTIVEN PLAC NA PONIKVA", city="Кочани", lat=41.92433, lng=22.40496)
        orig = geo.Geo.points
        geo.Geo.points = lambda self_, coords: [970.0] * len(coords)
        try:
            self.run_enrich()
        finally:
            geo.Geo.points = orig
        r = self.row(1)
        self.assertEqual((r["lat"], r["elevation_src"], r["elevation"]), (None, "place:Нижеполе", 1044))
        self.assertEqual((self.row(2)["elevation_src"], self.row(2)["elevation"]), ("gps", 970))
        self.assertEqual(self.row(3)["elevation_src"], "place:Пониква")

    def test_old_locations_are_redone_once_per_gazetteer_version(self):
        self.add(1, "PLAC GOLIEVO CUCER SANDEVO", elevation_src="area:Чучер", approx_lat=42.1, approx_lng=21.4)
        self.add(2, "Plac vo Velestovo", city="Охрид", elevation=1060, elevation_src="place:Велестово")
        self.add(3, "Plac vo Patishka Reka", elevation=957, elevation_src="place:Патишка Река")
        self.assertEqual(geo.reset_for_gazetteer(self.db, CFG), 1)
        self.assertIsNone(self.row(1)["elevation_src"])
        self.assertEqual(self.row(2)["elevation_src"], "place:Велестово")    # already right: untouched
        self.assertEqual(geo.reset_for_gazetteer(self.db, CFG), 0)


class MapsQueryTests(unittest.TestCase):
    def test_found_village_goes_into_the_map_search(self):
        self.assertEqual(maps.query({"city": "Охрид", "elevation_src": "place:Велгошти"}), "Велгошти, Охрид, North Macedonia")
        self.assertEqual(maps.query({"city": "Охрид", "elevation_src": "city:Охрид"}), "Охрид, North Macedonia")


if __name__ == "__main__":
    unittest.main()
