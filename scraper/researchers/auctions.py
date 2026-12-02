"""Researcher 5 — Bailiff auctions (KIRSM register).

Flats, houses and land sold by bailiffs across North Macedonia, compared
with what similar property asks on the open market. Only sales whose date is
still ahead are shown.

Honest numbers: a starting price is not what the property costs you. The
comparison uses the all-in cost — start price + transfer tax (2–4% by
municipality, worst case assumed) + fees + a reserve for an occupant who has to
be moved out (unless the notice says it is vacant) + a refresh budget for a flat
or house nobody let you inspect — against what similar property *sells* for
(asking prices less a negotiation margin). A local comparison is required:
in Skopje that means the municipality, read from the cadastral area in the
notice ("КО Кисела Вода 1"); a Skopje-wide median says little about one flat.
"""
from __future__ import annotations

import re
from datetime import date

from .. import places
from ..market import Market, ppm2, total_price
from ..text import norm
from .common import base, clamp

NAME = "auctions"
TITLE = "Bailiff auctions — official sales below market"
ROUND_TXT = {1: "1st sale", 2: "2nd sale (lower start)", 3: "3rd sale (lowest start)"}

# Notice wording (normalised, Latin). "слободен од лица и предмети" = handed over empty.
_VACANT = re.compile(r"slobod\w* od lica|prazen od lica|ispraznet|nenaselen|bez lica i predmeti")
_TENANT = re.compile(r"(?<![a-z])(?:zakup\w*|naemat\w*|vo vladenie na dolznik\w*|ziveal\w*|ziveat|zivee)")
_UNBUILT = re.compile(r"idna gradba|predbelezuvanje na gradba|list za predbelezuvanje")
_KO = re.compile(r"(?<![\w.])(?:КО|K\.?O\.?)\s+(.+?)(?=\s+при\b|\s+издаден|,|\.|;|Продажбата|Почетната|$)", re.I)
_OUT_OF_TOWN = re.compile(r"von\s*grad")


def notice_area(note: str | None, city: str | None) -> tuple[str | None, bool]:
    """(Skopje municipality, outside the city?) from the cadastral area in the notice.
    'КО Кисела Вода 1' → ('Кисела Вода', False); 'КО Кучевиште - Вонград' → (None, True)."""
    m = _KO.search(note or "")
    if not m:
        return None, False
    ko = m.group(1)
    outside = bool(_OUT_OF_TOWN.search(norm(ko)))
    if city != places.SKOPJE or outside:
        return None, outside
    words = re.sub(r"[\d\-–]+", " ", ko)
    if norm(words).strip().startswith("centar"):
        return places.CENTAR, False
    return places.infer_district(words, city), False


def run(listings: list[dict], market: Market, cfg: dict) -> list[dict]:
    c = cfg["auctions"]
    today = date.today()
    out = []
    for l in listings:
        if l["deal"] != "auction" or l["kind"] not in c["kinds"] or not l.get("auction_date"):
            continue
        sale = date.fromisoformat(l["auction_date"])
        days_left = (sale - today).days
        if days_left < 0:
            continue
        price, area = total_price(l), l.get("area_m2")
        b = cfg.get("budget", {})
        # Land could be your own home; flats and houses at auction are business buys.
        limit = b.get("personal_home") if l["kind"] == "land" else b.get("business")
        if not price or price < c["min_price_eur"] or (limit and price > limit):
            continue
        extra = l.get("extra") or {}
        # Only a share of the property (e.g. 1/6 идеален дел): you'd co-own with strangers.
        if extra.get("share") and not c["include_partial_shares"]:
            continue
        note = extra.get("note") or ""
        notice = norm(" ".join(filter(None, [note, l.get("description")])))
        district, outside = notice_area(note, l.get("city"))
        district = district or l.get("district")
        unit = ppm2({**l, "deal": "sale"})          # sanity bounds of a normal sale
        rf = market.reference(l["kind"], "sale", l.get("city"), district, area)
        ref, samples, level = rf
        # Credible local comparison: the municipality, or a town small enough for one median.
        # Not the whole country, not "Skopje" as a whole, not a village filed under a town.
        skopje_wide = l.get("city") == places.SKOPJE and level == "city"
        local = bool(ref) and level in ("district", "city") and not skopje_wide and not outside
        raw = (1 - unit / ref) if (unit and ref and level != "national") else None

        # ---- all-in cost against what similar property sells for
        vacant = bool(_VACANT.search(notice))
        building = l["kind"] in ("apartment", "house")
        tax = price * c.get("transfer_tax", 0.04)
        fees = c.get("buyer_fees_eur", 300)
        occupancy = 0.0 if vacant else max(price * c.get("occupancy_reserve", 0.05), c.get("occupancy_reserve_min_eur", 1500))
        condition = (area or 0) * c.get("unseen_condition_eur_m2", 100) if building else 0.0
        all_in = price + tax + fees + occupancy + condition
        value = ref * area * c.get("asking_to_sale", 0.92) if (ref and area and level != "national") else None
        effective = (1 - all_in / value) if value else None

        rnd = l.get("auction_round")
        reasons = []
        # Starting price: 1st sale = court appraisal; 2nd = appraisal − 1/3; 3rd lower still.
        appraisal = price * {2: 1.5, 3: 2.0}.get(rnd or 1, 1.0)
        app_gap = (1 - (appraisal / area) / ref) if (ref and area and level != "national") else None
        if app_gap is not None and app_gap >= c.get("suspicious_appraisal_gap", 0.35):
            reasons.append(f"⚠ court appraisal ~{appraisal:,.0f} € is {app_gap:.0%} under local asking — usually a "
                           f"problem asset (basement, shared land, encumbrance): read the notice")
        if _UNBUILT.search(notice):
            reasons.append("⚠ not built yet (идна градба / предбележување): you buy a claim on an unfinished flat")
        if _TENANT.search(notice):
            reasons.append("⚠ the notice mentions a lease or the debtor living there — moving them out takes time")
        where = f"{l.get('city')} {district}" if district and level == "district" else l.get("city")
        if effective is not None:
            reasons.append(f"all-in ~{all_in:,.0f} € vs ~{value:,.0f} € for similar property in {where} "
                           f"({ref:,.0f} €/m² asking −{1 - c.get('asking_to_sale', 0.92):.0%}, {samples} listings): "
                           + (f"{effective:.0%} below" if effective > 0 else f"{-effective:.0%} above"))
            reasons.append(f"start {raw:.0%} {'below' if raw >= 0 else 'above'} asking; all-in adds tax "
                           f"{c.get('transfer_tax', 0.04):.0%} (2–4%), fees"
                           + (", an eviction reserve" if occupancy else "")
                           + (f", {c.get('unseen_condition_eur_m2', 100)} €/m² for unseen condition" if condition else ""))
        if outside:
            reasons.append("outside the town (вонград) — the town's prices don't apply")
        elif skopje_wide:
            reasons.append("compared with all of Skopje only — the notice doesn't say which municipality")
        elif ref is None or level == "national":
            reasons.append("too few comparable listings in the town to judge the price")
        if rnd and rnd > 1:
            reasons.append(ROUND_TXT[rnd] + " — the earlier round found no buyer")
        reasons.append(f"sale on {sale.strftime('%d.%m.%Y')} ({'today' if days_left == 0 else f'in {days_left} days'})")
        if building:
            reasons.append(("vacant per the notice" if vacant else "occupancy unknown")
                           + " · condition unknown — no viewing before the sale")
        if l["kind"] == "land":
            reasons.append("utilities unknown — check the notice and the cadastre")
        if extra.get("share"):
            reasons.append(f"⚠ only a {extra['share']} ownership share is sold — co-ownership")
        reasons.append("deposit 10% the day before; pay within 15 days or lose it; "
                       "check товари, third-party land and occupancy in the notice")

        if raw is not None and raw < c["max_premium"] * -1:
            continue    # starts far above market — not a deal at this round
        prep = 1.0 if days_left >= 7 else 0.6 if days_left >= 3 else 0.2      # time to read the file and see it
        quality = (1.0 if level == "district" else 0.8) * clamp(samples / 30) if local else 0.3 if ref else 0.0
        info = 0.5 * vacant + 0.5 * bool(l.get("description"))
        score = 100 * clamp(0.65 * clamp((effective or 0) / c.get("full_marks_discount", 0.35))
                            + 0.15 * quality + 0.10 * info + 0.10 * prep)
        score -= 10 * sum("⚠" in x for x in reasons)
        r = base(l)
        r.update({
            "score": round(clamp(score, 0, 100)),
            "district": district,
            "utilities": {"electricity": "unknown", "water": "unknown", "road": "unknown"} if l["kind"] == "land"
                         else {"electricity": "assumed", "water": "assumed", "road": "assumed"},
            "qualified": True,
            "comps": samples if local else 0,
            "_evidence": rf.evidence(unit) if raw is not None else None,
            "reasons": reasons,
            "auction_date": l["auction_date"],
            # What a top rating needs (read by rating.py).
            "auction": {"local": local, "vacant": vacant, "notice_text": bool(l.get("description")),
                        "effective_discount": round(effective, 3) if effective is not None else None,
                        "top": c.get("top", {})},
            "metrics": {
                "Starting price": round(price),
                "All-in cost est.": round(all_in),
                "Area (m²)": round(area) if area else None,
                "€/m²": round(unit) if unit else None,
                ("District" if level == "district" else "City") + " asking median €/m²":
                    round(ref) if (ref and level != "national") else None,
                # after costs and reserves, against a local comparison only
                "Below market": f"{effective:.0%}" if effective is not None and local and effective > 0 else None,
                "Start vs asking": f"{raw:.0%}" if raw is not None else None,
                "Sale date": sale.strftime("%d.%m.%Y"),
                "Days until sale": days_left,
                "Round": ROUND_TXT.get(rnd, "unknown"),
                "Court appraisal est.": round(appraisal),
                "Deposit (10%)": round(appraisal * 0.1),
                "Case no.": extra.get("case"),
                "Bailiff": extra.get("bailiff"),
            },
            "sort_value": effective or 0,
        })
        out.append(r)
    out.sort(key=lambda r: -r["score"])
    return out
