"""Researcher 2 — land to build a house or villa.

Skopje and Ohrid plots, plus plots anywhere in mountain areas. Electricity,
water and road access must be confirmed in the ad.
"""
from __future__ import annotations

from ..market import Market, ppm2, total_price
from ..text import KeywordSet, land_type, norm
from .common import _distance as r_dist
from .common import base, clamp, fmt_drive, text_of, utilities_ok, utilities_status

NAME = "land"
TITLE = "Land for a house / villa"


def run(listings: list[dict], market: Market, cfg: dict) -> list[dict]:
    c = cfg["land"]
    mountains = KeywordSet(c["mountain_keywords"])
    out = []
    for l in listings:
        if l["kind"] != "land" or l["deal"] != "sale" or l.get("abroad"):
            continue
        price, area = total_price(l), l.get("area_m2")
        budget = cfg.get("budget", {}).get("personal_home", c["max_price_eur"])
        if not price or not area or not (c["min_area_m2"] <= area <= c["max_area_m2"]) or price > budget:
            continue
        text = text_of(l)
        n = norm(text)
        peaks = mountains.find(n)
        high = (l.get("elevation") or 0) >= c.get("mountain_min_elevation", 700)
        in_city = l.get("city") in c["cities"]
        if not (in_city or peaks or high):
            continue

        ltype = l.get("land_type_confirmed") or land_type((l.get("fields") or {}).get("Тип на земјиште"), text)
        if c["require_building_land"] and ltype != "building":
            continue
        util = utilities_status(l, urban_assumed=False)
        if any(v == "no" for v in util.values()):
            continue
        qualified = utilities_ok(util, strict=c["require_all_utilities"])

        reasons = []
        unit = ppm2(l)
        rf = market.reference("land", "sale", l.get("city"), l.get("district"), area)
        ref, samples, level = rf
        # A national median is dominated by plots around Skopje: a village plot would
        # look "80% below market" just for being in a village. Only compare locally.
        discount = (1 - unit / ref) if (ref and unit and level != "national") else None
        if discount is not None and discount > 0:
            reasons.append(f"{discount:.0%} below the {rf.describe('land')} ({ref:.0f} €/m², {samples} listings)")
        if peaks:
            reasons.append("mountain area: " + ", ".join(peaks[:3]))
        if ltype == "building":
            reasons.append("building land (градежно)")
        elif ltype == "agricultural":
            reasons.append("⚠ agricultural — needs re-zoning to build")
        confirmed = [k for k, v in util.items() if v == "yes"]
        if confirmed:
            reasons.append("confirmed: " + ", ".join(confirmed))
        missing = [k for k, v in util.items() if v != "yes"]
        if missing:
            reasons.append("not mentioned: " + ", ".join(missing) + " — ask the seller")

        villa_size = 1.0 if 400 <= area <= 3000 else 0.6
        score = 100 * clamp(
            0.30 * clamp((discount or 0) / 0.5)
            + 0.35 * (len(confirmed) / 3)
            + (c["building_land_bonus"] / 100) * (ltype == "building")
            + 0.10 * villa_size
            + 0.10 * (1 if (peaks or high) else 0.6)
        )
        if ltype == "agricultural":
            score *= 0.7
        r = base(l)
        r.update({
            "score": round(score),
            "utilities": util,
            "qualified": qualified,
            "comps": samples if level and level != "national" else 0,
            "reasons": reasons,
            "metrics": {
                "Price": round(price),
                "Area (m²)": round(area),
                "€/m²": round(unit, 1) if unit else None,
                "Area median €/m²": round(ref, 1) if ref else None,
                "Below market": f"{discount:.0%}" if discount is not None else None,
                "Compared against": (f"{samples} plots {rf.band or 'of all sizes'} ({level})"
                                     if level and level != "national"
                                     else "too few comparable plots nearby to judge the price"),
                "Land type": {"building": "Building", "agricultural": "Agricultural"}.get(ltype, "Unknown"),
                "Region": "Mountain" if (peaks or high) else l.get("city"),
                "Altitude (m)": round(l["elevation"]) if l.get("elevation") is not None else None,
                "To Skopje": fmt_drive(r_dist(l, "skopje")),
                "To Ohrid": fmt_drive(r_dist(l, "ohrid")),
            },
            "sort_value": discount or 0,
        })
        if discount is not None:
            r["_evidence"] = rf.evidence(unit)      # the ads behind the median (export lists them)
        out.append(r)
    out.sort(key=lambda r: (not r["qualified"], -r["score"]))
    return out
