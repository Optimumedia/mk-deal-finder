"""Entry point:  python -m scraper.run [--full] [--no-scrape] [--max-pages N] [--detail-budget N]

1. Read search pages (all pages on a full sweep, only new ads otherwise).
2. Read detail pages for the most promising new listings.
3. Rebuild market medians, run the four researchers.
4. Write docs/data.json for the dashboard and send Telegram alerts.
"""
from __future__ import annotations

import argparse
import re
import logging
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import requests

from . import clean, export, feedback, geo, needs_info, notify, places, rating
from .db import DB, now
from .http import Blocked, PoliteSession
from .market import Market, ppm2
from .researchers.common import days_listed
from .researchers import airbnb, auctions, flip, land, motivated, weekend
from .sources import bank_ip, kirsm, nedviznosti, novel, reklama5, stb

# Which parser reads a listing's detail page.
DETAIL_PARSERS = {reklama5.SOURCE: reklama5.parse_detail, novel.SOURCE: novel.parse_detail}
from .text import (KeywordSet, altitude_in_text, classify_deal, detect_furnished, detect_utilities, is_abroad,
                   land_type, mentions_price_per_m2, needs_renovation, norm, price_by_agreement, price_in_text,
                   price_per_m2_in_text, redact)

ROOT = Path(__file__).resolve().parent.parent
RESEARCHERS = [airbnb, land, weekend, flip, motivated, auctions]
log = logging.getLogger("scraper")


# ----------------------------------------------------------------- normalise
# 1111, 9999, 11111111, 1234, 123456 … — typed to get past the form, not prices.
_PLACEHOLDER = re.compile(r"^(\d)\1{3,}$|^9{3,}$|^1234(5(6(7(8)?)?)?)?$")


def price_and_deal(raw, kind: str, area, title: str, desc: str = "") -> tuple[float | None, str | None, str]:
    """Return (price, price_note, deal), sorting out how the price is meant.

    Sellers often type a price per m² ("1.400 €" for a flat) or a placeholder
    ("1 €"). Left alone, these become fake 99% bargains and fake rentals.
    """
    text = f"{title} {desc}"
    if raw is None:
        return None, None, classify_deal(title, desc, None, kind)
    if kind == "land" and area and area >= 1000 and 3 <= raw <= 15:
        return raw, "per_m2", classify_deal(title, desc, None, kind)     # "10 €" for 6,200 m² = €10/m²
    if raw < 15 or _PLACEHOLDER.match(f"{raw:.0f}"):
        return None, "placeholder", classify_deal(title, desc, None, kind)
    if kind == "land":
        if raw < 400 or (raw < 3000 and mentions_price_per_m2(text)):
            return raw, "per_m2", classify_deal(title, desc, None, kind)
        return raw, None, classify_deal(title, desc, raw, kind)

    deal = classify_deal(title, desc, raw, kind)
    said_rent = classify_deal(title, desc, None, kind) == "rent"
    if said_rent and 3000 <= raw <= 200000 and 80 <= raw / 61.5 <= 3000:
        # "20.000 €" rent is 20,000 denars typed into the euro field.
        return round(raw / 61.5), "mkd_converted", "rent"
    if kind == "apartment" and raw < 60 and (said_rent or deal == "rent"):
        return raw, None, "short_term"                  # €25 "rent" in Ohrid is per night
    if deal == "sale" and raw < 6000:
        # Nobody sells a flat for €1,400 total: it's €/m², or meaningless.
        return (raw, "per_m2", deal) if (area and raw >= 150) else (None, "placeholder", deal)
    if deal == "rent" and not said_rent and area and raw / area > 12:
        # €1,200 for a 60 m² flat is a sale price per m², not a monthly rent.
        return raw, "per_m2", "sale"
    return raw, None, deal


_BUILT = ("apartment", "house", "weekend_house")


def reconcile_text_price(kind: str, price, note, area, title: str, desc: str,
                         mkd_per_eur: float = 61.5) -> tuple[float | None, str | None]:
    """Check the price field against what the seller wrote in the ad.

    - 'Cena..20000evra' while the field holds a placeholder / per-m² figure → the text total.
    - 'Цена 2250 евра/м2' or, for a flat, 'CENA 1400E' → a rate, never a €1,400 total.
      If the field total works out well under that rate, the rate wins (no fake bargains).
    - a €3–15 plot "price" with 'цена по договор' is a placeholder, not €5/m².
    """
    text = f"{title or ''}\n{desc or ''}"
    said_rent = classify_deal(title or "", desc or "", None, kind) in ("rent", "short_term")
    total = price_in_text(text, mkd_per_eur)
    if said_rent:
        # Rents: only fill a missing price. "Цена 20000" a month is denars (€325), not €20,000.
        if price is None and total and 80 <= total / mkd_per_eur <= 3000:
            return round(total / mkd_per_eur), "mkd_converted"
        return price, note
    per = price_per_m2_in_text(text, mkd_per_eur, unique=kind == "land")
    implied = False
    if kind in _BUILT and total and total < 6000:
        if not per and 300 <= total <= 4000:
            per, implied = total, True                  # nobody sells a flat for €1,400 total
        total = None
    if total and (price is None or note in ("placeholder", "per_m2", "from_text") or price < 0.1 * total):
        return total, "from_text"
    if per and area:
        if price is None or note in ("placeholder", "from_text"):
            return per, "per_m2"
        # The field total works out well under the rate the ad states: trust the rate.
        # (An implied rate must be in the same ballpark — "цена за паркинг 5000" isn't one.)
        if kind in _BUILT and note is None and price / area < 0.8 * per and not (implied and price / area < 0.5 * per):
            return per, "per_m2"
    if (kind == "land" and note == "per_m2" and price is not None and price <= 15
            and price_by_agreement(text) and not mentions_price_per_m2(text)):
        return None, "placeholder"
    return price, note


def _deal_for(price, note, area, title: str, desc: str, kind: str) -> str:
    # A rate says nothing about rent vs sale (€1,900/m² is not €1,900 a month): words only.
    return classify_deal(title, desc, price if note in (None, "from_text") else None, kind)


def land_area(area, title: str, desc: str):
    """A plot's size: the form's 999 / 1111 or a 10 m² "plot" is a placeholder —
    take the size from the ad ("1.5 dekari", "3047 m2") or leave it unknown."""
    if area and area >= 50 and not _PLACEHOLDER.match(f"{area:.0f}"):
        return area
    from .text import parse_area
    alt = parse_area(title) or parse_area(desc)
    return alt if alt and alt >= 50 else None


def normalise_card(card: dict) -> dict:
    card["title"] = redact(card["title"])
    card["price_eur"], card["price_note"], card["deal"] = price_and_deal(
        card["price_eur"], card["kind"], card["area_m2"], card["title"])
    card["abroad"] = is_abroad(card["title"])
    return card


def detail_update(listing: dict, d: dict) -> dict:
    title = redact(d.get("title") or listing["title"])
    desc = redact(d.get("description"))
    text = "\n".join(filter(None, [title, desc, d.get("address")]))
    fields = d.get("fields") or {}
    area = d.get("area_m2") or listing.get("area_m2")
    # "116 m² (35 m² inside + 81 m² terrace)": the interior is what's worth money.
    m = re.search(r"(?:vnatres[a-z]*|stanben[a-z]*|neto|korisn[a-z]*) (?:prostor|povrsin[a-z]*)[^0-9]{0,15}(\d+)",
                  norm(desc))
    if m and area and 0.35 * area <= float(m.group(1)) < 0.95 * area:
        area = float(m.group(1))
    cap = {"apartment": 400, "house": 1500, "weekend_house": 800}.get(listing["kind"])
    if cap and area and area > cap:
        from .text import parse_area
        alt = parse_area(title) or parse_area(desc)
        area = alt if alt and alt <= cap else None
    # Houses: "се продава куќа од 168м2" in the text beats a stored number that is
    # really the plot (600 m²). Only when the stored area is over twice as big.
    if listing["kind"] in ("house", "weekend_house") and area:
        hm = re.search(r"(?:kuk[a-z]*|vila|vikendic[a-z]*|objekt[a-z]*)(?: [a-z]+){0,3} "
                       r"(?:od|so povrsina od|so|povrsina|na) (\d{2,4}) ?(?:m2|m|kv|kvadrat)", norm(desc))
        if hm and 25 <= float(hm.group(1)) and area > 2 * float(hm.group(1)):
            area = float(hm.group(1))
    if listing["kind"] == "land":
        area = land_area(area, title, desc)
    raw = d.get("price_eur") if d.get("price_eur") is not None else listing.get("price_eur")
    price, note, deal = price_and_deal(raw, listing["kind"], area, title, desc)
    # The seller often writes the real price in the text ("Cena..20000evra") while
    # the price field holds a placeholder, denars, or a per-m² figure.
    fixed = reconcile_text_price(listing["kind"], price, note, area, title, desc)
    if fixed != (price, note):
        price, note = fixed
        deal = _deal_for(price, note, area, title, desc, listing["kind"])
    stated_alt = altitude_in_text(desc)
    upd = {
        "title": title,
        **({"elevation": stated_alt, "elevation_src": "text"} if stated_alt else {}),
        "description": desc,
        "fields": fields,
        "price_eur": price,
        "price_note": note,
        "area_m2": area,
        "rooms": d.get("rooms") or listing.get("rooms"),
        "address": redact(d.get("address")),
        "agency": int(bool(d.get("agency"))),
        "deal": deal,
        "utilities": detect_utilities(text),
        "furnished": _bool_int(detect_furnished(fields.get("Опрема", "") + " " + desc)),
        # Site field: "Реновиран(а)" = renovated; "За реновирање" = needs renovation.
        "renovation": int(needs_renovation(text) or "за реновир" in fields.get("Состојба", "").lower()),
        "land_type": land_type(fields.get("Тип на земјиште"), text) if listing["kind"] == "land" else None,
        "abroad": int(is_abroad(text)),
    }
    if d.get("city"):
        upd["city"] = d["city"]
    if d.get("district"):
        upd["district"] = d["district"]
    if d.get("posted"):
        upd["posted"] = d["posted"]             # original posting date (the card shows the last renewal)
    raw_desc = d.get("description") or ""
    # Only a page that has a pin sets one: a re-read without a map must not erase the
    # pin we already have (and the GPS altitude worked out from it).
    if d.get("lat") is not None and d.get("lng") is not None:
        upd["lat"], upd["lng"] = d["lat"], d["lng"]
    else:
        g = re.search(r"\b(4[0-2]\.\d{3,})[,\s]+(2[0-3]\.\d{3,})\b", raw_desc)      # before redact() eats it
        if g:
            upd["lat"], upd["lng"] = float(g.group(1)), float(g.group(2))
    upd["sold"] = int(bool(re.search(r"\b(продаден[оа]?|издаден[оа]?|prodaden[oa]?|izdaden[oa]?|sold|rented)\b",
                                     raw_desc[:200] + " " + str(fields.get("Статус", "")), re.I)))
    return upd


def _bool_int(v):
    return None if v is None else int(v)


# ----------------------------------------------------------------- scraping
def expand_queries(cfg: dict) -> list[tuple[str, int, int]]:
    out = []
    for q in cfg["scraper"]["queries"]:
        if q["city"] == "each":
            out += [(f"{q['name']}/{name}", q["cat"], cid) for cid, name in reklama5.CITIES.items()]
        else:
            out.append((q["name"], q["cat"], int(q["city"])))
    return out


def scrape_lists(db: DB, http: PoliteSession, cfg: dict, full: bool, max_pages_override: int | None,
                 stats: dict) -> None:
    """Read search pages; counts go into `stats` so a crash midway keeps them."""
    sc = cfg["scraper"]
    mkd = cfg["market"]["mkd_per_eur"]
    for name, cat, city in expand_queries(cfg):
        max_pages = max_pages_override or (sc["full_sweep_max_pages"] if full else sc["max_pages"])
        known_streak = 0
        seen_in_query: set[str] = set()
        for page in range(1, max_pages + 1):
            try:
                html = http.get(reklama5.search_url(cat, city, page))
            except requests.RequestException as e:
                log.warning("%s page %d failed, skipping it: %s", name, page, e)
                continue
            stats["pages"] += 1
            cards = reklama5.parse_list(html, cat, mkd)
            # Past the last page the site repeats earlier results — stop there.
            unseen = {c["source_id"] for c in cards if not c["promoted"]} - seen_in_query
            if not cards or not unseen:
                break
            seen_in_query |= unseen
            # Newest first: once a whole page is older than the limit, the rest is too.
            ages = [days_listed(c) for c in cards if not c["promoted"] and c.get("posted")]
            if ages and min(ages) > sc["max_listing_age_days"]:
                break
            cards = [c for c in cards if not c.get("posted") or days_listed(c) <= sc["max_listing_age_days"]]
            ts = now()
            fresh = 0
            for card in cards:
                is_new, changed = db.upsert_card(normalise_card(card), ts)
                stats["new"] += is_new
                stats["changed"] += changed
                fresh += is_new and not card["promoted"]
            db.conn.commit()
            known_streak = 0 if fresh else known_streak + 1
            if not full and known_streak >= sc["stop_after_known_pages"]:
                break
        log.info("%-28s pages so far %4d  new %4d  price changes %3d", name, stats["pages"], stats["new"], stats["changed"])


_NORM_COLS = ("source", "kind", "deal", "title", "description", "address", "fields", "price_eur", "price_note",
              "area_m2", "utilities", "land_type", "elevation", "elevation_src")


def rules_fingerprint(mkd_per_eur: float) -> str:
    """Changes whenever the text rules renormalise() applies change (text.py, or the
    run.py helpers it calls), so an edited rule re-reads every stored ad once."""
    import hashlib
    import inspect
    from . import text
    h = hashlib.sha1(inspect.getsource(text).encode())
    for fn in (renormalise, land_area, reconcile_text_price, _deal_for):
        h.update(inspect.getsource(fn).encode())
    h.update(f"{_PLACEHOLDER.pattern}|{reklama5.SOURCE}|{mkd_per_eur}".encode())
    return h.hexdigest()[:16]


def _norm_key(rules: str, r) -> str:
    import hashlib
    return hashlib.sha1(repr((rules, *(r[c] for c in _NORM_COLS))).encode()).hexdigest()[:16]


def renormalise(db: DB, cfg: dict) -> dict:
    """Re-read stored descriptions with the current rules: price, plot size,
    utilities, land type and altitude stated in the text. Cheap, no network; runs
    at the start of each run so parser improvements reach ads collected earlier
    (detail pages of old ads are rarely read again).

    Each ad remembers a key of (rules fingerprint, its inputs) from the last pass, so
    only new / changed ads are parsed — unless a rule changed, then all of them once.
    (Re-parsing all ~17k every run cost ~10 s of CPU, twice a day, for nothing.)"""
    import json
    stats = {"price": 0, "wanted": 0, "area": 0, "utilities": 0, "land_type": 0, "altitude": 0}
    mkd = cfg["market"]["mkd_per_eur"]
    rules = rules_fingerprint(mkd)
    cols = ", ".join(_NORM_COLS)
    where = "WHERE description IS NOT NULL AND description != '' AND deal != 'auction'"
    rows = [r for r in db.conn.execute(f"SELECT id, norm_key, {cols} FROM listings {where}")
            if r["norm_key"] != _norm_key(rules, r)]
    stats["checked"] = len(rows)
    for r in rows:
        title = r["title"] or ""
        if (desc := redact(r["description"])) != r["description"]:
            db.conn.execute("UPDATE listings SET description=? WHERE id=?", (desc, r["id"]))
        area = r["area_m2"]
        if r["kind"] == "land" and (new_area := land_area(area, title, desc)) != area:
            db.conn.execute("UPDATE listings SET area_m2=? WHERE id=?", (new_area, r["id"]))
            area = new_area
            stats["area"] += 1
        price, note = reconcile_text_price(r["kind"], r["price_eur"], r["price_note"], area, title, desc, mkd)
        if (price, note) != (r["price_eur"], r["price_note"]):
            # The site's own category stays authoritative for agency feeds.
            deal = r["deal"] if r["source"] != reklama5.SOURCE else _deal_for(price, note, area, title, desc, r["kind"])
            db.conn.execute("UPDATE listings SET price_eur=?, price_note=?, deal=? WHERE id=?",
                            (price, note, deal, r["id"]))
            stats["price"] += 1
        elif r["source"] == reklama5.SOURCE and r["deal"] in ("sale", "rent") and classify_deal(title, desc, None, r["kind"]) == "wanted":
            db.conn.execute("UPDATE listings SET deal='wanted' WHERE id=?", (r["id"],))   # "Kupuvam stan…"
            stats["wanted"] += 1
        if r["utilities"] is not None:          # only ads whose detail page was read
            util = json.dumps(detect_utilities("\n".join(filter(None, [title, desc, r["address"]]))))
            if util != r["utilities"]:
                db.conn.execute("UPDATE listings SET utilities=? WHERE id=?", (util, r["id"]))
                stats["utilities"] += 1
        if r["kind"] == "land" and r["land_type"] is not None:
            fields = json.loads(r["fields"] or "{}")
            lt = land_type(fields.get("Тип на земјиште"), "\n".join(filter(None, [title, desc, r["address"]])))
            if lt != r["land_type"]:
                db.conn.execute("UPDATE listings SET land_type=? WHERE id=?", (lt, r["id"]))
                stats["land_type"] += 1
        alt = altitude_in_text(desc)
        if alt and (r["elevation_src"] != "text" or r["elevation"] != alt):
            db.conn.execute("UPDATE listings SET elevation=?, elevation_src='text' WHERE id=?", (alt, r["id"]))
            stats["altitude"] += 1
    # Remember what each ad looks like now, so the next run skips it until it (or a rule) changes.
    ids = [r["id"] for r in rows]
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        now_rows = db.conn.execute(f"SELECT id, {cols} FROM listings WHERE id IN ({','.join('?' * len(chunk))})",
                                   chunk).fetchall()
        db.conn.executemany("UPDATE listings SET norm_key=? WHERE id=?",
                            [(_norm_key(rules, r), r["id"]) for r in now_rows])
    db.conn.commit()
    fixed = {k: v for k, v in stats.items() if k != "checked"}
    if any(fixed.values()):
        log.info("re-read descriptions with current rules: %s", ", ".join(f"{v} {k}" for k, v in fixed.items()))
    return stats


def scrape_kirsm(db: DB, http: PoliteSession, cfg: dict, stats: dict) -> None:
    """Bailiff sales: read pages until one holds only sales that are already over."""
    c = cfg.get("auctions", {})
    if not c.get("enabled", True):
        return
    mkd = cfg["market"]["mkd_per_eur"]
    seen = 0
    for page in range(1, c.get("max_pages", 30) + 1):
        try:
            html = http.get(kirsm.search_url(page))
        except requests.RequestException as e:
            log.warning("kirsm page %d failed: %s", page, e)
            break
        stats["pages"] += 1
        items = kirsm.parse_list(html, mkd)
        if not items:
            break
        ts = now()
        for it in items:
            is_new, changed = db.upsert_card(it, ts)
            stats["new"] += is_new
            stats["changed"] += changed
            db.apply_detail(f"{kirsm.SOURCE}:{it['source_id']}",
                            {k: it[k] for k in ("auction_date", "auction_round", "extra", "kind", "deal")}, ts)
            seen += 1
        db.conn.commit()
        if kirsm.all_past(items):
            break
    log.info("%-28s pages so far %4d  bailiff sales read %d", "auctions (KIRSM)", stats["pages"], seen)


def scrape_novel(db: DB, http: PoliteSession, cfg: dict, full: bool, stats: dict) -> None:
    """novelestate.com (big Skopje agency, mostly rentals). Pages aren't sorted
    by date, so the daily full sweep reads everything; other runs skim."""
    c = cfg.get("novel", {})
    if not c.get("enabled", True):
        return
    mkd = cfg["market"]["mkd_per_eur"]
    for deal, kind in (("rent", "apartment"), ("rent", "house"), ("sale", "apartment"), ("sale", "house"),
                       ("sale", "land")):
        seen: set[str] = set()
        for page in range(1, (c.get("full_max_pages", 110) if full else c.get("quick_pages", 3)) + 1):
            try:
                html = http.get(novel.search_url(deal, kind, page))
            except requests.RequestException as e:
                log.warning("novel %s/%s page %d failed: %s", deal, kind, page, e)
                break
            stats["pages"] += 1
            cards = novel.parse_list(html, mkd)
            unseen = {c["source_id"] for c in cards} - seen
            if not cards or not unseen:
                break
            seen |= unseen
            ts = now()
            for card in cards:
                card = normalise_card(card)
                card["deal"] = deal          # the list type is authoritative
                is_new, changed = db.upsert_card(card, ts)
                stats["new"] += is_new
                stats["changed"] += changed
            db.conn.commit()
    log.info("%-28s pages so far %4d  new %4d", "novelestate.com", stats["pages"], stats["new"])


def scrape_nedviznosti(db: DB, http: PoliteSession, cfg: dict, stats: dict, first_run: bool) -> None:
    """nedviznosti.com.mk via its sitemap (robots.txt forbids paginated search).
    Only pages whose <lastmod> changed are fetched, capped per run. Their terms
    forbid redistributing content: descriptions stay in the private database
    and photos are not stored, so neither reaches the public dashboard."""
    c = cfg.get("nedviznosti", {})
    if not c.get("enabled", True):
        return
    try:
        entries = nedviznosti.parse_sitemap(http.get(nedviznosti.SITEMAP_URL))
    except requests.RequestException as e:
        log.warning("nedviznosti sitemap failed: %s", e)
        return
    stats["pages"] += 1
    lastmods = dict(entries)
    todo = nedviznosti.changed_since(entries, db.sitemap_known())
    todo.sort(key=lambda u: lastmods.get(u) or "", reverse=True)          # newest changes first
    cap = c.get("backfill_per_run", 250) if first_run else c.get("per_run", 60)
    mkd = cfg["market"]["mkd_per_eur"]
    done = 0
    for url in todo[:cap]:
        try:
            html = http.get(url)
        except requests.RequestException as e:
            log.warning("nedviznosti %s failed: %s", url, e)
            continue
        stats["pages"] += 1
        db.sitemap_seen(url, lastmods.get(url))
        if not html:
            continue
        d = nedviznosti.parse_listing(html, url, mkd)
        deal = d.get("deal")
        card = normalise_card({**d, "image": None})     # no photos: their terms forbid redistribution
        if deal in ("sale", "rent", "short_term"):
            card["deal"] = deal                          # the site's own category is authoritative
        ts = now()
        is_new, changed = db.upsert_card(card, ts)
        stats["new"] += is_new
        stats["changed"] += changed
        db.apply_detail(f"{nedviznosti.SOURCE}:{card['source_id']}", {**detail_update(card, d), "deal": card["deal"]}, ts)
        done += 1
        if done % 25 == 0:
            db.conn.commit()
    db.conn.commit()
    log.info("%-28s pages so far %4d  %d changed listings read (%d waiting)", "nedviznosti.com.mk",
             stats["pages"], done, max(0, len(todo) - cap))


def bank_enabled(cfg: dict, key: str) -> bool:
    """[banks] <key> = true/false; the old [stb] enabled = … still works."""
    banks = cfg.get("banks") or {}
    if key in banks:
        return bool(banks[key])
    return bool((cfg.get(key) or {}).get("enabled", True))


def _store_bank_items(db: DB, items: list[dict], stats: dict, mod) -> None:
    ts = now()
    for it in items:
        is_new, changed = db.upsert_card(it, ts)
        stats["new"] += is_new
        stats["changed"] += changed
        db.apply_detail(f"{it['source']}:{it['source_id']}", mod.detail_fields(it), ts)
    db.conn.commit()


def scrape_stb(db: DB, http: PoliteSession, cfg: dict, stats: dict) -> None:
    """Stopanska banka's monthly list of property it owns and sells (2 requests)."""
    if not bank_enabled(cfg, "stb"):
        return
    try:
        url = stb.xlsx_url(http.get(stb.PAGE_URL))
        data = stb.fetch_bytes(http, url) if url else None
    except (requests.RequestException, Blocked) as e:     # a small extra source: never stop the run for it
        log.warning("stb bank list skipped: %s", e)
        return
    stats["pages"] += 1 + bool(url)
    items = stb.parse_xlsx(data) if data else []
    _store_bank_items(db, items, stats, stb)
    log.info("%-28s pages so far %4d  bank-owned properties %d", "Stopanska banka (bank sale)", stats["pages"],
             len(items))


def scrape_bank(db: DB, http: PoliteSession, cfg: dict, stats: dict, key: str) -> None:
    """Another bank's monthly IP report (PDF): sale page + newest report = 2 requests.
    Any failure (site down, robots.txt, layout change) only skips this bank."""
    bank = bank_ip.BANKS[key]
    if not bank_enabled(cfg, key):
        return
    try:
        page = http.get(bank_ip.encode_url(bank.page_url))
        stats["pages"] += 1
        url = bank_ip.report_link(page, bank)
        data = bank_ip.fetch_bytes(http, url) if url else None
        stats["pages"] += bool(data)
        items = bank_ip.parse_pdf(data, bank, cfg.get("market", {}).get("mkd_per_eur", 61.5)) if data else []
    except (requests.RequestException, Blocked) as e:
        log.warning("%s bank list skipped: %s", key, e)
        return
    except Exception:                                     # a broken PDF / new layout: log it, carry on
        log.exception("%s bank list could not be read", key)
        return
    if not url:
        log.warning("%s bank list: no report link on %s", key, bank.page_url)
    _store_bank_items(db, items, stats, bank_ip)
    log.info("%-28s pages so far %4d  bank-owned properties with a price %d", f"{bank.name} (bank sale)",
             stats["pages"], len(items))


def detail_priority(l: dict, cfg: dict, market: Market, land_kw: KeywordSet, urgent_kw: KeywordSet) -> float:
    """How likely is this listing to matter? Only >0 gets its detail page read."""
    title = norm(l.get("title"))
    p = 0.0
    if l["kind"] in ("apartment", "house") and l["deal"] in ("rent", "short_term") \
            and l.get("city") == cfg["airbnb"]["city"]:
        if l.get("price_eur") and cfg["airbnb"]["min_rent"] <= l["price_eur"] <= cfg["airbnb"]["max_rent"]:
            p = max(p, 3)     # a "short-term" ad at a monthly price is usually a mis-filed rental
        elif not l.get("price_eur") and l["deal"] == "rent":
            p = max(p, 1.0)   # "price on request" cards: the price is often in the description
    if l["kind"] == "apartment" and l["deal"] == "short_term" and l.get("city") == cfg["airbnb"]["city"]:
        p = max(p, 1.5)   # real nightly prices calibrate the Airbnb researcher
    if l["kind"] == "land" and l["deal"] == "sale":
        in_region = (l.get("city") in cfg["land"]["cities"] or land_kw.any(title)
                     or (l.get("elevation") or 0) >= cfg.get("weekend", {}).get("min_elevation", 700))
        # Land cards carry no area or utilities — the detail page is everything.
        p = max(p, (3.5 if l.get("price_eur") else 2.5) if in_region else 0.5)
    if l["kind"] in ("apartment", "house", "weekend_house") and l["deal"] == "sale":
        v = ppm2(l)
        ref, _, _ = market.reference(l["kind"], "sale", l.get("city"), l.get("district"), l.get("area_m2"))
        if v and ref and v < ref * (1 - cfg["flip"]["min_discount"] + 0.05):
            p = max(p, 2.5)
        elif l["kind"] == "weekend_house":
            p = max(p, 0.5)
        if l["kind"] in ("house", "weekend_house") and not l.get("area_m2") and l.get("price_eur") \
                and l["price_eur"] <= cfg.get("budget", {}).get("business", 10**9):
            p = max(p, 1.0)             # size unknown until the page is read; within budget, so worth it
    if l["deal"] == "sale" and (urgent_kw.any(title) or (l.get("site_old_price") or 0) > (l.get("price_eur") or 0)):
        p = max(p, 2)
    return p


def fetch_details(db: DB, http: PoliteSession, cfg: dict, budget: int) -> int:
    market = Market.from_config(db.market_rows(cfg["market"]["window_days"]), cfg["market"])
    land_kw = KeywordSet(cfg["land"]["mountain_keywords"])
    urgent_kw = KeywordSet(cfg["motivated"]["urgent_keywords"])
    queue = [(detail_priority(l, cfg, market, land_kw, urgent_kw), l) for l in db.pending_details()]
    max_age = cfg["scraper"]["max_listing_age_days"]
    queue = [x for x in queue if x[0] > 0 and days_listed(x[1]) <= max_age]
    # Re-read promising ads every week or so: sellers change the price or add facts.
    s = cfg["scraper"]
    stale = [(p * 0.6, l) for l in db.stale_details(s.get("refresh_details_days", 7))
             if (p := detail_priority(l, cfg, market, land_kw, urgent_kw)) >= 2.5]
    stale.sort(key=lambda x: (-x[0], x[1].get("detail_at") or ""))
    queue += stale[:s.get("refresh_details_per_run", 80)]
    # Highest priority first; within a priority the most recently posted ads
    # (first_seen is misleading on a backfill: later pages = older ads).
    queue.sort(key=lambda x: (-x[0], days_listed(x[1])))
    log.info("detail queue: %d listings worth reading, budget %d", len(queue), budget)
    done = 0
    for _, l in queue[:budget]:
        try:
            html = http.get(l["url"])
        except requests.RequestException as e:
            log.warning("detail %s failed: %s", l["url"], e)
            continue
        if not html:          # ad was removed
            db.conn.execute("UPDATE listings SET gone_at=? WHERE id=?", (now(), l["id"]))
            continue
        parse = DETAIL_PARSERS.get(l["source"])
        if parse is None:
            continue
        d = parse(html, cfg["market"]["mkd_per_eur"])
        db.apply_detail(l["id"], detail_update(l, d), now())
        done += 1
        if done % 25 == 0:
            db.conn.commit()
            log.info("  details %d/%d", done, min(budget, len(queue)))
    db.conn.commit()
    return done


# ----------------------------------------------------------------- analysis
def analyse(db: DB, cfg: dict) -> tuple[dict, Market]:
    m = cfg["market"]
    rows = db.market_rows(m["window_days"])
    places.fix_districts(rows)
    for r in rows:
        if places.centar_unconfirmed(r):
            r["district"] = None            # seller left the form default — compare city-wide instead
    market = Market.from_config(clean.dedupe(rows), m)
    max_age = cfg["scraper"]["max_listing_age_days"]
    listings = [l for l in db.active(cfg["scraper"]["stale_after_days"])
                if l["deal"] != "wanted" and not l.get("sold") and not l.get("gone_at")
                and (l["deal"] == "auction" or days_listed(l) <= max_age)]
    clean.add_real_age(listings, cfg["scraper"]["reklama5_ids_per_day"])
    clean.drop_shared_pins(listings)
    moved = places.fix_districts(listings)
    # Ads filed under the wrong town: the title names another town, or the pin is far away.
    refiled = 0
    for l in listings:
        if places.refile_by_gps(l):
            refiled += 1
        elif places.other_town(l):
            l["city_form"], l["city"], l["district"] = l.get("city"), None, None
            refiled += 1
    if refiled:
        log.info("clean-up: %d ads re-filed (pin or title says another town)", refiled)
    before = len(listings)
    listings = clean.dedupe(listings)
    facts, confirmed = feedback.load_overrides()
    n = feedback.apply_overrides(listings, facts, confirmed)
    if n or confirmed:
        log.info("seller info applied to %d listings (%d confirmed by you)", n, len(confirmed))
    log.info("clean-up: %d districts corrected from titles, %d duplicate ads merged", moved, before - len(listings))
    reposted = motivated.attach_history(listings, db.price_histories(), rows)
    log.info("price history attached; %d ads re-post an earlier ad for the same property", reposted)
    results = {}
    for r in RESEARCHERS:
        if cfg[r.NAME].get("enabled", True):
            results[r.NAME] = r.run(listings, market, cfg)
            log.info("researcher %-10s %4d deals (%d qualified)", r.NAME, len(results[r.NAME]),
                     sum(1 for x in results[r.NAME] if x["qualified"]))
    by_id = {l["id"]: l for l in listings}
    return needs_info.annotate(results, by_id, cfg), market, by_id


PRIVATE_JSON = ROOT / "data" / "private.json"


def write_outputs(db: DB, cfg: dict, results: dict, market: Market, by_id: dict, public: bool = True) -> dict:
    """Write docs/data.json (public, published) and data/private.json (yours: votes,
    seller facts and personalised scores; git-ignored, served only on your PC).
    Returns the private results (what alerts are based on)."""
    votes = feedback.load_votes()
    if public:
        pub = needs_info.public(rating.rate_all(feedback.apply(results, votes, personalize=False)))
        reviewed = {e["listing_id"] for e in feedback.load_pipeline()}
        pub = {k: [x for x in v if x["id"] not in reviewed] for k, v in pub.items()}
        export.write(ROOT / "docs" / "data.json", pub, market, db, cfg, RESEARCHERS)
    private = rating.rate_all(feedback.apply(results, votes, rejections=feedback.load_rejections(), listings=by_id))
    private = feedback.annotate_mine(private)
    # Deals you marked 👍 / ✅ leave the lists and live in My pipeline.
    lists, pipeline = feedback.take_pipeline(private)
    export.write(PRIVATE_JSON, lists, market, db, cfg, RESEARCHERS,
                 extra={"rejected": feedback.rejected_list(), "pipeline": pipeline})
    return lists, pipeline


def rescore(cfg: dict | None = None) -> None:
    """Re-score from the database without scraping and refresh data/private.json
    (the "↻ Re-score now" button on your private dashboard)."""
    import shutil
    import sqlite3
    import tempfile
    cfg = cfg or tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    # Work on a snapshot: a scheduled run may be writing the live database.
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "snapshot.db"
        src = sqlite3.connect((ROOT / "data" / "deals.db").as_uri() + "?mode=ro", uri=True, timeout=120)
        dst = sqlite3.connect(snap)
        src.backup(dst)
        dst.close()
        src.close()
        db = DB(snap)
        results, market, by_id = analyse(db, cfg)
        write_outputs(db, cfg, results, market, by_id, public=False)
        db.conn.close()


def is_due(db_path: str | Path, cfg: dict) -> tuple[bool, str]:
    """Catch-up check (the logon / hourly catch-up task): was a scheduled slot missed?"""
    import sqlite3
    from . import ops
    if ops.RunLock(Path(db_path).parent / "run.lock").held_elsewhere():
        return False, "a run is in progress"
    if not Path(db_path).exists():
        return True, "no database yet"
    con = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        runs = con.execute("SELECT started_at, status FROM runs ORDER BY id DESC LIMIT 20").fetchall()
    finally:
        con.close()
    slots = tuple(cfg.get("ops", {}).get("slots", ops.SLOTS))
    slot = ops.missed_slot(datetime.now().astimezone(), runs, slots)
    if slot is None:
        return False, "the last scheduled run went fine"
    return True, f"the {slot:%H:%M} run on {slot:%d %b} was missed or cut short"


def run_health(db: DB, run_id: int, mode: str, started: str, sources: dict, details: dict, counter, http,
               db_path: str | Path) -> tuple[dict, list[dict]]:
    """Per-source counts for this run, plus which sources look broken against their recent average."""
    from . import ops
    seen = db.seen_since(started)
    for src, c in sources.items():
        c["seen"] = seen.get(src, 0)
        c["warnings"] = counter.warnings.get(src, 0)
    broken = ops.broken_sources(sources, db.source_history(mode, before_id=run_id))
    for b in broken:
        sources[b["source"]]["broken"] = True
    if details:
        details["queue"] = counter.detail_queue
        details["warnings"] = counter.warnings.get("details", 0)
        if ops.details_look_broken(details.get("read", 0), details["queue"], details.get("budget", 0)):
            broken.append({"source": "details", "seen": details.get("read", 0), "usual": None,
                           "why": f"only {details.get('read', 0)} of {min(details['queue'], details['budget'])} "
                                  "detail pages could be read"})
    health = {"sources": sources, "details": details, "http": http.stats() if http else None,
              "warnings_by_step": dict(counter.warnings),
              "db_mb": ops.file_mb(db_path), "wal_mb": ops.file_mb(str(db_path) + "-wal")}
    return health, broken


def main(argv=None) -> int:
    from . import ops
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true", help="read every page (default: automatic, once a day)")
    ap.add_argument("--quick", action="store_true", help="only new ads, even if a full sweep is due")
    ap.add_argument("--no-scrape", action="store_true", help="skip the network; re-run analysis + export only")
    ap.add_argument("--max-pages", type=int, help="cap pages per query (testing)")
    ap.add_argument("--detail-budget", type=int, help="override detail pages per run")
    ap.add_argument("--is-due", action="store_true",
                    help="only check whether a scheduled run was missed (exit 0 = run now, 1 = not needed)")
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--db", default=str(ROOT / "data" / "deals.db"))
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S", stream=sys.stdout)
    cfg = tomllib.loads(Path(args.config).read_text(encoding="utf-8"))
    if args.is_due:
        due, why = is_due(args.db, cfg)
        print(f"catch-up {'needed' if due else 'not needed'}: {why}")
        return 0 if due else 1

    # One run at a time. Two scheduled tasks catching up at boot used to start
    # together and fail each other with "database is locked" (9 runs in Oct-Nov 2026).
    lock = ops.RunLock(Path(args.db).parent / "run.lock")
    if not lock.acquire():
        log.warning("another run is still going; this one is skipped")
        return 3
    counter = ops.Counter()
    logging.getLogger().addHandler(counter)
    ops.keep_awake()                 # no idle sleep mid-run (a sleeping PC pauses the run for hours)
    try:
        return _run(args, cfg, counter)
    finally:
        ops.keep_awake(False)
        logging.getLogger().removeHandler(counter)
        lock.release()


def _run(args, cfg: dict, counter) -> int:
    import time as _time
    from . import ops
    import os as _os
    t_start = _time.monotonic()
    # First line of every run, so the log shows when Python really started and each
    # startup step below is timed: a silence before "run #N" is always explained.
    log.info("starting (pid %d)", _os.getpid())
    timed = ops.StepTimer()
    timed("settings", notify.load_settings)
    sc = cfg["scraper"]
    db = timed("open DB", DB, args.db)
    first_run = not db.has_completed_run()     # backfill until one run has succeeded
    # Full sweep once a day: whenever the last one is older than ~20 h — so a PC
    # that slept through the morning slot still gets its full sweep when it wakes up.
    since = db.hours_since_full_sweep()
    full = args.full or first_run or (not args.quick and (since is None or since >= sc["full_sweep_every_hours"]))
    mode = "rescore" if args.no_scrape else ("full" if full else "quick")

    norm = timed("re-read descriptions", renormalise, db, cfg)
    timed.note(f"{norm['checked']:,} new/changed ads" if isinstance(norm, dict) and "checked" in norm else "")
    run_id = timed("start run", db.start_run)
    log.info(timed.summary())
    if timed.idle() > 120:
        log.warning("startup took %s but only %.0f s of that was work: the process was paused "
                    "(PC asleep / Modern Standby) or waiting on a lock or the disk",
                    ops._secs(timed.wall()), timed.wall() - timed.idle())
    started = db.run_started(run_id)
    status, message, stats, details = "ok", "", {"pages": 0, "new": 0, "changed": 0}, 0
    sources: dict = {}
    detail_info: dict = {}
    http = None

    def step(name: str, fn, *a):
        """Run one source; its pages / new / changed / seconds go into the health summary."""
        counter.phase = name
        before, t0 = dict(stats), _time.monotonic()
        try:
            fn(*a)
        finally:
            sources[name] = {k: stats[k] - before[k] for k in ("pages", "new", "changed")}
            sources[name]["seconds"] = round(_time.monotonic() - t0)

    if not args.no_scrape:
        http = PoliteSession(sc["delay_seconds"], sc["jitter_seconds"], sc["timeout_seconds"])
        log.info("run #%d — %s sweep", run_id, mode)
        try:
            step("reklama5", scrape_lists, db, http, cfg, full, args.max_pages, stats)
            if cfg.get("auctions", {}).get("enabled", True):
                step("kirsm", scrape_kirsm, db, http, cfg, stats)
            if cfg.get("novel", {}).get("enabled", True):
                step("novel", scrape_novel, db, http, cfg, full, stats)
            if cfg.get("nedviznosti", {}).get("enabled", True):
                step("nedviznosti", scrape_nedviznosti, db, http, cfg, stats, first_run)
            if bank_enabled(cfg, "stb"):
                step("stb", scrape_stb, db, http, cfg, stats)
            for key in bank_ip.BANKS:                       # TTK, Sparkasse: monthly PDF lists
                if bank_enabled(cfg, key):
                    step(key, scrape_bank, db, http, cfg, stats, key)
            budget = args.detail_budget or (sc["backfill_detail_budget"] if first_run else sc["detail_budget"])
            counter.phase, t0 = "details", _time.monotonic()
            details = fetch_details(db, http, cfg, budget)
            detail_info = {"read": details, "budget": budget, "seconds": round(_time.monotonic() - t0)}
        except Blocked as e:
            status, message = "blocked", str(e)
            log.error("STOPPED — the site is refusing automated requests: %s", e)
        except Exception as e:     # still analyse + publish what we have
            status, message = "error", f"{type(e).__name__}: {e}"[:300]
            log.exception("run failed — publishing what was collected")
        counter.phase = "geo"
        try:
            geo.enrich(db, cfg)                     # altitude + distances (free services, own servers)
        except Exception:                           # never let it stop a run
            log.exception("altitude / distance lookup failed")
        db.prune(sc["prune_after_days"])

    counter.phase = "analyse"
    results, market, by_id = analyse(db, cfg)
    if args.no_scrape:
        health, broken = {"db_mb": ops.file_mb(args.db)}, []
    else:
        health, broken = run_health(db, run_id, mode, started, sources, detail_info, counter, http, args.db)
    note = ops.plain_summary(broken)
    if note and status == "ok":
        message = f"Looks broken: {note}"
    db.finish_run(run_id, status=status, mode=mode, pages=stats["pages"], details=details,
                  new_listings=stats["new"], price_changes=stats["changed"], message=message,
                  duration_s=round(_time.monotonic() - t_start), warnings=counter.total(),
                  broken=note or None, health=health)
    counter.phase = "publish"
    private, pipeline = write_outputs(db, cfg, results, market, by_id)
    notify.send(private, db, cfg, RESEARCHERS)
    notify.send_due(pipeline, db)
    if status != "ok":
        notify.send_status(
            f"⚠️ MK Deal Finder run #{run_id} {status.upper()} after {stats['pages']} pages.\n{message}\n\n"
            + ("The site is refusing automated requests; the scraper stopped instead of forcing its way in. "
               "It will try again at the next scheduled time." if status == "blocked"
               else "Data collected before the error was still published. Details: data\\local-run.log"),
            db, key=f"run-{status}")             # once a day: later failures that day stay quiet
    elif note:
        notify.send_status(
            f"⚠️ MK Deal Finder run #{run_id}: a source looks broken.\n{note}\n\n"
            "The run finished and the dashboard is updated, but this source probably changed its pages "
            "(or is down), so its deals may be missing until the scraper is fixed.")
    if not args.no_scrape:
        log.info("health: %s", ", ".join(
            f"{k} {v.get('seen', 0)} ads/{v['pages']} pages/{v['seconds']}s" for k, v in sources.items())
            + (f", details {detail_info.get('read', 0)} of queue {detail_info.get('queue')}" if detail_info else "")
            + f", {counter.total()} warnings, took {round((_time.monotonic() - t_start) / 60)} min, "
              f"DB {health.get('db_mb')} MB" + (f" — LOOKS BROKEN: {note}" if note else ""))
    db.close(vacuum=datetime.now(timezone.utc).weekday() == 6 and full)     # Sunday full sweep only
    log.info("done: %s", status)
    return 0 if status == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
