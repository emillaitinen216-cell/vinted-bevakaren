#!/usr/bin/env python3
"""
Blocket-bevakaren
=================

Söker igenom Blocket efter elektronik som ligger klart under vad samma modell brukar kosta
(iPhone, Samsung Galaxy, PlayStation 5, Nintendo Switch, grafikkort, AirPods och MacBook)
och lägger upp fynden i en egen, betald Telegram-grupp – med vad inköpssajter som Swappie
betalar för samma modell.

    python blocket_bot.py --once          # en körning: sök, lägg upp fynd, svara i Telegram
    python blocket_bot.py --dry-run       # visa vad som skulle läggas upp, skicka inget
    python blocket_bot.py --marknad       # visa marknadspriserna boten räknat fram

Se README.md för hur den ställs in.
"""
from __future__ import annotations

import argparse
import base64
import html as htmllib
import json
import logging
import os
import random
import re
import sqlite3
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

import yaml

try:
    from zoneinfo import ZoneInfo
    STOCKHOLM = ZoneInfo("Europe/Stockholm")
except Exception:  # saknas tidszonsdata: nära nog
    STOCKHOLM = timezone(timedelta(hours=1))

log = logging.getLogger("blocket-bot")
HERE = Path(__file__).resolve().parent
QUIET = False   # --tyst: inga fynd, namn eller chatt-id i loggen (loggarna i ett publikt repo syns för alla)

DEFAULTS: dict = {
    "name": "TechSnipes",
    "price": 149,                 # medlemskapet i kronor per period
    "interval": "month",          # month eller year (kortbetalning via Stripe)
    "member_days": 30,            # så länge en Swish-betalning gäller
    "remind_days": 3,             # påminnelse så här många dagar innan medlemskapet går ut
    "window_days": 21,            # marknadspriset räknas på annonser från de senaste så här många dagarna
    "min_samples": 8,             # ... och kräver minst så här många annonser av samma modell
    "min_discount": 0.25,         # fynd = minst så här mycket under marknadspriset (0.25 = 25 %)
    "max_discount": 0.65,         # mer än så under = troligen fel, trasig eller bluff – hoppas över
    "resale_share": 0.92,         # vinsten räknas som om du säljer för så här stor del av marknadspriset
    "min_profit": 500,            # minsta vinst i kronor (kan sättas per sökning)
    "pages": 2,                   # sidor per sökning och körning (50 annonser per sida)
    "seed_pages": 6,              # första körningen: så här många sidor, tyst, för att lära sig priserna
    "max_deals_per_run": 12,
    "sold_check_hours": 96,       # fynd kollas om de sålts så här länge
    "quiet_hours": [23, 7],       # fynd utan ljud mellan de här timmarna (svensk tid)
    "buyback_every_hours": 24,    # inköpssajternas priser läses av så här ofta
    "pause": [3, 6],              # sekunder mellan anropen till Blocket
    "exclude_keywords": [],
    "searches": [],
    "buyback_sites": [],
}

BLOCKET_SEARCH = "https://www.blocket.se/recommerce/forsale/search"
BLOCKET_ITEM = "https://www.blocket.se/recommerce/forsale/item/{id}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")


# --------------------------------------------------------------------------
# Text och modeller
# --------------------------------------------------------------------------

def fold(text: str) -> str:
    """Gemener, utan accenter (men å/ä/ö kvar), enkla mellanslag."""
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    text = text.replace("″", '"').replace("”", '"').replace("’", "'")
    return re.sub(r"\s+", " ", text).strip()


def money(value: float) -> str:
    return f"{round(value):,}".replace(",", " ")


NEGATION = re.compile(r"(?<![a-zåäö])(ej|inte|inga|ingen|inget|aldrig|utan|no|not|noll|0)\s+([a-zåäö]+\s+)?$")


def bad_words_in(text: str, words: list[str]) -> list[str]:
    """Vilka av orden som står i texten och inte är nekade ("inga sprickor", "inte låst" räknas inte)."""
    t = " " + fold(text) + " "
    found = []
    for word in words:
        w = fold(word)
        own_negation = bool(NEGATION.match(w.split()[0] + " "))      # "ej face id" är själva varningen
        end = r"(?![a-zåäö0-9])" if len(w) <= 3 else ""             # korta ord ("pc") bara som hela ord
        for m in re.finditer(r"(?<![a-zåäö0-9])" + re.escape(w) + end, t):
            if own_negation or not NEGATION.search(t[max(0, m.start() - 25):m.start()]):
                found.append(word)
                break
    return found


def storage_of(title: str, memory: str = "") -> str:
    """"128 GB" / "1 TB" ur Blockets fält eller titeln, annars ""."""
    for text in (memory, title):
        m = re.search(r"(?<![\d.])(\d{2,4}|1|2)\s*(gb|tb)\b", fold(text))
        if m and (m.group(2) == "tb" or int(m.group(1)) >= 16):
            return f"{int(m.group(1))} {m.group(2).upper()}"
    return ""


def _iphone(t: str) -> str | None:
    m = re.search(r"\biphone\s*(se|air|duo|xs|xr|x|\d{1,2}e?)\b(?:\s*(pro\s*max|pro|plus|max|mini))?", t)
    if not m:
        return None
    gen, kind = m.group(1), re.sub(r"\s+", " ", m.group(2) or "")
    if gen == "se":
        year = re.search(r"\b(2020|2022|2016)\b", t)
        return f"iPhone SE {year.group(1)}" if year else "iPhone SE"
    name = {"air": "Air", "duo": "Duo", "xs": "XS", "xr": "XR", "x": "X"}.get(gen, gen)
    return " ".join(["iPhone", name] + [w.capitalize() for w in kind.split()])


def _galaxy(t: str) -> str | None:
    if not re.search(r"\b(galaxy|samsung)\b", t):
        return None
    m = re.search(r"(?<![a-z0-9])(s|a|z ?fold ?|z ?flip ?)(\d{1,2})(?![0-9])\s*(ultra|plus|\+|fe|edge)?(?![a-z])", t)
    if not m:
        return None
    series = {"s": "S", "a": "A"}.get(m.group(1).strip()) or ("Z Fold " if "fold" in m.group(1) else "Z Flip ")
    extra = {"+": "Plus", "plus": "Plus", "ultra": "Ultra", "fe": "FE", "edge": "Edge"}.get(m.group(3) or "", "")
    return " ".join(filter(None, ["Galaxy", f"{series}{m.group(2)}", extra]))


def _ps5(t: str) -> str | None:
    if not re.search(r"\bps\s*-?5\b|\bplaystation\s*5\b", t):
        return None
    if re.search(r"\bpro\b", t):
        return "PS5 Pro"
    slim, digital = "slim" in t, bool(re.search(r"digital|utan (skiv|disc)", t))
    return "PS5" + (" Slim" if slim else "") + (" Digital" if digital else "")


def _switch(t: str) -> str | None:
    if not re.search(r"\bswitch\b", t):
        return None
    if re.search(r"\bswitch\s*2\b", t):
        return "Switch 2"
    if "oled" in t:
        return "Switch OLED"
    if "lite" in t:
        return "Switch Lite"
    return "Switch"


def _gpu(t: str) -> str | None:
    cards = set()
    for m in re.finditer(r"\b(rtx|gtx)\s*-?\s*(\d{4})\s*(ti\s*super|ti|super)?\b", t):
        cards.add(" ".join(filter(None, [m.group(1).upper(), m.group(2), re.sub(r"\s+", " ", m.group(3) or "").title()])))
    for m in re.finditer(r"\b(?:radeon\s*)?rx\s*-?\s*(\d{4})\s*(xtx|xt|gre)?\b", t):
        cards.add(" ".join(filter(None, ["RX", m.group(1), (m.group(2) or "").upper()])))
    return cards.pop() if len(cards) == 1 else None   # flera kort i samma annons: hoppa över


def _airpods(t: str) -> str | None:
    if "airpods" not in t:
        return None
    if re.search(r"airpods\s*max", t):
        return "AirPods Max"
    if re.search(r"airpods\s*pro", t):
        gen = re.search(r"airpods\s*pro\s*\(?\s*(2|3)\b|\b(2|3)\s*(?::?a|nd|rd)?\s*gen", t)
        return f"AirPods Pro {gen.group(1) or gen.group(2)}" if gen else "AirPods Pro"
    gen = re.search(r"airpods\s*\(?\s*(2|3|4)\b|\b(2|3|4)\s*(?::?a|nd|rd|th)?\s*gen", t)
    return f"AirPods {gen.group(1) or gen.group(2)}" if gen else None


def _macbook(t: str) -> str | None:
    m = re.search(r"\bmacbook\s*(air|pro)\b", t)
    chip = re.search(r"\bm([1-6])\s*(pro|max|ultra)?\b", t)
    if not m or not chip:
        return None
    size = re.search(r"\b(13|14|15|16)(?:[.,]\d)?\s*(?:\"|'|tum|inch|”)", t) or re.search(r"\b(13|14|15|16)\b", t)
    parts = ["MacBook", m.group(1).title(), "M" + chip.group(1) + (" " + chip.group(2).title() if chip.group(2) else "")]
    return " ".join(parts + ([size.group(1) + '"'] if size else []))


FAMILIES = {"iphone": _iphone, "galaxy": _galaxy, "ps5": _ps5, "switch": _switch, "gpu": _gpu,
            "airpods": _airpods, "macbook": _macbook}
WITH_STORAGE = ("iphone", "galaxy")   # där lagringen påverkar priset mycket


def model_key(family: str, title: str, memory: str = "") -> str | None:
    """Modellen som annonsen gäller, t.ex. "iPhone 15 Pro 256 GB" – None om den inte går att avgöra."""
    model = FAMILIES[family](fold(title))
    if not model:
        return None
    if family in WITH_STORAGE:
        size = storage_of(title, memory)
        if not size:
            return None
        return f"{model} {size}"
    return model


# --------------------------------------------------------------------------
# Blocket
# --------------------------------------------------------------------------

class Blocked(Exception):
    """Blocket svarar 403/429: sluta för den här körningen."""


@dataclass
class Listing:
    id: int
    title: str
    price: float
    url: str
    image: str = ""
    location: str = ""
    ts: float = 0.0            # när annonsen lades upp (sekunder)
    private: bool = True
    shipping: bool = False
    memory: str = ""


@dataclass
class ItemPage:
    description: str = ""
    condition: str = ""
    sold: bool = False         # såld eller borttagen
    gone: bool = False         # sidan finns inte längre


def http_get(url: str, timeout: float = 25) -> tuple[int, str]:
    """Hämtar en sida som en vanlig webbläsare. curl_cffi om det finns (ser ut som Chrome), annars urllib."""
    headers = {"Accept-Language": "sv-SE,sv;q=0.9,en;q=0.8"}
    try:
        from curl_cffi import requests as creq  # type: ignore
        r = creq.get(url, impersonate="chrome", timeout=timeout, headers=headers)
        return r.status_code, r.text
    except ImportError:
        pass
    req = urllib.request.Request(url, headers={**headers, "User-Agent": UA,
                                               "Accept": "text/html,application/xhtml+xml"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""


def search_url(search: dict, page: int = 1) -> str:
    params: list[tuple[str, str]] = [("q", search["q"]), ("sort", "PUBLISHED_DESC")]
    if search.get("category"):
        cat = str(search["category"])
        params.append(("product_category" if cat.startswith("2.") else "sub_category", cat))
    params += [("trade_type", "1"), ("dealer_segment", "1")]          # säljes, privatpersoner
    params += [("condition", c) for c in ("1", "2", "3", "4")]        # inte "Funkar inte"
    if page > 1:
        params.append(("page", str(page)))
    return BLOCKET_SEARCH + "?" + urllib.parse.urlencode(params)


def _state(page: str) -> dict | None:
    """Sökresultatet som sidan själv använder (base64-JSON i en script-tagg)."""
    m = re.search(r'<script[^>]*data-react-query-state[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return None
    raw = m.group(1).strip()
    for decode in (lambda r: base64.b64decode(r + "=" * (-len(r) % 4)), lambda r: r):
        try:
            data = json.loads(decode(raw))
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            return data
    return None


def page_hint(page: str) -> str:
    """Kort beskrivning av en sida som inte gick att läsa – sidans titel och storlek, inget om annonserna."""
    m = re.search(r"<title[^>]*>(.*?)</title>", page or "", re.S | re.I)
    title = re.sub(r"\s+", " ", htmllib.unescape(m.group(1))).strip()[:60] if m else "ingen titel"
    return f"{len(page or '')} tecken, titel: {title!r}"


def _from_state(page: str) -> tuple[list[Listing], int] | None:
    state = _state(page)
    if not state:
        return None
    data = None
    for q in state.get("queries") or []:
        key = (q.get("queryKey") or [None])[0]
        if isinstance(key, dict) and key.get("scope") == "search":
            data = (q.get("state") or {}).get("data") or {}
            break
    if data is None:
        return None
    out = []
    for doc in data.get("docs") or []:
        try:
            ad_id = int(doc.get("ad_id") or doc.get("id"))
            price = float((doc.get("price") or {}).get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if doc.get("type") not in (None, "bap") or price <= 0:
            continue
        flags = doc.get("flags") or []
        extras = {e.get("id"): (e.get("values") or [""])[0] for e in doc.get("extras") or [] if isinstance(e, dict)}
        out.append(Listing(
            id=ad_id, title=str(doc.get("heading") or ""), price=price,
            url=str(doc.get("canonical_url") or BLOCKET_ITEM.format(id=ad_id)),
            image=str((doc.get("image") or {}).get("url") or ""), location=str(doc.get("location") or ""),
            ts=float(doc.get("timestamp") or 0) / 1000, private="private" in flags,
            shipping="shipping_exists" in flags, memory=str(extras.get("memory_size") or "")))
    last = int((((data.get("metadata") or {}).get("paging") or {}).get("last")) or 1)
    return out, last


def _price(text: str) -> float:
    m = re.search(r"([\d\s\u00a0\u202f]+)\s*kr", htmllib.unescape(text))
    return float(re.sub(r"\D", "", m.group(1)) or 0) if m else 0.0


def _from_cards(page: str) -> list[Listing]:
    """Annonskorten i själva HTML-koden (om sidans JSON saknas)."""
    out = []
    for card in re.findall(r"<article\b.*?</article>", page, re.S):
        m = re.search(r'href="([^"]*/recommerce/forsale/item/(\d+))"', card)
        title = re.search(r"<h2[^>]*>(.*?)</h2>", card, re.S)
        if not m or not title or "Betald placering" in card:     # annonsplatser som butiker köpt
            continue
        spans = [htmllib.unescape(re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<span[^>]*>(.*?)</span>", card, re.S)]
        price = next((_price(x) for x in spans if re.fullmatch(r"[\d\s\u00a0\u202f]+kr", x)), 0.0)
        if price <= 0:
            continue
        memory = next((x for x in spans if re.fullmatch(r"\d+\s*(GB|TB)", x)), "")
        img = re.search(r'<img[^>]*src="([^"]+)"', card)
        loc = re.search(r'<span class="[^"]*truncate[^"]*">([^<]+)</span>', card)
        out.append(Listing(id=int(m.group(2)), title=htmllib.unescape(re.sub(r"<[^>]+>", "", title.group(1))).strip(),
                           price=price, url=m.group(1), image=img.group(1) if img else "",
                           location=htmllib.unescape(loc.group(1)).strip() if loc else "", memory=memory))
    return out


def _from_ld(page: str) -> list[Listing]:
    """Annonserna ur sidans strukturerade data för sökmotorer (sista utvägen)."""
    out = []
    for raw in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        items = ((data.get("mainEntity") or {}).get("itemListElement") or []) if isinstance(data, dict) else []
        for el in items:
            item = (el or {}).get("item") or {}
            m = re.search(r"/item/(\d+)", str(item.get("url") or ""))
            try:
                price = float(((item.get("offers") or {}).get("price")) or 0)
            except (TypeError, ValueError):
                price = 0
            if m and price > 0:
                out.append(Listing(id=int(m.group(1)), title=str(item.get("name") or ""), price=price,
                                   url=str(item["url"]), image=str(item.get("image") or "")))
    return out


def parse_search(page: str) -> tuple[list[Listing], int] | None:
    """Annonserna på en söksida och sista sidans nummer. None om sidan inte gick att läsa."""
    found = _from_state(page)
    if found is not None:
        return found
    for parse in (_from_cards, _from_ld):
        listings = parse(page)
        if listings:
            return listings, (99 if len(listings) >= 40 else 1)    # sista sidan okänd: fortsätt så länge sidorna är fulla
    return None


def parse_item(page: str) -> ItemPage:
    """Beskrivning, skick och om annonsen är såld, från annonssidan."""
    info = ItemPage()
    m = re.search(r'data-testid="description">(.*?)</div>\s*</div>', page, re.S)
    if m:
        text = re.sub(r"</p>|<br\s*/?>", "\n", m.group(1))
        info.description = htmllib.unescape(re.sub(r"<[^>]+>", "", text)).strip()
    if not info.description:
        m = re.search(r'<meta name="description" content="([^"]*)"', page)
        info.description = htmllib.unescape(m.group(1)) if m else ""
    m = re.search(r'\\?"id\\?":\\?"condition\\?",\\?"label\\?":\\?"Skick\\?",\\?"value\\?":\\?"([^"\\]+)', page)
    info.condition = m.group(1) if m else ""
    disposed = re.search(r'\\?"disposed\\?":(true|false)', page)
    avail = re.search(r'"availability"\s*:\s*"https?://schema\.org/(\w+)"', page)
    info.sold = (disposed is not None and disposed.group(1) == "true") or \
                (avail is not None and avail.group(1) not in ("InStock", "LimitedAvailability"))
    return info


class Blocket:
    def __init__(self, fetch=None, pause: tuple[float, float] = (3, 6), sleep=time.sleep):
        self.fetch = fetch or http_get
        self.pause, self.sleep = pause, sleep
        self.calls = 0
        self.between = None     # anropas i pauserna (svarar i Telegram under tiden)

    def _wait(self) -> None:
        if self.calls:
            delay = random.uniform(*self.pause)
            if self.between:
                self.between(delay)
            else:
                self.sleep(delay)
        self.calls += 1

    def search(self, search: dict, page: int = 1) -> tuple[list[Listing], int]:
        self._wait()
        status, body = self.fetch(search_url(search, page))
        if status in (403, 429):
            raise Blocked(f"Blocket svarade {status}")
        if status != 200:
            raise OSError(f"Blocket svarade {status}")
        parsed = parse_search(body)
        if parsed is None:
            raise OSError(f"kunde inte läsa sökresultatet (svar {status}, {page_hint(body)})")
        return parsed

    def item(self, item_id: int) -> ItemPage:
        self._wait()
        status, body = self.fetch(BLOCKET_ITEM.format(id=item_id))
        if status in (404, 410):
            return ItemPage(sold=True, gone=True)
        if status in (403, 429):
            raise Blocked(f"Blocket svarade {status}")
        if status != 200:
            raise OSError(f"Blocket svarade {status}")
        return parse_item(body)


# --------------------------------------------------------------------------
# Inköpssajter (Swappie, Fix My Phone …): "Upp till X kr" per modell, från deras öppna säljsidor
# --------------------------------------------------------------------------

def parse_buyback(page: str) -> dict[str, float]:
    """{modellnamn: högsta inköpspris} ur en säljsida där varje modell följs av "Prisuppskattning … Upp till X kr"."""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S | re.I)
    lines = [htmllib.unescape(line).strip(" \t\r*:\\") for line in re.sub(r"<[^>]+>", "\n", text).split("\n")]
    lines = [line for line in lines if line]
    prices: dict[str, float] = {}
    for n, line in enumerate(lines):
        if not line.lower().startswith("prisuppskattning") or n == 0:
            continue
        m = re.search(r"upp till\s*([\d\s ]+)\s*kr", " ".join(lines[n:n + 5]).lower())
        name = lines[n - 1]
        if m and len(name) < 60:
            price = float(re.sub(r"\D", "", m.group(1)) or 0)
            if price >= 300:     # "upp till 100 kr" = köper inte egentligen
                prices[name] = max(price, prices.get(name, 0))
    if not prices:   # Swappie skickar priserna som data i sidan ("model" … "examplePrice": {"amount": N})
        for name, amount in re.findall(r'"model":"([^"]{2,50})"[^{}]{0,800}?"examplePrice":\{[^{}]*?"amount":(\d+)', page):
            name = name.encode().decode("unicode_escape") if "\\u" in name else name
            if float(amount) >= 300:
                prices[name] = max(float(amount), prices.get(name, 0))
    return prices


def model_tokens(name: str) -> frozenset:
    t = fold(name).replace("+", " plus").replace('"', " ").replace("″", " ")
    t = re.sub(r"\(\s*\d{4}\s*\)|\b5g\b|\bsamsung\b|\bapple\b|\b\d+\s*(gb|tb)\b", " ", t)
    t = re.sub(r"\bgen\b|\bth\b|\bnd\b|\brd\b", " ", t)
    t = re.sub(r"\b(m\d)\s+(pro|max|ultra)\b", r"\1\2", t)   # M3 Pro-chip ≠ MacBook Pro M3
    return frozenset(re.findall(r"[a-zåäö0-9]+", t))


SIZE_TOKENS = {"11", "13", "14", "15", "16"}


def buyback_for(model: str, table: dict[str, float]) -> float | None:
    """Inköpspriset för modellen (utan lagring) i en sajts tabell. Bara exakt samma modell räknas."""
    want = model_tokens(model)
    for name, price in table.items():
        have = model_tokens(name)
        if have == want or (have < want and (want - have) <= SIZE_TOKENS):
            return price
    return None


# --------------------------------------------------------------------------
# Databas
# --------------------------------------------------------------------------

class Store:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(str(path))
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS listings (
                id INTEGER PRIMARY KEY, key TEXT, price REAL, first_seen REAL, last_seen REAL);
            CREATE INDEX IF NOT EXISTS listings_key ON listings (key, last_seen);
            CREATE TABLE IF NOT EXISTS deals (
                id INTEGER PRIMARY KEY, ts REAL, key TEXT, price REAL, market REAL, profit REAL,
                chat TEXT, message_id INTEGER, kind TEXT, html TEXT, url TEXT, status TEXT DEFAULT '',
                checked REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS members (
                user_id INTEGER PRIMARY KEY, name TEXT, status TEXT, via TEXT, since REAL, until REAL,
                reminded INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS buyback (site TEXT, model TEXT, price REAL, url TEXT, ts REAL,
                PRIMARY KEY (site, model));
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        """)
        self.db.commit()

    # inställningar
    def get(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row and row[0] is not None else default

    def set(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, "" if value is None else str(value)))
        self.db.commit()

    def starting_with(self, prefix: str) -> list[tuple[str, str]]:
        return self.db.execute("SELECT key, value FROM settings WHERE key LIKE ? AND value != ''",
                               (prefix.replace("%", "") + "%",)).fetchall()

    # annonser och marknadspris
    def see(self, listing: Listing, key: str | None, now: float) -> float | None:
        """Sparar annonsen. Returnerar förra priset (None = ny annons)."""
        row = self.db.execute("SELECT price FROM listings WHERE id = ?", (listing.id,)).fetchone()
        if row:
            self.db.execute("UPDATE listings SET price = ?, last_seen = ?, key = COALESCE(?, key) WHERE id = ?",
                            (listing.price, now, key, listing.id))
        else:
            self.db.execute("INSERT INTO listings VALUES (?, ?, ?, ?, ?)", (listing.id, key, listing.price, now, now))
        return row[0] if row else None

    def commit(self) -> None:
        self.db.commit()

    def market(self, key: str, since: float, exclude: int | None = None) -> tuple[float | None, int]:
        prices = [p for (p,) in self.db.execute(
            "SELECT price FROM listings WHERE key = ? AND last_seen >= ? AND id != ?", (key, since, exclude or -1))]
        return (statistics.median(prices) if prices else None), len(prices)

    def markets(self, since: float) -> list[tuple[str, float, int]]:
        rows: dict[str, list[float]] = {}
        for key, price in self.db.execute("SELECT key, price FROM listings WHERE key IS NOT NULL AND last_seen >= ?",
                                          (since,)):
            rows.setdefault(key, []).append(price)
        return sorted((k, statistics.median(v), len(v)) for k, v in rows.items())

    def prune(self, before: float) -> None:
        self.db.execute("DELETE FROM listings WHERE last_seen < ?", (before,))
        self.db.execute("DELETE FROM deals WHERE ts < ?", (before - 60 * 86400,))
        self.db.commit()

    # fynd
    def deal_posted(self, item_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM deals WHERE id = ?", (item_id,)).fetchone() is not None

    def add_deal(self, item_id: int, key: str, price: float, market: float, profit: float, chat: str,
                 message_id: int | None, kind: str, html: str, url: str, now: float) -> None:
        self.db.execute("INSERT OR REPLACE INTO deals (id, ts, key, price, market, profit, chat, message_id, kind, "
                        "html, url, status, checked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)",
                        (item_id, now, key, price, market, profit, chat, message_id, kind, html, url, now))
        self.db.commit()

    def deals_to_check(self, since: float, older_than: float, limit: int) -> list[tuple]:
        return self.db.execute(
            "SELECT id, chat, message_id, kind, html FROM deals WHERE status = '' AND ts >= ? AND checked <= ? "
            "AND message_id IS NOT NULL ORDER BY checked LIMIT ?", (since, older_than, limit)).fetchall()

    def set_deal(self, item_id: int, **values) -> None:
        for k, v in values.items():
            self.db.execute(f"UPDATE deals SET {k} = ? WHERE id = ?", (v, item_id))
        self.db.commit()

    def deal(self, item_id: int) -> tuple | None:
        return self.db.execute("SELECT chat, message_id, kind, html, url, status FROM deals WHERE id = ?",
                               (item_id,)).fetchone()

    def deal_stats(self, since: float) -> tuple[int, int, float]:
        row = self.db.execute("SELECT COUNT(*), SUM(status = 'SÅLD'), AVG(profit) FROM deals WHERE ts >= ?",
                              (since,)).fetchone()
        return int(row[0] or 0), int(row[1] or 0), float(row[2] or 0)

    # medlemmar
    def member(self, user_id: int) -> dict | None:
        row = self.db.execute("SELECT user_id, name, status, via, since, until, reminded FROM members "
                              "WHERE user_id = ?", (user_id,)).fetchone()
        return dict(zip(("user_id", "name", "status", "via", "since", "until", "reminded"), row)) if row else None

    def set_member(self, user_id: int, **values) -> None:
        if not self.member(user_id):
            self.db.execute("INSERT INTO members (user_id, name, status, via, since, until) VALUES (?, '', '', '', ?, 0)",
                            (user_id, time.time()))
        for k, v in values.items():
            self.db.execute(f"UPDATE members SET {k} = ? WHERE user_id = ?", (v, user_id))
        self.db.commit()

    def members(self, status: str | None = None) -> list[dict]:
        rows = self.db.execute("SELECT user_id FROM members" + (" WHERE status = ?" if status else ""),
                               (status,) if status else ()).fetchall()
        return [self.member(r[0]) for r in rows]

    # inköpssajter
    def set_buyback(self, site: str, prices: dict[str, float], url: str, now: float) -> None:
        self.db.execute("DELETE FROM buyback WHERE site = ?", (site,))
        self.db.executemany("INSERT INTO buyback VALUES (?, ?, ?, ?, ?)",
                            [(site, m, p, url, now) for m, p in prices.items()])
        self.db.commit()

    def buyback_tables(self) -> dict[str, tuple[str, dict[str, float]]]:
        out: dict[str, tuple[str, dict[str, float]]] = {}
        for site, model, price, url in self.db.execute("SELECT site, model, price, url FROM buyback"):
            out.setdefault(site, (url, {}))[1][model] = price
        return out


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

class TelegramError(Exception):
    def __init__(self, code, description: str, parameters: dict | None = None):
        super().__init__(f"{code}: {description}")
        self.code, self.description = code, str(description)
        self.parameters = parameters or {}


def telegram_api(token: str, method: str, params: dict | None = None, timeout: float = 40):
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(params or {}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read())
        except ValueError:
            data = {"ok": False, "error_code": e.code, "description": e.reason}
    except OSError as e:  # inte URL:en i felet – där står token
        raise TelegramError(None, f"kunde inte nå Telegram ({type(e).__name__})") from None
    if not data.get("ok"):
        raise TelegramError(data.get("error_code"), data.get("description", ""), data.get("parameters"))
    return data.get("result")


class Telegram:
    def __init__(self, token: str, api=None):
        self.token, self.api = token, api or telegram_api
        self.on_migrate = None     # anropas när en grupp blivit supergrupp (nytt chatt-id)

    def __call__(self, method: str, **params):
        params = {k: v for k, v in params.items() if v is not None}
        try:
            return self.api(self.token, method, params)
        except TelegramError as e:
            new = e.parameters.get("migrate_to_chat_id")
            if not new or "chat_id" not in params:
                raise
            if self.on_migrate:
                self.on_migrate(params["chat_id"], new)
            return self.api(self.token, method, {**params, "chat_id": new})


# --------------------------------------------------------------------------
# Stripe (kortbetalning som prenumeration – boten frågar Stripe själv, ingen server behövs)
# --------------------------------------------------------------------------

STRIPE_ENDED = ("canceled", "unpaid", "incomplete_expired")


def _form(params: dict, prefix: str = "") -> list[tuple[str, str]]:
    out = []
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            out += _form(value, name)
        elif isinstance(value, list):
            for n, v in enumerate(value):
                out += _form(v, f"{name}[{n}]") if isinstance(v, dict) else [(f"{name}[{n}]", str(v))]
        elif value is not None:
            out.append((name, "true" if value is True else "false" if value is False else str(value)))
    return out


def stripe_api(key: str, method: str, path: str, params: dict | None = None):
    query = urllib.parse.urlencode(_form(params or {}))
    url = "https://api.stripe.com" + path + (f"?{query}" if method == "GET" and query else "")
    req = urllib.request.Request(url, data=query.encode() if method != "GET" else None, method=method,
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read())["error"]["message"]
        except (ValueError, KeyError, TypeError):
            why = e.reason
        raise TelegramError(e.code, f"Stripe: {why}") from None


class Stripe:
    def __init__(self, key: str, cfg: dict, store: Store, api=None):
        self.key, self.cfg, self.store = key, cfg, store
        self.api = api or stripe_api

    def call(self, method: str, path: str, params: dict | None = None):
        return self.api(self.key, method, path, params)

    def price_id(self) -> str:
        amount, interval = int(self.cfg["price"]), "year" if self.cfg.get("interval") == "year" else "month"
        lookup = f"blocket_vip_{amount}_{interval}"
        if found := self.store.get(f"stripe:price:{lookup}"):
            return found
        prices = (self.call("GET", "/v1/prices", {"lookup_keys": [lookup], "active": True}) or {}).get("data") or []
        price = prices[0] if prices else self.call("POST", "/v1/prices", {
            "currency": "sek", "unit_amount": amount * 100, "recurring": {"interval": interval},
            "lookup_key": lookup, "product_data": {"name": f"{self.cfg['name']} medlemskap"}})
        self.store.set(f"stripe:price:{lookup}", price["id"])
        return str(price["id"])

    def checkout_link(self, user_id: int) -> str | None:
        saved = json.loads(self.store.get(f"stripe:open:{user_id}") or "{}")
        if saved.get("url") and time.time() - saved.get("ts", 0) < 20 * 3600:
            return saved["url"]
        session = self.call("POST", "/v1/checkout/sessions", {
            "mode": "subscription", "locale": "sv", "client_reference_id": str(user_id),
            "line_items": [{"price": self.price_id(), "quantity": 1}],
            "success_url": "https://telegram.org/", "metadata": {"tg": str(user_id)},
            "subscription_data": {"metadata": {"tg": str(user_id)}}}) or {}
        if not session.get("url"):
            return None
        self.store.set(f"stripe:open:{user_id}", json.dumps({"url": session["url"], "ts": int(time.time())}))
        self.store.set(f"stripe:pending:{session['id']}", json.dumps({"tg": user_id, "ts": int(time.time())}))
        return str(session["url"])

    def paid(self) -> list[tuple[int, dict]]:
        done = []
        for key, raw in self.store.starting_with("stripe:pending:"):
            info, session_id = json.loads(raw), key.split(":", 2)[2]
            session = self.call("GET", f"/v1/checkout/sessions/{session_id}") or {}
            if session.get("status") == "complete" and session.get("payment_status") in ("paid", "no_payment_required"):
                done.append((int(info["tg"]), session))
                self.store.set(key, "")
                self.store.set(f"stripe:open:{info['tg']}", "")
            elif session.get("status") == "expired" or time.time() - info.get("ts", 0) > 26 * 3600:
                self.store.set(key, "")
        return done

    def subscription_status(self, sub: str) -> str:
        try:
            return str((self.call("GET", f"/v1/subscriptions/{sub}") or {}).get("status") or "")
        except TelegramError as e:
            if e.code == 404:
                return "canceled"
            raise

    def portal(self, customer: str) -> str | None:
        return (self.call("POST", "/v1/billing_portal/sessions",
                          {"customer": customer, "return_url": "https://telegram.org/"}) or {}).get("url")


# --------------------------------------------------------------------------
# Fynd
# --------------------------------------------------------------------------

@dataclass
class Deal:
    listing: Listing
    key: str
    search: dict
    market: float
    samples: int
    profit: float
    discount: float
    buyback: list[tuple[str, float, str]] = field(default_factory=list)   # (sajt, pris, länk)
    page: ItemPage | None = None


def evaluate(listing: Listing, key: str, search: dict, cfg: dict, market: float | None, samples: int) -> tuple[Deal | None, str]:
    """Är annonsen ett fynd? (fynd, varför inte)."""
    if market is None or samples < int(cfg["min_samples"]):
        return None, f"för få annonser ({samples})"
    discount = 1 - listing.price / market
    if discount < float(search.get("min_discount", cfg["min_discount"])):
        return None, f"bara {round(discount * 100)} % under"
    if discount > float(cfg["max_discount"]):
        return None, f"misstänkt billig ({round(discount * 100)} % under)"
    if listing.price < float(search.get("min_price", 0)):
        return None, "under minpriset"
    profit = market * float(cfg["resale_share"]) - listing.price
    if profit < float(search.get("min_profit", cfg["min_profit"])):
        return None, f"vinst {round(profit)} kr"
    return Deal(listing, key, search, market, samples, profit, discount), ""


def in_quiet_hours(cfg: dict, now: float) -> bool:
    hours = cfg.get("quiet_hours")
    if not hours:
        return False
    h = datetime.fromtimestamp(now, STOCKHOLM).hour
    start, end = int(hours[0]), int(hours[1])
    return h >= start or h < end if start > end else start <= h < end


def deal_html(deal: Deal) -> tuple[str, list]:
    l = deal.listing
    lines = [f"🔥 <b>{escape(deal.key)} – {money(l.price)} kr</b>",
             f"📉 {round(deal.discount * 100)} % under Blocket-priset (≈ {money(deal.market)} kr, {deal.samples} annonser)",
             f"💰 Vinst ≈ <b>+{money(deal.profit)} kr</b> om du säljer vidare på Blocket"]
    sure = [(site, price) for site, price, _ in deal.buyback if price > l.price]
    for site, price, _ in deal.buyback:
        lines.append(f"🏷️ {escape(site)} betalar upp till {money(price)} kr")
    if sure:
        site, price = max(sure, key=lambda s: s[1])
        lines.append(f"🔒 Sälj direkt till {escape(site)}: upp till <b>+{money(price - l.price)} kr</b>")
    facts = [f"📍 {escape(l.location)}" if l.location else "", "📦 Kan skickas" if l.shipping else "",
             escape(deal.page.condition) if deal.page and deal.page.condition else ""]
    if any(facts):
        lines.append(" · ".join(f for f in facts if f))
    lines.append(f"<i>{escape(l.title[:90])}</i>")
    if deal.page and deal.page.description:
        desc = re.sub(r"\s+", " ", deal.page.description).strip()
        lines.append("💬 " + escape(desc[:180] + ("…" if len(desc) > 180 else "")))
    while len("\n".join(lines)) > 1000 and len(lines) > 3:   # bildtexten får vara högst 1024 tecken (med "❌ SÅLD")
        lines.pop()
    buttons = [[{"text": "🔗 Öppna på Blocket", "url": l.url}],
               [{"text": "🙋 Jag tar den", "callback_data": f"claim:{l.id}"}]]
    for site, _, url in deal.buyback[:2]:
        buttons.append([{"text": f"🏷️ Sälj till {site}", "url": url}])
    return "\n".join(lines), buttons


# --------------------------------------------------------------------------
# Texter
# --------------------------------------------------------------------------

def start_text(cfg: dict) -> str:
    return "\n".join([
        f"<b>📖 Så funkar {escape(cfg['name'])}</b>",
        "",
        "Boten söker igenom Blocket dygnet runt och lägger upp elektronik som ligger klart under vad samma "
        "modell brukar kosta: iPhone, Samsung Galaxy, PlayStation 5, Nintendo Switch, grafikkort, AirPods och MacBook.",
        "",
        "<b>Ett fynd</b>",
        "🔥 Modell och pris",
        f"📉 Hur mycket under Blocket-priset den ligger. Blocket-priset är mittpriset för samma modell (och lagring) "
        f"bland privata annonser de senaste {cfg['window_days']} dagarna.",
        f"💰 Ungefärlig vinst om du säljer vidare för {round(cfg['resale_share'] * 100)} % av Blocket-priset.",
        "🏷️ Vad inköpssajter som Swappie betalar som mest för modellen – då kan du sälja direkt utan att vänta "
        "på en köpare. Deras pris gäller bästa skick och största lagring, så räkna med lite mindre.",
        "",
        "<b>🙋 Jag tar den</b> – tryck när du köper, så vet de andra att den är tagen. Tryck igen för att släppa den.",
        "<b>❌ SÅLD</b> – boten kollar fynden och markerar dem när annonsen är borta.",
        "",
        "<b>Innan du köper</b>: be om fler bilder, kolla att mobilen inte är spärrad (iCloud/Google-konto), fråga "
        "efter kvitto och betala hellre med Blockets köpskydd än i förväg med Swish till en okänd.",
    ])


def pay_text(cfg: dict, payinfo: str, card_url: str | None) -> str:
    price = f"{money(cfg['price'])} kr"
    lines = [f"<b>💎 Bli medlem i {escape(cfg['name'])}</b>",
             f"Underprisad elektronik från Blocket direkt i mobilen. <b>{price} per "
             f"{'år' if cfg.get('interval') == 'year' else 'månad'}</b>.", ""]
    if card_url:
        lines.append(f'💳 <b>Kort / Apple Pay</b>: <a href="{escape(card_url)}">Betala här</a> – du släpps in direkt '
                     "och kan avsluta när du vill.")
    if payinfo:
        lines.append(f"📱 <b>Swish</b>: {escape(payinfo)} – skicka sedan en <b>skärmdump på betalningen</b> här i "
                     f"chatten. Gäller {cfg['member_days']} dagar.")
    if not card_url and not payinfo:
        lines.append("Betalningen är inte inställd än – försök igen om en stund.")
    return "\n".join(lines)


def owner_help(cfg: dict) -> str:
    return "\n".join([
        f"<b>👑 Du styr {escape(cfg['name'])}</b>",
        "",
        "1. Skapa en grupp i Telegram, slå på <b>Ämnen</b> (Topics) och lägg till mig som admin med rätten att "
        "bjuda in användare, hantera ämnen och ta bort meddelanden.",
        "2. <code>/betalinfo Swish 07X-XXX XX XX (Namn)</code> – vad som visas för den som vill betala med Swish.",
        "3. <code>/lank</code> – ansökningslänken du delar på TikTok m.m. Den som ansöker får betalinfon av mig.",
        "",
        "Betalningar med skärmdump kommer hit med ✅ Släpp in / ❌ Neka. Kortbetalningar (Stripe) släpps in direkt.",
        "<code>/medlemmar</code> – vilka som är med och när de går ut",
        "<code>/status</code> – hur det går: fynd, sålda, marknadspriser",
    ])


# --------------------------------------------------------------------------
# Boten
# --------------------------------------------------------------------------

class Bot:
    STRIPE_EVERY = 20
    SUBSCRIPTIONS_EVERY = 6 * 3600

    def __init__(self, cfg: dict, store: Store, blocket: Blocket, tg: Telegram | None = None,
                 stripe: Stripe | None = None, fetch=None, dry_run: bool = False, clock=time.time):
        self.cfg, self.store, self.blocket, self.tg, self.stripe = cfg, store, blocket, tg, stripe
        self.fetch = fetch or http_get
        self.dry_run, self.clock = dry_run, clock
        self.next_stripe = 0.0
        self.posted = 0
        self.blocket.between = self.listen
        if tg:
            tg.on_migrate = self.migrate

    # ---- Telegram-läget ----
    @property
    def owner(self) -> str:
        return self.store.get("owner")

    @property
    def group(self) -> str:
        return self.store.get("group")

    def send(self, chat, text: str, buttons: list | None = None, **extra) -> dict | None:
        if not self.tg or not chat:
            return None
        try:
            return self.tg("sendMessage", chat_id=chat, text=text, parse_mode="HTML",
                           link_preview_options={"is_disabled": True},
                           reply_markup={"inline_keyboard": buttons} if buttons else None, **extra)
        except TelegramError as e:
            log.warning("Telegram: kunde inte skicka ett meddelande (%s)", e.code)
            return None

    def topic(self, name: str) -> int | None:
        """Ämnets id i gruppen – skapas första gången. None = gruppen har inga ämnen."""
        if not name or not self.forum():
            return None
        key = f"topic:{self.group}:{name}"
        if found := self.store.get(key):
            return int(found)
        try:
            res = self.tg("createForumTopic", chat_id=self.group, name=name)
        except TelegramError as e:
            if "not a forum" in e.description.lower() or "topics" in e.description.lower():
                self.store.set("group_forum", "0")
                self.store.set("group_forum_checked", int(self.clock()))
            log.warning("Telegram: kunde inte skapa ämnet (%s: %s)", e.code, e.description[:80])
            return None
        self.store.set(key, res["message_thread_id"])
        return int(res["message_thread_id"])

    def forum(self) -> bool:
        """Har gruppen Ämnen? Saknades de förra gången kollar boten igen var 15:e minut."""
        if self.store.get("group_forum") != "0":
            return True
        now = self.clock()
        if now - float(self.store.get("group_forum_checked") or 0) < 900:
            return False
        self.store.set("group_forum_checked", int(now))
        try:
            chat = self.tg("getChat", chat_id=self.group) or {}
        except TelegramError:
            return False
        if chat.get("is_forum"):
            self.store.set("group_forum", "1")
            log.info("Telegram: gruppen har nu Ämnen – fynden sorteras i ämnen")
            return True
        return False

    def migrate(self, old, new) -> None:
        if str(old) == self.group:
            self.store.set("group", new)
            self.store.set("group_forum", "")
            log.info("Telegram: gruppen blev en supergrupp – fortsätter där")

    def setup_group(self) -> None:
        """Skriver "📖 Start här" i ett eget ämne och skapar ämnena för fynden. Försöker igen var 15:e
        minut tills det gått (t.ex. om boten inte var admin än eller gruppen saknade Ämnen)."""
        if not self.group or self.store.get(f"topic:{self.group}:📖 Start här"):
            return
        written = self.store.get(f"start_written:{self.group}")
        now = self.clock()
        if written and now - float(self.store.get("setup_tried") or 0) < 900:
            return
        self.store.set("setup_tried", int(now))
        if self.store.get("group_forum") == "0":
            self.forum()
        thread = self.topic("📖 Start här")
        if written and not thread:
            return
        res = self.send(self.group, start_text(self.cfg), message_thread_id=thread)
        if not res:
            return
        self.store.set(f"start_written:{self.group}", "1")
        try:
            self.tg("pinChatMessage", chat_id=self.group, message_id=res["message_id"], disable_notification=True)
            if thread:
                self.tg("closeForumTopic", chat_id=self.group, message_thread_id=thread)
        except TelegramError:
            pass
        if thread:
            for name in dict.fromkeys(s.get("topic") for s in self.cfg["searches"] if s.get("topic")):
                self.topic(name)
            log.info("Telegram: ämnena i gruppen är klara")

    # ---- lyssna på Telegram (mellan anropen till Blocket och efter sökningen) ----
    def listen(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return
            if not self.tg or left < 1:
                time.sleep(left)
                return
            self.poll(min(int(left), 25))
            if self.stripe and time.monotonic() >= self.next_stripe:
                self.next_stripe = time.monotonic() + self.STRIPE_EVERY
                self.stripe_check()

    def poll(self, timeout: int = 0) -> int:
        offset = int(self.store.get("tg:offset") or 0)
        try:
            updates = self.tg("getUpdates", offset=offset or None, timeout=max(0, timeout),
                              allowed_updates=["message", "callback_query", "chat_join_request", "my_chat_member"]) or []
        except TelegramError as e:
            log.warning("Telegram: %s", e.description[:80])
            time.sleep(min(5, max(1, timeout)))
            return 0
        for update in updates:
            self.store.set("tg:offset", int(update["update_id"]) + 1)
            try:
                self.handle(update)
            except Exception:
                log.exception("Telegram: kunde inte hantera en uppdatering")
        return len(updates)

    def handle(self, u: dict) -> None:
        if "my_chat_member" in u:
            self.on_member_change(u["my_chat_member"])
        elif "chat_join_request" in u:
            self.on_join_request(u["chat_join_request"])
        elif "callback_query" in u:
            self.on_button(u["callback_query"])
        elif "message" in u:
            msg = u["message"]
            chat = msg.get("chat") or {}
            if msg.get("migrate_to_chat_id"):
                self.migrate(chat.get("id"), msg["migrate_to_chat_id"])
                return
            if chat.get("type") == "private":
                self.on_private(msg)
            elif str(chat.get("id")) and (msg.get("text") or "").split("@")[0].strip() == "/start" \
                    and str((msg.get("from") or {}).get("id")) == self.owner:
                self.use_group(chat)

    def use_group(self, chat: dict) -> None:
        if str(chat["id"]) == self.group:
            return
        self.store.set("group", chat["id"])
        self.store.set("group_forum", "1" if chat.get("is_forum") else "")
        log.info("Telegram: fynden går nu till %s", "en grupp" if QUIET else chat.get("title"))
        self.setup_group()
        self.send(self.owner, "✅ Fynden läggs upp i gruppen från och med nu. Ansökningslänk: /lank")

    def on_member_change(self, m: dict) -> None:
        chat, who = m.get("chat") or {}, str((m.get("from") or {}).get("id") or "")
        new = (m.get("new_chat_member") or {}).get("status")
        if chat.get("type") == "private":
            return
        if new in ("member", "administrator"):
            if not self.owner and who:
                self.store.set("owner", who)
            if who == self.owner:
                self.use_group(chat)
        elif new in ("left", "kicked") and str(chat.get("id")) == self.group:
            self.store.set("group", "")
            self.send(self.owner, "⚠️ Jag är borttagen ur gruppen – inga fynd läggs upp förrän du lägger till mig igen.")

    def is_active(self, user_id: int) -> bool:
        m = self.store.member(user_id)
        return bool(m and m["status"] == "medlem")

    def on_private(self, msg: dict) -> None:
        user = msg.get("from") or {}
        uid, chat = int(user.get("id")), msg["chat"]["id"]
        text = (msg.get("text") or "").strip()
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if not self.owner:
            self.store.set("owner", uid)
            log.info("Telegram: ägaren har kopplat boten")
        if str(uid) == self.owner:
            self.owner_command(cmd, arg.strip(), chat)
            return
        if cmd == "/prenumeration":
            self.subscription(chat, uid)
            return
        member = self.store.member(uid)
        if member and member["status"] == "medlem" and not ("photo" in msg or "document" in msg):
            until = (" till " + datetime.fromtimestamp(member["until"], STOCKHOLM).strftime("%-d/%-m")
                     if member.get("until") and member["via"] == "swish" else "")
            self.send(chat, f"✅ Du är medlem{until}. Fynden kommer i gruppen."
                      + (" Ändra eller avsluta kortbetalningen: /prenumeration" if member["via"] == "stripe" else ""))
            return
        if "photo" in msg or "document" in msg:
            self.payment_proof(msg, uid, user)
            return
        self.send(chat, self.pay_message(uid))

    def pay_message(self, uid: int, preview: bool = False) -> str:
        card = "https://checkout.stripe.com/…" if preview and self.stripe else None
        if self.stripe and not preview:
            try:
                card = self.stripe.checkout_link(uid)
            except (TelegramError, OSError) as e:
                log.warning("Stripe: kunde inte skapa en betallänk (%s)", getattr(e, "code", type(e).__name__))
        text = pay_text(self.cfg, self.store.get("payinfo"), card)
        link = self.store.get("join_link")
        if link and not self.store.member(uid):
            text += f"\n\nAnsök till gruppen här: {escape(link)}"
        return text

    def payment_proof(self, msg: dict, uid: int, user: dict) -> None:
        """Skärmdump på en Swish-betalning: till ägaren med ✅ / ❌."""
        name = str(user.get("first_name") or user.get("username") or "Någon")[:30]
        member = self.store.member(uid) or {}
        if member.get("status") not in ("medlem",):
            self.store.set_member(uid, name=name, status="väntar", via=member.get("via") or "")
        renew = member.get("status") == "medlem"
        caption = (f"<b>💸 {'Förnyelse' if renew else 'Betalning'} från</b> "
                   f'<a href="tg://user?id={uid}">{escape(name)}</a>'
                   + (f" (@{escape(user['username'])})" if user.get("username") else "") + "\nSläpp in?")
        try:
            self.tg("copyMessage", chat_id=self.owner, from_chat_id=msg["chat"]["id"], message_id=msg["message_id"],
                    caption=caption, parse_mode="HTML", reply_markup={"inline_keyboard": [[
                        {"text": "✅ Godkänn", "callback_data": f"join:ok:{uid}"},
                        {"text": "❌ Neka", "callback_data": f"join:no:{uid}"}]]})
        except TelegramError as e:
            log.warning("Telegram: kunde inte skicka skärmdumpen till ägaren (%s)", e.code)
            self.send(msg["chat"]["id"], "Något gick fel – försök igen om en stund.")
            return
        self.send(msg["chat"]["id"], "✅ Tack! Skärmdumpen är skickad. Du får ett meddelande här när den är kollad.")

    def owner_command(self, cmd: str, arg: str, chat) -> None:
        if cmd == "/betalinfo":
            if arg:
                self.store.set("payinfo", arg)
                self.send(chat, "✅ Sparat. Så här ser det ut för den som vill gå med:\n\n" + self.pay_message(0, preview=True))
            else:
                self.send(chat, "Skriv till exempel: <code>/betalinfo Swish 07X-XXX XX XX (Ditt namn)</code>")
        elif cmd == "/lank":
            if not self.group:
                self.send(chat, "Lägg först till mig i gruppen (som admin), så skapar jag länken.")
                return
            try:
                res = self.tg("createChatInviteLink", chat_id=self.group, name="Ansökan", creates_join_request=True)
            except TelegramError as e:
                self.send(chat, f"Telegram sa nej: {escape(e.description)}. Jag behöver rätten att bjuda in användare.")
                return
            self.store.set("join_link", res["invite_link"])
            self.send(chat, f"🔗 <b>Ansökningslänk</b>\n{escape(res['invite_link'])}\n\nDen som ansöker får "
                            "betalinfon av mig och släpps in när betalningen är klar.")
        elif cmd == "/medlemmar":
            rows = sorted(self.store.members("medlem"), key=lambda m: m["until"] or 9e12)
            waiting = self.store.members("väntar")
            lines = [f"<b>👥 {len(rows)} medlemmar</b>, {len(waiting)} väntar"]
            for m in rows[:40]:
                until = datetime.fromtimestamp(m["until"], STOCKHOLM).strftime("%-d/%-m") if m["until"] else "kort"
                lines.append(f'• <a href="tg://user?id={m["user_id"]}">{escape(m["name"] or "?")}</a> – '
                             f'{"💳 kort" if m["via"] == "stripe" else "📱 till " + until}')
            self.send(chat, "\n".join(lines))
        elif cmd == "/status":
            now = self.clock()
            total, sold, profit = self.store.deal_stats(now - 7 * 86400)
            markets = self.store.markets(now - self.cfg["window_days"] * 86400)
            ready = [m for m in markets if m[2] >= self.cfg["min_samples"]]
            self.send(chat, "\n".join([
                "<b>📊 Senaste 7 dagarna</b>",
                f"{total} fynd, {sold} markerade som sålda, snittvinst ≈ {money(profit)} kr",
                f"Marknadspris för {len(ready)} modeller (av {len(markets)} sedda).",
                f"Grupp: {'✅ kopplad' if self.group else '❌ saknas – lägg till mig i gruppen'}",
                f"Swish-info: {'✅' if self.store.get('payinfo') else '❌ /betalinfo'} · "
                f"Kort (Stripe): {'✅' if self.stripe else '–'}"]))
        else:
            self.send(chat, owner_help(self.cfg))

    def on_join_request(self, req: dict) -> None:
        chat = str((req.get("chat") or {}).get("id"))
        user = req.get("from") or {}
        uid = user.get("id")
        if chat != self.group or not isinstance(uid, int) or user.get("is_bot"):
            return
        name = str(user.get("first_name") or user.get("username") or "Någon")[:30]
        member = self.store.member(uid)
        if member and member["status"] == "medlem":      # betalat redan (t.ex. kort innan ansökan)
            self.approve(uid)
            return
        self.store.set_member(uid, name=name, status="väntar")
        reached = self.send(req.get("user_chat_id") or uid,
                            f"<b>👋 Tack för din ansökan!</b>\n\n{self.pay_message(uid)}")
        self.send(self.owner, f'<b>🆕 Ny ansökan</b> från <a href="tg://user?id={uid}">{escape(name)}</a>'
                  + ("" if reached else "\n⚠️ Jag kunde inte skriva till hen – skriv själv och be om betalning."),
                  [[{"text": "✅ Släpp in", "callback_data": f"join:ok:{uid}"},
                    {"text": "❌ Neka", "callback_data": f"join:no:{uid}"}]])

    def approve(self, uid: int) -> bool:
        """Släpper in personen: väntande ansökan godkänns, annars en personlig inbjudan."""
        try:
            self.tg("approveChatJoinRequest", chat_id=self.group, user_id=uid)
            return True
        except TelegramError as e:
            if "USER_ALREADY_PARTICIPANT" in e.description:
                return True
        try:
            link = self.tg("createChatInviteLink", chat_id=self.group, name=f"medlem:{uid}", member_limit=1)
        except TelegramError as e:
            log.warning("Telegram: kunde inte bjuda in en ny medlem (%s)", e.code)
            return False
        self.send(uid, f"Gå med i gruppen här: {escape(link['invite_link'])}")
        return True

    def add_time(self, uid: int, via: str, name: str = "") -> None:
        now = self.clock()
        m = self.store.member(uid) or {}
        if via == "swish":
            base = max(now, m.get("until") or 0) if m.get("status") == "medlem" else now
            until = base + int(self.cfg["member_days"]) * 86400
        else:
            until = 0
        self.store.set_member(uid, status="medlem", via=via, until=until, reminded=0,
                              **({"name": name} if name else {}))

    def on_button(self, q: dict) -> None:
        data, uid = str(q.get("data") or ""), int((q.get("from") or {}).get("id") or 0)
        answer = ""
        if data.startswith("claim:"):
            answer = self.claim(q, int(data.split(":")[1]))
        elif m := re.fullmatch(r"join:(ok|no):(\d+)", data):
            if str(uid) != self.owner:
                answer = "Bara ägaren kan göra det."
            else:
                answer = self.decide(int(m.group(2)), m.group(1) == "ok", q)
        try:
            self.tg("answerCallbackQuery", callback_query_id=q["id"], text=answer or None)
        except TelegramError:
            pass

    def decide(self, uid: int, ok: bool, q: dict) -> str:
        member = self.store.member(uid) or {}
        renew = member.get("status") == "medlem"
        if ok:
            if not renew and not self.approve(uid):
                return "Telegram sa nej – jag behöver rätten att bjuda in användare."
            self.add_time(uid, "swish")
            until = datetime.fromtimestamp(self.store.member(uid)["until"], STOCKHOLM).strftime("%-d/%-m")
            self.send(uid, f"<b>✅ {'Förnyat' if renew else 'Välkommen'}!</b>\nDu är med till och med <b>{until}</b>. "
                           "Fynden kommer i gruppen – läs gärna 📖 Start här först.")
            result = f"✅ Godkänd till {until}"
        else:
            if not renew:
                try:
                    self.tg("declineChatJoinRequest", chat_id=self.group, user_id=uid)
                except TelegramError:
                    pass
                self.store.set_member(uid, status="nekad")
            self.send(uid, "Betalningen kunde inte godkännas. Hör av dig om du tror att det är fel.")
            result = "❌ Nekad"
        msg = q.get("message") or {}
        try:  # visa beslutet i ägarens meddelande och ta bort knapparna
            if msg.get("caption") is not None or "photo" in msg or "document" in msg:
                self.tg("editMessageCaption", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
                        caption=f"{msg.get('caption') or ''}\n{result}"[:1000])
            elif msg:
                self.tg("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
                        text=f"{msg.get('text') or ''}\n{result}"[:4000])
        except TelegramError:
            pass
        return result

    def claim(self, q: dict, item_id: int) -> str:
        user = q.get("from") or {}
        uid, name = str(user.get("id")), str(user.get("first_name") or user.get("username") or "Någon")[:20]
        key = f"claim:{item_id}"
        holder = json.loads(self.store.get(key) or "{}")
        if holder and holder.get("id") != uid:
            return f"{holder.get('name')} har redan tagit den."
        taken = not holder
        self.store.set(key, json.dumps({"id": uid, "name": name}) if taken else "")
        msg = q.get("message") or {}
        rows = [row for row in ((msg.get("reply_markup") or {}).get("inline_keyboard") or [])]
        for row in rows:
            for b in row:
                if b.get("callback_data") == key:
                    b["text"] = f"🙋 {name} tar den (tryck för att släppa)" if taken else "🙋 Jag tar den"
        try:
            self.tg("editMessageReplyMarkup", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
                    reply_markup={"inline_keyboard": rows})
        except (TelegramError, KeyError):
            pass
        return "Den är din – lycka till!" if taken else "Släppt."

    def subscription(self, chat, uid: int) -> None:
        sub = json.loads(self.store.get(f"stripe:sub:{uid}") or "{}")
        url = None
        if sub.get("customer") and self.stripe:
            try:
                url = self.stripe.portal(sub["customer"])
            except (TelegramError, OSError):
                url = None
        self.send(chat, f'<b>💳 Din prenumeration</b>\nÄndra kort eller avsluta här: <a href="{escape(url)}">Öppna</a>'
                  if url else "Du har ingen kortprenumeration som jag kan öppna.")

    # ---- betalningar ----
    def stripe_check(self) -> None:
        try:
            paid = self.stripe.paid()
        except (TelegramError, OSError) as e:
            log.warning("Stripe: kunde inte kolla betalningarna (%s)", getattr(e, "code", type(e).__name__))
            return
        for uid, session in paid:
            self.store.set(f"stripe:sub:{uid}", json.dumps({"sub": session.get("subscription"),
                                                           "customer": session.get("customer")}))
            self.add_time(uid, "stripe")
            if self.group:
                self.approve(uid)
            self.send(uid, "<b>✅ Välkommen!</b>\nBetalningen gick igenom och du är med i gruppen. "
                           "Ändra eller avsluta: /prenumeration")
            name = (self.store.member(uid) or {}).get("name") or "Någon"
            self.send(self.owner, f'💳 <a href="tg://user?id={uid}">{escape(name)}</a> betalade med kort och släpptes in.')
            log.info("Stripe: en ny medlem betalade med kort")

    def kick(self, uid: int) -> None:
        if not self.group:
            return
        try:  # bannlys och häv direkt: personen åker ut men kan gå med igen
            self.tg("banChatMember", chat_id=self.group, user_id=uid)
            self.tg("unbanChatMember", chat_id=self.group, user_id=uid, only_if_banned=True)
        except TelegramError as e:
            log.warning("Telegram: kunde inte ta bort en medlem (%s)", e.code)

    def check_members(self) -> None:
        """Swish-medlemskap som går ut: påminnelse några dagar innan, sedan ut ur gruppen."""
        now = self.clock()
        for m in self.store.members("medlem"):
            if m["via"] != "swish" or not m["until"]:
                continue
            if m["until"] < now:
                self.kick(m["user_id"])
                self.store.set_member(m["user_id"], status="slut")
                self.send(m["user_id"], "<b>Ditt medlemskap har gått ut.</b>\nVill du vara med igen: betala och "
                                        "skicka en skärmdump här, så släpper jag in dig.\n\n" + self.pay_message(m["user_id"]))
            elif m["until"] - now < int(self.cfg["remind_days"]) * 86400 and not m["reminded"]:
                self.store.set_member(m["user_id"], reminded=1)
                day = datetime.fromtimestamp(m["until"], STOCKHOLM).strftime("%-d/%-m")
                self.send(m["user_id"], f"⏰ <b>Ditt medlemskap går ut {day}.</b>\nFörnya genom att betala igen och "
                                        "skicka skärmdumpen här.\n\n" + self.pay_message(m["user_id"]))
        if self.stripe and now - float(self.store.get("stripe:checked") or 0) > self.SUBSCRIPTIONS_EVERY:
            self.store.set("stripe:checked", int(now))
            for key, raw in self.store.starting_with("stripe:sub:"):
                uid, info = int(key.rsplit(":", 1)[1]), json.loads(raw)
                try:
                    status = self.stripe.subscription_status(info.get("sub") or "")
                except (TelegramError, OSError):
                    continue
                if status in STRIPE_ENDED:
                    self.kick(uid)
                    self.store.set_member(uid, status="slut")
                    self.store.set(key, "")
                    self.send(uid, "💳 Din prenumeration har slutat och du är inte längre med i gruppen. "
                                   "Välkommen tillbaka när du vill!")

    # ---- inköpssajter ----
    def refresh_buyback(self) -> None:
        now = self.clock()
        if now - float(self.store.get("buyback:last") or 0) < float(self.cfg["buyback_every_hours"]) * 3600:
            return
        failed = False
        for site in self.cfg.get("buyback_sites") or []:
            try:
                status, body = self.fetch(site["url"])
                prices = parse_buyback(body) if status == 200 else {}
            except Exception as e:
                log.warning("Inköpspriser: %s gick inte att läsa (%s)", site["name"], type(e).__name__)
                failed = True
                continue
            failed = failed or not prices
            if prices:
                self.store.set_buyback(site["name"], prices, site.get("link") or site["url"], now)
                log.info("Inköpspriser: %d modeller från %s", len(prices), site["name"])
            else:
                log.warning("Inköpspriser: hittade inga priser hos %s (svar %s, %s, %d × prisuppskattning)",
                            site["name"], status, page_hint(body), body.lower().count("prisuppskattning"))
        # Gick någon sajt inte att läsa: försök igen om två timmar i stället för i morgon.
        every = float(self.cfg["buyback_every_hours"]) * 3600
        self.store.set("buyback:last", int(now - every + 2 * 3600) if failed else int(now))

    def buyback(self, key: str, family: str) -> list[tuple[str, float, str]]:
        model = re.sub(r"\s+\d+\s*(GB|TB)$", "", key)
        out = []
        for site, (url, table) in self.store.buyback_tables().items():
            sites = next((s for s in self.cfg.get("buyback_sites") or [] if s["name"] == site), {})
            if sites.get("families") and family not in sites["families"]:
                continue
            if (price := buyback_for(model, table)) is not None:
                out.append((site, price, url))
        return sorted(out, key=lambda x: -x[1])

    # ---- sökningen ----
    def run_searches(self, until: float) -> list[Deal]:
        now = self.clock()
        excl = list(self.cfg.get("exclude_keywords") or [])
        candidates: list[tuple[Listing, str, dict]] = []
        for search in self.cfg["searches"]:
            if time.monotonic() > until:
                log.info("Tiden är slut – resten av sökningarna tas nästa körning.")
                break
            seeded = self.store.get(f"seeded:{search['name']}")
            pages = int(self.cfg["pages"] if seeded else self.cfg["seed_pages"])
            seen = 0
            for page in range(1, pages + 1):
                try:
                    listings, last = self.blocket.search(search, page)
                except Blocked:
                    raise
                except OSError as e:
                    log.warning("%s: %s", search["name"], e)
                    break
                fresh = 0
                for listing in listings:
                    key = model_key(search["family"], listing.title, listing.memory)
                    if key and bad_words_in(listing.title, excl + list(search.get("exclude_keywords") or [])
                                            + list(search.get("title_exclude") or [])):
                        key = None
                    before = self.store.see(listing, key, now)
                    fresh += before is None
                    if key and seeded and (before is None or listing.price < before * 0.97):
                        candidates.append((listing, key, search))
                self.store.commit()
                seen += len(listings)
                if page >= last or (seeded and fresh == 0):
                    break
            if not seeded and seen:
                self.store.set(f"seeded:{search['name']}", int(now))
                log.info("%s: lärde mig priserna från %d annonser (inga fynd första gången)", search["name"], seen)
        deals = []
        since = now - self.cfg["window_days"] * 86400
        for listing, key, search in candidates:
            if self.store.deal_posted(listing.id):
                continue
            market, n = self.store.market(key, since, exclude=listing.id)
            deal, _ = evaluate(listing, key, search, self.cfg, market, n)
            if deal:
                deals.append(deal)
        deals.sort(key=lambda d: -d.profit)
        return deals

    def check_and_post(self, deals: list[Deal]) -> int:
        excl = list(self.cfg.get("exclude_keywords") or [])
        posted = 0
        for deal in deals:
            if posted >= int(self.cfg["max_deals_per_run"]):
                break
            try:
                deal.page = self.blocket.item(deal.listing.id)
            except Blocked:
                raise
            except OSError:
                deal.page = None
            if deal.page and (deal.page.sold or bad_words_in(
                    deal.page.description, excl + list(deal.search.get("exclude_keywords") or []))):
                self.store.add_deal(deal.listing.id, deal.key, deal.listing.price, deal.market, deal.profit,
                                    "", None, "skip", "", deal.listing.url, self.clock())
                continue
            deal.buyback = self.buyback(deal.key, deal.search["family"])
            if self.post(deal):
                posted += 1
        return posted

    def post(self, deal: Deal) -> bool:
        text, buttons = deal_html(deal)
        now = self.clock()
        if self.dry_run or not self.tg:
            print("\n" + re.sub(r"<[^>]+>", "", text) + f"\n{deal.listing.url}")
            self.store.add_deal(deal.listing.id, deal.key, deal.listing.price, deal.market, deal.profit,
                                "", None, "dry", text, deal.listing.url, now)
            return True
        if not self.group:
            log.warning("Ett fynd, men ingen grupp är kopplad – lägg till boten i gruppen.")
            return False
        thread = self.topic(deal.search.get("topic") or "")
        silent = in_quiet_hours(self.cfg, now)
        kind, res = "text", None
        if deal.listing.image:
            try:
                res = self.tg("sendPhoto", chat_id=self.group, photo=deal.listing.image, caption=text[:1024],
                              parse_mode="HTML", message_thread_id=thread, disable_notification=silent,
                              reply_markup={"inline_keyboard": buttons})
                kind = "photo"
            except TelegramError as e:
                log.warning("Telegram: bilden gick inte att skicka (%s) – skickar text", e.code)
        if res is None:
            res = self.send(self.group, text, buttons, message_thread_id=thread, disable_notification=silent)
        if not res:
            return False
        self.store.add_deal(deal.listing.id, deal.key, deal.listing.price, deal.market, deal.profit,
                            self.group, res["message_id"], kind, text, deal.listing.url, now)
        log.info("Fynd: %s", "ett fynd upplagt" if QUIET else f"{deal.key} {deal.listing.price} kr")
        return True

    def check_sold(self, until: float, limit: int = 15) -> int:
        now = self.clock()
        marked = 0
        rows = self.store.deals_to_check(now - self.cfg["sold_check_hours"] * 3600, now - 1800, limit)
        for item_id, chat, message_id, kind, text in rows:
            if time.monotonic() > until:
                break
            try:
                page = self.blocket.item(item_id)
            except OSError:
                continue
            self.store.set_deal(item_id, checked=now)
            if not page.sold:
                continue
            status = "BORTTAGEN" if page.gone else "SÅLD"
            self.store.set_deal(item_id, status=status)
            new = f"❌ <b>{status}</b>\n{text}"
            try:
                if kind == "photo":
                    self.tg("editMessageCaption", chat_id=chat, message_id=message_id, caption=new[:1024],
                            parse_mode="HTML")
                else:
                    self.tg("editMessageText", chat_id=chat, message_id=message_id, text=new[:4096], parse_mode="HTML",
                            link_preview_options={"is_disabled": True})
                marked += 1
            except TelegramError as e:
                log.warning("Telegram: kunde inte markera ett fynd som sålt (%s)", e.code)
        return marked

    def run_once(self, max_time: float = 420, listen_until: float = 0) -> int:
        start = time.monotonic()
        if self.tg and not self.dry_run:
            self.poll(0)
            self.setup_group()
            self.check_members()
        self.refresh_buyback()
        posted = 0
        try:
            deals = self.run_searches(start + max_time)
            posted = self.check_and_post(deals)
            if self.tg and not self.dry_run:
                n = self.check_sold(start + max_time + 60)
                if n:
                    log.info("Markerade %d fynd som sålda.", n)
        except Blocked as e:
            log.warning("%s – pausar till nästa körning.", e)
        self.store.prune(self.clock() - 60 * 86400)
        log.info("Klart: %d fynd.", posted)
        if self.tg and not self.dry_run and listen_until:
            left = start + listen_until - time.monotonic()
            if left > 0:
                self.listen(left)
        return posted


# --------------------------------------------------------------------------
# Start
# --------------------------------------------------------------------------

def load_config(path: Path) -> dict:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = {**DEFAULTS, **raw}
    for s in cfg["searches"]:
        if s.get("family") not in FAMILIES:
            raise SystemExit(f"config.yaml: sökningen {s.get('name')!r} har okänd family {s.get('family')!r} "
                             f"(finns: {', '.join(FAMILIES)})")
        s.setdefault("name", s["q"])
    return cfg


def main(argv: list[str] | None = None) -> int:
    global QUIET
    p = argparse.ArgumentParser(description="Bevakar Blocket efter underprisad elektronik.")
    p.add_argument("--config", default=str(HERE / "config.yaml"))
    p.add_argument("--db", default=str(HERE / "blocket_bot.db"))
    p.add_argument("--once", action="store_true", help="en körning (standard)")
    p.add_argument("--dry-run", action="store_true", help="skriv ut fynden i stället för att skicka dem")
    p.add_argument("--marknad", action="store_true", help="visa marknadspriserna")
    p.add_argument("--tyst", action="store_true", help="inga fynd eller namn i loggen")
    p.add_argument("--max-tid", type=float, default=420, help="sekunder för sökningen")
    p.add_argument("--lyssna", type=float, default=0, help="svara i Telegram tills så här många sekunder gått")
    p.add_argument("--meddela", help="skicka ett meddelande till ägaren och avsluta")
    args = p.parse_args(argv)
    QUIET = args.tyst
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    cfg = load_config(Path(args.config))
    store = Store(args.db)
    if args.marknad:
        for key, median, n in store.markets(time.time() - cfg["window_days"] * 86400):
            print(f"{key:40} {money(median):>8} kr  ({n} annonser)")
        return 0
    token = os.environ.get("BLOCKET_TELEGRAM_TOKEN", "").strip()
    tg = Telegram(token) if token and not args.dry_run else None
    if not tg and not args.dry_run:
        log.warning("BLOCKET_TELEGRAM_TOKEN saknas – kör utan Telegram (som --dry-run).")
    stripe_key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    stripe = Stripe(stripe_key, cfg, store) if stripe_key and tg else None
    bot = Bot(cfg, store, Blocket(pause=tuple(cfg["pause"])), tg, stripe, dry_run=args.dry_run or not tg)
    if args.meddela:
        if tg and bot.owner:
            bot.send(bot.owner, escape(args.meddela))
        return 0
    bot.run_once(args.max_tid, args.lyssna)
    return 0


if __name__ == "__main__":
    sys.exit(main())
