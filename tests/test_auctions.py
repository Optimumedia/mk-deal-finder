"""Bailiff auction scoring (scraper/researchers/auctions.py + the auction part of scraper/rating.py).
Synthetic listings and markets only — no network, no real data."""
import unittest
from datetime import date, timedelta

from scraper import rating
from scraper.market import Market
from scraper.researchers import auctions

CFG = {"auctions": {"kinds": ["apartment", "house", "land"], "min_price_eur": 1000, "max_premium": 0.30,
                    "suspicious_appraisal_gap": 0.35, "include_partial_shares": False, "transfer_tax": 0.04,
                    "buyer_fees_eur": 300, "occupancy_reserve": 0.05, "occupancy_reserve_min_eur": 1500,
                    "unseen_condition_eur_m2": 100, "asking_to_sale": 0.92, "full_marks_discount": 0.35},
       "budget": {"personal_home": 170000, "business": 80000}}


def ad(i, ppm, city="Скопје", district="Кисела Вода", area=60):
    return {"id": f"r:{i}", "kind": "apartment", "deal": "sale", "city": city, "district": district,
            "price_eur": ppm * area, "area_m2": area}


def market(n_district=50, n_other=50):
    rows = [ad(i, 1800 + (i % 5) * 10) for i in range(n_district)]                       # Kisela Voda ~1,820
    rows += [ad(1000 + i, 2600 + (i % 5) * 10, district="Скопје Центар") for i in range(n_other)]
    return Market(rows, 8, 8, 15)


def sale(note="", price=60000, area=60, city="Скопје", days=10, rnd=2, desc="", **kw):
    return {"id": "kirsm:1", "url": "u", "title": "Bailiff sale", "kind": "apartment", "deal": "auction",
            "city": city, "district": None, "price_eur": price, "area_m2": area, "description": desc,
            "auction_date": (date.today() + timedelta(days=days)).isoformat(), "auction_round": rnd,
            "extra": {"case": "1/2026", "bailiff": "X", "note": note, "share": None}} | kw


def score(listing, m=None):
    out = auctions.run([listing], m or market(), CFG)
    return rating.rate_all({"auctions": out})["auctions"][0] if out else None


class NoticeAreaTests(unittest.TestCase):
    def test_skopje_municipality_from_the_cadastral_area(self):
        self.assertEqual(auctions.notice_area("Имотен лист бр.15108 за КО Кисела Вода 1 при АКН", "Скопје"),
                         ("Кисела Вода", False))
        self.assertEqual(auctions.notice_area("ИЛ бр.26388 КО Синѓелиќ-1,ИЛ бр.25173", "Скопје"), ("Гази Баба", False))
        self.assertEqual(auctions.notice_area("имотен лист број 194604 за КО ДРАЧЕВО 2 при АКН", "Скопје"),
                         ("Кисела Вода", False))
        self.assertEqual(auctions.notice_area("Имотен лист бр.94923 за КО ЧАИР -Почетната", "Скопје"), ("Чаир", False))

    def test_outside_town_and_other_towns(self):
        self.assertEqual(auctions.notice_area("имотен лист бр.3891 за КО Кучевиште - Вонград при АКН", "Скопје"),
                         (None, True))
        self.assertEqual(auctions.notice_area("ИМОТЕН ЛИСТ БРОЈ 1965 КО Кавадарци Продажбата", "Кавадарци"),
                         (None, False))


class ScoringTests(unittest.TestCase):
    def test_all_in_cost_and_honest_discount(self):
        r = score(sale("Имотен лист за КО Кисела Вода 1 при АКН", price=60000, area=60))
        a, m = r["auction"], r["metrics"]
        # 60,000 + 4% tax 2,400 + 300 fees + eviction reserve max(3,000, 1,500) + 100 €/m² × 60 = 71,700
        self.assertEqual(m["All-in cost est."], 71700)
        self.assertTrue(a["local"])
        self.assertAlmostEqual(a["effective_discount"], 1 - 71700 / (1820 * 60 * 0.92), places=2)
        self.assertEqual(m["Start vs asking"], f"{1 - 1000 / 1820:.0%}")      # the raw gap is shown, not scored
        self.assertTrue(any("occupancy unknown" in x for x in r["reasons"]))

    def test_vacant_notice_drops_the_eviction_reserve(self):
        r = score(sale("КО Кисела Вода 1 при АКН, станот е слободен од лица и предмети", price=60000))
        self.assertEqual(r["metrics"]["All-in cost est."], 60000 + 2400 + 300 + 6000)
        self.assertTrue(r["auction"]["vacant"])

    def test_skopje_wide_comparison_is_not_local(self):
        r = score(sale("имотен лист без катастарска општина", price=50000))
        self.assertFalse(r["auction"]["local"])
        self.assertIsNone(r["metrics"]["Below market"])
        self.assertIn(r["rating"]["tier"], ("great", "good", "watch"))
        self.assertTrue(any("all of Skopje" in x for x in r["reasons"]))

    def test_unfinished_building_is_a_warning(self):
        r = score(sale("стан во идна градба, лист за предбележување на градба КО Кисела Вода 1", price=50000))
        self.assertTrue(any(x.startswith("⚠ not built yet") for x in r["reasons"]))
        self.assertIn(r["rating"]["tier"], ("great", "good", "watch"))

    def test_a_cheap_start_in_a_cheap_area_is_not_a_diamond(self):
        # 48% under the Skopje-wide median but only ~4% under its own municipality after costs.
        m = Market([ad(i, 1300 + (i % 5) * 10, district="Чаир") for i in range(40)]
                   + [ad(100 + i, 2600, district="Скопје Центар") for i in range(200)], 8, 8, 15)
        r = score(sale("Имотен лист бр.94923 за КО ЧАИР -Почетната", price=63684, area=61), m)
        self.assertLess(r["auction"]["effective_discount"], 0.05)
        self.assertEqual(r["rating"]["tier"], "watch")


class TopTierTests(unittest.TestCase):
    def item(self, **a):
        base = {"score": 95, "comps": 50, "qualified": True, "has_details": True, "status": "ready", "reasons": [],
                "metrics": {"Below market": "40%"},
                "auction": {"local": True, "vacant": True, "notice_text": True, "effective_discount": 0.4}}
        base["auction"].update(a)
        return base

    def test_diamond_needs_vacant_read_notice(self):
        self.assertEqual(rating.rate(self.item(), "auctions")["tier"], "once")
        self.assertEqual(rating.rate(self.item(vacant=False), "auctions")["tier"], "exceptional")
        self.assertEqual(rating.rate(self.item(notice_text=False), "auctions")["tier"], "exceptional")

    def test_top_tiers_need_a_local_real_discount(self):
        self.assertEqual(rating.rate(self.item(local=False), "auctions")["tier"], "great")
        self.assertEqual(rating.rate(self.item(effective_discount=0.15), "auctions")["tier"], "great")
        self.assertEqual(rating.rate(self.item(effective_discount=0.25), "auctions")["tier"], "exceptional")
        self.assertEqual(rating.rate({**self.item(), "comps": 15}, "auctions")["tier"], "great")

    def test_config_can_tighten_thresholds(self):
        it = self.item(top={"exceptional": {"comps": 60}})
        it["auction"]["vacant"] = False
        self.assertEqual(rating.rate(it, "auctions")["tier"], "great")


if __name__ == "__main__":
    unittest.main()
