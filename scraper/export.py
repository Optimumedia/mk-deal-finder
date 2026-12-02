"""Write docs/data.json — everything the static dashboard needs."""
from __future__ import annotations

import json
from pathlib import Path

from . import trends
from .db import now


def compared(item: dict, market, table: dict, n: int) -> dict | None:
    """The ads a "below market" claim rests on: the median and the `n` closest
    comparables of the same reference bucket. Comparables go into `table` (shared:
    the same ad backs many deals; listing id → position) and the deal keeps their
    positions in the exported "comparables" list."""
    ev = item.get("_evidence")
    if not ev or not ev.get("key") or not hasattr(market, "comparables"):
        return None
    rows = market.comparables(ev["key"], item, n)
    if not rows:
        return None
    for r in rows:
        if r["id"] not in table:
            table[r["id"]] = (len(table), {k: v for k, v in r.items() if k not in ("id", "ppm2")})
    return {
        "median": ev.get("median"), "n": ev.get("n"), "level": ev.get("level"), "band": ev.get("band"),
        "own": ev.get("own") if ev.get("own") is not None else item.get("ppm2"),
        "ids": [table[r["id"]][0] for r in rows],
    }


def _export_items(items: list[dict], market, table: dict, cap: int, n: int) -> list[dict]:
    out = []
    for k, x in enumerate(items):
        y = {key: v for key, v in x.items() if key != "_evidence"}
        c = compared(x, market, table, n) if k < cap else None
        if c:
            y["compared"] = c
        out.append(y)
    return out


def write(path: Path, results: dict, market, db, cfg: dict, researchers, extra: dict | None = None) -> None:
    ec = cfg["export"]
    cap = ec["max_items_per_researcher"]
    comp_cap, comp_n = ec.get("comparables_for_top", 150), ec.get("comparables_per_deal", 6)
    table: dict[str, tuple[int, dict]] = {}
    extra = dict(extra or {})
    if isinstance(extra.get("pipeline"), list):     # your pipeline deals keep their evidence too
        extra["pipeline"] = [dict(e, item=_export_items([e["item"]], market, table, 1, comp_n)[0])
                             if isinstance(e, dict) and isinstance(e.get("item"), dict) else e
                             for e in extra["pipeline"]]
    payload = {
        "generated_at": now(),
        "listings_tracked": db.count(),
        "runs": db.recent_runs(14),
        "researchers": [
            {
                "key": r.NAME,
                "title": r.TITLE,
                # Docstring: "Researcher N — title" / blank line / explanation.
                "description": " ".join(((r.__doc__ or "").strip().split("\n\n") + [""])[1].split()),
                "count": len(results.get(r.NAME, [])),
                "qualified": sum(1 for x in results.get(r.NAME, []) if x["qualified"]),
                "items": _export_items(results.get(r.NAME, [])[:cap], market, table, comp_cap, comp_n),
            }
            for r in researchers if r.NAME in results
        ],
        "market": market.summary(),
        # Comparable ads (title, price, area, place, link, days listed); each deal's
        # "compared.ids" are positions in this list. No phones, no descriptions.
        "comparables": [row for _, row in sorted(table.values(), key=lambda t: t[0])],
        "trends": trends.cached(db, cfg),        # weekly asking-price trends (Market prices tab)
        **(extra or {}),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
