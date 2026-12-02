"""Instant verdict on a deal you found yourself (Facebook, Viber, a friend…).

Forward or paste the post — or a Reklama5 link — to the Telegram bot. It
pulls out price, area, type and place and runs the lead through exactly what
a scraped ad goes through: the same market (built like run.analyse: recency
window, evidence weights, dedupe, minimum samples), the same researchers,
your votes and rejections, and the same rating. So a forwarded ad gets the
verdict it would get on your dashboard, plus what's still unknown.

Nothing here is published: leads you forward stay on your PC (posts from
closed groups don't belong on a public website).
"""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import clean, feedback, needs_info, places, rating
from .db import DB
from .market import Market, ppm2
from .places import infer_district
from .text import detect_utilities, mentions_price_per_m2, norm, parse_area, parse_price, parse_rooms

ROOT = Path(__file__).resolve().parent.parent
DEALS_DB = ROOT / "data" / "deals.db"
log = logging.getLogger("quick_check")
_KIND = [("land", re.compile(r"(?<![a-z])(plac|placot|parcel|zemjist|niva|lozje|livada)", re.I)),
         ("weekend_house", re.compile(r"(?<![a-z])(vikend|vikendic)", re.I)),
         ("house", re.compile(r"(?<![a-z])(kuk|kuka|vila|shtepi|house)", re.I)),
         ("apartment", re.compile(r"(?<![a-z])(stan|stanot|apartman|garsonjer|studio|banes|flat|dupleks|penthaus)", re.I))]
_CITY_WORDS = {
    "Скопје": ["skopje", "скопје"], "Охрид": ["ohrid", "охрид"], "Битола": ["bitola", "битола"],
    "Струга": ["struga", "струга"], "Тетово": ["tetovo", "тетово"], "Куманово": ["kumanovo", "куманово"],
    "Прилеп": ["prilep", "прилеп"], "Велес": ["veles", "велес"], "Штип": ["stip", "штип"],
    "Струмица": ["strumica", "струмица"], "Гевгелија": ["gevgelija", "гевгелија"], "Гостивар": ["gostivar", "гостивар"],
    "Кочани": ["kocani", "кочани"], "Кавадарци": ["kavadarci", "кавадарци"], "Крушево": ["krusevo", "крушево"],
    "Маврово": ["mavrovo", "маврово"], "Берово": ["berovo", "берово"],
}
CACHE_SECONDS = 3600
_market_cache: dict[str, tuple[float, Market]] = {}


def build_market(rows: list[dict], cfg: dict, now: datetime | None = None) -> Market:
    """The market exactly as run.analyse builds it from db.market_rows():
    districts fixed from titles, unconfirmed "Centar" compared city-wide,
    duplicates merged, then Market.from_config (window, weights, min samples)."""
    places.fix_districts(rows)
    for r in rows:
        if places.centar_unconfirmed(r):
            r["district"] = None
    return Market.from_config(clean.dedupe(rows), cfg["market"], now=now)


def market_rows(cfg: dict, db_path: Path | None = None) -> list[dict]:
    """db.market_rows() on a read-only connection (the bot never writes deals.db)."""
    path = Path(db_path or DEALS_DB)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        return DB.market_rows(SimpleNamespace(conn=conn), cfg["market"]["window_days"])


def market(cfg: dict, db_path: Path | None = None) -> Market:
    """Market built from the scraped listings (cached for an hour)."""
    key = str(db_path or DEALS_DB)
    hit = _market_cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    mkt = build_market(market_rows(cfg, db_path), cfg)
    _market_cache[key] = (time.time(), mkt)
    return mkt


def extract(text: str) -> dict:
    n = norm(text)
    kind = next((k for k, rx in _KIND if rx.search(n)), "apartment")
    city = next((c for c, words in _CITY_WORDS.items() if any(re.search(rf"(?<![a-z]){norm(w).strip()}", n) for w in words)),
                None)
    district = infer_district(text, city or "Скопје")
    if district and not city:
        city = "Скопје"
    area = parse_area(text)
    from .run import price_and_deal          # same price/deal rules as the scraper
    price, note, deal = price_and_deal(parse_price(text), kind, area, text)
    if price and note is None and price < 6000 and mentions_price_per_m2(text):
        note, deal = "per_m2", "sale"         # "1.500 €/m²" said explicitly
    return {"kind": kind, "city": city, "district": district, "price_eur": price, "price_note": note,
            "area_m2": area, "rooms": parse_rooms(text), "deal": deal,
            "utilities": detect_utilities(text), "title": text[:120]}


def as_listing(lead: dict, text: str = "", url: str | None = None) -> dict:
    """The lead shaped like a scraped listing whose detail page has been read
    (you forwarded the whole post), so the researchers treat it the same way."""
    ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    digest = hashlib.sha1((url or text or lead.get("title") or "").encode("utf-8")).hexdigest()[:12]
    return {"id": f"quick:{digest}", "source": "quick", "source_id": digest, "url": url or "",
            "description": text or None, "fields": {}, "abroad": 0, "agency": None, "image": None,
            "first_seen": ts, "last_seen": ts, "detail_at": ts, **lead}


def evaluate(lead: dict, cfg: dict, mkt: Market, text: str = "", url: str | None = None,
             personalize: bool = True) -> dict:
    """{researcher: [rated result]} — run.analyse + write_outputs for one lead."""
    from .run import RESEARCHERS
    listing = as_listing(lead, text, url)
    by_id = {listing["id"]: listing}
    results = {}
    for r in RESEARCHERS:
        if cfg.get(r.NAME, {}).get("enabled", True):
            try:
                found = r.run([dict(listing)], mkt, cfg)
            except Exception:                # one researcher choking on a forwarded post must not stop the rest
                log.exception("quick check: researcher %s failed", r.NAME)
                continue
            if found:
                results[r.NAME] = found
    results = needs_info.annotate(results, by_id, cfg)
    if personalize:
        try:
            results = feedback.apply(results, feedback.load_votes(), rejections=feedback.load_rejections(),
                                     listings=by_id)
        except Exception:
            log.exception("quick check: your votes could not be applied")
    return {k: v for k, v in rating.rate_all(results).items() if v}


def _price_line(lead: dict, mkt: Market, deal: str) -> tuple[str | None, bool]:
    """'1,450 €/m² vs typical 1,900 €/m² in Карпош (…): 24% below' — and whether a local comparison exists."""
    unit = ppm2({**lead, "deal": deal})
    if not unit:
        return None, False
    rf = mkt.reference(lead["kind"], deal, lead.get("city"), lead.get("district"), lead.get("area_m2"))
    ref, n, level = rf
    if not ref or level == "national":
        return "Not enough comparable listings in that area yet to judge the price.", False
    diff = 1 - unit / ref
    where = lead["district"] if level == "district" else lead["city"]
    size = f" ({rf.band})" if rf.band else ""
    return (f"{unit:,.0f} €/m² vs typical {ref:,.0f} €/m² in {where}{size} ({n} listings): "
            f"{'%d%% below' % round(diff * 100) if diff > 0 else '%d%% above' % round(-diff * 100)}"), True


TITLES = {"airbnb": "Airbnb arbitrage", "land": "Land for a house", "weekend": "Weekend house", "flip": "Fix & flip",
          "motivated": "Motivated seller", "auctions": "Bailiff auction"}


def verdict(lead: dict, mkt: Market, cfg: dict | None = None, text: str = "", url: str | None = None,
            personalize: bool = True) -> str:
    k, deal = lead["kind"], lead["deal"] if lead["deal"] in ("sale", "rent") else "sale"
    where = ", ".join(x for x in (lead.get("district"), lead.get("city")) if x)
    lines = [f"🔎 Quick check — {k.replace('_', ' ')} for {deal}" + (f" in {where}" if where else "")]
    total = lead["price_eur"] * lead["area_m2"] if lead.get("price_note") == "per_m2" and lead.get("area_m2") else lead["price_eur"]
    facts = []
    if total:
        facts.append(f"price {total:,.0f} €" + ("/month" if deal == "rent" else ""))
    if lead.get("area_m2"):
        facts.append(f"{lead['area_m2']:.0f} m²")
    if lead.get("rooms"):
        facts.append(f"{lead['rooms']:g} rooms")
    if facts:
        lines.append(" · ".join(facts))
    missing = []
    if not total:
        missing.append("the price")
    if not lead.get("area_m2"):
        missing.append("the area (m²)")
    if not lead.get("city"):
        missing.append("the town / neighbourhood")
    price_line, _ = _price_line(lead, mkt, deal)
    if price_line:
        lines.append(price_line)
    questions: list[str] = []
    if cfg is not None:
        rated = evaluate(lead, cfg, mkt, text, url, personalize)
        best = sorted(((x, r) for r, items in rated.items() for x in items),
                      key=lambda p: (p[0]["rating"]["rank"], -p[0].get("score", 0)))
        if best:
            lines.append("")
            for x, r in best:
                status = " · ❓ needs info" if x.get("status") == "needs_info" else ""
                lines.append(f"{rating.label(x)} — {TITLES.get(r, r)} (score {x.get('score', 0)}){status}")
                for why in (x.get("reasons") or [])[:3]:
                    lines.append(f"  • {why}")
                questions += [q for q in x.get("questions") or [] if q not in questions]
        else:
            lines.append("None of the researchers would list it (outside their budget, size, area or "
                         "discount filters), so it wouldn't show on your dashboard.")
    if k == "land":
        u = lead["utilities"]
        unknown = [name for key, name in (("electricity", "electricity"), ("water", "water"), ("road", "road access"))
                   if u.get(key) is not True]
        if unknown and not questions:
            missing.append(", ".join(unknown) + " (not confirmed)")
    if missing:
        lines.append("❓ Still unknown: " + "; ".join(missing))
    if questions:
        lines.append("Ask the seller:\n" + "\n".join(f"• {q}" for q in questions[:5]))
    return "\n".join(lines)
