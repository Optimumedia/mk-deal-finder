"""Other banks' "Образец ИП" property-for-sale lists (TTK, Sparkasse) — run:  python -m unittest discover tests

Fixtures are pypdf layout text of the real 31.10.2026 reports with the contact column
and the co-owners' names blanked out (tests/fixtures/*_ip_layout.txt).
"""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import requests

from scraper.sources import bank_ip, reklama5

FIX = Path(__file__).parent / "fixtures"
TODAY = date(2026, 12, 2)
TTK, SPK = bank_ip.BANKS["ttk"], bank_ip.BANKS["sparkasse"]


def layout(name: str) -> list[str]:
    text = (FIX / name).read_text(encoding="utf-8").split("\n", 1)[1]      # first line: where it came from
    return text.split("\n\f\n")


def parse(name: str, bank) -> list[dict]:
    with mock.patch.object(bank_ip, "_pdf_pages", return_value=layout(name)):
        return bank_ip.parse_pdf(b"%PDF", bank, 61.5, today=TODAY)


class LinkTests(unittest.TestCase):
    def test_sparkasse_newest_report(self):
        base = "https://cdn.erstegroup.com/content/dam/mk/spkmk/www_sparkasse_mk/"
        html = f"""<a href="{base}prodazba-na-imot-2026/kuka-kicevo.pdf">куќа</a>
            <a href="{base}prodazba-na-imot-2026/obrazec_IP_30.09.2026.pdf">ИП</a>
            <a href="{base}prodazba-na-imot-2026/obrazec_IP_31.10.2026.pdf">ИП</a>
            <a href="{base}prodazhba-na-imot-preku-izvrshitel-dokumenti-2025/obrazec-ip-30.11.2025.pdf">ИП</a>"""
        self.assertEqual(bank_ip.report_link(html, SPK), base + "prodazba-na-imot-2026/obrazec_IP_31.10.2026.pdf")

    def test_ttk_real_estate_not_movables_and_encoded(self):
        d = "/CMS/Upload/PDF/Nedvizen%20imot/Zakazani%20prodazbi/"
        html = f"""<a href="{d}Ponuda_prezemeni_sredstva_14_10_2026%20godina.pdf">понуда</a>
            <a href="{d}Недвижен_имот_преземени_средства_31.10.2026.pdf">недвижен</a>
            <a href="{d}Движен_имот_преземени_средства_31.10.2026.pdf">движен</a>
            <a href="{d}30.9.2026_Закажани_продажби.pdf">закажани</a>"""
        url = bank_ip.report_link(html, TTK)
        self.assertTrue(url.startswith("https://www.ttk.com.mk/CMS/Upload/PDF/Nedvizen%20imot/"), url)
        self.assertIn("%D0%9D%D0%B5%D0%B4%D0%B2", url)                     # Недвижен…, percent-encoded
        self.assertTrue(url.endswith("_31.10.2026.pdf"))

    def test_no_link(self):
        self.assertIsNone(bank_ip.report_link("<a href='/x.pdf'>x</a>", TTK))


class TtkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.header = bank_ip.rows_from_layout(layout("ttk_ip_layout.txt"))
        cls.items = parse("ttk_ip_layout.txt", TTK)
        cls.by_sheet = {i["extra"]["sheet"]: i for i in cls.items}

    def test_rows_and_keys(self):
        self.assertEqual([r["no"] for r in self.rows], [str(n) for n in range(1, 8)])
        self.assertEqual(len(self.items), 7)
        r5 = reklama5.parse_list((FIX / "list_apartments.html").read_text(encoding="utf-8"), 159)
        missing = (set(r5[0]) | {"deal"}) - set(self.items[0])
        self.assertFalse(missing)

    def test_prices_in_denars_become_euros(self):
        self.assertEqual(bank_ip.table_currency(self.header, [r["price"] for r in self.rows]), "MKD")
        flat = self.by_sheet["ИЛ 101892"]
        self.assertEqual(flat["price_eur"], round(4532550 / 61.5))
        self.assertEqual(flat["extra"]["currency"], "MKD")
        self.assertIn("≈ 73.700 €", flat["description"])
        self.assertEqual(self.by_sheet["ИЛ 30531"]["price_eur"], round(3939382 / 61.5))   # no unit in the cell

    def test_kinds_areas_places(self):
        garage = self.by_sheet["ИЛ 587178"]
        self.assertEqual((garage["kind"], garage["area_m2"], garage["city"], garage["district"]),
                         ("garage", 12, "Скопје", "Кисела Вода"))
        self.assertEqual(self.by_sheet["ИЛ 101892"]["kind"], "apartment")
        land = self.by_sheet["ИЛ: 356;381;316;315;172;30 0;320;329 и 330"]
        self.assertEqual((land["kind"], land["area_m2"], land["city"]), ("land", 14822, "Отуње"))
        shop = self.by_sheet["ИЛ 11524 и ИЛ 61524"]
        self.assertEqual((shop["kind"], shop["area_m2"], shop["city"]), ("commercial", 16, "Штип"))
        self.assertEqual(self.by_sheet["ИЛ 30531"]["city"], "Тетово")

    def test_co_owned_share_without_names(self):
        share = self.by_sheet["ИЛ 1469"]
        self.assertTrue(share["extra"]["co_owned"])
        self.assertEqual(share["area_m2"], 168)                    # the bank's part of the 420 m² plot
        self.assertEqual(share["fields"]["Сопственост"], "Банката и други сосопственици")
        self.assertIn("Сосопственост", share["description"])
        for i in self.items:
            self.assertNotIn("ЛИЦЕ", repr(i))                      # co-owners' names never stored
        self.assertFalse(self.by_sheet["ИЛ 587178"]["extra"]["co_owned"])

    def test_no_contacts(self):
        from scraper.text import redact
        self.assertFalse(any("contact" in r or 10 in r for r in self.rows))
        for i in self.items:
            blob = repr(i)
            self.assertEqual(redact(blob), blob)
            self.assertNotIn("@", blob)

    def test_ids_freshness_flags(self):
        ids = [i["source_id"] for i in self.items]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(self.by_sheet["ИЛ 587178"]["source_id"], "587178-kisela-voda-1")
        self.assertTrue(all(i["source"] == "ttk" and i["renewed"] == "2026-12-02" for i in self.items))
        self.assertTrue(all(i["extra"]["report_date"] == "2026-10-31" for i in self.items))
        self.assertTrue(all(i["extra"]["possession"] and i["extra"]["encumbered"] is False for i in self.items))


class SparkasseTests(unittest.TestCase):
    def test_rows_read_but_unpriced_skipped(self):
        rows, header = bank_ip.rows_from_layout(layout("sparkasse_ip_layout.txt"))
        self.assertEqual([r["no"] for r in rows], ["1", "2", "4", "5", "6", "7", "7"])   # table 2 (movables) not read
        self.assertEqual(bank_ip.table_currency(header, [r.get("price", "") for r in rows]), "EUR")
        self.assertFalse(any("@" in v for r in rows for v in r.values()))
        self.assertEqual(parse("sparkasse_ip_layout.txt", SPK), [])     # "price will be set later" everywhere

    def test_row_mapping(self):
        rows, _ = bank_ip.rows_from_layout(layout("sparkasse_ip_layout.txt"))
        plot = bank_ip.to_listing(rows[-1], SPK, "2026-10-31", today=TODAY)
        self.assertEqual((plot["kind"], plot["area_m2"], plot["city"], plot["price_eur"]),
                         ("land", 1789, "Скопје", None))
        self.assertEqual(plot["source_id"], "273-cucer-sandevo-skopje")
        farm = bank_ip.to_listing(rows[3], SPK, "2026-10-31", today=TODAY)       # bank owns only part of it
        self.assertTrue(farm["extra"]["co_owned"])
        self.assertEqual(bank_ip.to_listing(rows[0], SPK, "2026-10-31", today=TODAY)["city"], "Кичево")


class HelperTests(unittest.TestCase):
    def test_money(self):
        self.assertEqual(bank_ip.parse_money("1.910.000ЕУР"), (1910000, "EUR"))
        self.assertEqual(bank_ip.parse_money("498.516 ден."), (498516, "MKD"))
        self.assertEqual(bank_ip.parse_money("3.939.382", "MKD"), (3939382, "MKD"))
        self.assertEqual(bank_ip.parse_money("3.939.382"), (None, None))         # unknown currency: no price
        self.assertEqual(bank_ip.parse_money("Дополнително ќе биде формирана цена.", "EUR"), (None, None))

    def test_areas_and_owner(self):
        self.assertEqual(bank_ip.parse_areas("ДП-8348 м2, земјиште 2849 м2"), [8348, 2849])
        self.assertEqual(bank_ip.parse_areas("863"), [863])
        self.assertEqual(bank_ip.ownership("ТТК Банка АД Скопје", "12 m²", TTK), ("Банката", False))
        self.assertEqual(bank_ip.ownership("Сосопственост", "", TTK), ("Сосопственост", True))
        self.assertEqual(bank_ip.ownership("Петар Петровски", "", TTK)[0], "Друго лице (не банката)")
        self.assertIsNone(bank_ip.report_date_text("нема датум"))


class RunStepTests(unittest.TestCase):
    def test_bank_enabled(self):
        from scraper.run import bank_enabled
        self.assertTrue(bank_enabled({}, "ttk"))
        self.assertFalse(bank_enabled({"banks": {"ttk": False}}, "ttk"))
        self.assertFalse(bank_enabled({"stb": {"enabled": False}}, "stb"))          # old config still works
        self.assertTrue(bank_enabled({"banks": {"stb": True}, "stb": {"enabled": False}}, "stb"))

    def test_scrape_bank_into_temp_db(self):
        from scraper import run
        from scraper.db import DB

        http = mock.Mock()
        http.get.return_value = ('<a href="/CMS/Upload/PDF/Nedvizen%20imot/Zakazani%20prodazbi/'
                                 'Недвижен_имот_преземени_средства_31.10.2026.pdf">x</a>')
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(bank_ip, "fetch_bytes", return_value=b"%PDF") as fb, \
                mock.patch.object(bank_ip, "_pdf_pages", return_value=layout("ttk_ip_layout.txt")):
            db = DB(str(Path(tmp) / "t.db"))
            stats = {"pages": 0, "new": 0, "changed": 0}
            run.scrape_bank(db, http, {"banks": {"ttk": True}, "market": {"mkd_per_eur": 61.5}}, stats, "ttk")
            self.assertEqual(stats, {"pages": 2, "new": 7, "changed": 0})
            fb.assert_called_once()
            row = db.conn.execute("SELECT price_eur, deal, kind, detail_at FROM listings "
                                  "WHERE id='ttk:101892-ul-ivo-ribar-lola-br-345'").fetchone()
            self.assertEqual(tuple(row[:3]), (73700, "sale", "apartment"))
            self.assertIsNotNone(row[3])
            run.scrape_bank(db, http, {"market": {"mkd_per_eur": 61.5}}, stats, "ttk")     # nothing new
            self.assertEqual(stats["new"], 7)
            db.conn.close()

    def test_failures_never_stop_the_run(self):
        from scraper import run
        stats = {"pages": 0, "new": 0, "changed": 0}
        http = mock.Mock()
        http.get.side_effect = requests.ConnectionError("down")
        with self.assertLogs("scraper", "WARNING"), self.assertLogs("pypdf", "WARNING"):
            run.scrape_bank(None, http, {}, stats, "sparkasse")                    # site down
            http.get.side_effect = None
            http.get.return_value = '<a href="/a/obrazec_IP_31.10.2026.pdf">ИП</a>'
            with mock.patch.object(bank_ip, "fetch_bytes", return_value=b"not a pdf"):
                run.scrape_bank(None, http, {}, stats, "sparkasse")                # broken file: logged, skipped
        self.assertEqual(stats["new"], 0)

    def test_disabled(self):
        from scraper import run
        http = mock.Mock()
        run.scrape_bank(None, http, {"banks": {"sparkasse": False}}, {"pages": 0}, "sparkasse")
        http.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
