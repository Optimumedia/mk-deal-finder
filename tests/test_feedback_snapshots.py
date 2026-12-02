"""Quick check = dashboard verdict, rejection snapshots + backfill, altitude of vanished
rejected ads, reasons required, once-a-day run-failure warning. Temp files only."""
import json
import os
import sqlite3
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from scraper import bot, feedback, notify, quick_check, web
from scraper.db import DB

CFG = tomllib.loads((Path(__file__).parent.parent / "config.toml").read_text(encoding="utf-8"))


def _ts(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(microsecond=0).isoformat()


def make_deals_db(path: Path) -> None:
    """Ohrid plots: 20 real asks around 50 €/m², 4 copies of one ad, 3 one-off cheap
    sightings and 3 old asks outside the window."""
    db = DB(path)
    rows = []
    for i in range(20):
        rows.append((f"reklama5:{i}", "reklama5", str(1000 + i), 600.0, 600 * (40 + i * 2),
                     f"Plac vo Ohrid broj {i} pogled ezero", _ts(20), _ts(0.5)))
    for i in range(4):          # same plot re-advertised by agencies
        rows.append((f"reklama5:d{i}", "reklama5", str(2000 + i), 600.0, 600 * 52.0,
                     "Plac Ohrid kopija oglas agencija", _ts(10), _ts(0.5)))
    for i in range(3):          # seen once, gone for days: not evidence
        rows.append((f"reklama5:o{i}", "reklama5", str(3000 + i), 600.0, 600 * (10.0 + 3 * i),
                     f"Plac eden den {i}", _ts(6), _ts(6)))
    for i in range(3):          # outside the 60-day window
        rows.append((f"reklama5:x{i}", "reklama5", str(4000 + i), 600.0, 600 * 200.0,
                     f"Plac star {i}", _ts(120), _ts(100)))
    for id_, src, sid, area, price, title, first, last in rows:
        db.conn.execute("INSERT INTO listings (id, source, source_id, url, kind, deal, title, price_eur, area_m2, "
                        "city, district, abroad, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (id_, src, sid, "u", "land", "sale", title, price, area, "Охрид", None, 0, first, last))
    db.conn.execute("UPDATE listings SET elevation = 910 WHERE id = 'reklama5:0'")
    db.close()


class QuickCheckMarketTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.deals = Path(self.tmp.name) / "deals.db"
        make_deals_db(self.deals)
        quick_check._market_cache.clear()
        self.patch = mock.patch.object(feedback, "DB_PATH", Path(self.tmp.name) / "feedback.db")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        quick_check._market_cache.clear()
        self.tmp.cleanup()

    def test_same_market_as_the_main_run(self):
        from scraper import run
        db = DB(self.deals)
        try:
            _, main_market, _ = run.analyse(db, CFG)
        finally:
            db.close()
        mkt = quick_check.market(CFG, self.deals)
        self.assertEqual(mkt.medians, main_market.medians)
        self.assertEqual({k: len(v) for k, v in mkt.buckets.items()},
                         {k: len(v) for k, v in main_market.buckets.items()})
        # one-off sightings left out, the 4 copies counted once, old asks outside the window
        self.assertEqual(mkt.excluded, 3)
        self.assertEqual(len(mkt.buckets[("land", "sale", "Охрид", None)]), 21)
        ref, n, level = mkt.reference("land", "sale", "Охрид", None, 600)
        self.assertEqual(level, "city")
        self.assertTrue(50 <= ref <= 70)

    def test_verdict_uses_the_researchers_and_rating(self):
        mkt = quick_check.market(CFG, self.deals)
        text = "Prodavam plac vo Ohrid 600m2, gradezno zemjiste, ima struja, voda i asfalten pat. Cena 15.000€"
        lead = quick_check.extract(text)
        rated = quick_check.evaluate(lead, CFG, mkt, text)
        self.assertIn("land", rated)
        item = rated["land"][0]
        self.assertIn("rating", item)
        self.assertTrue(any("below the city median" in r for r in item["reasons"]))
        out = quick_check.verdict(lead, mkt, CFG, text=text)
        self.assertIn(f"{item['rating']['emoji']} {item['rating']['label']} — Land for a house", out)
        self.assertIn("below", out)

    def test_verdict_says_when_no_researcher_would_list_it(self):
        mkt = quick_check.market(CFG, self.deals)
        text = "Prodavam plac vo Ohrid 600m2 cena 900.000€"
        out = quick_check.verdict(quick_check.extract(text), mkt, CFG, text=text)
        self.assertIn("None of the researchers would list it", out)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "feedback.db"
        self.pj = self.dir / "private.json"
        self.patches = [mock.patch.object(feedback, "DB_PATH", self.path),
                        mock.patch.object(web, "PRIVATE_JSON", self.pj),
                        mock.patch.object(bot, "PRIVATE_JSON", self.pj),
                        mock.patch.object(web, "_listing", lambda lid: {"kind": "land", "city": "Охрид",
                                                                         "title": "Plac", "area_m2": 600,
                                                                         "price_eur": 30000})]
        for p in self.patches:
            p.start()
        self.card = {"id": "reklama5:1", "title": "Plac Ohrid", "kind": "land", "city": "Охрид", "area": 600,
                     "price": 30000, "elevation": 850, "score": 70, "rating": {"rank": 2}, "qualified": True}
        self.pj.write_text(json.dumps({"researchers": [{"key": "land", "items": [self.card], "count": 1, "qualified": 1}],
                                       "pipeline": [], "rejected": []}), encoding="utf-8")

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_reject_on_the_dashboard_keeps_the_card(self):
        self.assertTrue(web.vote({"id": "reklama5:1", "researcher": "land", "vote": "down", "reason": "loc"})["ok"])
        rj = feedback.load_rejections()[0]
        self.assertEqual((rj["snapshot"]["title"], rj["elevation"]), ("Plac Ohrid", 850))
        listed = feedback.rejected_list()[0]
        self.assertEqual(listed["item"]["id"], "reklama5:1")

    def test_down_needs_a_reason_but_drop_still_works(self):
        res = web.vote({"id": "reklama5:1", "researcher": "land", "vote": "down"})
        self.assertFalse(res["ok"])
        self.assertIn("reason", res["error"])
        self.assertEqual(feedback.load_rejections(), [])
        web.vote({"id": "reklama5:1", "researcher": "land", "vote": "up"})
        with feedback.closing(feedback.connect()) as conn:
            conn.execute("UPDATE pipeline SET snapshot=? WHERE listing_id='reklama5:1'", (json.dumps(self.card),))
            conn.commit()
        self.assertTrue(web.pipeline({"id": "reklama5:1", "stage": "dropped", "reason": "prc"})["ok"])
        self.assertTrue(web.pipeline({"id": "reklama5:2", "researcher": "land", "stage": "dropped"})["ok"])
        rjs = {r["listing_id"]: r for r in feedback.load_rejections()}
        self.assertEqual(rjs["reklama5:1"]["reason"], "prc")
        self.assertEqual(rjs["reklama5:1"]["snapshot"]["elevation"], 850)
        self.assertEqual(rjs["reklama5:2"]["reason"], "oth")

    def test_old_rejections_are_backfilled_on_the_next_run(self):
        # an old feedback.db: rejections without the snapshot column
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE rejections (listing_id TEXT NOT NULL, researcher TEXT NOT NULL, reason TEXT NOT NULL, "
                     "note TEXT, kind TEXT, city TEXT, district TEXT, area REAL, price REAL, title TEXT, "
                     "rejected_at TEXT NOT NULL, PRIMARY KEY (listing_id, researcher))")
        for lid in ("reklama5:1", "reklama5:0", "reklama5:404"):
            conn.execute("INSERT INTO rejections VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (lid, "land", "loc", None, "land", "Охрид", None, None, None, "t", "2026-11-01"))
        conn.commit()
        conn.close()
        make_deals_db(self.dir / "deals.db")
        rjs = {r["listing_id"]: r for r in feedback.load_rejections()}
        self.assertEqual(rjs["reklama5:1"]["snapshot"]["elevation"], 850)          # from private.json
        self.assertEqual(rjs["reklama5:0"]["snapshot"]["from"], "deals.db")        # from the stored listing
        self.assertEqual(rjs["reklama5:0"]["elevation"], 910)
        self.assertEqual(rjs["reklama5:0"]["area"], 600.0)
        self.assertIsNone(rjs["reklama5:404"]["snapshot"])                          # nothing anywhere
        with feedback.closing(feedback.connect()) as conn:
            self.assertEqual(feedback.backfill_snapshots(conn, self.path), 0)      # only the hopeless one left

    def test_apply_sees_altitude_of_vanished_rejected_ads(self):
        make_deals_db(self.dir / "deals.db")
        rjs = [{"listing_id": "reklama5:0", "researcher": "land", "reason": "loc", "kind": "land", "city": "Охрид"}]
        seen = {}

        def capture(item, listing, exs, researcher):
            seen.update({e.id: e.elevation for e in exs})
            return 0, []
        with mock.patch("scraper.reasons.learned", capture):
            feedback.apply({"land": [{"id": "new", "score": 50, "kind": "land", "city": "Охрид"}]}, [],
                           rejections=rjs, liked=[])
        self.assertEqual(seen["reklama5:0"], 910)

    def test_bot_reject_without_reason_and_learn_asks(self):
        with feedback.closing(feedback.connect()) as conn:
            # a legacy 👎 vote with no rejection row
            feedback.record(conn, "reklama5:7", "land", -1, {"kind": "land", "city": "Охрид", "title": "Old plac"})
            with mock.patch.object(bot, "listing_info", return_value={"kind": "land", "title": "Plac"}), \
                    mock.patch.object(bot.notify, "api") as api:
                bot.on_vote({"id": "cb", "data": "v|dn|land|reklama5:1", "message": {}}, conn)
                rjs = {r["listing_id"]: r for r in feedback.load_rejections()}
                self.assertEqual((rjs["reklama5:1"]["reason"], rjs["reklama5:1"]["note"]),
                                 ("oth", feedback.NO_REASON_NOTE))
                self.assertEqual(rjs["reklama5:1"]["snapshot"]["elevation"], 850)
                self.assertEqual((rjs["reklama5:7"]["reason"], rjs["reklama5:7"]["note"]),
                                 ("oth", feedback.NO_REASON_NOTE))
                self.assertEqual(len(bot.missing_reasons()), 2)
                api.return_value = {"message_id": 99}
                with mock.patch("scraper.learn.report", return_value="report"):
                    bot.cmd_learn("chat", conn)
                markups = [c.kwargs["reply_markup"] for c in api.call_args_list if "reply_markup" in c.kwargs]
                self.assertEqual(len(markups), 2)
                self.assertTrue(markups[0]["inline_keyboard"][0][0]["callback_data"].startswith("r|"))
                self.assertIsNotNone(feedback.message_listing(conn, 99))
                # picking a reason replaces the placeholder (and keeps the snapshot)
                bot.on_reason({"id": "cb", "data": "r|loc|land|reklama5:1", "message": {}}, conn)
            rj = next(r for r in feedback.load_rejections() if r["listing_id"] == "reklama5:1")
            self.assertEqual((rj["reason"], rj["note"]), ("loc", None))
            self.assertEqual(rj["snapshot"]["title"], "Plac Ohrid")
            self.assertEqual(len(bot.missing_reasons()), 1)
            # a typed reason replaces the placeholder note
            feedback.add_rejection_note(conn, "reklama5:7", "too far from the lake")
            self.assertEqual(bot.missing_reasons(), [])


class RunFailureAlertTests(unittest.TestCase):
    def test_failure_warning_once_a_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DB(Path(tmp) / "deals.db")
            try:
                with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}), \
                        mock.patch.object(notify, "api", return_value={"message_id": 1}) as api:
                    self.assertTrue(notify.send_status("run #1 ERROR <boom>", db, key="run-error", today="2026-12-02"))
                    self.assertFalse(notify.send_status("run #2 ERROR", db, key="run-error", today="2026-12-02"))
                    self.assertTrue(notify.send_status("run #3 ERROR", db, key="run-error", today="2026-12-03"))
                    self.assertTrue(notify.send_status("unguarded"))
                self.assertEqual(api.call_count, 3)
                self.assertNotIn("parse_mode", api.call_args_list[0].kwargs)     # plain text: "<boom>" is safe
            finally:
                db.close()

    def test_run_passes_the_guard(self):
        src = (Path(__file__).parent.parent / "scraper" / "run.py").read_text(encoding="utf-8")
        self.assertIn('db, key=f"run-{status}")', src)


if __name__ == "__main__":
    unittest.main()
