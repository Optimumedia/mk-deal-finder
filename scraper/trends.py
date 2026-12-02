"""Weekly asking-price trends, to help time an offer.

For each week (Monday–Sunday, UTC) we take every for-sale ad that was on the
market that week, at the price it asked that week, and apply the same rules as
the market medians (scraper/market.py): plausible €/m² only, one-off sightings
left out, districts corrected from titles, duplicate ads merged, trimmed
median, and a week only counts when it has enough ads and its median is pinned
down. Then:

- a trend is only called once there are MIN_WEEKS such weeks; before that the
  dashboard says "too early to tell";
- "flat" means the change over the period is within the week-to-week wobble
  of the medians (the ± shown);
- weekly counts of new ads, ads taken down and price cuts (share of the ads on
  the market that week that lowered their price).

Asking prices, not sale prices. The result is small (a few KB) and goes into
docs/data.json as "trends".
"""
from __future__ import annotations

import logging
import math
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from statistics import median

from . import clean, places
from .market import evidence_weight, is_stable, median_range, ppm2, robust_median

log = logging.getLogger(__name__)

MIN_WEEKS = 6           # weeks with enough ads before any trend is called
MAX_WEEKS = 12          # weeks kept in the export
GONE_AFTER_DAYS = 3     # not seen for this long (daily full sweeps) = taken down
CUT_MIN, CUT_MAX = 0.005, 0.5   # a drop of 0.5%–50%; bigger "cuts" are typos being fixed
MAX_NOISE = 0.15        # weekly medians uncertain by more than ±15%: too noisy to call

NAMES = {"Скопје": "Skopje", "Охрид": "Ohrid", "Битола": "Bitola", "Тетово": "Tetovo", "Куманово": "Kumanovo",
         "Струга": "Struga", "Скопје Центар": "Centar", "Карпош": "Karpoš", "Аеродром": "Aerodrom",
         "Кисела Вода": "Kisela Voda", "Ѓорче Петров": "Gjorče Petrov", "Гази Баба": "Gazi Baba", "Чаир": "Čair",
         "Бутел": "Butel", "Илинден": "Ilinden", "Автокоманда": "Avtokomanda", "Петровец": "Petrovec"}
SKOPJE = "Скопје"
FLAT_TOWNS = ["Охрид", "Битола", "Тетово", "Куманово", "Струга"]
KINDS = ("apartment", "house", "land", "weekend_house")


def _when(ts):
    d = datetime.fromisoformat(ts)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def monday(d: datetime) -> datetime:
    d = d.astimezone(timezone.utc)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) - timedelta(days=d.weekday())


def groups() -> list[tuple[str, str, callable]]:
    """(key, plain label, row filter). Skopje municipalities are added in build()
    once we know which ones have enough ads."""
    flat = lambda r: r["kind"] == "apartment"
    out = [("flats:Скопје", "Skopje flats (all)", lambda r: flat(r) and r.get("city") == SKOPJE)]
    out += [(f"flats:{c}", f"{NAMES[c]} flats", (lambda c: lambda r: flat(r) and r.get("city") == c)(c))
            for c in FLAT_TOWNS]
    out += [("land:Скопје", "Skopje land", lambda r: r["kind"] == "land" and r.get("city") == SKOPJE),
            ("land:Охрид", "Ohrid land", lambda r: r["kind"] == "land" and r.get("city") == "Охрид"),
            ("land:700", "Land at 700 m+", lambda r: r["kind"] == "land" and (r.get("elevation") or 0) >= 700),
            ("weekend", "Weekend houses", lambda r: r["kind"] == "weekend_house")]
    return out


def theil_sen(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Robust straight line (median of pairwise slopes): one odd week can't tilt it."""
    slopes = [(ys[j] - ys[i]) / (xs[j] - xs[i]) for i in range(len(xs)) for j in range(i + 1, len(xs)) if xs[j] != xs[i]]
    b = median(slopes) if slopes else 0.0
    return b, median(y - b * x for x, y in zip(xs, ys))


def verdict(weeks: list, min_weeks: int = MIN_WEEKS) -> dict:
    """Trend from weekly points [median, n, cut%, ci_halfwidth%] (median None = too few ads).
    Returns {"dir": up|down|flat|early, "pct": change %, "band": ± %, "weeks": k}."""
    pts = [(i, w[0], w[3]) for i, w in enumerate(weeks) if w and w[0]]
    k = len(pts)
    if k < min_weeks:
        return {"dir": "early", "weeks": k, "need": min_weeks}
    noise = median(p[2] for p in pts) / 100
    if noise > MAX_NOISE:
        return {"dir": "early", "weeks": k, "need": min_weeks, "noisy": round(noise * 100)}
    xs, ys = [p[0] for p in pts], [math.log(p[1]) for p in pts]
    b, a = theil_sen(xs, ys)
    resid = [y - (a + b * x) for x, y in zip(xs, ys)]
    sd = 1.4826 * median(abs(r - median(resid)) for r in resid)
    change = math.exp(b * (xs[-1] - xs[0])) - 1
    # The ± is the larger of the week-to-week wobble around the line and half the
    # sampling uncertainty of a weekly median (weeks share most of their ads, so
    # the wobble alone would understate it). Never below 1%.
    band = round(100 * max(0.01, 2 * sd, noise / 2))
    pct = round(change * 100, 1)
    d = "flat" if round(abs(pct)) <= band else ("up" if pct > 0 else "down")
    return {"dir": d, "pct": pct, "band": band, "weeks": k}


def takeaway(label: str, v: dict, cut_pct: float | None, when: str) -> str:
    """'Skopje Centar flats: asking prices flat over 8 weeks (±1%); 6% of ads cut their price this week.'"""
    if v["dir"] == "early":
        why = (f"asking prices vary so much from ad to ad that each week's median is only known to ±{v['noisy']}%"
               if v.get("noisy")
               else f"{v['weeks']} of the {v['need']} weeks needed have enough ads")
        s = f"{label}: too early to tell ({why})"
    elif v["dir"] == "flat":
        s = f"{label}: asking prices flat over {v['weeks']} weeks (±{v['band']}%)"
    else:
        s = f"{label}: asking prices {v['dir']} {abs(v['pct']):.0f}% over {v['weeks']} weeks (±{v['band']}%)"
    if cut_pct is not None:
        s += f"; {cut_pct:.0f}% of ads cut their price {when}"
    return s + "."


def _load(db) -> list[dict]:
    rows = db.conn.execute(
        """SELECT id, source, source_id, kind, deal, city, district, title, description, address, price_eur,
                  price_note, area_m2, image, detail_at, first_seen, last_seen, elevation FROM listings
           WHERE deal = 'sale' AND abroad = 0 AND source != 'kirsm' AND kind IN (?,?,?,?)""", KINDS)
    return [dict(r) for r in rows]


def build(db, cfg: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    m = cfg["market"]
    min_n, max_ci, min_listed = m["min_samples_district"], m.get("max_ci_width"), m.get("min_days_listed")
    rows = _load(db)
    hist = db.price_histories()
    places.fix_districts(rows)
    for r in rows:
        if places.centar_unconfirmed(r):
            r["district"] = None
        r["_f"], r["_l"] = _when(r["first_seen"]), _when(r["last_seen"])
        # one-off sightings never count (same rule as the market medians)
        r["_ok"] = evidence_weight(r, now, None, None, min_listed) > 0
        h = [(_when(t), p) for t, p in hist.get(r["id"], ())]
        r["_ht"], r["_hp"] = [t for t, _ in h], [p for _, p in h]
    if not rows:
        return {}

    first = monday(min(r["_f"] for r in rows))
    start = max(first, monday(now) - timedelta(weeks=MAX_WEEKS - 1))
    weeks = []
    w = start
    while w <= now:
        weeks.append(w)
        w += timedelta(weeks=1)
    src_start = {}
    for r in rows:
        s = monday(r["_f"])
        if r["source"] not in src_start or s < src_start[r["source"]]:
            src_start[r["source"]] = s

    base = groups()
    skopje_districts = sorted({r["district"] for r in rows if r["kind"] == "apartment" and r.get("city") == SKOPJE
                               and r.get("district")})
    base[1:1] = [(f"flats:Скопје:{d}", f"Skopje {NAMES.get(d, d)} flats",
                  (lambda d: lambda r: r["kind"] == "apartment" and r.get("city") == SKOPJE and r.get("district") == d)(d))
                 for d in skopje_districts]
    series = {g[0]: [] for g in base}
    counts = []
    for ws in weeks:
        we = min(ws + timedelta(weeks=1), now)
        active, cut_ids = [], set()
        new = removed = on_market = 0
        for r in rows:
            if not r["_ok"]:
                continue
            if ws <= r["_f"] < we and src_start[r["source"]] < ws:
                new += 1
            if ws <= r["_l"] < we and (now - r["_l"]).days >= GONE_AFTER_DAYS:
                removed += 1
            if not (r["_f"] < we and r["_l"] >= ws):
                continue
            ht, hp = r["_ht"], r["_hp"]
            i = bisect_right(ht, we) - 1
            row = r
            if hp and hp[-1] and i >= 0 and hp[i] and hp[i] != hp[-1]:
                row = dict(r, price_eur=r["price_eur"] * hp[i] / hp[-1]) if r["price_eur"] else r
            for j in range(1, len(ht)):
                if ws <= ht[j] < we and hp[j] and hp[j - 1] and CUT_MIN <= 1 - hp[j] / hp[j - 1] <= CUT_MAX:
                    cut_ids.add(r["id"])
                    break
            on_market += 1
            v = ppm2(row)
            if v is not None:
                active.append(dict(row, _v=v))
        merged = clean.dedupe(active)
        # counts are over every for-sale ad on the market that week (copies on two sites count twice)
        counts.append([ws.date().isoformat(), new, removed, on_market,
                       round(100 * len(cut_ids) / on_market, 1) if on_market else None])
        for key, _, keep in base:
            vals = [r for r in merged if keep(r)]
            pv = [r["_v"] for r in vals]
            if len(pv) < min_n:
                series[key].append([None, len(pv), None, None])
                continue
            med = robust_median(pv)
            cut = round(100 * sum(1 for r in vals if r["id"] in cut_ids) / len(vals), 1)
            if not is_stable(pv, med, max_ci):
                series[key].append([None, len(pv), cut, None])
                continue
            lo, hi = median_range(pv)
            series[key].append([round(med, 1) if med < 100 else round(med), len(pv), cut,
                                round(50 * (hi - lo) / med, 1)])

    cur_days = (now - weeks[-1]).total_seconds() / 86400
    full_week = cur_days >= 4                       # the current week has enough days to speak of "this week"
    cut_idx, when = (len(weeks) - 1, "this week") if full_week else (len(weeks) - 2, "last week")
    out_groups = []
    for key, label, _ in base:
        pts = series[key]
        if not any(p[0] for p in pts):
            continue                                # never enough ads: not worth a chart
        v = verdict(pts)
        cp = pts[cut_idx][2] if 0 <= cut_idx < len(pts) and pts[cut_idx][0] else None
        out_groups.append({"key": key, "label": label, "w": pts, "v": v, "text": takeaway(label, v, cp, when)})
    return {
        "weeks": [w.date().isoformat() for w in weeks],
        "partial": cur_days < 7,                   # the last week is still running
        "baseline": weeks[0] <= first,               # the first week is when tracking began: no "new" count
        "min_n": min_n, "min_weeks": MIN_WEEKS,
        "counts": counts,
        "groups": out_groups,
    }


_cache: dict = {}


def cached(db, cfg: dict) -> dict | None:
    """build() once per database state (export writes the public and the private file)."""
    try:
        sig = (id(db), db.count(), db.conn.execute("SELECT MAX(last_seen) FROM listings").fetchone()[0])
        if _cache.get("sig") != sig:
            _cache.clear()
            _cache.update(sig=sig, out=build(db, cfg))
        return _cache["out"]
    except Exception:                                  # trends are a nice-to-have: never break the export
        log.exception("price trends failed")
        return None
