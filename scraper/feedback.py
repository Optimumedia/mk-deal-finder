"""Your 👍 / 👎 votes from Telegram, and how they change scores.

Votes live in data/feedback.db — local only (git-ignored): the repo is public
and which deals you like is nobody else's business.

Effect on results:
- 👎 on a deal hides it everywhere (dashboard + alerts; a plot on both Land and Weekend).
- Votes on similar deals for the same researcher nudge scores by up to ±20:
  same district ±10, same city ±5, same property type ±5, each scaled by
  (likes − dislikes) / (likes + dislikes + 3) so one vote is a nudge, not a verdict.
- Rejection reasons lower deals that match them (reasons.penalties), and
  deals that resemble ones you voted on move by −20 … +8 (reasons.learned):
  re-posts and near-copies of rejected ads, plots like your 👍 ones, altitude.
  Every adjustment is written into the deal's reasons.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "feedback.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS votes (
    listing_id TEXT NOT NULL,
    researcher TEXT NOT NULL,
    vote       INTEGER NOT NULL,      -- +1 interested, -1 not for me
    kind       TEXT,
    city       TEXT,
    district   TEXT,
    title      TEXT,
    voted_at   TEXT NOT NULL,
    PRIMARY KEY (listing_id, researcher)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
-- Facts you learned from the seller ("water yes", "area 450"), applied on every run.
CREATE TABLE IF NOT EXISTS overrides (
    listing_id TEXT NOT NULL,
    field      TEXT NOT NULL,       -- price_eur | area_m2 | electricity | water | road | land_type | note
    value      TEXT,
    set_at     TEXT NOT NULL,
    PRIMARY KEY (listing_id, field)
);
-- "✅ Fits": you checked the open questions with the seller.
CREATE TABLE IF NOT EXISTS confirmations (listing_id TEXT PRIMARY KEY, confirmed_at TEXT NOT NULL);
-- Why you rejected a deal (reason code from scraper/reasons.py) + a snapshot of
-- the deal, so later deals can be compared with it.
CREATE TABLE IF NOT EXISTS rejections (
    listing_id TEXT NOT NULL,
    researcher TEXT NOT NULL,
    reason     TEXT NOT NULL,
    note       TEXT,
    kind       TEXT,
    city       TEXT,
    district   TEXT,
    area       REAL,
    price      REAL,
    title      TEXT,
    rejected_at TEXT NOT NULL,
    snapshot   TEXT,                   -- JSON copy of the deal (kept if the ad disappears)
    PRIMARY KEY (listing_id, researcher)
);
-- My pipeline: deals you marked 👍 / ✅, with the stage you're at and the next step.
CREATE TABLE IF NOT EXISTS pipeline (
    listing_id TEXT PRIMARY KEY,
    researcher TEXT NOT NULL,
    stage      TEXT NOT NULL,          -- see STAGES
    next_step  TEXT,
    due        TEXT,                   -- ISO date of the next step
    notes      TEXT,
    snapshot   TEXT,                   -- JSON copy of the deal (kept if the ad disappears)
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- Which Telegram message shows which deal, so replies can be matched.
CREATE TABLE IF NOT EXISTS messages (
    message_id INTEGER PRIMARY KEY,
    listing_id TEXT NOT NULL,
    researcher TEXT NOT NULL
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or DB_PATH          # looked up at call time (tests and tools can redirect it)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if "snapshot" not in {r[1] for r in conn.execute("PRAGMA table_info(rejections)")}:
        conn.execute("ALTER TABLE rejections ADD COLUMN snapshot TEXT")      # older feedback.db
        conn.commit()
    return conn


def record(conn, listing_id: str, researcher: str, vote: int, listing: dict | None):
    listing = listing or {}
    conn.execute(
        "INSERT OR REPLACE INTO votes VALUES (?,?,?,?,?,?,?,?)",
        (listing_id, researcher, vote, listing.get("kind"), listing.get("city"), listing.get("district"),
         listing.get("title"), datetime.now(timezone.utc).replace(microsecond=0).isoformat()),
    )
    conn.commit()


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def set_override(conn, listing_id: str, field: str, value) -> None:
    conn.execute("INSERT OR REPLACE INTO overrides VALUES (?,?,?,?)", (listing_id, field, str(value), _now()))
    conn.commit()


def confirm(conn, listing_id: str) -> None:
    conn.execute("INSERT OR REPLACE INTO confirmations VALUES (?,?)", (listing_id, _now()))
    conn.commit()


def remember_message(conn, message_id: int, listing_id: str, researcher: str) -> None:
    conn.execute("INSERT OR REPLACE INTO messages VALUES (?,?,?)", (message_id, listing_id, researcher))
    conn.commit()


def message_listing(conn, message_id: int) -> tuple[str, str] | None:
    r = conn.execute("SELECT listing_id, researcher FROM messages WHERE message_id=?", (message_id,)).fetchone()
    return (r[0], r[1]) if r else None


NO_REASON_NOTE = "no reason given"


def _dump(item: dict | None) -> str | None:
    return json.dumps(item, ensure_ascii=False, default=str) if item else None


def reject(conn, listing_id: str, researcher: str, reason: str, listing: dict | None,
           snapshot: dict | None = None, note: str | None = None) -> None:
    """Archive a rejection. *snapshot* is the full deal as shown (dashboard card); without
    one, the copy already saved for this deal (earlier rejection or pipeline) is kept, so
    the learning still sees the deal after the ad disappears."""
    l = listing or {}
    snap = _dump(snapshot)
    if snap is None:
        row = (conn.execute("SELECT snapshot FROM rejections WHERE listing_id=? AND snapshot IS NOT NULL",
                            (listing_id,)).fetchone()
               or conn.execute("SELECT snapshot FROM pipeline WHERE listing_id=? AND snapshot IS NOT NULL",
                               (listing_id,)).fetchone())
        snap = row[0] if row else None
    s = json.loads(snap) if snap else {}
    pick = lambda k, sk: l.get(k) if l.get(k) is not None else s.get(sk)
    conn.execute("INSERT OR REPLACE INTO rejections (listing_id, researcher, reason, note, kind, city, district, "
                 "area, price, title, rejected_at, snapshot) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (listing_id, researcher, reason, note, pick("kind", "kind"), pick("city", "city"),
                  pick("district", "district"), pick("area_m2", "area"), pick("price_eur", "price"),
                  pick("title", "title"), _now(), snap))
    conn.commit()


def add_rejection_note(conn, listing_id: str, note: str) -> bool:
    # A real note replaces the "no reason given" placeholder.
    cur = conn.execute("UPDATE rejections SET note = CASE WHEN note IS NULL OR note = ? THEN ? "
                       "ELSE note || ' / ' || ? END WHERE listing_id = ?", (NO_REASON_NOTE, note, note, listing_id))
    conn.commit()
    return cur.rowcount > 0


def undo(conn, listing_id: str, researcher: str) -> None:
    """Forget your vote, rejection and confirmation for a deal."""
    conn.execute("DELETE FROM rejections WHERE listing_id=? AND researcher=?", (listing_id, researcher))
    conn.execute("DELETE FROM votes WHERE listing_id=? AND researcher=?", (listing_id, researcher))
    conn.execute("DELETE FROM confirmations WHERE listing_id=?", (listing_id,))
    conn.commit()


def annotate_mine(results: dict, path: Path | None = None) -> dict:
    """Add my_vote / my_reason / my_note / facts to each result (private dashboard only)."""
    path = path or DB_PATH
    if not path.exists():
        return results
    with closing(connect(path)) as conn:
        votes = {(r["listing_id"], r["researcher"]): r["vote"] for r in conn.execute("SELECT * FROM votes")}
        confirmed = {r[0] for r in conn.execute("SELECT listing_id FROM confirmations")}
        rejected = {(r["listing_id"], r["researcher"]): dict(r) for r in conn.execute("SELECT * FROM rejections")}
        facts: dict[str, dict] = {}
        for r in conn.execute("SELECT listing_id, field, value FROM overrides"):
            facts.setdefault(r[0], {})[r[1]] = r[2]
    out = {}
    for researcher, items in results.items():
        rows = []
        for x in items:
            v = votes.get((x["id"], researcher))
            mine = {"my_vote": "ok" if x["id"] in confirmed else "up" if v and v > 0 else "down" if v and v < 0 else None}
            rj = rejected.get((x["id"], researcher))
            if rj:
                mine["my_reason"], mine["my_note"] = rj["reason"], rj["note"]
            if x["id"] in facts:
                f = dict(facts[x["id"]])
                for k in ("area_m2", "price_eur"):
                    if k in f:
                        try:
                            f[k] = float(f[k])
                        except ValueError:
                            f.pop(k)
                mine["facts"] = f
            rows.append({**x, **mine})
        out[researcher] = rows
    return out


def rejected_list(path: Path | None = None) -> list[dict]:
    """Deals you rejected (they disappear from results), for the Undo list."""
    from .reasons import BY_CODE
    path = path or DB_PATH
    if not path.exists():
        return []
    with closing(connect(path)) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM rejections ORDER BY rejected_at DESC")]
        # 👎 without a reason (older Telegram votes) count as rejections too
        bare = [dict(r) for r in conn.execute(
            "SELECT v.listing_id, v.researcher, v.title, v.voted_at AS rejected_at FROM votes v WHERE v.vote < 0 AND NOT "
            "EXISTS (SELECT 1 FROM rejections r WHERE r.listing_id = v.listing_id AND r.researcher = v.researcher)")]
    out = []
    for r in rows + bare:
        code = r.get("reason")
        reason = BY_CODE.get(code)
        learned = ("similar deals now rank lower" if reason and reason.learn == "learn"
                   else "smaller deals now rank lower" if reason and reason.learn == "size_min"
                   else "bigger deals now rank lower" if reason and reason.learn == "size_max"
                   else "reported as a data problem" if reason and reason.learn == "data"
                   else "this deal only" if reason else "no reason given — nothing learned")
        row = {"id": r["listing_id"], "researcher": r["researcher"], "title": r.get("title"),
               "reason": code, "reason_label": reason.label if reason else "no reason given",
               "learned": learned, "note": r.get("note"), "rejected_at": r.get("rejected_at")}
        item = _load(r.get("snapshot"))
        if item:
            row["item"] = item          # the card as it was, for the Rejected list and Undo
        out.append(row)
    return out


STAGES = ["interested", "contacted", "viewing", "checks", "offer", "negotiating", "won", "dropped"]
NEXT_STEP = {
    "interested": "Call the seller / agency",
    "contacted": "Book a viewing",
    "viewing": "Visit: condition, documents, utilities on site",
    "checks": "Check the property sheet (имотен лист), debts and charges on it (товари), zoning / building permit",
    "offer": "Wait for the answer — follow up in 2 days",
    "negotiating": "Agree price, deposit and notary date",
    "won": "Done 🎉",
    "dropped": "—",
}
NEXT_STEP_AUCTION = {
    "interested": "Read the official notice",
    "contacted": "Ask the bailiff for a viewing",
    "checks": "Check debts and charges (товари) and whether it's occupied",
    "offer": "Pay the deposit before the sale",
    "negotiating": "Attend the sale",
}


def default_next_step(stage: str, researcher: str) -> str:
    if researcher == "auctions" and stage in NEXT_STEP_AUCTION:
        return NEXT_STEP_AUCTION[stage]
    return NEXT_STEP.get(stage, "")


def pipeline_add(conn, listing_id: str, researcher: str) -> None:
    """Put a deal into My pipeline (stage 'interested') unless it's already there."""
    ts = _now()
    conn.execute("INSERT OR IGNORE INTO pipeline (listing_id, researcher, stage, next_step, created_at, updated_at) "
                 "VALUES (?,?,?,?,?,?)",
                 (listing_id, researcher, "interested", default_next_step("interested", researcher), ts, ts))
    conn.commit()


def pipeline_update(conn, listing_id: str, **fields) -> bool:
    row = conn.execute("SELECT researcher, stage, next_step FROM pipeline WHERE listing_id=?", (listing_id,)).fetchone()
    if not row:
        return False
    sets = {}
    if "stage" in fields and fields["stage"] in STAGES and fields["stage"] != row["stage"]:
        sets["stage"] = fields["stage"]
        # Moving on: the next step becomes that stage's default unless you typed one.
        if "next_step" not in fields:
            sets["next_step"] = default_next_step(fields["stage"], row["researcher"])
    if "next_step" in fields:
        sets["next_step"] = (fields["next_step"] or "")[:300]
    if "due" in fields:
        sets["due"] = fields["due"] or None
    if "notes" in fields:
        sets["notes"] = (fields["notes"] or "")[:5000]
    if sets:
        sets["updated_at"] = _now()
        conn.execute(f"UPDATE pipeline SET {', '.join(k + '=?' for k in sets)} WHERE listing_id=?",
                     (*sets.values(), listing_id))
        conn.commit()
    return True


def pipeline_remove(conn, listing_id: str) -> None:
    conn.execute("DELETE FROM pipeline WHERE listing_id=?", (listing_id,))
    conn.commit()


def load_pipeline(path: Path | None = None) -> list[dict]:
    path = path or DB_PATH
    if not path.exists():
        return []
    with closing(connect(path)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM pipeline ORDER BY updated_at DESC")]


def drop_from_pipeline(conn, listing_id: str, researcher: str, reason: str, note: str | None,
                       listing: dict | None = None, snapshot: dict | None = None) -> None:
    """Dropped = not a fit: out of the pipeline, into the rejected archive (learned from).
    The pipeline's saved copy of the deal goes with it (reject() picks it up)."""
    record(conn, listing_id, researcher, -1, listing)
    reject(conn, listing_id, researcher, reason, listing, snapshot)
    if note:
        add_rejection_note(conn, listing_id, note)
    pipeline_remove(conn, listing_id)


def migrate_dropped(conn) -> int:
    """Older pipelines kept a "Dropped" column: archive those deals as rejected."""
    rows = conn.execute("SELECT listing_id, researcher, snapshot FROM pipeline WHERE stage='dropped'").fetchall()
    for r in rows:
        s = json.loads(r["snapshot"]) if r["snapshot"] else {}
        info = {"kind": s.get("kind"), "city": s.get("city"), "district": s.get("district"),
                "area_m2": s.get("area"), "price_eur": s.get("price"), "title": s.get("title")}
        if not conn.execute("SELECT 1 FROM rejections WHERE listing_id=?", (r["listing_id"],)).fetchone():
            drop_from_pipeline(conn, r["listing_id"], r["researcher"], "oth", "dropped from the pipeline", info)
        else:
            pipeline_remove(conn, r["listing_id"])
    return len(rows)


def take_pipeline(results: dict, path: Path | None = None) -> tuple[dict, list[dict]]:
    """Move pipeline deals out of the result lists into their own list.

    Each entry carries the latest version of the deal if it's still found,
    otherwise the saved copy (flagged removed). Saved copies are refreshed."""
    if (path or DB_PATH).exists():
        with closing(connect(path or DB_PATH)) as conn:
            migrate_dropped(conn)
    entries = load_pipeline(path)
    if not entries:
        return results, []
    ids = {e["listing_id"] for e in entries}
    latest: dict[str, dict] = {}
    kept = {}
    for researcher, items in results.items():
        kept[researcher] = []
        for x in items:
            if x["id"] in ids:
                latest.setdefault(x["id"], x)
            else:
                kept[researcher].append(x)
    out = []
    with closing(connect(path or DB_PATH)) as conn:
        for e in entries:
            item = latest.get(e["listing_id"])
            if item is not None:
                conn.execute("UPDATE pipeline SET snapshot=? WHERE listing_id=?",
                             (json.dumps(item, ensure_ascii=False), e["listing_id"]))
            elif e.get("snapshot"):
                item = json.loads(e["snapshot"])
            out.append({"id": e["listing_id"], "researcher": e["researcher"], "stage": e["stage"],
                        "next_step": e["next_step"], "due": e["due"], "notes": e["notes"],
                        "created_at": e["created_at"], "updated_at": e["updated_at"],
                        # not in today's results: sold, removed, or now outside your filters
                        "removed": e["listing_id"] not in latest, "item": item or {"id": e["listing_id"]}})
        conn.commit()
    return kept, out


def _load(snap) -> dict | None:
    if isinstance(snap, dict):
        return snap
    try:
        return json.loads(snap) if snap else None
    except ValueError:
        return None


def deals_db_path(path: Path | None = None) -> Path:
    """data/deals.db, next to feedback.db (tests that move feedback.db move this too)."""
    return (path or DB_PATH).parent / "deals.db"


def private_json_path(path: Path | None = None) -> Path:
    return (path or DB_PATH).parent / "private.json"


# What a snapshot built from the stored listing keeps (when no dashboard card was saved).
_STORED_FIELDS = ("id", "url", "title", "description", "kind", "deal", "city", "district", "price_eur",
                  "price_note", "area_m2", "rooms", "land_type", "utilities", "elevation", "elevation_src",
                  "lat", "lng", "approx_lat", "approx_lng", "image", "first_seen", "last_seen")


def stored_listings(ids, deals_db: Path | None = None) -> dict[str, dict]:
    """Listings from deals.db (read-only), including ads that have since disappeared."""
    ids = [i for i in dict.fromkeys(ids) if i]
    path = deals_db or deals_db_path()
    if not ids or not path.exists():
        return {}
    out = {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
            conn.row_factory = sqlite3.Row
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                for r in conn.execute(f"SELECT * FROM listings WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                    d = dict(r)
                    if isinstance(d.get("utilities"), str):
                        d["utilities"] = _load(d["utilities"]) or {}
                    out[d["id"]] = d
    except sqlite3.Error:
        return out
    return out


def private_cards(json_path: Path | None = None) -> dict[tuple, dict]:
    """Every deal card in data/private.json, keyed (id, researcher) and (id, None)."""
    try:
        d = json.loads((json_path or private_json_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    cards: dict = {}
    for e in (d.get("pipeline") or []) + (d.get("rejected") or []):
        if isinstance(e.get("item"), dict) and e.get("id") and len(e["item"]) > 1:
            cards.setdefault((e["id"], e.get("researcher")), e["item"])
            cards.setdefault((e["id"], None), e["item"])
    for r in d.get("researchers") or []:
        for x in r.get("items") or []:
            cards[(x["id"], r.get("key"))] = x          # today's version wins
            cards.setdefault((x["id"], None), x)
    return cards


def private_card(listing_id: str, researcher: str | None = None, json_path: Path | None = None) -> dict | None:
    """The deal as the private dashboard shows it (saved with a rejection as its snapshot)."""
    cards = private_cards(json_path)
    return cards.get((listing_id, researcher)) or cards.get((listing_id, None))


def fill_missing_reasons(conn) -> int:
    """👎 without a reason (older Telegram votes): archive as "Other" with the note
    "no reason given", so they count as rejections and /learn can ask about them."""
    rows = conn.execute("SELECT v.* FROM votes v WHERE v.vote < 0 AND NOT EXISTS (SELECT 1 FROM rejections r "
                        "WHERE r.listing_id = v.listing_id AND r.researcher = v.researcher)").fetchall()
    for v in rows:
        reject(conn, v["listing_id"], v["researcher"], "oth",
               {"kind": v["kind"], "city": v["city"], "district": v["district"], "title": v["title"]},
               note=NO_REASON_NOTE)
    return len(rows)


def backfill_snapshots(conn, path: Path | None = None) -> int:
    """Rejections saved before snapshots existed: take the card from private.json
    (rejected list, pipeline, today's lists), the pipeline copy, or failing that the
    stored listing in deals.db. Runs on the owner's PC at the next run; a no-op once
    every rejection has a copy."""
    todo = conn.execute("SELECT listing_id, researcher FROM rejections WHERE snapshot IS NULL").fetchall()
    if not todo:
        return 0
    cards = private_cards(private_json_path(path))
    stored =stored_listings([r["listing_id"] for r in todo], deals_db_path(path))
    n = 0
    for r in todo:
        lid = r["listing_id"]
        snap = cards.get((lid, r["researcher"])) or cards.get((lid, None))
        if snap is None:
            pipe = conn.execute("SELECT snapshot FROM pipeline WHERE listing_id=? AND snapshot IS NOT NULL",
                                (lid,)).fetchone()
            snap = _load(pipe[0]) if pipe else None
        if snap is None and lid in stored:
            snap = {k: stored[lid][k] for k in _STORED_FIELDS if stored[lid].get(k) is not None}
            snap["from"] = "deals.db"
        if snap:
            conn.execute("UPDATE rejections SET snapshot=? WHERE listing_id=? AND researcher=?",
                         (_dump(snap), lid, r["researcher"]))
            n += 1
    conn.commit()
    return n


def load_rejections(path: Path | None = None) -> list[dict]:
    """Every rejection, with its saved copy parsed (row["snapshot"]: dict or None) and
    gaps in the row (place, area, price, altitude) filled from that copy."""
    path = path or DB_PATH
    if not path.exists():
        return []
    with closing(connect(path)) as conn:
        try:
            fill_missing_reasons(conn)
            backfill_snapshots(conn, path)
        except sqlite3.Error:                   # busy: learning still works without it
            pass
        rows = [dict(r) for r in conn.execute("SELECT * FROM rejections")]
    for r in rows:
        snap = r["snapshot"] = _load(r.get("snapshot"))
        if snap:
            for k, sk in (("kind", "kind"), ("city", "city"), ("district", "district"), ("title", "title"),
                          ("area", "area"), ("area", "area_m2"), ("price", "price"), ("price", "price_eur")):
                if r.get(k) is None and snap.get(sk) is not None:
                    r[k] = snap[sk]
            if snap.get("elevation") is not None:
                r["elevation"] = snap["elevation"]
    return rows


def load_overrides(path: Path | None = None) -> tuple[dict[str, dict], set[str]]:
    """({listing_id: {field: value}}, {confirmed listing ids})."""
    path = path or DB_PATH
    if not path.exists():
        return {}, set()
    with closing(connect(path)) as conn:
        facts: dict[str, dict] = {}
        for r in conn.execute("SELECT listing_id, field, value FROM overrides"):
            facts.setdefault(r[0], {})[r[1]] = r[2]
        confirmed = {r[0] for r in conn.execute("SELECT listing_id FROM confirmations")}
    return facts, confirmed


def apply_overrides(listings: list[dict], facts: dict[str, dict], confirmed: set[str]) -> int:
    """Put what you learned from sellers into the listings before scoring."""
    n = 0
    for l in listings:
        f = facts.get(l["id"])
        if f:
            n += 1
            if "price_eur" in f:
                l["price_eur"], l["price_note"] = float(f["price_eur"]), None
            if "area_m2" in f:
                l["area_m2"] = float(f["area_m2"])
            util = dict(l.get("utilities") or {})
            for k in ("electricity", "water", "road"):
                if k in f:
                    util[k] = f[k] == "yes"
            l["utilities"] = util
            if "land_type" in f:
                l["land_type"] = l["land_type_confirmed"] = f["land_type"]
            l["owner_note"] = f.get("note")
        if l["id"] in confirmed:
            l["confirmed"] = True
            l["detail_at"] = l.get("detail_at") or "confirmed"
    return n


def get_meta(conn, key: str, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(conn, key: str, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))
    conn.commit()


def load_votes(path: Path | None = None) -> list[dict]:
    path = path or DB_PATH
    if not path.exists():
        return []
    with closing(connect(path)) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM votes")]


def _lean(votes: list[dict]) -> tuple[float, int, int]:
    up = sum(1 for v in votes if v["vote"] > 0)
    dn = sum(1 for v in votes if v["vote"] < 0)
    return (up - dn) / (up + dn + 3), up, dn


def liked_snapshots(path: Path | None = None) -> list[dict]:
    """Saved copies of the deals in My pipeline (👍 / ✅), kept even after the ad is gone."""
    out = []
    for e in load_pipeline(path):
        try:
            snap = json.loads(e["snapshot"]) if e.get("snapshot") else {}
        except ValueError:
            snap = {}
        out.append({**snap, "id": e["listing_id"], "researcher": e["researcher"]})
    return out


def examples(results: dict, votes: list[dict], rejections: list[dict] | None, listings: dict | None,
             liked: list[dict] | None) -> list:
    """Every deal you voted on, rejected or put in your pipeline, with what's known about it."""
    from .reasons import effective_reason, example
    found: dict[str, dict] = {}
    for items in results.values():
        for x in items:
            found.setdefault(x["id"], x)
    listings, snaps = listings or {}, {s["id"]: s for s in liked or []}
    rjs = {(r["listing_id"], r["researcher"]): r for r in rejections or []}
    out, seen = [], set()

    def add(lid, researcher, vote, *extra):
        if (lid, researcher) in seen:
            return
        seen.add((lid, researcher))
        rj = rjs.get((lid, researcher))
        out.append(example(lid, researcher, vote, found.get(lid), listings.get(lid), snaps.get(lid),
                           _load((rj or {}).get("snapshot")), rj, *extra,
                           reason=effective_reason(rj) if rj else None, note=(rj or {}).get("note")))
    for r in rejections or []:
        add(r["listing_id"], r["researcher"], -1)
    for v in votes:
        add(v["listing_id"], v["researcher"], 1 if v["vote"] > 0 else -1, v)
    for s in liked or []:
        add(s["id"], s["researcher"], 1)
    return out


def apply(results: dict, votes: list[dict], personalize: bool = True, rejections: list[dict] | None = None,
          listings: dict | None = None, liked: list[dict] | None = None) -> dict:
    """Drop 👎 deals and (if personalize) adjust scores from your votes.

    The public dashboard uses personalize=False: a vanished listing reveals
    nothing, but "+8 from your votes in Карпош" would show your preferences.
    *liked* = saved pipeline deals; when rejections are given and liked isn't,
    they're read from feedback.db.
    """
    if not votes and not rejections:
        return results
    from .reasons import family, learned, penalties
    if personalize and liked is None and rejections is not None:
        liked = liked_snapshots()
    if personalize and rejections is not None:
        # Deals you rejected / voted on that are gone from today's listings: read them
        # from deals.db, so their altitude and description still teach the scoring.
        shown = {x["id"] for items in results.values() for x in items}
        missing = [i for i in [r["listing_id"] for r in rejections] + [v["listing_id"] for v in votes]
                   if i not in shown and i not in (listings or {})]
        if missing:
            listings = {**stored_listings(missing), **(listings or {})}
    exs = examples(results, votes, rejections, listings, liked) if personalize else []
    elevation = {(e.id, e.researcher): e.elevation for e in exs}
    rejections = [{**r, "elevation": elevation.get((r["listing_id"], r["researcher"]))} for r in rejections or []]
    out = {}
    for researcher, items in results.items():
        mine = [v for v in votes if v["researcher"] == researcher]
        # A plot you rejected under Land is the same plot under Weekend.
        rejected = {v["listing_id"] for v in votes if v["vote"] < 0 and family(v["researcher"]) == family(researcher)}
        one_kind = len({x.get("kind") for x in items}) <= 1     # then "same type" says nothing
        kept = []
        for item in items:
            if item["id"] in rejected:
                continue
            if not personalize:
                kept.append(item)
                continue
            item = dict(item)
            others = [v for v in mine if v["listing_id"] != item["id"]]
            d_lean, d_up, d_dn = _lean([v for v in others if item.get("district") and v["district"] == item.get("district")
                                        and v["city"] == item.get("city")])
            c_lean, _, _ = _lean([v for v in others if v["city"] == item.get("city")])
            k_lean = 0.0 if one_kind else _lean([v for v in others if v["kind"] == item.get("kind")])[0]
            delta = 10 * d_lean + 5 * c_lean + 5 * k_lean
            reasons = list(item.get("reasons", []))
            if abs(delta) >= 2:
                where = f" in {item['district']}" if (d_up or d_dn) else ""
                reasons.append(f"{delta:+.0f} from your votes on similar deals{where}")
            # What your rejection reasons say about deals like this one.
            listing = (listings or {}).get(item["id"], item)
            ask = list(item.get("questions") or [])
            pen, why = penalties(item, listing, rejections, researcher, ask=ask)
            reasons += why
            delta += pen
            # Re-posts / near-copies of rejected deals, resemblance to liked ones, altitude.
            adj, why = learned(item, listing, exs, researcher)
            reasons += why
            delta += adj
            if abs(delta) >= 2:
                item["score"] = int(max(0, min(100, round(item["score"] + delta))))
            item["reasons"] = reasons
            if len(ask) > len(item.get("questions") or []):
                item["questions"] = ask
            kept.append(item)
        kept.sort(key=lambda x: (not x.get("qualified", True), -x["score"]))
        out[researcher] = kept
    return out
