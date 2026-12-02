"""Weekly price trends (scraper/trends.py): honest verdicts, counts, and a small export.

Run:  python -m unittest discover tests
Only made-up listings in a temporary database — never the real data.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scraper import trends
from scraper.db import DB

CFG = {"market": {"min_samples_district": 15, "min_days_listed": 2, "max_ci_width": 0.8}}
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)          # a Wednesday


def week(med, n=40, ci=3.0, cut=2.0):
    return [med, n, cut, ci]


class VerdictTests(unittest.TestCase):
    def test_too_early_with_few_weeks(self):
        v = trends.verdict([week(2000)] * 4 + [[None, 9, None, None]] * 5)
        self.assertEqual(v["dir"], "early")
        self.assertEqual((v["weeks"], v["need"]), (4, trends.MIN_WEEKS))
        self.assertIn("too early to tell (4 of the 6 weeks needed have enough ads)",
                      trends.takeaway("Ohrid land", v, None, "last week"))

    def test_flat_within_noise(self):
        v = trends.verdict([week(m) for m in (2500, 2510, 2490, 2505, 2500, 2495, 2510, 2500)])
        self.assertEqual(v["dir"], "flat")
        self.assertGreaterEqual(v["band"], 1)
        self.assertEqual(trends.takeaway("Skopje Centar flats", v, 6, "this week"),
                         f"Skopje Centar flats: asking prices flat over 8 weeks (±{v['band']}%); "
                         "6% of ads cut their price this week.")

    def test_steady_rise_is_called(self):
        v = trends.verdict([week(round(2000 * 1.01 ** i)) for i in range(8)])
        self.assertEqual(v["dir"], "up")
        self.assertAlmostEqual(v["pct"], 7.2, delta=0.3)
        self.assertIn("asking prices up 7% over 8 weeks", trends.takeaway("Bitola flats", v, None, "this week"))

    def test_one_odd_week_does_not_make_a_trend(self):
        v = trends.verdict([week(m) for m in (2000, 2000, 2000, 2300, 2000, 2000, 2000, 2000)])
        self.assertEqual(v["dir"], "flat")

    def test_wide_medians_are_too_noisy_to_call(self):
        v = trends.verdict([week(50 + i * 3, ci=35) for i in range(8)])
        self.assertEqual(v["dir"], "early")
        self.assertEqual(v["noisy"], 35)
        self.assertIn("only known to ±35%", trends.takeaway("Land at 700 m+", v, None, "this week"))


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "deals.db")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add(self, i, first, last, area, ppm, city="Скопје", district="Карпош", kind="apartment", history=None):
        ts = lambda d: d.replace(microsecond=0).isoformat()
        price = (history or [(first, area * ppm)])[-1][1]
        self.db.conn.execute(
            "INSERT INTO listings (id, source, source_id, url, kind, deal, title, price_eur, area_m2, city, district, "
            "image, first_seen, last_seen, abroad) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            (f"reklama5:{i}", "reklama5", str(i), f"u{i}", kind, "sale", f"стан број {i} продава {i * 7}", price,
             area, city, district, f"img{i}", ts(first), ts(last)))
        for when, p in history or [(first, price)]:
            self.db.conn.execute("INSERT INTO price_history VALUES (?,?,?)", (f"reklama5:{i}", ts(when), p))

    def test_weekly_medians_counts_and_cuts(self):
        start = datetime(2026, 10, 5, 9, tzinfo=timezone.utc)      # Monday; tracking starts that week
        for i in range(30):                                          # on the market the whole time
            self.add(i, start, NOW - timedelta(hours=2), 40 + 2 * i, 2000 + 10 * i)
        # one flat cuts its price 10% in the week of 16 Nov
        cut_day = datetime(2026, 11, 18, 9, tzinfo=timezone.utc)
        self.add(100, start, NOW - timedelta(hours=2), 120, 2500,
                 history=[(start, 300000), (cut_day, 270000)])
        # five ads taken down in the week of 2 Nov, three new ads in the week of 9 Nov
        for i in range(200, 205):
            self.add(i, start, datetime(2026, 11, 4, 9, tzinfo=timezone.utc), 140 + 4 * i, 2100)
        for i in range(300, 303):
            self.add(i, datetime(2026, 11, 10, 9, tzinfo=timezone.utc), NOW - timedelta(hours=2), 1200 + 50 * i, 2050)
        # a one-off sighting (first crawl leftover) never counts
        self.add(400, start, start + timedelta(hours=5), 77, 900)
        # a few Ohrid land ads: never enough for a chart
        for i in range(500, 505):
            self.add(i, start, NOW - timedelta(hours=2), 600 + 30 * i, 40, city="Охрид", district=None, kind="land")
        self.db.conn.commit()

        out = trends.build(self.db, CFG, now=NOW)
        self.assertEqual(out["weeks"][0], "2026-10-05")
        self.assertEqual(out["weeks"][-1], "2026-12-07")
        self.assertTrue(out["partial"] and out["baseline"])
        counts = {c[0]: c for c in out["counts"]}
        self.assertEqual(counts["2026-10-05"][1], 0)                 # tracking began: nothing is "new"
        self.assertEqual(counts["2026-11-09"][1], 3)
        self.assertEqual(counts["2026-11-02"][2], 5)
        self.assertEqual(counts["2026-11-16"][4], round(100 / counts["2026-11-16"][3], 1))
        groups = {g["key"]: g for g in out["groups"]}
        self.assertNotIn("land:Охрид", groups)
        k = groups["flats:Скопје:Карпош"]
        self.assertEqual(k["label"], "Skopje Karpoš flats")
        self.assertEqual(len(k["w"]), len(out["weeks"]))
        self.assertTrue(all(p[0] and 2000 <= p[0] <= 2400 for p in k["w"]))
        self.assertEqual(k["v"]["dir"], "flat")
        self.assertTrue(k["text"].startswith("Skopje Karpoš flats: asking prices flat over 10 weeks"))
        self.assertIn("of ads cut their price last week", k["text"])  # the running week has only 2 days
        # the cut shows in its own week only, at the old price before and the new one after
        weeks = out["weeks"]
        self.assertGreater(k["w"][weeks.index("2026-11-16")][2], 0)
        self.assertEqual(k["w"][weeks.index("2026-11-23")][2], 0)
        self.assertLess(len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()), 20_000)

    def test_young_data_says_too_early(self):
        start = NOW - timedelta(days=20)
        for i in range(30):
            self.add(i, start, NOW - timedelta(hours=2), 40 + 2 * i, 2000 + 10 * i)
        self.db.conn.commit()
        out = trends.build(self.db, CFG, now=NOW)
        g = {g["key"]: g for g in out["groups"]}["flats:Скопје"]
        self.assertEqual(g["v"]["dir"], "early")
        self.assertIn("too early to tell", g["text"])

    def test_cached_never_breaks_the_export(self):
        with self.assertLogs("scraper.trends", "ERROR"):
            self.assertIsNone(trends.cached(self.db, {}))            # bad config → None, logged, no exception


if __name__ == "__main__":
    unittest.main()
