"""Dashboard page (docs/index.html): structure the private server relies on, and honest labels.

Run:  python -m unittest discover tests
The behaviour tests run the page's own JavaScript in Node (skipped when Node isn't installed).
Only made-up items are used — never the real data files.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "docs" / "index.html"
HARNESS = ROOT / "tests" / "fixtures" / "dashboard_harness.js"
HTML = PAGE.read_text(encoding="utf-8")


def exported_metrics() -> dict[str, list[str]]:
    """Metric labels each researcher exports, read from its "metrics": {...} block in scraper/researchers/<key>.py.
    f-string labels get a sample value ("Max rent for €{target:.0f} profit" → "Max rent for €150 profit")."""
    out = {}
    for py in sorted((ROOT / "scraper" / "researchers").glob("*.py")):
        src = py.read_text(encoding="utf-8")
        m = re.search(r'"metrics":\s*\{\n(.*?)\n\s*\},', src, re.S)
        if not m:
            continue
        keys = re.findall(r'^\s*f?"([^"]+)"\s*:', m.group(1), re.M)
        out[py.stem] = [re.sub(r"\{[^}]*\}", "150", k) for k in keys]
    return out


class StaticTests(unittest.TestCase):
    def test_ids_and_endpoints_private_mode_needs(self):
        for el_id in ("health", "tabs", "main", "drawer", "dBody", "dClose", "dShare", "scrim", "toasts",
                      "rescoreBtn", "privPill", "themeBtn", "rejPanel", "rejReason", "rejNote", "rejGo", "fSave",
                      "factsForm", "pStage", "pDue", "pNext", "pNotes", "pipeDrop", "pipeRemove", "archive"):
            self.assertRegex(HTML, rf'id="{el_id}"|id=\\?"{el_id}', el_id)
        for ep in ("/api/ping", "/api/vote", "/api/facts", "/api/pipeline", "/api/rescore", "/api/reasons", "/private.json"):
            self.assertIn(ep, HTML)

    def test_every_css_variable_is_defined(self):
        defined = set(re.findall(r"(--[\w-]+)\s*:", HTML))
        used = set(re.findall(r"var\((--[\w-]+)\)", HTML))      # var(--x, fallback) is allowed to be undefined
        self.assertEqual(used - defined, set())

    def test_muted_text_meets_wcag_aa_in_light_mode(self):
        root = re.search(r":root\{(.*?)\}", HTML, re.S).group(1)
        tok = dict(re.findall(r"(--[\w-]+):(#[0-9a-fA-F]{6})", root))

        def lum(h):
            c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            c = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in c]
            return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]

        def ratio(a, b):
            hi, lo = sorted((lum(a), lum(b)), reverse=True)
            return (hi + .05) / (lo + .05)
        for bg in ("--bg", "--surface", "--surface-2"):
            self.assertGreaterEqual(ratio(tok["--ink-3"], tok[bg]), 4.5, bg)

    def test_no_fixed_offer_percentage(self):
        # The motivated researcher sets the opening offer from signals (8–20%), not a flat 15%.
        self.assertNotRegex(HTML, r"15\s?% under asking")

    def test_no_blanket_local_claim(self):
        # The comparison may be district, city-wide or 700 m+ plots: never call it "local" across the board.
        self.assertFalse("under local asking" in HTML)


@unittest.skipUnless(shutil.which("node"), "Node.js not installed")
class BehaviourTests(unittest.TestCase):
    PLOT = {"id": "t:1", "_r": "land", "kind": "land", "city": "Скопје", "district": "Карпош", "price": 30000, "area": 1000,
            "ppm2": 30, "score": 86, "status": "needs_info", "lat": None, "lng": None, "elevation": 700,
            "elevation_approx": False, "distance_approx": True, "to_ohrid": {"km": 2, "min": 3},
            "utilities": {"electricity": "yes", "water": "unknown", "road": "yes"},
            "questions": ["Is it building land (градежно)?"], "is_new": True,
            "rating": {"tier": "good", "emoji": "👍", "label": "Good deal", "rank": 3},
            "reasons": ["50% below the city median for 800–1,500 m² plots (60 €/m², 166 listings)"],
            "metrics": {"€/m²": 30, "Area median €/m²": 60, "Below market": "50%",
                        "Compared against": "166 plots 800–1,500 m² (city)"}}

    @classmethod
    def run_js(cls, cases):
        p = subprocess.run(["node", str(HARNESS), str(PAGE)], input=json.dumps(cases), capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        if p.returncode:
            raise AssertionError(p.stderr)
        out = json.loads(p.stdout)
        for k, v in out.items():
            if isinstance(v, dict) and "error" in v:
                raise AssertionError(f"{k}: {v['error']}")
        return out

    def test_cards_say_what_is_approximate_and_unconfirmed(self):
        it = json.dumps(self.PLOT, ensure_ascii=False)
        above = json.dumps(dict(self.PLOT, metrics=dict(self.PLOT["metrics"], **{"Below market": "-20%"})), ensure_ascii=False)
        district = json.dumps(dict(self.PLOT, metrics=dict(self.PLOT["metrics"], **{"Compared against": "27 plots (district)"})),
                              ensure_ascii=False)
        r = self.run_js({
            "card": f"card({it})",
            "under": f"underTxt({it}, 50)",
            "under_district": f"underTxt({district}, 43)",
            "above": f"cfg('land').key({above}).line2",
            "reason": "reasonTxt('starts 50% below the Скопје city median for 45–75 m² flats')",
            "reason_district": "reasonTxt('43% below the district median for plots')",
            "alt": f"altChip({it})",
            "capped": f"isCapped({it})",
            "short_drive": "fmtMin(3) + '|' + fmtMin(119.6) + '|' + fmtMin(45)",
        })
        self.assertEqual(r["under"], "50% under city-wide asking (166 listings)")
        self.assertEqual(r["under_district"], "43% under nearby asking (27 listings)")
        self.assertEqual(r["above"], "20% above city-wide asking (166 listings)")
        self.assertEqual(r["reason"], "starts 50% under Скопје city-wide asking for 45–75 m² flats")
        self.assertEqual(r["reason_district"], "43% under nearby asking for plots")
        # No pin → the altitude is approximate even though it wasn't flagged as a village altitude.
        self.assertIn("~700 m approx.", r["alt"])
        self.assertIn("alt approx", r["alt"])
        self.assertTrue(r["capped"])                    # 86 would be 🔥, but it's held at 👍
        self.assertEqual(r["short_drive"], "under 5 min|2 h 00|45 min")
        card = r["card"]
        self.assertIn("Ask: Is it building land", card)  # what's unconfirmed is on the card itself
        self.assertIn("Power ✓ · Water ? · Road ✓", card)
        self.assertIn('class="pill new"', card)
        self.assertIn("rating held back", card)
        self.assertIn("under 5 min", card)
        self.assertNotIn("~under", card)

    def test_every_exported_metric_has_a_drawer_group(self):
        # Researchers rename and add metrics; each one must land in a named group, not "Other numbers".
        found = exported_metrics()
        self.assertTrue({"land", "weekend", "flip", "motivated", "auctions", "airbnb"} <= set(found), found)
        cases = {}
        for key, labels in found.items():
            it = dict(self.PLOT, _r=key, metrics={k: 1 for k in labels})
            cases[key] = f"metricGroups({json.dumps(it, ensure_ascii=False)})"
        r = self.run_js(cases)
        for key, groups in r.items():
            grouped = [k for title, ks in groups for k in ks if title not in ("Other numbers", "Numbers")]
            leftovers = [k for title, ks in groups for k in ks if title in ("Other numbers", "Numbers")]
            self.assertEqual(leftovers, [], f"{key}: metrics with no group in RCFG.{key}.groups")
            self.assertEqual(sorted(grouped), sorted(found[key]), key)

    def test_flip_columns_use_current_metric_names(self):
        labels = exported_metrics()["flip"]
        it = dict(self.PLOT, _r="flip", kind="apartment",
                  metrics=dict({k: 1 for k in labels}, **{"Est. profit": 12000, "ROI": "18%", "Below market": "30%",
                                                         "Compared against": "city · under 100 m² · 26 listings",
                                                         "Condition": "heavy"}))
        s = json.dumps(it, ensure_ascii=False)
        r = self.run_js({"cols": f"cfg('flip').cols.map(c => c.v({s}))",
                         "hl": f"cfg('flip').highlight.every(h => Object.keys({s}.metrics).some(k => k.startsWith(h)))",
                         "scope": f"cmpScope({s}).w", "cond": "fmtMetric('Condition', 'heavy')"})
        self.assertEqual(r["cols"], [12000, 18, 30])          # nothing shows as "—"
        self.assertTrue(r["hl"])
        self.assertEqual(r["scope"], "city-wide asking")
        self.assertEqual(r["cond"], "Needs full renovation")

    def test_location_precision_is_said_in_words(self):
        town = dict(self.PLOT, elevation=None, to_skopje=None, to_ohrid=None, location="town", location_place="Кичево",
                    metrics=dict(self.PLOT["metrics"], **{"Altitude (m)": None, "To Skopje": None}))
        village = dict(self.PLOT, elevation_approx=True, elevation_place="Велгошти", location="village",
                       location_place="Велгошти")
        pin = dict(self.PLOT, lat=41.1, lng=20.8, distance_approx=False, location="pin")
        pending = dict(self.PLOT, elevation=None, to_skopje=None, to_ohrid=None, location=None)
        j = lambda x: json.dumps(x, ensure_ascii=False)
        r = self.run_js({"town": f"card({j(town)})", "village": f"card({j(village)})", "pin": f"card({j(pin)})",
                         "pending": f"card({j(pending)})", "town_line": f"locLine({j(town)})",
                         "town_metrics": f"Object.keys(drawerMetrics({j(town)}, true))"})
        self.assertIn("Location: town only — ask the seller where exactly", r["town"])
        self.assertNotIn("pending", r["town"])            # a town-only ad never gets an altitude: don't promise one
        self.assertIn("Location: village (approx.) · Велгошти", r["village"])
        self.assertIn("Location: exact pin", r["pin"])
        self.assertIn("altitude & distance pending", r["pending"])
        self.assertIn("no altitude or drive time", r["town_line"])
        self.assertNotIn("Altitude (m)", r["town_metrics"])   # no bare "—": the Location section explains it
        self.assertNotIn("To Skopje", r["town_metrics"])

    def test_motivated_offer_explains_itself(self):
        why = ("8% under asking: 10% = usual gap between asking and sale price, +3% on the market ~45 months, "
               "−4% already cut 15%+, but at least 8% under asking")
        it = dict(self.PLOT, _r="motivated", kind="apartment", price=25000,
                  metrics={"Price now": 25000, "Price cut": "20%", "Opening offer idea": 23000, "Why this offer": why})
        s = json.dumps(it, ensure_ascii=False)
        r = self.run_js({"card": f"card({s})", "why": f"whyOfferHtml({json.dumps(why, ensure_ascii=False)})",
                         "hint": "HINT['Opening offer']", "groups": f"metricGroups({s})"})
        self.assertRegex(r["card"], r'title="8% under asking: 10% = usual gap[^"]*">Offer idea <b>[^<]*23[,.\s  ]?000[^<]*\(8% under\)</b>')
        self.assertIn("8–20%", r["hint"])
        self.assertNotIn("15%", r["hint"])
        self.assertEqual(r["why"].count("<li>"), 4)
        self.assertIn("Why this offer", r["groups"][0][1])

    def test_compared_with_lists_the_ads_behind_the_median(self):
        comps = [{"title": f"Плац {k}", "price": p, "area": 1000, "place": "Карпош, Скопје",
                  "url": f"https://example.mk/{k}", "days": d} for k, (p, d) in enumerate([(60000, 3), (50000, 40), (70000, 1)])]
        comps.append({"title": "<b>x</b>", "price": 1, "area": 1, "url": "javascript:alert(1)", "days": None})
        it = dict(self.PLOT, compared={"median": 55, "n": 113, "level": "city", "band": "800–1,500 m²",
                                       "own": 32, "ids": [0, 1, 2, 9]})
        auction = dict(it, _r="auctions", city="Скопје", compared=dict(it["compared"], level="district"))
        gone = dict(it, _gone=True)
        j = lambda x: json.dumps(x, ensure_ascii=False)
        setup = f"DATA = {{comparables: {j(comps)}, researchers: []}}, "
        r = self.run_js({"html": f"({setup}comparedHtml({j(it)}))",
                         "explain": f"({setup}cmpExplain({j(it)}))",
                         "auction": f"({setup}cmpExplain({j(auction)}))",
                         "gone": f"({setup}comparedHtml({j(gone)}))",
                         "none": f"({setup}comparedHtml({j(self.PLOT)}))",
                         "unsafe": f"({setup}comparedHtml({j(dict(it, compared=dict(it['compared'], ids=[3])))}))"})
        self.assertEqual(r["explain"], "Similar plots 800–1,500 m² in Скопје ask a median 55 €/m²; this one asks 32 €/m².")
        self.assertEqual(r["auction"],
                         "Similar plots 800–1,500 m² in Карпош, Скопје ask a median 55 €/m²; this one starts at 32 €/m².")
        h = r["html"]
        self.assertIn("Compared with", h)
        self.assertEqual(h.count('href="https://example.mk/'), 3)        # id 9 doesn't exist: skipped
        self.assertIn("Median of 113 listings", h)
        self.assertIn("40 days listed", h)
        # Sorted by €/m²: this ad (32), comparable 1 (50), median (55), comparable 0 (60), comparable 2 (70).
        order = [h.index(s) for s in ("This ad", "Плац 1", "Median of", "Плац 0", "Плац 2")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(r["gone"], "")                    # saved copy from an older run: ids may point elsewhere
        self.assertEqual(r["none"], "")
        self.assertNotIn("javascript:", r["unsafe"])
        self.assertNotIn("<b>x", r["unsafe"])

    def test_comparison_confidence_hint(self):
        few = dict(self.PLOT, comps=None, metrics=dict(self.PLOT["metrics"], **{"Compared against": "12 plots 800–1,500 m² (district)"}))
        near = dict(self.PLOT, metrics=dict(self.PLOT["metrics"], **{"Compared against": "92 plots of all sizes (district)"}))
        none = dict(self.PLOT, metrics=dict(self.PLOT["metrics"], **{"Compared against": "too few comparable plots nearby to judge the price"}))
        j = lambda x: json.dumps(x, ensure_ascii=False)
        r = self.run_js({"few": f"cmpHint({j(few)}).short", "city": f"cmpHint({j(self.PLOT)}).short",
                         "near": f"cmpHint({j(near)})", "none": f"cmpHint({j(none)}).short", "card": f"card({j(few)})"})
        self.assertEqual(r["few"], "based on 12 plots — rough guide")
        self.assertEqual(r["city"], "compared city-wide — rough guide")
        self.assertIsNone(r["near"])
        self.assertEqual(r["none"], "too few similar ads to judge the price")
        self.assertIn("based on 12 plots — rough guide", r["card"])

    def test_price_trends_render_accessibly_and_honestly(self):
        weeks = ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26", "2026-11-02", "2026-11-09", "2026-11-16",
                 "2026-11-23", "2026-11-30"]
        flat = {"key": "flats:Скопје:Скопје Центар", "label": "Skopje Centar flats",
                "w": [[2550, 160, 2.0, 3.0]] * 8 + [[2500, 150, 6.0, 4.0]],
                "v": {"dir": "flat", "pct": -0.4, "band": 1, "weeks": 9},
                "text": "Skopje Centar flats: asking prices flat over 9 weeks (±1%); 6% of ads cut their price this week."}
        early = {"key": "land:700", "label": "Land at 700 m+",
                 "w": [[None, 9, None, None]] * 5 + [[25, 16, 0.0, 30.0]] * 4,
                 "v": {"dir": "early", "weeks": 4, "need": 6},
                 "text": "Land at 700 m+: too early to tell (4 of the 6 weeks needed have enough ads)."}
        down = dict(flat, label="Bitola flats", v={"dir": "down", "pct": -3.4, "band": 2, "weeks": 9}, text="x")
        T = {"weeks": weeks, "partial": True, "baseline": True, "min_n": 15, "min_weeks": 6,
             "counts": [[w, 0 if i == 0 else 400, 300, 6400, 1.5] for i, w in enumerate(weeks)], "groups": [flat, early, down]}
        j = json.dumps(T, ensure_ascii=False)
        r = self.run_js({"html": f"trendsHtml({j})", "none": "trendsHtml(undefined) + trendsHtml({weeks:[]})",
                         "pill_down": f"trendPill({json.dumps(down['v'])})",
                         "gap": "sparkSvg([10, null, 12, 13])", "empty": "sparkSvg([null, null])"})
        h = r["html"]
        self.assertEqual(r["none"], "")
        self.assertIn("Asking prices flat over 9 weeks (±1%); 6% of ads cut their price this week.", h)
        self.assertIn("Flat ±1%", h)
        self.assertIn("Too early to tell", h)
        self.assertIn("2,500 €/m²", h)
        self.assertIn("25 €/m²", h)                                    # land medians keep their scale
        # every chart is an image with its numbers in words; weeks with too few ads say so
        self.assertEqual(h.count('role="img"'), 3 + 3)                  # 3 activity sparklines + 3 cards
        self.assertIn("5 Oct too few ads", h)
        self.assertIn("Skopje Centar flats, median asking € per m² by week: 5 Oct 2,550 €", h)
        self.assertIn("<caption", h)
        # the running week is left out of the activity counts (removals show after 3 days)
        self.assertIn("week of 23 Nov", h)
        self.assertIn("New ads by week: 5 Oct not yet known", h)       # tracking began: not "0 new"
        self.assertIn("Falling −3%", r["pill_down"])
        self.assertEqual(r["gap"].count("M"), 2)                       # a gap, not a line through the missing week
        self.assertEqual(r["empty"], "")

    def test_price_trend_styles_work_in_dark_mode(self):
        for cls in (".trd-card", ".trd-spark path", ".pill.trd-move"):
            self.assertIn(cls + "{", HTML)
        css = re.search(r"/\* weekly price trends.*?\n(.*?)\n\.status", HTML, re.S).group(1)
        self.assertNotRegex(css, r"#[0-9a-fA-F]{3,6}\b")               # colours come from theme tokens only


if __name__ == "__main__":
    unittest.main()
