"""Banks' monthly "Образец ИП" lists of property they own and sell — shared code.

A National Bank rule makes every bank publish, each month, the land, houses, flats
and business premises it took over from unpaid loans and wants to sell: one table
with the same ten numbered columns everywhere —

    1 no | 2 description | 3 address | 4 property sheet | 5 area | 6 possession |
    7 encumbrances | 8 owner | 9 price | 10 contact person

Stopanska banka publishes it as XLSX (stb.py); TTK and Sparkasse as PDF (read here
with pypdf's layout mode, columns found from the "1 2 3 … 10" header row). Every
format ends up as the same row dict, and `to_listing` turns a row into a listing.

Privacy: column 10 (bank staff names, phones, e-mails) is never read, and the
owner column is reduced to "the bank / the bank and co-owners / someone else":
co-owners are often private people, and their names are never stored.

Which banks are used, and why the others aren't (checked 2026-12-02), is in
BANKS below and in the README.
"""
from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import quote, unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from ..places import SKOPJE, infer_district
from ..text import clean, norm, redact

# A generic client name; never a personal e-mail.
USER_AGENT = "Mozilla/5.0 (compatible; MKDealFinder/1.0; personal non-commercial use)"
KEYS = {1: "no", 2: "type", 3: "address", 4: "sheet", 5: "area", 6: "possession", 7: "encumbrance",
        8: "owner", 9: "price"}                       # 10 = contact person: never read


@dataclass(frozen=True)
class Bank:
    source: str            # listing id prefix and run step name
    name: str              # legal name, shown in the description
    short: str             # how the owner column names the bank
    page_url: str          # the bank's sale page (every listing links back to it)
    link: str              # regex on the decoded href of the monthly report on that page


BANKS = {
    "ttk": Bank("ttk", "ТТК Банка АД Скопје", "ттк",
                "https://www.ttk.com.mk/Web/ЗА_БАНКАТА/Инвеститори/Продажба_на_недвижен_имот_и_опрема.aspx",
                r"недвижен_имот_преземени_средства.*\.pdf$"),
    "sparkasse": Bank("sparkasse", "Шпаркасе Банка АД Скопје", "шпаркасе",
                      "https://www.sparkasse.mk/mk/za-nas/prodazba-na-imot",
                      r"obrazec[-_]ip[-_].*\.pdf$"),
}

KIND_WORDS = [  # first match wins, checked against the normalised type text
    ("spr", "apartment"), ("kat od kuk", "apartment"),
    ("vikend", "weekend_house"), ("kuk", "house"), ("vila", "house"),   # before "stan": "станбена куќа"
    ("stan", "apartment"),
    # before land: "индустриски објект со земјиште" is a factory, not a plot
    ("dukan", "commercial"), ("delov", "commercial"), ("lokal", "commercial"), ("magacin", "commercial"),
    ("industr", "commercial"), ("hotel", "commercial"), ("fabrik", "commercial"), ("kancelar", "commercial"),
    ("market", "commercial"), ("restoran", "commercial"),
    ("garaz", "garage"),
    ("zemjist", "land"), ("zemja", "land"), ("plac", "land"), ("niva", "land"), ("parcel", "land"),
]
# Seats of municipalities; the address names one of them or only a cadastral municipality (КО).
TOWNS = ["Скопје", "Битола", "Куманово", "Прилеп", "Тетово", "Велес", "Штип", "Охрид", "Гостивар", "Струмица",
         "Кавадарци", "Кочани", "Кичево", "Струга", "Радовиш", "Гевгелија", "Дебар", "Крива Паланка",
         "Свети Николе", "Неготино", "Делчево", "Виница", "Ресен", "Пробиштип", "Берово", "Кратово", "Крушево",
         "Македонски Брод", "Валандово", "Демир Хисар", "Богданци", "Пехчево", "Демир Капија",
         "Македонска Каменица", "Дојран", "Вевчани", "Маврово"]
SKOPJE_PARTS = ["Бутел", "Шуто Оризари", "Карпош", "Аеродром", "Кисела Вода", "Гази Баба", "Чаир", "Ѓорче Петров",
                "Сарај", "Центар", "Илинден", "Петровец", "Арачиново", "Студеничани", "Сопиште", "Зелениково"]
_TOWN_NORM = sorted(((norm(t).strip(), t) for t in TOWNS), key=lambda x: -len(x[0]))
_KO = re.compile(r"\b[КK][ОO]\.?\s+([^,;]+)")
_AREA = re.compile(r"(\d[\d.,]*)\s*(?:м2|м²|m2|m²|м\b|m\b)")


# ----------------------------------------------------------------- network
def fetch_bytes(http, url: str) -> bytes | None:
    """GET through the shared polite session: robots.txt, the session's pace (or the
    site's Crawl-delay if longer), a generic User-Agent. None on 404."""
    import time

    from ..http import Blocked

    if not http._allowed(url):
        raise Blocked(f"robots.txt disallows {url}")
    rp = http._robots.get(urlparse(url).netloc)
    crawl_delay = (rp.crawl_delay(USER_AGENT) or rp.crawl_delay("*")) if rp else None
    if crawl_delay and float(crawl_delay) > http.delay:
        time.sleep(max(0.0, float(crawl_delay) - (time.monotonic() - http._last)))
    http._wait()
    http._last = time.monotonic()
    http.requests_made += 1
    r = http.s.get(url, timeout=http.timeout, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    if r.status_code == 404:
        return None
    if r.status_code == 403:
        raise Blocked(f"403 at {url}")
    r.raise_for_status()
    return r.content


def encode_url(url: str) -> str:
    """Percent-encode a Cyrillic / spaced path (keeps existing %XX escapes)."""
    p = urlparse(url)
    return p._replace(path=quote(p.path, safe="/%")).geturl()


def _date_in(s: str) -> date | None:
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{2,4})", s)
    if not m:
        return None
    y = int(m.group(3))
    try:
        return date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def report_link(html: str, bank: Bank) -> str | None:
    """The newest monthly report linked from the bank's sale page (by the date in its
    file name; page order breaks the tie)."""
    soup = BeautifulSoup(html, "html.parser")
    best = None
    for i, a in enumerate(soup.select("a[href]")):
        href = a["href"].strip()
        name = unquote(href).split("?")[0].rsplit("/", 1)[-1]
        if not re.search(bank.link, name, re.I):
            continue
        key = (_date_in(name) or date.min, -i)
        if best is None or key > best[0]:
            best = (key, encode_url(urljoin(bank.page_url, href)))
    return best[1] if best else None


# ----------------------------------------------------------------- PDF → rows
def _pdf_pages(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [p.extract_text(extraction_mode="layout") or "" for p in PdfReader(io.BytesIO(data)).pages]


_HEADER = re.compile(r"^\s*1\s+2\s+3\s+4\s+5\s+6\s+7\s+8\s+9(?:\s+10)?\s*$")


def _chunks(line: str):
    """Text pieces separated by 2+ spaces: (start, end, text)."""
    for m in re.finditer(r"\S+(?: \S+)*", line):
        yield m.start(), m.end(), m.group()


def _column(start: int, end: int, centers: dict[int, float]) -> int:
    inside = [c for c, x in centers.items() if start - 1 <= x <= end + 1]
    if len(inside) == 1:
        return inside[0]
    mid = (start + end) / 2
    return min(centers, key=lambda c: abs(centers[c] - mid))


def rows_from_layout(pages: list[str]) -> tuple[list[dict], str]:
    """Layout text of an IP report → ([{key: text}], header text).
    Only table 1 (real estate) is read: reading stops at "Табела бр.2" (movables)."""
    rows, header_text, centers = [], [], None
    for page in pages:
        page = re.split(r"Табела\s*бр\.?\s*2\b", page)[0]
        lines = page.splitlines()
        start = 0
        for i, line in enumerate(lines):
            if _HEADER.match(line):
                centers = {}
                for m in re.finditer(r"\d+", line):
                    centers[int(m.group())] = (m.start() + m.end() - 1) / 2
                header_text += lines[:i]
                start = i + 1
                break
        if not centers:
            continue
        body = lines[start:]
        gap = min(centers[2] - centers[1], 12)
        anchors = []
        for i, line in enumerate(body):
            m = re.match(r"\s*(\d{1,3})\s{2,}\S", line)
            if m and abs((m.start(1) + m.end(1) - 1) / 2 - centers[1]) <= gap:
                anchors.append(i)
        if not anchors:
            continue
        cells = [dict() for _ in anchors]
        for i, line in enumerate(body):
            if not line.strip():
                continue
            # nearest anchor; a line exactly between two belongs to the upper row
            k = min(range(len(anchors)), key=lambda j: (abs(anchors[j] - i), anchors[j]))
            for a, b, text in _chunks(line):
                col = _column(a, b, centers)
                if col == 1:
                    if i == anchors[k] and text.isdigit():
                        cells[k][1] = [text]
                        continue
                    col = 2                     # the narrow number column holds nothing else
                cells[k].setdefault(col, []).append(text)
        for c in cells:
            row = {KEYS[n]: clean(" ".join(v)) for n, v in c.items() if n in KEYS}   # 10 (contact) dropped
            if row.get("no", "").isdigit():
                rows.append(row)
    return rows, "\n".join(header_text)


def report_date_text(text: str) -> str | None:
    """'со состојба на 31.10.2026 година' → '2026-10-31'"""
    m = re.search(r"состојба\s+на\s+(\d{1,2}\.\d{1,2}\.\d{4})", text or "")
    d = _date_in(m.group(1)) if m else None
    return d.isoformat() if d else None


def parse_pdf(data: bytes, bank: Bank, mkd_per_eur: float = 61.5, today: date | None = None) -> list[dict]:
    """A bank's IP report PDF → listings (rows without a usable price are left out:
    'the price will be set later' is not an offer)."""
    pages = _pdf_pages(data)
    rows, header = rows_from_layout(pages)
    as_of = report_date_text("\n".join(pages))
    currency = table_currency(header, [r.get("price", "") for r in rows])
    out = []
    for r in rows:
        it = to_listing(r, bank, as_of, today=today, currency=currency, mkd_per_eur=mkd_per_eur)
        if it and it["price_eur"]:
            out.append(it)
    return out


# ----------------------------------------------------------------- cell parsers
def _number(s: str) -> float | None:
    """'1.008' → 1008, '2.380' → 2380, '12,5' → 12.5, '4.532.550' → 4532550"""
    s = (s or "").replace(" ", "")
    if not s:
        return None
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", s):
        s = s.replace(".", "")
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", s):
        s = s.replace(",", "")
    s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


_EUR = r"ЕУР|EUR|евра|евро|€"
_MKD = r"ден|МКД|MKD|денари"


def unit_of(text: str) -> str | None:
    if re.search(_EUR, text or "", re.I):
        return "EUR"
    if re.search(_MKD, text or "", re.I):
        return "MKD"
    return None


def table_currency(header: str, prices: list[str]) -> str | None:
    """The table's currency: the price column header ('Цена (ЕУР)', 'Цена (во МКД)'),
    else the unit most price cells use."""
    m = re.search(r"Цена[^\n]{0,30}", header or "")
    if m and unit_of(m.group()):
        return unit_of(m.group())
    units = Counter(u for u in map(unit_of, prices) if u)
    return units.most_common(1)[0][0] if units else None


def parse_money(text: str, default: str | None = None) -> tuple[float | None, str | None]:
    """'2.380ЕУР' → (2380, 'EUR'); '4.532.550 ден' → (4532550, 'MKD'); '3.939.382' → (…, default).
    Text with no number in it ('the price will be set later') → (None, None)."""
    m = re.search(rf"(\d[\d.,\s]*\d|\d)\s*({_EUR}|{_MKD})?", text or "", re.I)
    if not m:
        return None, None
    unit = unit_of(m.group(2) or "") or default
    return (_number(m.group(1).strip()), unit) if unit else (None, None)


def parse_areas(text: str) -> list[float]:
    """'5.322м2+6.553м2' → [5322, 6553]; a bare '863' → [863]"""
    found = [a for a in (_number(x) for x in _AREA.findall(text or "")) if a]
    if not found and re.fullmatch(r"\s*\d[\d.,]*\s*", text or ""):
        found = [a for a in [_number(text.strip())] if a]
    return found


def owned_part(text: str) -> float | None:
    """'420 m² од кои 168 m² во сопственост на ТТК Банка' → 168"""
    m = re.search(r"од\s+кои\s+(\d[\d.,]*)\s*(?:м2|м²|m2|m²)", text or "", re.I)
    return _number(m.group(1)) if m else None


def kind_of(type_text: str) -> str:
    n = norm(type_text)
    for stem, kind in KIND_WORDS:
        if f" {stem}" in n:
            return kind
    return "other"


def place(address: str) -> tuple[str | None, str | None]:
    """Address → (city, Skopje municipality or None)."""
    n = norm(address)
    m = _KO.search(address or "")

    def skopje():   # the cadastral municipality decides when the street part names another
        return SKOPJE, (infer_district(m.group(1), SKOPJE) if m else None) or infer_district(address, SKOPJE)

    for t_norm, town in _TOWN_NORM:
        if f" {t_norm} " in n:
            return skopje() if town == SKOPJE else (town, None)
    if any(f" {norm(p).strip()} " in n for p in SKOPJE_PARTS):
        return skopje()
    if m:   # only a cadastral municipality: 'КО Србица Вон Град' → 'Србица'
        ko = re.sub(r"\s*\bвон\s+град\b.*$", "", m.group(1), flags=re.I)
        ko = clean(re.sub(r"^\d[\d\-\s]*|\s+\d+$", "", ko))
        return ko or None, None
    return None, None


def yes(s: str | None) -> bool | None:
    s = norm(s).strip()
    if s.startswith(("da", "ima")):
        return True
    return False if s.startswith("ne") else None


def ownership(owner: str, area: str, bank: Bank) -> tuple[str, bool]:
    """Owner column → (plain label, co-owned?). Names of other owners are never kept."""
    o = norm(owner)
    shared = "sosopstv" in o or " del od " in o or owned_part(area) is not None
    if not clean(owner):
        return "?", shared
    if norm(bank.short).strip() not in o and " banka " not in o:
        return ("Сосопственост" if "sosopstv" in o else "Друго лице (не банката)"), shared
    rest = re.sub(r"\([^)]*\)?", " ", owner or "")                      # '(за дел од имотот…)'
    rest = re.sub(rf"(?i){re.escape(bank.name)}|{re.escape(bank.short)}\w*\s+банка(\s+ад)?(\s+скопје)?", " ", rest)
    shared = shared or bool(re.search(r"[А-ЯЃЌЉЊЏЅЈA-Z]{2,}", rest))      # other owners' names follow the bank
    return ("Банката и други сосопственици" if shared else "Банката"), shared


def source_id(row: dict) -> str:
    """Stable across monthly reports (the row number is not): property sheet + cadastral municipality."""
    m = _KO.search(row.get("address", ""))
    ko = norm(m.group(1) if m else row.get("address", "")).replace(".", " ")
    sheet = re.sub(r"\D+", "-", row.get("sheet", "")).strip("-")
    return "-".join(filter(None, [sheet or None, "-".join(ko.split())[:40] or None]))


def detail_fields(item: dict) -> dict:
    """What run.py stores as the listing's detail (there is no detail page). Prices
    are taken as written: the bank's figures are totals, never €/m² or placeholders."""
    from ..text import detect_utilities, land_type, needs_renovation

    text = f"{item['title']}\n{item['description']}"
    return {
        "description": item["description"],
        "fields": item["fields"],
        "address": item["address"],
        "extra": item["extra"],
        "deal": "sale",
        "agency": 0,
        "abroad": 0,
        "utilities": detect_utilities(text),
        "renovation": int(needs_renovation(text)),
        "land_type": land_type(None, text) if item["kind"] == "land" else None,
    }


# ----------------------------------------------------------------- row → listing
def to_listing(row: dict, bank: Bank, as_of: str | None, today: date | None = None,
               currency: str | None = "EUR", mkd_per_eur: float = 61.5) -> dict | None:
    """One IP-report row ({no, type, address, sheet, area, possession, encumbrance, owner,
    price}) → a listing dict (same shape as the other sources) plus 'description',
    'fields', 'extra' for the detail update."""
    type_mk = clean(row.get("type", ""))
    if not type_mk:
        return None
    today = today or date.today()
    # The report is the bank's current offer: while it is recent, count the
    # listing as fresh (the 30-day age filter is meant for stale classifieds).
    fresh = as_of and (today - date.fromisoformat(as_of)).days <= 62
    renewed = today.isoformat() if fresh else as_of
    address, area_text, price_text = row.get("address", ""), row.get("area", ""), row.get("price", "")
    kind = kind_of(type_mk)
    if kind == "other":
        kind = kind_of(f"{address} {area_text}")       # 'Градежен објект' + 'Гаража' / 'деловен простор'
    areas = parse_areas(area_text)
    part = owned_part(area_text)
    amount, unit = parse_money(price_text, currency)
    price = amount / mkd_per_eur if amount and unit == "MKD" else amount
    city, district = place(address)
    if not city:
        city, district = place(f"{address} {type_mk}")  # 'Пекара … - Охрид', 'с.Орланци'
    possession, encumbered = yes(row.get("possession")), yes(row.get("encumbrance"))
    owner_label, co_owned = ownership(row.get("owner", ""), area_text, bank)
    area = part or (areas[0] if areas else None)
    title = redact(f"{type_mk[:1].upper()}{type_mk[1:]}" + (f" {int(area)} м²" if area else "")
                   + (f", {city}" if city else "") + " — продажба од банка")
    notes = []
    if possession is False:
        notes.append("Банката нема владение (имотот не е во нејзин посед).")
    if encumbered:
        notes.append("Има заложно право или други товари на имотот.")
    if co_owned:
        notes.append("Сосопственост — не е целиот имот во сопственост на банката.")
    price_shown = price_text + (f" (≈ {round(price):,} €)".replace(",", ".") if unit == "MKD" and price else "")
    desc = redact(
        f"Имот во сопственост на {bank.name} наменет за продажба (Образец ИП"
        + (f", состојба на {datetime.fromisoformat(as_of).strftime('%d.%m.%Y')}" if as_of else "") + "). "
        f"{type_mk}, {address}. Имотен лист: {row.get('sheet') or '?'}. "
        f"Површина: {area_text or '?'}. Владение: {row.get('possession') or '?'}. "
        f"Товари: {row.get('encumbrance') or '?'}. Сопственост: {owner_label}. "
        f"Цена: {price_shown or '?'}. " + " ".join(notes))
    fields = {"Тип": type_mk, "Адреса": address, "Имотен лист": row.get("sheet", ""),
              "Површина": area_text, "Владение": row.get("possession", ""),
              "Товари": row.get("encumbrance", ""), "Сопственост": owner_label, "Цена": price_shown}
    if len(areas) > 1 and not part:
        fields["Земјиште"] = f"{int(areas[1])} м²"
    return {
        "source": bank.source,
        "source_id": source_id(row),
        "url": encode_url(bank.page_url),
        "cat": None,
        "kind": kind,
        "deal": "sale",
        "title": title,
        "price_eur": round(price) if price else None,
        "price_note": None,
        "price_text": price_text,
        "old_price_eur": None,
        "area_m2": area,
        "rooms": None,
        "city": city,
        "district": district,
        "posted": None,
        "renewed": renewed,
        "image": None,
        "promoted": False,
        "abroad": False,
        # detail-level facts (applied at once: there is no detail page to read)
        "description": desc,
        "fields": fields,
        "address": address or None,
        "extra": {"bank": bank.name, "report_date": as_of, "possession": possession, "encumbered": encumbered,
                  "co_owned": co_owned, "sheet": row.get("sheet"), "type_mk": type_mk,
                  "currency": unit, "price_amount": amount},
    }
