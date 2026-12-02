"""Stopanska banka — property the bank took over from bad loans and now sells.

Page: https://www.stb.com.mk/ostanati-sodrzini/prodazba-na-imot/
Every bank must publish an "Образец ИП" report each month (a National Bank
rule): the land, houses, flats and business premises it owns and wants to sell,
with the property-sheet number, area, whether the bank holds possession,
encumbrances, owner and an asking price in euros. Stopanska publishes it as a
small XLSX file linked from the page (17 properties on 31.10.2026).

Access (checked 2026-11-26): robots.txt allows everything except /umbraco/;
no crawl-delay. The site's terms allow copying for non-commercial use and using
parts of the information when the source is cited — every listing links back
to the bank's page. Two requests per run (page + file).

The "Лице за контакт" column (bank staff names and phones) is never read.
The row → listing mapping is shared with the other banks (bank_ip.py).
The bank's other list on that page ("имот од хипотека", /api/property-sales)
is bailiff sales without real prices — KIRSM already covers those, so skip it.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import date
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup

from ..text import clean
from .bank_ip import (KIND_WORDS, SKOPJE_PARTS, TOWNS, USER_AGENT, Bank, _number, detail_fields,  # noqa: F401
                      encode_url, fetch_bytes, kind_of, parse_areas, parse_money, place, source_id, to_listing)
from .bank_ip import report_date_text
from .bank_ip import yes as _yes  # noqa: F401

SOURCE = "stb"
PAGE_URL = "https://www.stb.com.mk/ostanati-sodrzini/prodazba-na-imot/"
BANK = "Стопанска банка АД Скопје"
STB = Bank(SOURCE, BANK, "стопанска", PAGE_URL, r"\.xlsx$")

# Column letters of the IP form (header row "Реден број | Опис | Адреса | ...").
COLS = {"A": "no", "B": "type", "C": "address", "D": "sheet", "E": "area", "F": "possession",
        "G": "encumbrance", "H": "owner", "I": "price"}          # J = contact person: ignored on purpose


# ----------------------------------------------------------------- page
def xlsx_url(html: str, base: str = PAGE_URL) -> str | None:
    """Link to the latest 'Образец ИП' spreadsheet on the bank's sale page."""
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.select("a[href]"):
        href = a["href"]
        label = clean(a.get_text(" "))
        if href.lower().split("?")[0].endswith(".xlsx") and ("ИП" in label or "ип" in href.lower()):
            return encode_url(urljoin(base, href))                       # Cyrillic file name
    return None


# ----------------------------------------------------------------- spreadsheet
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def read_rows(data: bytes) -> list[dict[str, str]]:
    """First worksheet as [{column letter: text}], standard library only."""
    z = zipfile.ZipFile(io.BytesIO(data))
    names = z.namelist()
    shared = []
    if "xl/sharedStrings.xml" in names:
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{_NS}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{_NS}t")))
    sheet = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in names else \
        sorted(n for n in names if n.startswith("xl/worksheets/sheet"))[0]
    rows = []
    for row in ET.fromstring(z.read(sheet)).iter(f"{_NS}row"):
        cells = {}
        for c in row.iter(f"{_NS}c"):
            col = re.match(r"[A-Z]+", c.get("r", "")).group()
            if col not in COLS:
                continue                                  # contact column (J) is never read
            t, v = c.get("t"), c.find(f"{_NS}v")
            if t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{_NS}t"))
            elif v is None or v.text is None:
                continue
            elif t == "s":
                val = shared[int(v.text)]
            else:
                val = v.text
            cells[col] = clean(val)
        if cells:
            rows.append(cells)
    return rows


def parse_price(text: str) -> float | None:
    """Euro prices only (the STB form is in €): '1.910.000ЕУР' → 1910000."""
    amount, unit = parse_money(text)
    return amount if unit == "EUR" else None


def report_date(rows: list[dict]) -> str | None:
    """'со состојба на 31.10.2026 година' → '2026-10-31'"""
    return report_date_text("\n".join(" ".join(r.values()) for r in rows[:10]))


def parse_xlsx(data: bytes, page_url: str = PAGE_URL, today: date | None = None) -> list[dict]:
    """Rows of the IP report → listing dicts (same shape as the other sources)
    plus 'description', 'fields', 'extra' for the detail update."""
    rows = read_rows(data)
    as_of = report_date(rows)
    bank = STB if page_url == PAGE_URL else Bank(SOURCE, BANK, "стопанска", page_url, STB.link)
    out = []
    for r in rows:
        if not re.fullmatch(r"\d+", r.get("A", "")) or not r.get("B") or not r.get("I") and not r.get("E"):
            continue
        if r.get("B") == "2" and r.get("C") == "3":
            continue                                   # the "1 | 2 | 3 …" column-number row
        item = to_listing({COLS[k]: v for k, v in r.items()}, bank, as_of, today=today, currency="EUR")
        if item:
            out.append(item)
    return out
