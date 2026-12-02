"""Evidence behind "below market": the comparable ads each deal is shown with.
Run:  python -m unittest discover tests"""
import json
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from scraper import export
from scraper.market import Market
from scraper.researchers import land, weekend

NOW = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)
CFG = tomllib.loads((Path(__file__).parent.parent / "config.toml").read_text(encoding="utf-8"))


def plot(i, ppm2, area, district="Карпош", lat=None, lng=None, **kw):
    return {"id": f"r:{i}", "kind": "land", "deal": "sale", "city": "Скопје", "district": district,
            "price_eur": ppm2 * area, "area_m2": area, "title": f"Плац {i}", "url": f"https://example.mk/{i}",
            "description": "SECRET description", "phone": "070 123 456", "lat": lat, "lng": lng,
            "first_seen": (NOW - timedelta(days=12)).isoformat(), "last_seen": NOW.isoformat(), **kw}


class ComparablesTests(unittest.TestCase):
    def setUp(self):
        # 12 plots in the 800–1,500 m² band in Karpoš, plus a few of other sizes.
        self.rows = [plot(i, 50 + i, 800 + 50 * i) for i in range(12)] + \
                    [plot(100 + i, 90, 300) for i in range(5)]
        self.market = Market(self.rows, 8, 8, 15, now=NOW)

    def test_reference_names_its_bucket_and_lists_closest_in_size(self):
        rf = self.market.reference("land", "sale", "Скопје", "Карпош", 1000)
        self.assertEqual(rf[2], "district")
        self.assertEqual(rf.key, ("land", "sale", "Скопје", "Карпош", "800–1,500 m²"))
        deal = {"id": "deal", "area": 1000, "price": 25000, "district": "Карпош"}
        got = self.market.comparables(rf.key, deal, 3)
        self.assertEqual([g["area"] for g in got], [1000, 1050, 950])    # closest in size (by ratio) first
        g = got[0]
        self.assertEqual(set(g), {"id", "title", "price", "area", "ppm2", "place", "url", "days"})
        self.assertEqual(g["place"], "Карпош, Скопје")
        self.assertEqual(g["days"], 12)
        self.assertNotIn("SECRET", json.dumps(got, ensure_ascii=False))
        self.assertNotIn("070", json.dumps(got, ensure_ascii=False))

    def test_the_deal_and_its_copies_are_left_out(self):
        key = ("land", "sale", "Скопје", "Карпош", "800–1,500 m²")
        copy = self.rows[4]               # 1,000 m² at 54 €/m²
        deal = {"id": "r:4", "area": 1000, "price": copy["price_eur"]}
        self.assertNotIn("r:4", [g["id"] for g in self.market.comparables(key, deal, 12)])
        repost = {"id": "other-site:9", "area": 1010, "price": copy["price_eur"] * 1.005}
        self.assertNotIn("r:4", [g["id"] for g in self.market.comparables(key, repost, 12)])

    def test_distance_counts_when_both_are_pinned(self):
        rows = [plot(1, 50, 1000, lat=42.0, lng=21.4), plot(2, 50, 1100, lat=42.0, lng=21.41)] + \
               [plot(10 + i, 50, 1000, lat=42.5, lng=21.4) for i in range(8)]
        m = Market(rows, 8, 8, 15, now=NOW)
        key = ("land", "sale", "Скопје", "Карпош", "800–1,500 m²")
        got = m.comparables(key, {"id": "x", "area": 1000, "price": 1, "lat": 42.0, "lng": 21.405}, 2)
        self.assertEqual({g["id"] for g in got}, {"r:1", "r:2"})          # 55 km away loses to 10% bigger

    def test_land_deal_exports_its_comparables_compactly(self):
        listing = plot("deal", 25, 1000, utilities={"electricity": True, "water": True, "road": True},
                       land_type_confirmed="building")
        res = land.run([listing], self.market, CFG)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["_evidence"]["level"], "district")
        cfg = dict(CFG, export=dict(CFG["export"], comparables_for_top=1, comparables_per_deal=4))
        db = SimpleNamespace(count=lambda: 1, recent_runs=lambda n: [])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "data.json"
            export.write(p, {"land": res + [dict(res[0], id="second")]}, self.market, db, cfg, [land])
            out = json.loads(p.read_text(encoding="utf-8"))
        first, second = out["researchers"][0]["items"]
        self.assertNotIn("_evidence", first)
        self.assertNotIn("compared", second)                  # only the top `comparables_for_top` deals
        c = first["compared"]
        self.assertEqual((c["level"], c["band"], c["own"]), ("district", "800–1,500 m²", 25.0))
        self.assertEqual(len(c["ids"]), 4)
        rows = [out["comparables"][k] for k in c["ids"]]
        self.assertEqual(rows[0]["area"], 1000)
        self.assertTrue(all(r["url"].startswith("https://example.mk/") for r in rows))
        self.assertNotIn("SECRET", json.dumps(out, ensure_ascii=False))

    def test_weekend_lists_700m_plots(self):
        high = [dict(plot(i, 20 + i, 900 + 20 * i, district=None), elevation=900) for i in range(10)]
        deal = dict(plot("w", 10, 1000, district=None), elevation=1000,
                    utilities={"electricity": True, "water": True, "road": True})
        m = Market([], now=NOW)
        res = weekend.run(high + [deal], m, CFG)
        w = next(r for r in res if r["id"] == "r:w")
        ev = w["_evidence"]
        self.assertEqual(ev["level"], "mountain")
        got = m.comparables(ev["key"], w, 6)
        self.assertEqual(len(got), 6)
        self.assertNotIn("r:w", [g["id"] for g in got])


if __name__ == "__main__":
    unittest.main()
