#!/usr/bin/env python3
"""
Vinted-bevakaren
================

Söker igenom Vinted efter underprisade märkesplagg (jeans, fältjackor,
dunjackor …), uppskattar vinsten vid återförsäljning och skickar en notis
(Telegram, Discord och/eller ntfy) när något ser lönsamt ut.

    python vinted_bot.py               # bevaka i en loop
    python vinted_bot.py --dry-run     # visa vad som matchar just nu, skicka inget
    python vinted_bot.py --kalibrera   # visa aktuella medianpriser per märke
    python vinted_bot.py --test-notis  # skicka en testnotis

Se README.md för installation och inställningar.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import logging
import math
import os
import random
import re
import sqlite3
import statistics
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from html import escape, unescape
from pathlib import Path

import yaml

from bokforing import BookMenu, Books, deal_title

try:
    from zoneinfo import ZoneInfo
    STOCKHOLM = ZoneInfo("Europe/Stockholm")
except Exception:  # saknas tidszonsdata: nära nog
    STOCKHOLM = timezone(timedelta(hours=1))

log = logging.getLogger("vinted-bot")
sys.modules.setdefault("vinted_bot", sys.modules[__name__])  # startad direkt: discord_knappar.py ska få samma modul, inte en kopia
HERE = Path(__file__).resolve().parent

# Tyst läge (--tyst): skriv inte ut fynd, chattnamn eller chat-id i loggen. För körningar vars loggar
# är publika, t.ex. GitHub Actions i ett publikt repo – annars kan vem som helst läsa fynden i realtid.
QUIET = False


def who(name: str, chat_id: str) -> str:
    """Hur en chatt beskrivs i loggen – utan namn och id i tyst läge."""
    if QUIET:
        return "en grupp/kanal" if str(chat_id).startswith("-") else "en privat chatt"
    return f"{name} (chat-id {chat_id})"

DEFAULTS: dict = {
    "domain": "vinted.se",
    "currency": "SEK",
    "interval_seconds": 240,
    "delay_between_searches": [3, 7],
    "max_pages": 3,
    "impersonate": "chrome",
    "notify_on_first_run": False,
    "shipping_estimate": 49,
    "sell_fee_percent": 0,
    "min_profit": 100,
    "min_roi_percent": 0,
    "condition_multipliers": {
        "Ny med prislapp": 1.25,
        "Ny utan prislapp": 1.1,
        "Mycket bra": 1.0,
        "Bra": 0.85,
        "Tillfredsställande": 0.6,
    },
    "exclude_keywords": [],
    "exclude_exceptions": [],           # fraser som aldrig räknas som exclude-ord ("barn coat")
    "womens_keywords": [],              # damplagg – hoppas över om titeln inte också säger unisex/herr
    "unisex_keywords": [],
    "premium_keywords": {},
    "notify": {},
    # Ämnen i Telegram-gruppen: ämnets namn -> sökningarnas taggar som hör dit (första träffen gäller).
    "topics": {
        "Dunjackor": ["Dunjacka"],
        "Jackor": ["Jacka", "Fältjacka"],
        "Jeans": ["Jeans", "Bootcut"],
        "Tröjor & skjortor": ["Tröja", "Skjorta", "Hoodie"],
        "Byxor & shorts": ["Byxor", "Shorts", "Mjukisbyxor"],
    },
    "quiet_hours": [23, 7],             # fynd kommer utan ljud mellan de här timmarna (svensk tid); false = av
    "deal_risk": True,
    "mens_catalog": 5,                  # Vinteds kategori "Herr": annonser utanför den skickas inte; false = av                  # hämta annonssidan för varje fynd och visa kopierisken i fyndet
    "daily_summary_hour": 20,           # "Dagens 5 bästa fynd" efter den här timmen (svensk tid); false = av
    "summary_topic": "⭐ Dagens bästa",
    "weekly_report": True,
    "info_topics": True,
    "commands_topic": "🤖 Kommandon",
    "chat_topic": "💬 Snack",
    "stats_topic": "📊 Statistik",
    "price_topic": "💰 Prischeck",
    "resell_topic": "📈 Resell Guide",
    "bargain_share": 0.6,               # privata bevakningar med maxpris får även plagg med liten vinst, om de kostar högst så stor
                                        # andel av vad de brukar säljas för (0.6 = minst 40 % under); kommer aldrig i gruppen
    "wins_topic": "🏆 Vinster",             # öppen flik där medlemmarna visar sina vinster (/sald hamnar också här)      # låst flik: bevaka vilka plagg som helst + hur man resellar bäst         # flik där man skriver ett plagg och får vad det kostar på Vinted
    "remove_unwatched_deals": True,     # ta bort inlägg med märken som tagits bort ur config.yaml
    "owner_alarms": True,               # privat larm till ägaren när boten stått still, spärras eller inte hittar fynd
    "trial_days": False,                # provvecka: så många dagar, sedan tas personen bort om hen inte uppgraderat (false = av)
    "trial_price": 49,                  # vad provveckan kostar (visas för den som ansöker)
    "giveaway": True,                   # veckans giveaway i Discord (#giveaway)
    "giveaway_days": 30,                # vinsten: så många dagars medlemskap (false = för alltid)
    "giveaway_new": True,               # false = den pågående dras, sedan startar ingen ny
    "tiktok_giveaway": None,            # {"draw": "2027-01-03"}: följ, gilla och reposta på TikTok för att vara med
    "offer": None,                      # tillfälligt pris på VIP: {id, name, price, until}
    "stripe_price": 150,                # kortbetalning via Stripe (kräver STRIPE_SECRET_KEY): kronor per period
    "stripe_interval": "month",         # month = per månad, year = per år
    "stripe_success_url": "https://telegram.org/",  # dit köparen kommer efter betalningen
    "join_requests": True,              # ansökningslänk: den som ansöker skickar skärmdump på betalningen, ägaren släpper in
    "brand_topics": False,              # en flik per märke också: varje fynd kommer även där (utan ljud), och i Discord
    "brand_groups": {},                 # sällsynta märken som delar flik: märke -> flikens namn
    "clean_deal_topics": True,          # fynd-flikarna är bara för fynd: annat tas bort och hänvisas till General/Snack
    "market_check": True,               # säljvärdet får inte vara högre än vad märket annonseras för just nu
    "auto_tune": True,                  # boten justerar varje sökings vinstgräns efter hur fynden säljs             # öppen flik där medlemmarna kan prata; false = ingen                # flikarna "👋 Välkommen" och "📖 Start här", som boten skriver och låser              # veckorapport på söndagar, i samma ämne som dagens bästa
}


class ConfigError(Exception):
    pass


class FetchError(Exception):
    pass


class Blocked(FetchError):
    """Vinted/Cloudflare nekade anropet (403/429) – dags att pausa."""


class Unavailable(FetchError):
    """Vinted hade ett tillfälligt fel (500–599) – går oftast bra några sekunder senare."""


# --------------------------------------------------------------------------
# Textmatchning
# --------------------------------------------------------------------------

_FOLD_EXTRA = str.maketrans({"ø": "o", "æ": "ae", "œ": "oe", "đ": "d", "ł": "l", "þ": "th"})


def fold(text: str) -> str:
    """Gemener utan accenter och apostrofer: "Fjällräven" -> "fjallraven", "Norrøna" -> "norrona", "Levi's" -> "levis"."""
    text = unicodedata.normalize("NFKD", text.casefold().translate(_FOLD_EXTRA))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"['’`´.]", "", text)


def words(text: str) -> list[str]:
    return re.findall(r"\w+", fold(text))


def contains_words(haystack: list[str], needle: tuple[str, ...]) -> bool:
    n = len(needle)
    return n > 0 and any(tuple(haystack[i:i + n]) == needle for i in range(len(haystack) - n + 1))


def hashtag(text: str) -> str:
    """Telegram-hashtagg av ett namn: "C.P. Company" -> "#CPCompany", "Fjällräven" -> "#Fjällräven"."""
    parts = re.findall(r"\w+", re.sub(r"['’`´.]", "", text))
    return "#" + "".join(p[:1].upper() + p[1:] for p in parts) if parts else ""


# Inte "utan" – "inte äkta utan kopia" betyder att det ÄR en kopia.
_NEGATIONS = ("ingen", "inga", "inget", "inte", "ej", "not", "non", "no")
_FILLER = ("en", "ett", "a", "an", "nan", "nagon", "nagot", "nagra", "some", "any")
# "inte för herr", "not suitable for men", "nie męska", "nicht Herren", "geen heren", "pas homme"
_UNISEX_NEGATED = re.compile(r"(?<!\w)(?:%s)(?:\W+\w+){0,2}\W*$" % "|".join(
    ("inte", "ej", "ingen", "inga", "not", "no", "non", "nie", "nicht", "kein", "keine", "geen", "niet", "pas")))
_NEGATED_BEFORE = re.compile(r"(?<!\w)(?:%s)\s+(?:(?:%s)\s+)?$" % ("|".join(_NEGATIONS), "|".join(_FILLER)))


def negated(text: str, pos: int, extra: tuple[str, ...] = ()) -> bool:
    """Står ett nekande ord före positionen, med högst ett småord emellan? ("äkta, inte en kopia")
    Texten ska vara fold():ad. extra = fler nekande ord, t.ex. "utan" ("utan kvitto")."""
    if _NEGATED_BEFORE.search(text[:pos]):
        return True
    return bool(extra) and bool(re.search(r"(?<!\w)(?:%s)\s+$" % "|".join(map(re.escape, extra)), text[:pos]))


def keyword_re(keyword: str) -> re.Pattern:
    """Matchar nyckelordet som helt ord/fras, oavsett skiftläge och accenter."""
    return re.compile(r"(?<!\w)" + re.escape(fold(keyword)) + r"(?!\w)")


# --------------------------------------------------------------------------
# Datamodell
# --------------------------------------------------------------------------

@dataclass
class Item:
    id: int
    title: str
    brand: str
    size: str
    condition: str
    price: float          # säljarens pris
    total: float          # pris inkl. Vinteds köparskydd
    currency: str
    url: str
    photo: str | None = None
    is_business: bool = False


@dataclass
class BrandRule:
    label: str
    resale: float
    max_price: float
    suspicious_below: float = 0.0
    min_price: float = 0.0
    skip: bool = False  # undantaget märke, t.ex. en billig sidolinje som annars skulle matcha
    exact: bool = False  # märket måste heta exakt så (t.ex. "Essentials", inte "Nike Sport Essentials")
    base_resale: float | None = None  # resale i config.yaml; resale sänks om märket annonseras billigare just nu


@dataclass
class Search:
    name: str
    query: str
    catalog_ids: list[int]
    min_profit: float
    min_roi_percent: float
    brands: list[tuple[tuple[str, ...], BrandRule]]
    other_brands: BrandRule | None
    sizes: set[str]
    exclude: list[tuple[str, re.Pattern]]
    premium: list[tuple[str, re.Pattern, float]]
    tags: list[str] = field(default_factory=list)
    base_min_profit: float | None = None  # min_profit i config.yaml; min_profit kan justeras av boten
    womens: list[tuple[str, re.Pattern]] = field(default_factory=list)
    unisex: list[re.Pattern] = field(default_factory=list)
    exclude_exceptions: list[re.Pattern] = field(default_factory=list)
    hot: bool = False                   # toppmärke: körs en extra gång mitt i varvet
    base_hot: bool | None = None        # hot i config.yaml; boten byter själv till det som säljs snabbast
    require: list[str] = field(default_factory=list)  # minst ett måste stå i titeln (t.ex. en skomodell)

    def rule_for(self, brand: str) -> BrandRule | None:
        brand_words = words(brand)
        matches = [rule for key, rule in self.brands
                   if (tuple(brand_words) == key if rule.exact else contains_words(brand_words, key))]
        # Ett undantag gäller alltid, även när ett längre märkesnamn också matchar
        # ("Ralph Lauren Chaps" ska undantas av "Chaps" trots att "Ralph Lauren" är längre).
        return next((r for r in matches if r.skip), None) or (matches[0] if matches else self.other_brands)

    def all_rules(self) -> list[BrandRule]:
        """Alla regler som kan ge fynd (undantagna märken räknas inte)."""
        return [r for _, r in self.brands if not r.skip] + ([self.other_brands] if self.other_brands else [])

    def price_cap(self) -> float:
        return max(r.max_price for r in self.all_rules())

    def price_floor(self) -> float:
        return min(r.min_price for r in self.all_rules())


@dataclass
class Deal:
    item: Item
    search: str
    resale: float
    cost: float
    profit: float
    roi: float
    bonuses: list[str] = field(default_factory=list)
    suspicious: bool = False
    price_drop_from: float | None = None
    hashtags: list[str] = field(default_factory=list)
    risk: str | None = None             # kort legitcheck av annonsen, t.ex. "🟢 Säljare & annons: låg risk …"


# --------------------------------------------------------------------------
# Konfiguration
# --------------------------------------------------------------------------

def _num(value, what: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{what} måste vara ett tal, fick {value!r}") from None


def squash(text: str) -> str:
    """Utan mellanslag, bindestreck och punkter: "Gel-1130", "gel 1130" och "GEL1130" blir lika."""
    return re.sub(r"[\s\-_.]+", "", fold(text))


def build_search(raw: dict, cfg: dict) -> Search:
    name = str(raw.get("name") or raw.get("query") or "").strip()
    if not name:
        raise ConfigError("Varje sökning behöver 'name' eller 'query'")
    catalog = raw.get("catalog") or []
    catalog = [int(c) for c in (catalog if isinstance(catalog, list) else [catalog])]
    max_price = raw.get("max_price")
    suspicious = _num(raw.get("suspicious_below", 0), f"{name}: suspicious_below")
    min_price = _num(raw.get("min_price", 0), f"{name}: min_price")

    brands = []
    for label, spec in (raw.get("brands") or {}).items():
        if spec is None or spec is False or (isinstance(spec, str) and fold(spec) in ("ignorera", "ignore")):
            # T.ex. "Thomas Burberry: ignorera" – matchar annars "Burberry" men är en billig sidolinje.
            brands.append((tuple(words(str(label))), BrandRule(str(label), 0.0, 0.0, skip=True)))
            continue
        spec = spec if isinstance(spec, dict) else {"resale": spec}
        mp = spec.get("max_price", max_price)
        if mp is None:
            raise ConfigError(f"{name}: märket '{label}' saknar max_price (sätt det på märket eller sökningen)")
        rule = BrandRule(
            label=str(label),
            resale=_num(spec.get("resale"), f"{name}/{label}: resale"),
            max_price=_num(mp, f"{name}/{label}: max_price"),
            suspicious_below=_num(spec.get("suspicious_below", suspicious), f"{name}/{label}: suspicious_below"),
            min_price=_num(spec.get("min_price", min_price), f"{name}/{label}: min_price"),
            exact=bool(spec.get("exact", False)),
        )
        brands.append((tuple(words(str(label))), rule))
    # Längst namn först, så att t.ex. "polo ralph lauren" vinner över "ralph lauren".
    brands.sort(key=lambda kv: len(kv[0]), reverse=True)

    other = None
    if raw.get("resale") is not None:
        if max_price is None:
            raise ConfigError(f"{name}: 'resale' för övriga märken kräver 'max_price'")
        other = BrandRule("övriga märken", _num(raw["resale"], f"{name}: resale"),
                          _num(max_price, f"{name}: max_price"), suspicious, min_price)
    if not any(not r.skip for _, r in brands) and other is None:
        raise ConfigError(f"{name}: ange 'brands' och/eller 'resale'")

    premium = {**(cfg.get("premium_keywords") or {}), **(raw.get("premium_keywords") or {})}
    exclude = list(cfg.get("exclude_keywords") or []) + list(raw.get("exclude_keywords") or [])
    womens = list(cfg.get("womens_keywords") or []) + list(raw.get("womens_keywords") or [])
    return Search(
        name=name,
        query=str(raw.get("query") or "").strip(),
        catalog_ids=catalog,
        min_profit=_num(raw.get("min_profit", cfg["min_profit"]), f"{name}: min_profit"),
        min_roi_percent=_num(raw.get("min_roi_percent", cfg["min_roi_percent"]), f"{name}: min_roi_percent"),
        brands=brands,
        other_brands=other,
        sizes={fold(str(s)) for s in raw.get("sizes") or []},
        exclude=[(str(k), keyword_re(str(k))) for k in exclude],
        premium=[(str(k), keyword_re(str(k)), _num(v, f"premium_keywords/{k}")) for k, v in premium.items()],
        tags=[str(tag) for tag in (raw.get("tags") or [])],
        womens=[(str(k), keyword_re(str(k))) for k in womens],
        unisex=[keyword_re(str(k)) for k in cfg.get("unisex_keywords") or []],
        exclude_exceptions=[keyword_re(str(k)) for k in cfg.get("exclude_exceptions") or []],
        hot=bool(raw.get("hot", False)),
        require=[squash(str(k)) for k in raw.get("require_keywords") or [] if squash(str(k))],
    )


def load_config(path: Path) -> tuple[dict, list[Search]]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(f"Hittar inte konfigurationsfilen {path}") from None
    except yaml.YAMLError as e:
        raise ConfigError(f"Fel i {path.name}: {e}") from None
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if k != "searches"}}
    cfg["condition_multipliers"] = {
        fold(k): float(v)
        for k, v in {**DEFAULTS["condition_multipliers"], **(raw.get("condition_multipliers") or {})}.items()
    }
    quiet = cfg.get("quiet_hours")
    if quiet not in (False, None) and not (isinstance(quiet, list) and len(quiet) == 2 and
                                           all(isinstance(h, int) and 0 <= h <= 23 for h in quiet)):
        raise ConfigError(f"{path.name}: quiet_hours ska vara två timmar, t.ex. [23, 7], eller false")
    searches = [build_search(s, cfg) for s in raw.get("searches") or [] if s.get("enabled", True)]
    if not searches:
        raise ConfigError(f"{path.name} innehåller inga aktiva sökningar")
    names = [s.name for s in searches]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise ConfigError(f"Sökningarnas namn måste vara unika: {', '.join(sorted(dupes))}")
    return cfg, searches


def load_dotenv(path: Path) -> None:
    """Läser KEY=VALUE-rader från .env. Ifyllda värden gäller före miljövariabler med samma namn."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip().strip("\"'")
            if value:
                os.environ[key] = value
            else:
                os.environ.setdefault(key, value)


# --------------------------------------------------------------------------
# Tolkning av Vinteds katalogsida
# --------------------------------------------------------------------------
#
# Vinteds katalogsida är en Next.js-app. Sökresultaten skickas med i sidans
# "flight data" som JSON-objekt av formen {"id":…,"productItem":{…}}. Med
# headern "RSC: 1" fås enbart den datan (utan HTML); annars ligger den
# JSON-kodad i <script>self.__next_f.push([1,"…"])</script>-taggar.

_NEXT_F = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')
_LIST_MARK = '"items":{"items":'
_ITEM_START = re.compile(r'\{"id":\d+,"productItem":')
KNOWN_CONDITIONS = {fold(c) for c in DEFAULTS["condition_multipliers"]} | {"godtagbar"}


def _txt(value) -> str:
    if value is None or (isinstance(value, str) and value.startswith("$undefined")):
        return ""
    return str(value)


def _amount(value) -> float | None:
    if isinstance(value, dict):
        value = value.get("amount")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def buyer_fee(price: float) -> float:
    """Vinteds köparskydd i Sverige: 5 % + 7,50 kr."""
    return round(price * 0.05 + 7.5, 2)


def split_second_line(line: str) -> tuple[str, str]:
    """"46 | W29 · Mycket bra" -> ("46 | W29", "Mycket bra")."""
    parts = [p.strip() for p in line.split("·") if p.strip()]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return ("", parts[0]) if fold(parts[0]) in KNOWN_CONDITIONS else (parts[0], "")
    return " · ".join(parts[:-1]), parts[-1]


def _to_item(p: dict, base_url: str) -> Item | None:
    try:
        item_id = int(p.get("id"))
    except (TypeError, ValueError):
        return None
    price = _amount(p.get("price"))
    if price is None:
        return None
    total = _amount(p.get("totalItemPrice"))
    if total is None:
        fee = _amount(p.get("serviceFee"))
        total = price + (fee if fee is not None else buyer_fee(price))
    box = p.get("itemBox") if isinstance(p.get("itemBox"), dict) else {}
    size, condition = split_second_line(_txt(box.get("secondLine")))
    photos = p.get("photos") if isinstance(p.get("photos"), list) else []
    photo = next((ph["url"] for ph in photos if isinstance(ph, dict) and ph.get("url")), None)
    url = _txt(p.get("url")) or f"/items/{item_id}"
    price_obj = p.get("price")
    user = p.get("user") if isinstance(p.get("user"), dict) else {}
    return Item(
        id=item_id,
        title=_txt(p.get("title")),
        brand=_txt(box.get("firstLine")),
        size=size,
        condition=condition,
        price=price,
        total=total,
        currency=_txt(price_obj.get("currencyCode")) if isinstance(price_obj, dict) else "",
        url=base_url + url if url.startswith("/") else url,
        photo=photo or _txt(p.get("thumbnailUrl")) or None,
        is_business=bool(user.get("isBusiness")),
    )


def parse_items(body: str, base_url: str) -> list[Item] | None:
    """Plockar ut annonserna ur katalogsidan. None betyder att formatet inte känns igen."""
    if "self.__next_f.push" in body:
        body = "".join(json.loads(m.group(1)) for m in _NEXT_F.finditer(body))
    decoder = json.JSONDecoder()
    raw: list[dict] = []
    mark = body.find(_LIST_MARK)
    if mark != -1:
        try:
            entries, _ = decoder.raw_decode(body, mark + len(_LIST_MARK))
            raw = [e["productItem"] for e in entries
                   if isinstance(e, dict) and isinstance(e.get("productItem"), dict)]
        except (ValueError, TypeError):
            raw = []
    if not raw:
        for m in _ITEM_START.finditer(body):
            try:
                obj, _ = decoder.raw_decode(body, m.start())
            except ValueError:
                continue
            if isinstance(obj.get("productItem"), dict):
                raw.append(obj["productItem"])
        if not raw and mark == -1:
            return None
    items, seen = [], set()
    for p in raw:
        item = _to_item(p, base_url)
        if item and item.id not in seen:
            seen.add(item.id)
            items.append(item)
    return items


# --------------------------------------------------------------------------
# Vinted-klient
# --------------------------------------------------------------------------

class VintedClient:
    def __init__(self, domain: str, currency: str, impersonate: str = "chrome", debug_dir: Path | None = None):
        try:
            from curl_cffi import requests as curl_requests
        except ImportError:
            raise SystemExit("Paketet curl_cffi saknas – kör: pip install -r requirements.txt") from None
        self._http = curl_requests
        self.base = f"https://www.{domain}"
        self.currency = currency
        self.impersonate = impersonate
        self.debug_dir = debug_dir
        self.retries = 2                # nya försök med ny session när Vinted nekar
        self.retry_wait = (10.0, 20.0)  # sekunder, gånger försöksnumret
        self.timeout = 30.0
        self._new_session()

    def _new_session(self) -> None:
        # curl_cffi härmar Chromes TLS-fingeravtryck; vanliga requests stoppas av Cloudflare.
        self.session = self._http.Session(impersonate=self.impersonate)
        self.session.headers.update({"Accept-Language": "sv-SE,sv;q=0.9,en;q=0.8"})

    def params(self, search: Search, page: int, price_cap: bool) -> list[tuple[str, str]]:
        params = [("search_text", search.query)] if search.query else []
        params += [("catalog[]", str(c)) for c in search.catalog_ids]
        if price_cap:
            if search.price_floor() > 0:
                params.append(("price_from", f"{search.price_floor():g}"))
            params.append(("price_to", f"{search.price_cap():g}"))
        params += [("currency", self.currency), ("order", "newest_first")]
        if page > 1:
            params.append(("page", str(page)))
        return params

    def fetch(self, search: Search, page: int = 1, price_cap: bool = True, retries: int | None = None) -> list[Item]:
        params = self.params(search, page, price_cap)
        retries = self.retries if retries is None else retries
        for attempt in range(retries + 1):
            try:
                return self._fetch_once(search, page, params)
            except Unavailable as e:
                if attempt >= min(retries, 1):  # bara ett nytt försök, annars tar nästa varv den
                    raise
                log.debug("%s: %s – försöker igen", search.name, e)
                time.sleep(random.uniform(3.0, 6.0))
            except Blocked as e:
                if attempt == retries:
                    raise
                wait = random.uniform(*self.retry_wait) * (attempt + 1)
                log.debug("%s: nekad (%s) – försöker igen med ny session om %.0f s", search.name, e, wait)
                time.sleep(wait)
        raise AssertionError("unreachable")

    def fetch_listing_page(self, item_id: int) -> str | None:
        """Annonssidan, för legitcheck. None om annonsen inte finns (såld och borttagen)."""
        body = None
        for rsc in (True, False):
            headers = {"RSC": "1", "Accept": "*/*"} if rsc else {"Accept": "text/html,application/xhtml+xml"}
            try:
                resp = self.session.get(f"{self.base}/items/{item_id}", headers=headers, timeout=self.timeout)
            except Exception as e:
                raise FetchError(f"nätverksfel: {e}") from None
            if resp.status_code in (401, 403, 429):
                self._new_session()
                raise Blocked(f"HTTP {resp.status_code}")
            if resp.status_code in (404, 410):
                return None
            if resp.status_code != 200:
                raise FetchError(f"HTTP {resp.status_code}")
            body = resp.text
            if '"user_info_header"' in body or '"attributes"' in body:
                return body
        return body

    def _fetch_once(self, search: Search, page: int, params: list[tuple[str, str]]) -> list[Item]:
        for rsc in (True, False):
            headers = {"RSC": "1", "Accept": "*/*"} if rsc else {"Accept": "text/html,application/xhtml+xml"}
            try:
                resp = self.session.get(self.base + "/catalog", params=params, headers=headers, timeout=self.timeout)
            except Exception as e:  # nätverksfel, timeout …
                raise FetchError(f"nätverksfel: {e}") from None
            if resp.status_code in (401, 403, 429):
                self._new_session()
                raise Blocked(f"HTTP {resp.status_code}")
            if resp.status_code >= 500:
                raise Unavailable(f"HTTP {resp.status_code}")
            if resp.status_code != 200:
                raise FetchError(f"HTTP {resp.status_code}")
            if self.debug_dir:
                self.debug_dir.mkdir(parents=True, exist_ok=True)
                name = re.sub(r"\W+", "_", search.name)
                (self.debug_dir / f"{name}_p{page}_{'rsc' if rsc else 'html'}.txt").write_text(resp.text, encoding="utf-8")
            items = parse_items(resp.text, self.base)
            if items is not None:
                return items
        raise FetchError("kunde inte tolka svaret – Vinted kan ha ändrat sidan (kör med --debug-dir för att spara svaret)")


# --------------------------------------------------------------------------
# Värdering
# --------------------------------------------------------------------------

def unwanted(item: Item, search: Search) -> str | None:
    """Varför annonsen inte hör hemma i sökningen (ord i titeln, damplagg, storlek), eller None."""
    text = fold(item.title)
    if search.require and not any(r in squash(item.title) for r in search.require):
        return "modellnamnet saknas i titeln"
    def mentions(pattern: re.Pattern, text: str = text) -> bool:
        return any(not negated(text, m.start()) for m in pattern.finditer(text))

    def for_men() -> bool:  # "herr/dam", "unisex" – men inte "dam, inte för herr"
        return any(not _UNISEX_NEGATED.search(text[:m.start()]) for u in search.unisex for m in u.finditer(text))

    checked = text
    for exception in search.exclude_exceptions:  # "barn coat" är ett herrplagg, inte barnkläder
        checked = exception.sub(" ", checked)
    for keyword, pattern in search.exclude:
        if mentions(pattern, checked):
            return f"innehåller '{keyword}'"
    for keyword, pattern in search.womens:
        if mentions(pattern) and not for_men():
            return f"damplagg ('{keyword}')"
    if search.sizes and item.size and not search.sizes & set(words(item.size)):
        return f"storlek {item.size}"
    return None


def evaluate(item: Item, search: Search, cfg: dict) -> tuple[Deal | None, str]:
    """Returnerar (Deal, "ok") om annonsen är lönsam, annars (None, skäl)."""
    rule = search.rule_for(item.brand)
    if rule is None:
        return None, f"märket '{item.brand or '?'}' bevakas inte här"
    if rule.skip:
        return None, f"märket '{item.brand}' är undantaget ({rule.label})"
    if not rule.min_price <= item.price <= rule.max_price:
        return None, f"pris {item.price:.0f} utanför {rule.min_price:.0f}–{rule.max_price:.0f}"
    if why := unwanted(item, search):
        return None, why
    text = fold(item.title)

    multiplier = cfg["condition_multipliers"].get(fold(item.condition), 1.0)
    bonuses = [(kw, amount) for kw, pattern, amount in search.premium if pattern.search(text)]
    resale = rule.resale * multiplier + sum(amount for _, amount in bonuses)
    cost = item.total + float(cfg["shipping_estimate"])
    profit = resale * (1 - float(cfg["sell_fee_percent"]) / 100) - cost
    roi = profit / cost if cost > 0 else 0.0
    if profit < search.min_profit:
        return None, f"vinst {profit:.0f} < {search.min_profit:.0f}"
    if roi * 100 < search.min_roi_percent:
        return None, f"ROI {roi:.0%} < {search.min_roi_percent:.0f} %"
    return Deal(
        item=item,
        search=search.name,
        resale=resale,
        cost=cost,
        profit=profit,
        roi=roi,
        bonuses=[f"{kw} ({amount:+.0f})" for kw, amount in bonuses],
        suspicious=item.price < rule.suspicious_below,
        hashtags=[tag for tag in dict.fromkeys(
            [hashtag(item.brand if rule is search.other_brands else rule.label)]
            + [hashtag(t) for t in search.tags]) if tag],
    ), "ok"


def asking_prices(items: list[Item], search: Search) -> dict[str, tuple[float, int]]:
    """Vad sökningens märken annonseras för: märke -> (medianpris, antal annonser)."""
    prices: dict[str, list[float]] = {}
    for item in items:
        rule = search.rule_for(item.brand)
        if rule and not rule.skip and not unwanted(item, search):
            prices.setdefault(rule.label, []).append(item.price)
    return {label: (statistics.median(ps), len(ps)) for label, ps in prices.items()}


# --------------------------------------------------------------------------
# Notiser
# --------------------------------------------------------------------------

@dataclass
class Message:
    title: str
    lines: list[str]
    url: str
    photo: str | None = None
    item_id: int | None = None          # satt för fynd – då kan inlägget markeras som sålt senare
    topic: str | None = None            # ämnet i gruppen, om gruppen har Ämnen påslaget
    buttons: list | None = None         # egna knappar i stället för "Öppna på Vinted"
    silent: bool = False                # utan ljud (kopian i märkesfliken)
    topic_only: bool = False            # bara i ämnet: finns det inte (än) skickas inget, inte heller i General
    chat: str | None = None             # medlemmens privata chatt, för en bevakning som väntar på att skickas igen


def topic_for(tags: list[str], cfg: dict) -> str | None:
    """Ämnet ett fynd hör till, utifrån sökningens taggar (t.ex. [Dunjacka] -> "Dunjackor")."""
    topics = cfg.get("topics") or {}
    for tag in tags:
        for name, topic_tags in topics.items():
            if fold(tag) in {fold(str(t)) for t in topic_tags or []}:
                return str(name)
    return None


def within(seconds: float) -> str:
    """Hur snabbt något hände, avrundat uppåt: "inom 15 min" (hela 5-tal), "inom 3 tim", "inom 2 dygn"."""
    minutes = max(1, math.ceil(seconds / 60))
    if minutes <= 55:
        return f"inom {math.ceil(minutes / 5) * 5} min"
    if minutes <= 23 * 60:
        return f"inom {math.ceil(minutes / 60)} tim"
    return f"inom {math.ceil(minutes / (24 * 60))} dygn"


def money(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def bargain_message(deal: Deal) -> Message:
    """Ett billigt plagg till en privat bevakning: hur mycket under vanligt pris, ingen vinstkalkyl."""
    it = deal.item
    under = max(0, round((1 - it.price / deal.resale) * 100))
    lines = [it.title, f"💰 {money(it.price)} kr · brukar säljas för ≈ {money(deal.resale)} kr",
             f"📏 {it.size or '–'} · {it.condition or 'okänt skick'}"]
    if deal.suspicious:
        lines.append("⚠️ Misstänkt lågt pris – märket kopieras ofta, kolla äktheten (🔍 Legitcheck)")
    return Message(f"🏷️ {it.brand or 'Plagg'} – {money(it.price)} kr ({under} % under vanligt pris)", lines, it.url,
                   it.photo)


def deal_message(deal: Deal, cfg: dict) -> Message:
    it = deal.item
    cur = "kr" if it.currency in ("SEK", "") else it.currency
    icon = "📉" if deal.price_drop_from else ("⚠️" if deal.suspicious else "🔥")
    title = f"{icon} {it.brand or 'Okänt märke'} – {money(it.price)} {cur} (≈ +{money(deal.profit)} {cur})"
    lines = [it.title]
    if deal.price_drop_from:
        lines.append(f"Prissänkt från {money(deal.price_drop_from)} {cur}")
    lines += [
        f"💰 {money(it.price)} {cur} · {money(it.total)} {cur} inkl. köparskydd + ~{money(cfg['shipping_estimate'])} {cur} frakt",
        f"📈 Säljvärde ≈ {money(deal.resale)} {cur} → vinst ≈ {money(deal.profit)} {cur} ({deal.roi:.0%})",
        f"📏 {it.size or '–'} · {it.condition or 'okänt skick'}",
    ]
    if deal.risk:
        lines.append(deal.risk)
    if deal.bonuses:
        lines.append("✨ " + ", ".join(deal.bonuses))
    if deal.suspicious:
        lines.append("⚠️ Misstänkt lågt pris för märket – kolla äktheten (etiketter, sömmar, QR-kod/hologram) innan du köper.")
    if it.is_business:
        lines.append("🏪 Företagssäljare")
    lines.append(f"🔎 {deal.search}")
    if deal.hashtags:
        lines.append("🏷 " + " ".join(deal.hashtags))  # tryck på en hashtagg i Telegram för att se alla med samma
    return Message(title, lines, it.url, it.photo, item_id=it.id)


class NotifyError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail

    @property
    def description(self) -> str:
        """Telegrams förklaring, t.ex. "Bad Request: not enough rights to send text messages to the chat"."""
        try:
            return str(json.loads(self.detail).get("description") or self.detail)
        except (ValueError, AttributeError):
            return self.detail

    @property
    def is_rights_problem(self) -> bool:
        """Boten får inte skriva i chatten (inte fel i själva meddelandet, och inte en tillfällig spärr)."""
        if self.status == 403:
            return True
        text = self.description.lower()
        return self.status == 400 and any(s in text for s in (
            "not enough rights", "need administrator rights", "have no rights", "chat_write_forbidden",
            "chat not found", "bot is not a member", "bot was kicked", "topic_closed"))

    @property
    def migrate_to_chat_id(self) -> str | None:
        """Telegram svarar så här när en grupp har gjorts om till supergrupp (nytt chat-id)."""
        try:
            new_id = json.loads(self.detail).get("parameters", {}).get("migrate_to_chat_id")
        except (ValueError, AttributeError):
            return None
        return str(new_id) if new_id else None


RECONNECT_WAITS = (1.0, 3.0)  # sekunder före nytt försök när anslutningen bröts


def open_url(req: urllib.request.Request, timeout: float):
    """urlopen som försöker igen när anslutningen bröts innan anropet kom fram. (Bryts den medan man väntar på svaret
    kommer ett annat fel än URLError – då kan meddelandet ha skickats, och ett nytt försök kunde ge det två gånger.)"""
    for wait in (*RECONNECT_WAITS, None):
        started = time.monotonic()
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise  # servern svarade
        except urllib.error.URLError:
            if wait is None or time.monotonic() - started > 5:  # svarar servern inte alls: stå inte och vänta igen
                raise
            time.sleep(wait)


PHOTO_TIMEOUT = 60  # Telegram hämtar bilden från Vinted innan det svarar, och det kan ta mer än 20 s


def http_post_json(url: str, payload: dict, timeout: float | None = None):
    timeout = timeout or (PHOTO_TIMEOUT if url.endswith("/sendPhoto") else 20)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "vinted-bevakare/1.0"},
    )
    try:
        with open_url(req, timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        # Felet ska inte innehålla URL:en – för Telegram står token i den.
        raise NotifyError(e.code, e.read().decode("utf-8", "replace")[:300]) from None
    return json.loads(body) if body else None


def http_post_file(url: str, fields: dict, field_name: str, filename: str, data: bytes, mime: str, timeout: float = 30) -> None:
    """Skickar en fil som ett formulär (Telegrams sendDocument)."""
    mark = uuid.uuid4().hex
    body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    body += (f'--{mark}\r\nContent-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
             f"Content-Type: {mime}\r\n\r\n").encode() + data + f"\r\n--{mark}--\r\n".encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={mark}",
                                                          "User-Agent": "vinted-bevakare/1.0"})
    try:
        with open_url(req, timeout) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        raise NotifyError(e.code, e.read().decode("utf-8", "replace")[:300]) from None


DISCORD_API = "https://discord.com/api/v10"



# --------------------------------------------------------------------------
# Stripe: kortbetalning som prenumeration. Ingen server behövs – boten frågar Stripe själv
# om betalningarna (var 20:e sekund medan den lyssnar) och om prenumerationerna (var 6:e timme).
# --------------------------------------------------------------------------

STRIPE_API = "https://api.stripe.com"
STRIPE_COUPON = "vintedsnipes-vip50"   # halva priset första perioden (VIP50-koderna)
STRIPE_ENDED = ("canceled", "unpaid", "incomplete_expired")


def stripe_key() -> str:
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def _form(params: dict, prefix: str = "") -> list[tuple[str, str]]:
    """Stripes formulärformat: {"a": {"b": 1}, "c": [{"d": 2}]} -> a[b]=1&c[0][d]=2."""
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


def stripe_api(key: str, method: str, path: str, params: dict | None = None, timeout: float = 20):
    """Anropar Stripe. Kastar NotifyError med Stripes förklaring (aldrig nyckeln)."""
    data = urllib.parse.urlencode(_form(params or {})).encode() if params and method != "GET" else None
    url = STRIPE_API + path + (("&" if "?" in path else "?") + urllib.parse.urlencode(_form(params))
                               if params and method == "GET" else "")
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        try:
            detail = json.dumps({"description": json.loads(detail)["error"]["message"]})
        except (ValueError, KeyError, TypeError):
            pass
        raise NotifyError(e.code, detail[:300]) from None


class Stripe:
    """Betallänkar (Stripe Checkout, prenumeration) och koll av betalningar och prenumerationer."""

    def __init__(self, key: str, cfg: dict, api=None):
        self.key, self.cfg = key, cfg
        self.api = api or stripe_api

    @property
    def amount(self) -> int:
        return int(self.cfg.get("stripe_price") or 150)

    @property
    def interval(self) -> str:
        return "year" if str(self.cfg.get("stripe_interval")) == "year" else "month"

    def price_text(self) -> str:
        return f"{money(self.amount)} kr/{'år' if self.interval == 'year' else 'månad'}"

    def price_id(self, store: "Store") -> str:
        lookup = f"vintedsnipes_vip_{self.amount}_{self.interval}"
        key = f"stripe:price:{lookup}"
        if found := store.get_setting(key):
            return found
        prices = (self.api(self.key, "GET", "/v1/prices", {"lookup_keys": [lookup], "active": True}) or {}).get("data") or []
        price = prices[0] if prices else self.api(self.key, "POST", "/v1/prices", {
            "currency": "sek", "unit_amount": self.amount * 100, "recurring": {"interval": self.interval},
            "lookup_key": lookup, "product_data": {"name": "VintedSnipes VIP"}})
        store.set_setting(key, str(price["id"]))
        return str(price["id"])

    def coupon(self) -> str:
        try:
            self.api(self.key, "GET", f"/v1/coupons/{STRIPE_COUPON}")
        except NotifyError as e:
            if e.status != 404:
                raise
            self.api(self.key, "POST", "/v1/coupons", {"id": STRIPE_COUPON, "percent_off": 50, "duration": "once",
                                                      "name": "Halva priset (bjöd in 5)"})
        return STRIPE_COUPON

    def checkout_link(self, store: "Store", who: str, discount: bool = False) -> str | None:
        """Personlig betallänk (gäller ett dygn). who: "tg:<Telegram-id>" eller "dc:<Discord-id>"."""
        key = f"stripe:open:{who}"
        saved = json.loads(store.get_setting(key) or "{}")
        if saved.get("url") and time.time() - saved.get("ts", 0) < 20 * 3600 and saved.get("discount") == discount:
            return saved["url"]
        params = {"mode": "subscription", "locale": "sv", "client_reference_id": who,
                  "line_items": [{"price": self.price_id(store), "quantity": 1}],
                  "success_url": str(self.cfg.get("stripe_success_url") or "https://telegram.org/"),
                  "metadata": {"who": who}, "subscription_data": {"metadata": {"who": who}}}
        if discount:
            params["discounts"] = [{"coupon": self.coupon()}]
        session = self.api(self.key, "POST", "/v1/checkout/sessions", params) or {}
        if not session.get("url"):
            return None
        store.set_setting(key, json.dumps({"id": session["id"], "url": session["url"], "ts": int(time.time()),
                                           "discount": discount}))
        store.set_setting(f"stripe:pending:{session['id']}", json.dumps({"who": who, "ts": int(time.time())}))
        return str(session["url"])

    def paid_sessions(self, store: "Store") -> list[tuple[str, dict]]:
        """Betalningar som gått igenom och inte är hanterade än: [(who, session)]. Anropa handled() när köparen
        fått det hen betalat för – tills dess kommer betalningen tillbaka. Gamla obetalda länkar glöms."""
        done = []
        for key, raw in store.settings_starting_with("stripe:pending:"):
            info = json.loads(raw)
            session_id = key.split(":", 2)[2]
            try:
                session = self.api(self.key, "GET", f"/v1/checkout/sessions/{session_id}") or {}
            except (NotifyError, OSError) as e:  # en betalning som krånglar får inte stoppa de andra
                log.warning("Stripe: kunde inte kolla en betalning (%s)", getattr(e, "status", type(e).__name__))
                continue
            if session.get("status") == "complete" and session.get("payment_status") in ("paid", "no_payment_required"):
                done.append((info["who"], {**session, "id": session_id}))
            elif session.get("status") == "expired" or time.time() - info.get("ts", 0) > 26 * 3600:
                store.set_setting(key, "")
        return done

    def handled(self, store: "Store", who: str, session_id: str) -> None:
        store.set_setting(f"stripe:pending:{session_id}", "")
        store.set_setting(f"stripe:open:{who}", "")

    def portal_link(self, customer: str) -> str | None:
        session = self.api(self.key, "POST", "/v1/billing_portal/sessions", {
            "customer": customer, "return_url": str(self.cfg.get("stripe_success_url") or "https://telegram.org/")}) or {}
        return session.get("url")


def discord_api(token: str, method: str, path: str, payload: dict | None = None, timeout: float = 20):
    """Anropar Discords API som boten (DISCORD_BOT_TOKEN). Kastar NotifyError med Discords förklaring."""
    req = urllib.request.Request(
        DISCORD_API + path, method=method,
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        headers={"Authorization": f"Bot {token}", "Content-Type": "application/json",
                 "User-Agent": "DiscordBot (https://github.com, 1.0) vinted-bevakare"})
    for attempt in range(6):
        try:
            with open_url(req, timeout) as resp:
                body = resp.read()
            return json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if e.code != 429 or attempt == 5:
                raise NotifyError(e.code, detail[:300]) from None
            # För många anrop: Discord säger hur länge man ska vänta (retry_after i sekunder).
            try:
                wait = float(json.loads(detail).get("retry_after") or 0)
            except (ValueError, AttributeError):
                wait = 0.0
            wait = wait or float(e.headers.get("Retry-After") or 0) or 5.0 * (attempt + 1)
            if wait > 120:
                raise NotifyError(e.code, detail[:300]) from None
            log.info("Discord: för många anrop – väntar %.0f s", wait)
            time.sleep(wait + 0.5)
    return None


def discord_channel(token: str, name: str, guild_id: str | None = None, api=None) -> str | None:
    """Id för textkanalen med det namnet på bottens server (den enda, eller guild_id)."""
    api = api or discord_api
    guilds = [str(g["id"]) for g in api(token, "GET", "/users/@me/guilds") or []]
    for guild in ([guild_id] if guild_id else guilds):
        for channel in api(token, "GET", f"/guilds/{guild}/channels") or []:
            if channel.get("type") == 0 and channel.get("name") == name:
                return str(channel["id"])
    return None


DISCORD_VIP_ROLE = "💎 VIP"
DISCORD_INVITER_ROLE = "🎟️ Inbjudare"
DISCORD_MEMBER_ROLE = "✅ Medlem"   # ges när man läst #guide och reagerat med ✅ – då syns resten av servern
GATE_EMOJI = "✅"
VIP_COUNT_PREFIX = "💎 VIP-medlemmar"  # röstkanalen överst i Discord som visar antalet (ingen kan gå in i den)
VIP_COUNT_LINE = re.compile(r"💎 \*\*Just nu [^*\n]* VIP-medlemmar\*\*")  # raden i #guide som boten håller aktuell


GIVEAWAY_IN_GUIDE = re.compile(r",? och veckans giveaway i <#[^>]*>[^.\n]*\.")  # i #guide, tas bort efter den sista


def vip_count_text(count) -> str:
    return f"💎 **Just nu {count} VIP-medlemmar**"
GATE_MARK = "Har du läst guiden?"  # det fästa meddelandet i #guide som man reagerar på
# Roller man väljer själv genom att reagera i #välj-roller: emoji -> roll.
# Knapparna i #köp-vip, #support, #guide, #bjud-in och #partnerskap, se discord_knappar.py
BUY_BUTTON, TICKET_BUTTON, GATE_BUTTON = "vip:kop", "support:ticket", "guide:klar"
INVITE_BUTTON, PARTNER_BUTTON = "bjudin:lank", "partner:kontakt"
PARTNER_FOLLOWERS = 200  # så många följare på TikTok måste man ha fler än för att kontakta ägaren i #partnerskap
BUY_EMOJI, TICKET_EMOJI = "💳", "🎫"  # tryck på dem i #köp-vip och #support i stället för att skriva
REACTION_ROLES = {
    "🌱": "🌱 Nybörjare", "🔁": "🔁 Reseller", "🏆": "🏆 Proffs",
    "🧥": "🧥 Jackor & dun", "👖": "👖 Jeans", "👟": "👟 Skor", "⌚": "⌚ Accessoarer", "🔖": "🔖 Vintage",
}


def discord_guild(token: str, api=None) -> str | None:
    """Serverns id: DISCORD_GUILD_ID, eller den enda server boten är med i."""
    if guild := os.environ.get("DISCORD_GUILD_ID"):
        return guild
    guilds = (api or discord_api)(token, "GET", "/users/@me/guilds") or []
    return str(guilds[0]["id"]) if len(guilds) == 1 else None


def discord_role(token: str, guild: str, name: str = DISCORD_VIP_ROLE, api=None) -> str | None:
    for role in (api or discord_api)(token, "GET", f"/guilds/{guild}/roles") or []:
        if role.get("name") == name:
            return str(role["id"])
    return None


GIFT_CODE = re.compile(r"\bGRATIS-[A-Z0-9]{6}\b", re.I)
REFERRAL_CODE = re.compile(r"\bVIP50-[A-Z0-9]{6}\b", re.I)
# Ser ut som ett försök med rabattkod ("VIP50", "VIP50-ABC", "rabattkod", "har kod") men är ingen giltig kod.
CODE_ATTEMPT = re.compile(r"(vip\s*-?\s*50|rabatt|\bkod(en)?\b|\bcode\b|\bdiscount\b|halva\s+priset|\b75\s*(kr|:-))", re.I)


def current_offer(cfg: dict, today: str | None = None) -> dict | None:
    """Det tillfälliga priset på VIP (offer i config.yaml), till och med dagen i until."""
    offer = cfg.get("offer")
    return offer if offer and (today or f"{datetime.now(STOCKHOLM):%Y-%m-%d}") <= str(offer["until"]) else None


def base_price(cfg: dict) -> int:
    return int(cfg.get("stripe_price") or 150)


def vip_price(cfg: dict) -> int:
    return int((current_offer(cfg) or {}).get("price") or base_price(cfg))


def reduced_price(cfg: dict) -> int:
    """Med rabattkod: halva det vanliga priset, även när ett erbjudande gäller."""
    return min(round(base_price(cfg) / 2), vip_price(cfg))


MONTHS = ("januari februari mars april maj juni juli augusti september oktober november december").split()


def offer_until(offer: dict) -> str:
    _, month, day = str(offer["until"]).split("-")
    return f"{int(day)} {MONTHS[int(month) - 1]}"


def pay_text(cfg: dict, text: str) -> str:
    """Ägarens betalinfo, med erbjudandets pris i stället för det vanliga så länge det gäller."""
    offer, base = current_offer(cfg), base_price(cfg)
    if not offer:
        return text
    new = re.sub(rf"\b{base}(?=\s*(kr|kronor|sek|:-))", str(offer["price"]), text, flags=re.I)
    return new + f" ({offer['name']} t.o.m. {offer_until(offer)}, ordinarie {base} kr)"


def bad_code_text(cfg: dict, bold: str = "<b>", end: str = "</b>") -> str:
    """Svaret när någon skriver en rabattkod som inte gäller (fel format, påhittad eller redan använd)."""
    return "\n".join([
        f"❌ {bold}Ingen giltig rabattkod{end}",
        f"En rabattkod ser ut så här: {bold}VIP50-K7Q2MX{end} – du får en när du bjudit in 5 personer till Discord. "
        "Varje kod fungerar bara en gång.",
        f"Utan giltig kod kostar VIP {bold}{vip_price(cfg)} kr{end}. Betala hela summan och skicka en skärmdump här.",
    ])


def expected_payment(cfg: dict, discount: str | None, tried_code: bool = False) -> list[str]:
    """Raden till ägaren med beloppet köparen ska ha betalat – så att 75 kr utan kod syns direkt."""
    full = vip_price(cfg)
    if discount:
        return [f"💰 Ska ha betalat: <b>{reduced_price(cfg)} kr</b> (rabattkod {discount})"]
    return [f"💰 Ska ha betalat: <b>{full} kr</b> – ingen giltig rabattkod"] + (
        ["⚠️ Skrev en rabattkod som <b>inte gäller</b> – kolla att hela summan är betald"] if tried_code else [])


def prize_text(cfg: dict) -> str:
    """Vad veckans giveaway ger, t.ex. "1 månads VIP-medlemskap"."""
    days = cfg.get("giveaway_days")
    if not days:
        return "ett VIP-medlemskap"
    days = int(days)
    if days % 30 == 0:
        return f"{days // 30} {'månads' if days == 30 else 'månaders'} VIP-medlemskap"
    if days % 7 == 0:
        return f"{days // 7} {'veckas' if days == 7 else 'veckors'} VIP-medlemskap"
    return f"{days} dagars VIP-medlemskap"


def next_giveaway_draw(now: datetime) -> datetime:
    """Nästa söndag kl. 20 (svensk tid) som ligger minst ett dygn bort."""
    draw = (now + timedelta(days=(6 - now.weekday()) % 7)).replace(hour=20, minute=0, second=0, microsecond=0)
    if draw - now < timedelta(hours=24):
        draw += timedelta(days=7)
    return draw


VIP_PREFIX = "💎 "


def discord_set_vip_nick(token: str, guild: str, user: str, vip: bool, api=None) -> bool:
    """Lägger till (eller tar bort) 💎 framför namnet. Discord låter inte botar ändra ägarens namn – då False."""
    api = api or discord_api
    try:
        member = api(token, "GET", f"/guilds/{guild}/members/{user}") or {}
    except NotifyError:
        return False
    info = member.get("user") or {}
    name = member.get("nick") or info.get("global_name") or info.get("username") or ""
    has = name.startswith(VIP_PREFIX)
    if not name or has == vip:
        return False
    new = (VIP_PREFIX + name)[:32] if vip else name[len(VIP_PREFIX):]
    if not vip and new == (info.get("global_name") or info.get("username")):
        new = None  # tillbaka till vanliga namnet
    try:
        api(token, "PATCH", f"/guilds/{guild}/members/{user}", {"nick": new})
        return True
    except NotifyError:
        return False  # t.ex. serverns ägare, eller någon med högre roll än boten


def follower_count(text: str) -> int | None:
    """Antal följare så som folk skriver det: "850", "1 200", "1.200", "1,2k", "ca 3 tusen". None = ingen siffra."""
    m = re.search(r"(\d[\d\s.,]*)\s*(k\b|tusen|m\b|milj)?", str(text or "").lower())
    if not m:
        return None
    digits, unit = re.sub(r"\s", "", m.group(1)).strip(".,"), m.group(2) or ""
    if unit:
        return round(float(digits.replace(",", ".")) * (1_000_000 if unit[0] == "m" else 1000)) if digits.replace(
            ",", ".").count(".") < 2 else None
    return int(re.sub(r"[.,]", "", digits))


def tiktok_name(text: str) -> str | None:
    """Kontonamnet ur "@namn", "namn" eller en länk till profilen."""
    m = re.fullmatch(r"(?:https?://)?(?:www\.)?(?:tiktok\.com/)?@?([A-Za-z0-9_.]{2,24})(?:[/?].*)?", str(text or "").strip())
    return m.group(1) if m else None


def invite_counts(store: "Store") -> dict[str, int]:
    """Hur många som gått med via varje persons Discord-inbjudningar (högsta antalet som setts per inbjudan)."""
    counts: dict[str, int] = {}
    for _, value in store.settings_starting_with("discord:invite:"):
        inviter, _, uses = value.partition(":")
        counts[inviter] = counts.get(inviter, 0) + int(uses or 0)
    return counts


def member_status_ok(info: dict) -> bool:
    """getChatMember: med i gruppen? "restricted" räknas bara om personen inte har lämnat."""
    status = info.get("status") if isinstance(info, dict) else None
    return status in ("creator", "administrator", "member") or (status == "restricted" and bool(info.get("is_member")))


def price_cut(old: float, new: float) -> bool:
    """Har säljaren sänkt priset? Minst 3 %: annonser från andra länder ändras någon krona när Vinted räknar om
    växelkursen (varje natt), och då är det inte en prissänkning."""
    return old - new > max(0.5, old * 0.03)


def temporary_error(e: Exception) -> bool:
    """Nätverksfel, för många anrop eller fel hos Telegram – värt att försöka igen senare."""
    return isinstance(e, (OSError, http.client.HTTPException)) or (
        isinstance(e, NotifyError) and (e.status == 429 or e.status >= 500))


def never_arrived(e: Exception) -> bool:
    """Kom meddelandet säkert inte fram, fast det kan gå senare? (Vid timeout i svaret kan det ha kommit fram ändå.)"""
    return isinstance(e, urllib.error.URLError) or (isinstance(e, NotifyError) and temporary_error(e))


class TelegramNotifier:
    name = "Telegram"

    def __init__(self, token: str, chat_id: str, on_migrate=None, fallback_chat: str | None = None,
                 hint_gate=None, legit_button: bool = False, store: "Store | None" = None, quiet=None):
        self.api = f"https://api.telegram.org/bot{token}"
        self.legit_button = legit_button  # bara när LegitListener lyssnar, annars gör knapparna inget
        self.silent = False               # skicka utan ljud, t.ex. när fynd läggs upp igen
        self.store = store                # ämnenas id:n och skickade fynd (för "❌ SÅLD")
        self.quiet = quiet or (lambda: False)  # tyst natt: meddelanden utan ljud
        self._forum: bool | None = None   # har gruppen Ämnen påslaget? Kollas en gång per varv
        self._no_topic: set[str] = set()  # ämnen som inte gick att skapa det här varvet
        self._forum_retry = 0.0            # Telegram svarade inte: fråga inte igen förrän då (monotonic)
        self._temporary = False            # senaste _thread stötte på ett tillfälligt fel
        self._members: dict = {}           # person -> med i gruppen (bevakningar), kollas per varv
        self._topic_warned = False
        self.chat_id = chat_id
        self.on_migrate = on_migrate  # anropas med nytt chat-id när en grupp blivit supergrupp
        self.fallback_chat = fallback_chat  # ägarens privata chatt, om boten inte får skriva i chat_id
        self.hint_gate = hint_gate or (lambda: True)  # avgör om förklaringen till ägaren får skickas nu
        self._warned = False

    def _post(self, method: str, payload: dict, chat_id: str | None = None) -> dict:
        """Anropar Telegram och returnerar det skickade meddelandet."""
        try:
            response = http_post_json(f"{self.api}/{method}", {"chat_id": chat_id or self.chat_id, **payload})
        except NotifyError as e:
            if chat_id or not (new_id := e.migrate_to_chat_id):
                raise
            log.info("Telegram: gruppen har blivit en supergrupp – nytt chat-id %s", "(dolt)" if QUIET else new_id)
            self.chat_id, self._forum = new_id, None
            if self.on_migrate:
                self.on_migrate(new_id)
            payload = {k: v for k, v in payload.items() if k != "message_thread_id"}  # ämnena hörde till gamla gruppen
            response = http_post_json(f"{self.api}/{method}", {"chat_id": self.chat_id, **payload})
        result = (response or {}).get("result") if isinstance(response, dict) else None
        return result if isinstance(result, dict) else {}

    def new_run(self) -> None:
        """Nytt varv: kolla igen om gruppen har Ämnen (ägaren kan ha slagit på dem eller gett rätten)."""
        self._forum, self._no_topic, self._forum_retry = None, set(), 0.0
        self._members = {}

    MAX_NEW_TOPICS = 10  # nya ämnen per varv – Telegram begränsar takten (märkesflikarna kommer på några varv)

    def prepare_topics(self, topics: list[str]) -> None:
        """Skapar gruppens ämnen direkt, så att de syns redan innan första fyndet, och tar bort
        ämnen som boten skapat men som inte längre finns i config.yaml."""
        new = 0
        for topic in topics:
            if self.store and not self.store.get_setting(f"topic:{self.chat_id}:{topic}"):
                if new >= self.MAX_NEW_TOPICS:
                    continue  # nästa varv (eller när första fyndet i ämnet kommer)
                new += 1
            self._thread(str(self.chat_id), topic)
            if self._temporary or not self._forum:
                return  # Telegram svarar inte (nytt försök nästa varv), eller gruppen saknar Ämnen
        if self.store:
            self._remove_old_topics(set(topics))

    def post_info(self, pages: dict[str, str], locked: set[str] | None = None,
                  buttons: dict[str, list] | None = None) -> None:
        """Skriver flikarnas infotext (en gång och fäst; låst om fliken finns i locked, None = alla).
        Ändras texten redigeras inlägget."""
        if not self.store or not self._forum:
            return
        chat = str(self.chat_id)
        for topic, html in pages.items():
            thread = self._thread(chat, topic)
            if not thread:
                continue
            key = f"info:{chat}:{topic}"
            rows = (buttons or {}).get(topic) or []
            digest = hashlib.sha1((html + (json.dumps(rows) if rows else "")).encode("utf-8")).hexdigest()[:12]
            saved = (self.store.get_setting(key) or "").split(":")
            if len(saved) == 2 and saved[1] == digest:
                continue  # redan skickad, oförändrad
            body = {"text": html[:4096], "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
            if rows:
                body["reply_markup"] = {"inline_keyboard": rows}
            if len(saved) == 2 and saved[0].isdigit():
                try:
                    http_post_json(f"{self.api}/editMessageText", {"chat_id": chat, "message_id": int(saved[0]), **body})
                    self.store.set_setting(key, f"{saved[0]}:{digest}")
                    continue
                except NotifyError as e:
                    if "not modified" in e.description.lower():
                        self.store.set_setting(key, f"{saved[0]}:{digest}")
                        continue
                    # inlägget har tagits bort – skicka ett nytt
            sent = self._post("sendMessage", {**body, "message_thread_id": thread, "disable_notification": True}, chat)
            if not sent.get("message_id"):
                continue
            self.store.set_setting(key, f"{sent['message_id']}:{digest}")
            steps = [("pinChatMessage", {"message_id": sent["message_id"], "disable_notification": True})]
            if locked is None or topic in locked:
                steps.append(("closeForumTopic", {"message_thread_id": thread}))  # bara boten skriver här
            for method, payload in steps:
                try:
                    http_post_json(f"{self.api}/{method}", {"chat_id": chat, **payload})
                except (NotifyError, OSError, ValueError, http.client.HTTPException):
                    pass
            log.info("Telegram: skrev infotexten i ämnet '%s'.", topic)

    def set_icons(self, icons: dict[str, str]) -> int:
        """Riktiga ikoner på flikarna i stället för en färgad bubbla med emojin i namnet: "💰 Prischeck" får ikonen 💰
        och heter Prischeck. En gång per flik. Telegram har en bestämd uppsättning ikoner – finns den inte lämnas fliken."""
        if not self.store or not self._forum:
            return 0
        chat = str(self.chat_id)
        todo = [(topic, icon, thread) for topic, icon in icons.items()
                if (thread := self.store.get_setting(f"topic:{chat}:{topic}"))
                and self.store.get_setting(f"topicicon:{chat}:{topic}") != f"{thread}:{icon}"]
        if not todo:
            return 0
        done = 0
        try:
            stickers = (http_post_json(f"{self.api}/getForumTopicIconStickers", {}) or {}).get("result") or []
            ids = {str(x.get("emoji") or "").replace("\ufe0f", ""): str(x.get("custom_emoji_id") or "") for x in stickers}
            if not ids:
                return 0
            for topic, icon, thread in todo:
                if emoji_id := next((ids[i] for i in icon.replace("\ufe0f", "").split() if ids.get(i)), None):
                    try:
                        http_post_json(f"{self.api}/editForumTopic", {
                            "chat_id": chat, "message_thread_id": int(thread), "icon_custom_emoji_id": emoji_id,
                            "name": re.sub(r"^\W+\s", "", topic)[:128]})
                        done += 1
                    except NotifyError as e:
                        if e.status == 429:
                            break  # Telegram vill ha en paus – resten tas i nästa körning
                        if e.status != 400 or "rights" in e.description:
                            raise
                        # fliken har redan ikonen eller är borttagen: hoppa över den, resten ska få sina
                self.store.set_setting(f"topicicon:{chat}:{topic}", f"{thread}:{icon}")
        except (NotifyError, OSError, ValueError, http.client.HTTPException) as e:
            log.warning("Telegram: kunde inte sätta ikoner på flikarna (%s)",
                        e.description if isinstance(e, NotifyError) and not QUIET else type(e).__name__)
        if done:
            log.info("Telegram: satte ikoner på %d flikar.", done)
        return done

    def _remove_old_topics(self, keep: set[str]) -> None:
        prefix = f"topic:{self.chat_id}:"
        for key, thread in self.store.settings_starting_with(prefix):
            name = key[len(prefix):]
            if name in keep:
                continue
            payload = {"chat_id": self.chat_id, "message_thread_id": int(thread)}
            try:
                http_post_json(f"{self.api}/deleteForumTopic", payload)
                log.info("Telegram: tog bort ämnet '%s', som inte längre används.", name)
            except NotifyError as e:
                if temporary_error(e):
                    continue  # nytt försök nästa varv
                if "not found" not in e.description.lower() and "invalid" not in e.description.lower():
                    # Saknar boten rätten "Ta bort meddelanden" går ämnet åtminstone att stänga
                    # (boten skapade det), så att inget mer hamnar där.
                    try:
                        http_post_json(f"{self.api}/closeForumTopic", payload)
                    except (NotifyError, OSError, ValueError, http.client.HTTPException):
                        pass
                    log.warning("Telegram: kunde inte ta bort ämnet '%s' (%s) – stängde det i stället. Ta bort det i "
                                "Telegram, eller ge boten rätten 'Ta bort meddelanden'.", name, e.description)
            except (OSError, ValueError, http.client.HTTPException):
                continue
            self.store.set_setting(key, "")  # klart – försök inte igen

    def _thread(self, chat_id: str, topic: str | None, fresh: bool = False) -> int | None:
        """Ämnet (tråden) i gruppen för meddelandet – skapas första gången. None om gruppen saknar Ämnen."""
        self._temporary = False
        if not topic or not self.store or not str(chat_id).startswith("-") or topic in self._no_topic:
            return None
        if self._forum is None:
            if time.monotonic() < self._forum_retry:
                return None
            try:
                info = http_post_json(f"{self.api}/getChat", {"chat_id": chat_id}) or {}
                self._forum = bool((info.get("result") or {}).get("is_forum"))
            except (NotifyError, OSError, ValueError, http.client.HTTPException) as e:
                if not temporary_error(e):
                    self._forum = False
                self._temporary = temporary_error(e)
                self._forum_retry = time.monotonic() + 60  # Telegram hänger: vänta en minut med nästa fråga
                return None
        if not self._forum:
            return None
        key = f"topic:{chat_id}:{topic}"
        if not fresh and (saved := self.store.get_setting(key)):
            return int(saved)
        try:
            created = http_post_json(f"{self.api}/createForumTopic", {"chat_id": chat_id, "name": topic[:128]}) or {}
            thread = int(created["result"]["message_thread_id"])
        except (NotifyError, OSError, KeyError, TypeError, ValueError, http.client.HTTPException) as e:
            if temporary_error(e):
                self._temporary = True
                return None  # försök igen med nästa fynd
            self._no_topic.add(topic)  # ämnen som redan finns fungerar fortfarande
            if not self._topic_warned:
                self._topic_warned = True
                why = e.description if isinstance(e, NotifyError) else type(e).__name__
                log.warning("Telegram: kunde inte skapa ämnet '%s' (%s) – ge boten rätten 'Hantera ämnen'. "
                            "Fynden skickas utan ämnen så länge.", topic, why)
            return None
        self.store.set_setting(key, str(thread))
        return thread

    def _deliver(self, msg: Message, chat_id: str | None = None) -> None:
        text = f"<b>{escape(msg.title)}</b>\n" + "\n".join(escape(line) for line in msg.lines)
        target = str(chat_id or self.chat_id)
        if msg.buttons is not None:
            rows = msg.buttons
        else:
            rows = [[{"text": "Öppna på Vinted", "url": msg.url}]]
            item_id = msg.item_id or (int(m.group(1)) if (m := _ITEM_URL.search(msg.url)) else None)
            if self.legit_button and item_id:
                rows[0].append({"text": "🔍 Legitcheck", "callback_data": f"legit:{item_id}"})
                if msg.item_id and target.startswith("-"):  # i en grupp: så att inte två köper samma plagg
                    rows.append([{"text": "🙋 Jag tar den", "callback_data": f"claim:{item_id}"},
                                 {"text": "📝 Säljtext", "callback_data": f"sell:{item_id}"}])
                elif msg.item_id:
                    rows.append([{"text": "📝 Säljtext", "callback_data": f"sell:{item_id}"}])
        payload: dict = {"parse_mode": "HTML"}
        if rows:
            payload["reply_markup"] = {"inline_keyboard": rows}
        if self.silent or self.quiet() or msg.silent:
            payload["disable_notification"] = True
        topic_key = None
        if thread := self._thread(target, msg.topic):
            payload["message_thread_id"], topic_key = thread, f"topic:{target}:{msg.topic}"
        elif msg.topic_only:
            return  # ämnet finns inte (än) – hellre inget än en kopia i General

        def send(method: str, body: dict) -> dict:
            try:
                return self._post(method, {**payload, **body}, chat_id)
            except NotifyError as e:
                if not topic_key or "thread not found" not in e.description.lower():
                    raise
                self.store.set_setting(topic_key, "")  # ämnet har tagits bort – skapa det igen
                # Ändra payload på plats, så att även reservförsöket som text hamnar i det nya ämnet.
                payload.pop("message_thread_id", None)
                if new_thread := self._thread(target, msg.topic, fresh=True):
                    payload["message_thread_id"] = new_thread
                return self._post(method, {**payload, **body}, chat_id)

        sent, kind = None, "text"
        if msg.photo and len(text) <= 1024:  # bildtexter får vara max 1024 tecken
            try:
                sent, kind = send("sendPhoto", {"photo": msg.photo, "caption": text}), "photo"
            except NotifyError as e:
                if e.status in (401, 403, 404, 429):  # 429: för många meddelanden – vänta till nästa körning
                    raise
                log.debug("Telegram tog inte emot bilden (%s) – skickar som text", e)
        if sent is None:
            sent = send("sendMessage", {"text": text})
        if self.store and msg.item_id and sent.get("message_id"):
            chat = str((sent.get("chat") or {}).get("id") or target)
            self.store.record_sent(chat, int(sent["message_id"]), msg.item_id, kind, text, msg.url)

    def is_member(self, user_id: int) -> bool:
        """Är personen fortfarande med i gruppen fynden går till? Kollas en gång per varv och person."""
        if not str(self.chat_id).startswith("-"):
            return False  # fynden går till en privat chatt – då finns ingen grupp att vara med i
        if user_id not in self._members:
            try:
                info = (http_post_json(f"{self.api}/getChatMember", {"chat_id": self.chat_id, "user_id": user_id})
                        or {}).get("result") or {}
                self._members[user_id] = member_status_ok(info)
            except NotifyError as e:
                self._members[user_id] = temporary_error(e) or e.status >= 500  # osäkert: skicka hellre
            except (OSError, ValueError, http.client.HTTPException):
                self._members[user_id] = True
        return self._members[user_id]

    def delete_message(self, chat_id: str, message_id: int) -> str | None:
        """Tar bort ett inlägg. None om det gick (eller redan var borttaget), annars Telegrams förklaring."""
        try:
            http_post_json(f"{self.api}/deleteMessage", {"chat_id": chat_id, "message_id": message_id})
            return None
        except NotifyError as e:
            if temporary_error(e):
                raise
            return None if "not found" in e.description.lower() else e.description

    def send_private(self, user_id: str, msg: Message) -> None:
        """Ett fynd till en medlems privata chatt (bevakningar). NotifyError om personen inte startat boten."""
        self._deliver(msg, str(user_id))

    def mark_sold(self, chat_id: str, message_id: int, kind: str, html: str, url: str, status: str) -> None:
        """Ändrar ett fynd i gruppen till "❌ SÅLD" (eller "❌ BORTTAGEN")."""
        limit = 1024 if kind == "photo" else 4096
        text = f"❌ <b>{escape(status)}</b>\n{html}"
        if len(text) > limit:
            text = re.sub(r"&[^;\s]*$", "", text[:limit])  # klipp inte mitt i "&amp;"
        field_name, method = ("caption", "editMessageCaption") if kind == "photo" else ("text", "editMessageText")
        try:
            http_post_json(f"{self.api}/{method}", {
                "chat_id": chat_id, "message_id": message_id, field_name: text, "parse_mode": "HTML",
                "reply_markup": {"inline_keyboard": [[{"text": "Öppna på Vinted", "url": url}]]}})
        except NotifyError as e:
            if "not modified" not in e.description.lower() and "not found" not in e.description.lower():
                raise

    def send(self, msg: Message) -> None:
        try:
            self._deliver(msg)
        except NotifyError as e:
            # Får boten inte skriva i gruppen/kanalen: skicka till ägarens privata chatt i stället.
            if not e.is_rights_problem or not self.fallback_chat or self.fallback_chat == self.chat_id:
                raise
            if not self._warned:
                self._warned = True
                log.warning("Telegram: får inte skriva i %s (%s) – skickar till din privata chatt",
                            who("chatten", self.chat_id), e.description)
                if self.hint_gate():
                    try:
                        self._deliver(rights_hint(e.description, msg.url), self.fallback_chat)
                    except Exception as hint_error:
                        log.warning("Telegram: kunde inte skicka förklaringen: %s", hint_error)
            self._deliver(msg, self.fallback_chat)


def in_quiet_hours(cfg: dict, now: datetime | None = None) -> bool:
    """Är det tyst natt nu? quiet_hours: [23, 7] = från kl. 23 till kl. 7 (svensk tid)."""
    hours = cfg.get("quiet_hours")
    if not isinstance(hours, (list, tuple)) or len(hours) != 2:
        return False
    try:
        start, end = (int(h) for h in hours)
    except (TypeError, ValueError):
        return False
    hour = (now or datetime.now(STOCKHOLM)).hour
    return (start <= hour or hour < end) if start > end else (start <= hour < end)


def daily_gate(store: "Store | None", key: str, period: int = 86400):
    """Släpper igenom högst en gång per period (sparas i databasen), så att ägaren inte tjatas på."""
    def gate() -> bool:
        if not store:
            return True
        now = int(time.time())
        last = int(store.get_setting(key) or 0)
        if now - last < period:
            return False
        store.set_setting(key, str(now))
        return True
    return gate


def rights_hint(description: str, url: str) -> Message:
    return Message("⚠️ Jag kan inte skriva i gruppen", [
        f"Telegram säger: {description}",
        "Fynden skickas hit till dig tills det är fixat.",
        "Gör mig till administratör i gruppen (eller kanalen) med rätten att skicka meddelanden: "
        "tryck på gruppens namn › pennan › Administratörer › Lägg till administratör.",
    ], url)


DISCORD_COLOR, DISCORD_GOLD = 0x4DF285, 0xF1C40F  # samma gröna som i videorna, guld för VIP
DISCORD_FOOTER = "VintedSnipes"
_EMBED_COLORS = {"❌": 0xE74C3C, "⚠️": 0xE67E22, "📉": 0x3498DB, "🏆": DISCORD_GOLD}
_EMBED_FIELDS = {"💰": "💰 Pris", "📈": "📈 Säljvärde och vinst", "📏": "📏 Storlek och skick"}


def discord_embed(msg: Message) -> dict:
    """Ett inlägg i Discord: färg efter sort, och för fynd pris, vinst och storlek i egna rutor."""
    lines, fields = list(msg.lines), []
    if msg.item_id:
        rest = []
        for line in lines:
            icon, _, value = line.partition(" ")
            if icon in _EMBED_FIELDS and value:
                fields.append({"name": _EMBED_FIELDS[icon], "value": value[:1024], "inline": icon == "📏"})
            elif icon not in ("🏷", "🔎"):  # hashtaggar och sökningens namn säger inget i Discord
                rest.append(line)
        lines = rest
    embed: dict = {"title": msg.title[:256], "description": "\n".join(lines)[:4000],
                   "color": next((c for icon, c in _EMBED_COLORS.items() if msg.title.startswith(icon)), DISCORD_COLOR),
                   "footer": {"text": DISCORD_FOOTER}, "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if msg.url:
        embed["url"] = msg.url
    if fields:
        embed["fields"] = fields
    if msg.photo:
        embed["image"] = {"url": msg.photo}
    return embed


def discord_payload(msg: Message) -> dict:
    """Inlägget när boten själv skickar det (inte via webhook): fynd får också knappen Öppna på Vinted."""
    payload: dict = {"embeds": [discord_embed(msg)]}
    if msg.item_id and msg.url:
        payload["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 5, "label": "Öppna på Vinted", "url": msg.url}]}]
    return payload


def discord_text(message: dict) -> str:
    """All text i ett Discord-meddelande – både vanlig text och rutorna (embeds)."""
    parts = [str(message.get("content") or "")]
    for e in message.get("embeds") or []:
        parts += [str(e.get("title") or ""), str(e.get("description") or "")]
        parts += [f"{f.get('name')}\n{f.get('value')}" for f in e.get("fields") or []]
    return "\n".join(x for x in parts if x)


def discord_edited(message: dict, change) -> dict | None:
    """Det som ska skickas för att ändra texten i ett meddelande (change: text -> ny text), eller None om inget ändras."""
    payload: dict = {}
    content = str(message.get("content") or "")
    if (new := change(content)) != content:
        payload["content"] = new
    embeds = [{k: e[k] for k in ("title", "url", "description", "color", "fields", "footer", "image", "timestamp") if e.get(k)}
              for e in message.get("embeds") or []]
    changed = False
    for e in embeds:
        text = str(e.get("description") or "")
        if (new := change(text)) != text:
            e["description"], changed = new, True
    if changed:
        payload["embeds"] = embeds
    return payload or None


class DiscordNotifier:
    name = "Discord"

    def __init__(self, webhook: str):
        self.webhook = webhook

    def send(self, msg: Message) -> None:
        http_post_json(self.webhook, {"embeds": [discord_embed(msg)]})


class NtfyNotifier:
    name = "ntfy"

    def __init__(self, topic: str, server: str = "https://ntfy.sh"):
        self.topic = topic
        self.server = server.rstrip("/")

    def send(self, msg: Message) -> None:
        payload = {"topic": self.topic, "title": msg.title, "message": "\n".join(msg.lines),
                   "click": msg.url, "priority": 4, "tags": ["moneybag"]}
        if msg.photo:
            payload["attach"] = msg.photo
        http_post_json(self.server + "/", payload)


def telegram_settings(cfg: dict) -> tuple[str | None, str]:
    """(token, fast chat-id) från miljön/.env eller config.yaml."""
    tg = (cfg.get("notify") or {}).get("telegram") or {}
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or str(tg.get("bot_token") or "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID") or str(tg.get("chat_id") or "").strip()
    return clean_token(token), chat.strip().strip("\"'<>")


def build_notifiers(cfg: dict, store: "Store | None" = None, legit_button: bool = False) -> list:
    conf = cfg.get("notify") or {}
    tg = conf.get("telegram") or {}

    def setting(env: str, value) -> str:
        return os.environ.get(env) or (str(value).strip() if value else "")

    notifiers = []
    raw_token, chat = setting("TELEGRAM_BOT_TOKEN", tg.get("bot_token")), setting("TELEGRAM_CHAT_ID", tg.get("chat_id"))
    token = clean_token(raw_token)
    if raw_token and not token:
        log.warning("TELEGRAM_BOT_TOKEN ser inte ut som en token från @BotFather – kör: python vinted_bot.py --telegram")
    elif token:
        fixed_chat = chat.strip().strip("\"'<>")
        chat = fixed_chat or discover_telegram_chat(token, store, cfg)
        if chat:
            remember, fallback = None, None
            if store and not fixed_chat:
                remember = lambda new_id: store.set_setting(telegram_chat_key(token), new_id)  # noqa: E731
                fallback = store.get_setting(telegram_chat_key(token) + ":private") or None
            notifiers.append(TelegramNotifier(token, chat, on_migrate=remember, fallback_chat=fallback,
                                              hint_gate=daily_gate(store, telegram_chat_key(token) + ":hint"),
                                              legit_button=legit_button, store=store,
                                              quiet=lambda: in_quiet_hours(cfg)))
    if webhook := setting("DISCORD_WEBHOOK_URL", conf.get("discord_webhook")):
        notifiers.append(DiscordNotifier(webhook))
    if topic := setting("NTFY_TOPIC", conf.get("ntfy_topic")):
        notifiers.append(NtfyNotifier(topic, setting("NTFY_SERVER", conf.get("ntfy_server")) or "https://ntfy.sh"))
    return notifiers


def print_message(msg: Message) -> None:
    print(f"\n{msg.title}")
    for line in msg.lines:
        print(f"   {line}")
    print(f"   {msg.url}", flush=True)


# --------------------------------------------------------------------------
# Koppla Telegram (--telegram)
# --------------------------------------------------------------------------

# En token från @BotFather: botens id, kolon, ~35 tecken. Exempel: 123456789:AAHk3…
_TOKEN_RE = re.compile(r"(?<!\d)\d{5,}:[A-Za-z0-9_-]{30,}")


def clean_token(raw: str | None) -> str | None:
    """Plockar ut token ur det som klistrats in – även med <>, citattecken, "bot" före eller hela länken."""
    m = _TOKEN_RE.search(urllib.parse.unquote(raw or ""))  # en kopierad länk kan ha %20, %3C …
    return m.group(0) if m else None


def mask_token(token: str) -> str:
    return f"{token[:6]}…{token[-4:]}"


class TelegramError(Exception):
    def __init__(self, code, description: str):
        super().__init__(f"{code}: {description}")
        self.code = code
        self.description = description


def telegram_api(token: str, method: str, params: dict | None = None, timeout: float = 35):
    url = f"https://api.telegram.org/bot{token}/{method}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "vinted-bevakare/1.0"})
    try:
        with open_url(req, timeout) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read())
        except ValueError:
            data = {"ok": False, "error_code": e.code, "description": e.reason}
    except (OSError, http.client.HTTPException) as e:  # URLError, timeout, avbruten anslutning …
        raise TelegramError(None, f"kunde inte nå api.telegram.org ({getattr(e, 'reason', e)})") from None
    if not data.get("ok"):
        raise TelegramError(data.get("error_code"), str(data.get("description", "")))
    return data["result"]


def chats_from_updates(updates: list) -> list[dict]:
    """Unika chattar i uppdateringarna, den senaste sist."""
    chats: dict = {}
    for update in updates:
        for key in ("message", "edited_message", "channel_post", "edited_channel_post", "my_chat_member"):
            chat = (update.get(key) or {}).get("chat")
            if not isinstance(chat, dict) or "id" not in chat:
                continue
            if key == "my_chat_member" and (update[key].get("new_chat_member") or {}).get("status") in ("kicked", "left"):
                chats.pop(chat["id"], None)  # boten är blockerad eller borttagen där
                continue
            chats.pop(chat["id"], None)
            chats[chat["id"]] = {"id": chat["id"], "name": chat_name(chat), "type": chat.get("type", "")}
    return list(chats.values())


def chat_name(chat: dict) -> str:
    return (chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
            or chat.get("username") or str(chat.get("id", "")))


_SWITCH_COMMANDS = ("/start", "/vinted")


@dataclass
class ChatEvent:
    """En händelse i Telegram som kan flytta vart fynden skickas."""
    kind: str      # "switch" (/start), "added" (boten lades till), "removed", "migrated"
    when: tuple    # (datum, update_id) – datum först, eftersom update_id kan börja om efter en tyst vecka
    chat: dict
    user_id: int | None = None
    new_chat_id: str | None = None


def telegram_events(updates: list) -> list[ChatEvent]:
    events = []
    for update in updates:
        uid = update.get("update_id", 0)
        member = update.get("my_chat_member")
        if isinstance(member, dict) and "id" in (member.get("chat") or {}):
            new = (member.get("new_chat_member") or {}).get("status")
            old = (member.get("old_chat_member") or {}).get("status")
            user_id = (member.get("from") or {}).get("id")
            when = (member.get("date", 0), uid)
            if new in ("member", "administrator") and old in (None, "left", "kicked"):
                events.append(ChatEvent("added", when, member["chat"], user_id))
            elif new in ("left", "kicked"):
                events.append(ChatEvent("removed", when, member["chat"], user_id))
        message = update.get("message")  # inte channel_post: där syns inte vem som skrev
        if isinstance(message, dict) and "id" in (message.get("chat") or {}):
            when = (message.get("date", 0), uid)
            if message.get("migrate_to_chat_id"):
                events.append(ChatEvent("migrated", when, message["chat"],
                                        new_chat_id=str(message["migrate_to_chat_id"])))
            text = (message.get("text") or "").strip().lower()
            if any(text == c or text.startswith((c + "@", c + " ")) for c in _SWITCH_COMMANDS) \
                    and not text.startswith("/start "):  # "/start bevaka" = knappen "Starta boten", inget byte
                events.append(ChatEvent("switch", when, message["chat"], (message.get("from") or {}).get("id")))
    return sorted(events, key=lambda e: e.when)


def telegram_chat_key(token: str) -> str:
    return f"telegram_chat:{token.split(':')[0]}"


def discover_telegram_chat(token: str, store: "Store | None", cfg: dict, api=None,
                           updates: list | None = None) -> str | None:
    """Vart fynden ska skickas när TELEGRAM_CHAT_ID inte är satt. Gör att det räcker att lägga in token,
    t.ex. som hemlighet i GitHub Actions.

    - Första gången: din privata chatt med boten (du blir då dess ägare).
    - Lägger du till boten i en grupp, eller skriver /start i en chatt, byter den dit. Bara ägaren
      kan byta – andra som trycker Starta eller lägger till boten i sina grupper påverkar inget.
    - Tas boten bort ur chatten den skickar till går den tillbaka till din privata chatt.
    Valet sparas i databasen och gäller tills något av ovanstående händer igen.
    """
    api = api or telegram_api
    key = telegram_chat_key(token)
    get = (lambda k: store.get_setting(key + k) or None) if store else (lambda k: None)
    saved = get("")
    owner = get(":owner")
    private = get(":private")
    if saved and not owner and not saved.startswith("-"):
        owner = private = saved  # sparad av en äldre version: privat chatt-id = ägarens användar-id
    if updates is None:  # annars kommer de från legitcheck-lyssnaren, som redan hämtat dem
        try:
            updates = api(token, "getUpdates", {"timeout": 0}, timeout=20) or []
        except TelegramError as e:
            log.warning("Telegram: %s", e)
            return saved
    seen_raw = get(":seen")
    seen = tuple(int(x) for x in seen_raw.split(":")) if seen_raw else (0, 0)
    events = [e for e in telegram_events(updates) if e.when > seen]

    target = saved
    if not owner:
        if saved:
            # Grupp sparad av en äldre version: bara den som lade till boten i just den gruppen blir ägare.
            adders = [e for e in events if e.kind == "added" and str(e.chat["id"]) == saved and e.user_id]
            owner = str(adders[0].user_id) if adders else None
        else:
            owner, private = first_contact(updates, events)
            target = private
    if not target and not owner:
        chats = chats_from_updates(updates)  # ingen ägare att gå på, t.ex. --test-notis utan databas
        if chats:
            target = str(([c for c in chats if c["type"] == "private"] or chats)[-1]["id"])
        else:
            log.warning("Telegram: hittar inget chat-id. Skriv ett meddelande (t.ex. hej) till din bot, "
                        "så kopplas den nästa gång boten körs.")
            return None

    moved = False  # ägaren (eller en borttagning) har flyttat fynden – då skickas en välkomsthälsning
    for event in events:
        chat_id = str(event.chat["id"])
        if event.kind == "migrated" and chat_id == target:
            target = event.new_chat_id
        elif event.kind == "added" and owner and str(event.user_id) == owner and str(target or "").startswith("-") \
                and chat_id != target:
            # Fynden går redan till en grupp: en grupp till (t.ex. för ansökningarna) flyttar dem inte.
            # Vill ägaren flytta fynden skriver hen /start i den nya gruppen.
            log.info("Telegram: boten lades till i en grupp till – fynden går kvar till samma grupp.")
        elif event.kind in ("switch", "added") and owner and str(event.user_id) == owner:
            moved, target = moved or target != chat_id, chat_id
            if event.chat.get("type") == "private":
                private = chat_id
        elif event.kind == "removed":
            if chat_id == private:
                private = None  # ägaren har blockerat boten privat
            if chat_id == target:
                moved, target = True, private
    if events:
        seen = max(seen, events[-1].when)

    if store:
        for suffix, value in (("", target), (":owner", owner), (":private", private)):
            store.set_setting(key + suffix, value or "")
        if seen != (0, 0):
            store.set_setting(key + ":seen", f"{seen[0]}:{seen[1]}")
    if not target:
        log.warning("Telegram: boten är borttagen ur chatten den skickade till. Skriv /start till boten "
                    "eller lägg till den i en grupp, så kopplas den nästa gång boten körs.")
        return None
    if target != saved:
        name = next((chat_name(e.chat) for e in reversed(events)
                     if target in (str(e.chat["id"]), e.new_chat_id)), target)
        if saved and not moved:
            log.info("Telegram: %s har blivit en supergrupp", who(name, target))
            return target
        log.info("Telegram: skickar fynden till %s", who(name, target))
        if store:
            url = f"https://www.{cfg['domain']}/"
            try:
                TelegramNotifier(token, target).send(Message(
                    "✅ Vinted-bevakaren är kopplad hit!", ["Här kommer fynden att dyka upp."], url))
            except NotifyError as e:
                log.warning("Telegram: kunde inte skicka välkomstmeddelandet: %s", e)
                if e.is_rights_problem and private and private != target and daily_gate(store, key + ":hint")():
                    try:
                        TelegramNotifier(token, private).send(rights_hint(e.description, url))
                    except Exception as e2:
                        log.warning("Telegram: kunde inte heller skriva i din privata chatt: %s", e2)
            except Exception as e:
                log.warning("Telegram: kunde inte skicka välkomstmeddelandet: %s", e)
    return target


def first_contact(updates: list, events: list[ChatEvent]) -> tuple[str | None, str | None]:
    """(ägare, privat chatt) vid första kopplingen: den som först skrev till boten privat eller lade till
    den i en grupp. Den som var först gäller, inte den som var senast."""
    contacts = [(e.when, str(e.user_id), None) for e in events if e.kind == "added" and e.user_id]
    for update in updates:
        message = update.get("message")
        if isinstance(message, dict) and (message.get("chat") or {}).get("type") == "private":
            chat_id = str(message["chat"]["id"])
            contacts.append(((message.get("date", 0), update.get("update_id", 0)), chat_id, chat_id))
    if not contacts:
        return None, None
    contacts.sort(key=lambda c: c[0])
    _, owner, private = contacts[0]
    if len({c[1] for c in contacts}) > 1:
        log.warning("Telegram: flera personer har kontaktat boten – den som var först (id %s) räknas som ägare.",
                    "dolt" if QUIET else owner)
    return owner, private


def update_env_file(path: Path, values: dict[str, str]) -> None:
    """Sätter KEY=VALUE i .env – ersätter befintliga rader, behåller allt annat."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    done = set()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in values:
            lines[i] = f"{key}={values[key]}"
            done.add(key)
    lines += [f"{k}={v}" for k, v in values.items() if k not in done]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def ask_pasted(prompt: str) -> str:
    """input() som även läser resten av en inklistring med flera rader (t.ex. hela svaret från BotFather).

    Annars blir de övriga raderna kvar och körs som kommandon i terminalen när programmet avslutas.
    """
    text = input(prompt)
    try:
        import select
        while select.select([sys.stdin], [], [], 0.3)[0]:
            line = sys.stdin.readline()
            if not line:
                break
            text += "\n" + line.rstrip("\n")
    except (ImportError, OSError, ValueError):
        pass  # t.ex. Windows, där select inte fungerar på konsolen
    return text


def explain_telegram_error(e: TelegramError) -> str:
    if e.code is None:
        hint = ""
        if "CERTIFICATE_VERIFY_FAILED" in e.description and sys.platform == "darwin":
            hint = ("\nPå Mac: öppna Program › Python 3.x och dubbelklicka på \"Install Certificates.command\", "
                    "kör sedan kommandot igen.")
        return f"Kunde inte nå Telegram: {e.description}. Kontrollera internetanslutningen.{hint}"
    if e.code == 409:
        return ("Telegram lämnar inte ut meddelanden till den här boten eftersom den har en webhook eller\n"
                "redan körs i ett annat program. Skapa en ny bot hos @BotFather och kör kommandot igen.")
    return f"Telegram svarade: {e}"


def telegram_setup(cfg: dict, env_path: Path, ask=ask_pasted, api=telegram_api, wait_seconds: float = 180) -> int:
    """Kontrollerar token, hittar ditt chat-id, sparar båda i .env och skickar ett testmeddelande."""
    tg = (cfg.get("notify") or {}).get("telegram") or {}

    def check(token: str):
        try:
            return api(token, "getMe")
        except TelegramError as e:
            if e.code not in (401, 404):
                raise
            print(f"Telegram känner inte igen token {mask_token(token)} ({e.description}).\n"
                  "Kopiera den igen hos @BotFather (/mybots → din bot → API Token) – hela, utan mellanslag.")
            return None

    def ask_or_empty(prompt: str) -> str:
        try:
            return ask(prompt)
        except EOFError:
            print()
            return ""

    token = clean_token(os.environ.get("TELEGRAM_BOT_TOKEN") or str(tg.get("bot_token") or ""))
    bot = None
    try:
        if token and (bot := check(token)):
            reply = ask_or_empty(f"Hittade en sparad token för @{bot.get('username')}. "
                                 "Tryck Enter för att använda den, eller klistra in en ny: ")
            if (new := clean_token(reply)) and new != token:
                token, bot = new, check(new)
        for _ in range(5):
            if bot:
                break
            raw = ask_or_empty("Klistra in din token från @BotFather (ser ut som 123456789:AAH…): ")
            if not raw.strip():  # tomt svar eller Ctrl+D = avbryt
                return 1
            token = clean_token(raw)
            if not token:
                print("Det där ser inte ut som en token. Den består av siffror, ett kolon och ~35 tecken.\n"
                      "Hämta den igen hos @BotFather: /mybots → välj din bot → API Token.")
                continue
            bot = check(token)
    except TelegramError as e:
        print(explain_telegram_error(e))
        return 1
    if not bot:
        return 1
    username = bot.get("username", "din bot")
    print(f"✔ Token fungerar – boten heter @{username}")

    try:
        updates = api(token, "getUpdates", {"timeout": 0})
        chats = chats_from_updates(updates)
        if not chats:
            print(f"Öppna Telegram, sök upp @{username}, tryck Starta/Start och skriv ett meddelande (t.ex. hej).\n"
                  f"Jag väntar i upp till {wait_seconds / 60:.0f} minuter …")
            deadline = time.monotonic() + wait_seconds
            while not chats and time.monotonic() < deadline:
                params = {"timeout": 25}
                if updates:  # bekräfta det vi redan sett, annars kommer samma uppdateringar direkt igen
                    params["offset"] = max(u.get("update_id", 0) for u in updates) + 1
                updates = api(token, "getUpdates", params, timeout=40) or []
                chats = chats_from_updates(updates)
    except TelegramError as e:
        print(explain_telegram_error(e))
        return 1
    if not chats:
        print(f"Fick inget meddelande. Skriv något till @{username} och kör kommandot igen.")
        return 1

    chat = chats[-1]
    if len(chats) > 1:
        print("Hittade flera chattar:")
        for i, c in enumerate(chats, 1):
            print(f"  {i}. {c['name']} ({c['type']}, id {c['id']})")
        choice = ask_or_empty(f"Vilken ska notiserna gå till? [{len(chats)}]: ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(chats):
            chat = chats[int(choice) - 1]
    print(f"✔ Chat-id: {chat['id']} ({chat['name']})")

    update_env_file(env_path, {"TELEGRAM_BOT_TOKEN": token, "TELEGRAM_CHAT_ID": str(chat["id"])})
    os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"] = token, str(chat["id"])
    print(f"✔ Sparat i {env_path}")
    try:
        TelegramNotifier(token, str(chat["id"])).send(Message(
            "✅ Vinted-bevakaren är kopplad hit!", ["Här kommer fynden att dyka upp."], f"https://www.{cfg['domain']}/"))
    except Exception as e:
        print(f"Kunde inte skicka testmeddelandet: {e}")
        return 1
    print("✔ Testmeddelande skickat – kolla Telegram. Starta bevakningen med: python vinted_bot.py")
    return 0


# --------------------------------------------------------------------------
# Lagring av sedda annonser
# --------------------------------------------------------------------------

class Store:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(str(path), timeout=60)  # sökningen och lyssnarna skriver i samma fil och får vänta på varandra
        upgrading = self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'seen_by'").fetchone() is None
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS seen (
                item_id INTEGER PRIMARY KEY, price REAL, first_seen INTEGER, last_seen INTEGER,
                notified INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS searches (name TEXT PRIMARY KEY, initialized INTEGER);
            CREATE TABLE IF NOT EXISTS deals (
                item_id INTEGER, ts INTEGER, search TEXT, brand TEXT, title TEXT, price REAL,
                total REAL, resale REAL, profit REAL, url TEXT);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS photos (item_id INTEGER PRIMARY KEY, url TEXT, ts INTEGER);  -- för TikTok-videorna
            CREATE TABLE IF NOT EXISTS pending (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, message TEXT);
            -- Varje sökning bedömer en annons själv första gången den ser den, så att en bred sökning
            -- (t.ex. alla fältjackor) inte "tar" annonsen innan märkets egen sökning hunnit bedöma den.
            CREATE TABLE IF NOT EXISTS seen_by (
                search TEXT, item_id INTEGER, price REAL, last_seen INTEGER,
                PRIMARY KEY (search, item_id)) WITHOUT ROWID;
            -- Fynd som skickats till Telegram, så att de kan markeras "❌ SÅLD" när plagget sålts.
            -- Medlemmarnas egna bevakningar (/bevaka Moncler L): fynden skickas privat till dem.
            -- Medlemmarnas egna försäljningar (/sald 1200) – för månadens topplista.
            -- Gruppens medlemmar som boten sett (skrivit, gått med, tryckt på en knapp) – för /alla.
            CREATE TABLE IF NOT EXISTS members (
                chat_id TEXT, user_id INTEGER, name TEXT, ts INTEGER, PRIMARY KEY (chat_id, user_id));
            CREATE TABLE IF NOT EXISTS sales (
                user_id INTEGER, name TEXT, item_id INTEGER, sold REAL, bought REAL, profit REAL, ts INTEGER,
                PRIMARY KEY (user_id, item_id));
            -- Annonser som medlemmar följer (/följ): meddelande vid prissänkning eller när den säljs.
            CREATE TABLE IF NOT EXISTS follows (
                user_id INTEGER, item_id INTEGER, title TEXT, price REAL, created INTEGER, checked INTEGER,
                PRIMARY KEY (user_id, item_id));
            CREATE TABLE IF NOT EXISTS watches (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, query TEXT, sizes TEXT,
                created INTEGER, active INTEGER NOT NULL DEFAULT 1);
            -- Ansökningar via ansökningslänken (/lank): väntar -> insläppt / nekad.
            CREATE TABLE IF NOT EXISTS join_requests (
                user_id INTEGER, chat_id TEXT, name TEXT, ts INTEGER, status TEXT,
                PRIMARY KEY (user_id, chat_id));
            -- Rabattkoder för den som bjudit in 5 personer till Discord: halva priset för VIP.
            CREATE TABLE IF NOT EXISTS referral_codes (
                discord_user TEXT PRIMARY KEY, code TEXT UNIQUE, created INTEGER, used_by INTEGER, used_at INTEGER);
            -- VIP i Telegram kopplade till Discord (/discord ger en kod som klistras in i #verifiera).
            CREATE TABLE IF NOT EXISTS discord_links (
                code TEXT PRIMARY KEY, telegram_user INTEGER UNIQUE, discord_user TEXT, created INTEGER, linked INTEGER);
            -- Medlemskap via ansökan: provvecka (går ut) eller fullt medlemskap (går inte ut).
            CREATE TABLE IF NOT EXISTS memberships (
                user_id INTEGER, chat_id TEXT, plan TEXT, started INTEGER, expires INTEGER,
                warned INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, chat_id));
            -- Vinster i veckans giveaway: engångskoder som ger medlemskap utan betalning.
            CREATE TABLE IF NOT EXISTS giveaway_codes (
                code TEXT PRIMARY KEY, discord_user TEXT, week TEXT, created INTEGER, used_by INTEGER, used_at INTEGER);
            CREATE TABLE IF NOT EXISTS bargains (item_id INTEGER PRIMARY KEY, ts INTEGER);
            CREATE TABLE IF NOT EXISTS sent (
                chat_id TEXT, message_id INTEGER, item_id INTEGER, kind TEXT, html TEXT, url TEXT,
                ts INTEGER, checks INTEGER NOT NULL DEFAULT 0, status TEXT,
                PRIMARY KEY (chat_id, message_id));
        """)
        if "max_price" not in {row[1] for row in self.db.execute("PRAGMA table_info(watches)")}:
            self.db.execute("ALTER TABLE watches ADD COLUMN max_price REAL")  # /bevaka … max 800
            self.db.commit()
        if "mode" not in {row[1] for row in self.db.execute("PRAGMA table_info(watches)")}:
            self.db.execute("ALTER TABLE watches ADD COLUMN mode TEXT")  # 'allt' eller 'fynd', se watch_wants_all
            self.db.commit()
        if "sold_after" not in {row[1] for row in self.db.execute("PRAGMA table_info(sent)")}:
            self.db.execute("ALTER TABLE sent ADD COLUMN sold_after INTEGER")  # sekunder från fynd till såld
            # Förr kollades fynden efter 1, 6 och 24 timmar – samma antal gjorda kollar i det nya schemat,
            # annars kollas (och märks) alla fynd från de senaste två veckorna om på en gång.
            self.db.execute("UPDATE sent SET checks = CASE checks WHEN 1 THEN 3 WHEN 2 THEN 5 WHEN 3 THEN 6 "
                            "ELSE checks END")
            self.db.commit()
        Books.setup(self.db)  # medlemmarnas bokföring
        if upgrading:  # äldre databas: där räknades allt som setts som sett av alla sökningar
            self.db.execute("INSERT OR IGNORE INTO seen_by "
                            "SELECT s.name, seen.item_id, seen.price, seen.last_seen FROM searches s CROSS JOIN seen")
            self.db.commit()

    def add_pending(self, msg: "Message") -> None:
        self.db.execute("INSERT INTO pending (ts, message) VALUES (?, ?)",
                        (int(time.time()), json.dumps(asdict(msg), ensure_ascii=False)))
        self.db.commit()

    def pending(self, max_age: int = 86400) -> list[tuple[int, "Message"]]:
        """Notiser som inte kom fram, äldst först. Äldre än max_age sekunder slängs."""
        dropped = self.db.execute("DELETE FROM pending WHERE ts < ?", (int(time.time()) - max_age,)).rowcount
        self.db.commit()
        if dropped:
            log.warning("%d fynd kunde inte skickas på ett dygn och har slängts.", dropped)
        rows = self.db.execute("SELECT id, message FROM pending ORDER BY id").fetchall()
        return [(pid, Message(**json.loads(raw))) for pid, raw in rows]

    def delete_pending(self, pid: int) -> None:
        self.db.execute("DELETE FROM pending WHERE id = ?", (pid,))
        self.db.commit()

    def get_setting(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
        self.db.commit()

    def update_json(self, key: str, **changes) -> dict:
        """Ändrar några fält i en sparad JSON-inställning. Läser om den precis innan, så att det en annan tråd
        nyss sparade i den inte skrivs över."""
        state = {**json.loads(self.get_setting(key) or "{}"), **changes}
        self.set_setting(key, json.dumps(state, ensure_ascii=False))
        return state

    def settings_starting_with(self, prefix: str) -> list[tuple[str, str]]:
        return self.db.execute("SELECT key, value FROM settings WHERE substr(key, 1, ?) = ? AND value != ''",
                               (len(prefix), prefix)).fetchall()

    def seen_price(self, item_id: int, search: str) -> float | None:
        """Priset när sökningen senast såg annonsen (None = ny för den här sökningen)."""
        row = self.db.execute("SELECT price FROM seen_by WHERE search = ? AND item_id = ?",
                              (search, item_id)).fetchone()
        return row[0] if row else None

    def was_notified(self, item_id: int) -> bool:
        row = self.db.execute("SELECT notified FROM seen WHERE item_id = ?", (item_id,)).fetchone()
        return bool(row and row[0])

    def mark_seen(self, item_id: int, price: float, search: str) -> None:
        now = int(time.time())
        self.db.execute(
            "INSERT INTO seen (item_id, price, first_seen, last_seen) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(item_id) DO UPDATE SET price = excluded.price, last_seen = excluded.last_seen",
            (item_id, price, now, now))
        self.db.execute("INSERT OR REPLACE INTO seen_by VALUES (?, ?, ?, ?)", (search, item_id, price, now))
        self.db.commit()

    def touch(self, search: str, item_ids: list[int], prices: dict[int, float] | None = None) -> None:
        """Annonserna syns fortfarande: förnya last_seen så att prune() inte glömmer dem (och skickar dem igen).
        prices: nya priser att jämföra med nästa gång."""
        now = int(time.time())
        self.db.executemany("UPDATE seen_by SET price = ? WHERE search = ? AND item_id = ? AND price != ?",
                            [(p, search, i, p) for i, p in (prices or {}).items()])
        self.db.executemany("UPDATE seen_by SET last_seen = ? WHERE search = ? AND item_id = ?",
                            [(now, search, i) for i in item_ids])
        self.db.executemany("UPDATE seen SET last_seen = ? WHERE item_id = ?", [(now, i) for i in item_ids])
        self.db.commit()

    def unsold_messages(self, chat_id: str, item_id: int) -> list[int]:
        """Inläggen med annonsen i chatten som inte är markerade som sålda (plaggets och märkets flik)."""
        return [m for (m,) in self.db.execute(
            "SELECT message_id FROM sent WHERE chat_id = ? AND item_id = ? AND status IS NULL ORDER BY ts",
            (chat_id, item_id))]

    def record_sent(self, chat_id: str, message_id: int, item_id: int, kind: str, html: str, url: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO sent (chat_id, message_id, item_id, kind, html, url, ts) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)", (chat_id, message_id, item_id, kind, html, url, int(time.time())))
        self.db.commit()

    # Efter hur lång tid ett skickat fynd kollas igen (1:a, 2:a, … gången), i sekunder. Tätt i början,
    # så att "❌ SÅLD inom 20 min" blir rätt – de bästa fynden säljs ofta på minuter.
    SOLD_CHECKS = (10 * 60, 30 * 60, 3600, 3 * 3600, 6 * 3600, 24 * 3600)

    def due_sold_checks(self, limit: int) -> list[tuple]:
        """Skickade fynd som är dags att kolla igen, nyaste först (där spelar tiden störst roll):
        (chat, meddelande, annons, typ, html, url, skickat). Alla meddelanden för högst `limit` annonser –
        samma fynd kan ha skickats både till gruppen och privat till dem som bevakar märket."""
        now = int(time.time())
        rows = self.db.execute(
            "SELECT chat_id, message_id, item_id, kind, html, url, ts, checks FROM sent "
            "WHERE status IS NULL AND checks < ? AND ts >= ? ORDER BY ts DESC",
            (len(self.SOLD_CHECKS), now - 14 * 86400)).fetchall()
        due = [r for r in rows if now - r[6] >= self.SOLD_CHECKS[r[7]]]
        items = list(dict.fromkeys(r[2] for r in due))[:limit]
        return [r[:7] for r in rows if r[2] in items]

    def sold_checked(self, item_id: int, status: str | None) -> None:
        """status: t.ex. "SÅLD" när plagget är sålt, None om det fortfarande är till salu."""
        if status:
            self.db.execute("UPDATE sent SET status = ?, sold_after = ? - ts WHERE item_id = ? AND status IS NULL",
                            (status, int(time.time()), item_id))
        else:
            self.db.execute("UPDATE sent SET checks = checks + 1 WHERE item_id = ? AND status IS NULL", (item_id,))
        self.db.commit()

    def top_deals(self, since: int, limit: int = 5) -> list[tuple]:
        """Dygnets bästa fynd som inte sålts: (märke, titel, pris, vinst, länk, sökning)."""
        return self.db.execute(
            "SELECT d.brand, d.title, d.price, MAX(d.profit), d.url, d.search FROM deals d "
            "WHERE d.ts >= ? AND NOT EXISTS (SELECT 1 FROM sent s WHERE s.item_id = d.item_id AND s.status IS NOT NULL) "
            "GROUP BY d.item_id ORDER BY MAX(d.profit) DESC LIMIT ?", (since, limit)).fetchall()

    def remember_member(self, chat_id: str, user: dict) -> None:
        if not isinstance(user, dict) or user.get("is_bot") or not isinstance(user.get("id"), int):
            return
        name = str(user.get("first_name") or user.get("username") or "Medlem")[:30]
        self.db.execute("INSERT OR REPLACE INTO members VALUES (?, ?, ?, ?)", (chat_id, user["id"], name, int(time.time())))
        self.db.commit()

    def forget_member(self, chat_id: str, user_id) -> None:
        self.db.execute("DELETE FROM members WHERE chat_id = ? AND user_id = ?", (chat_id, user_id))
        self.db.commit()

    def add_join_request(self, user_id: int, chat_id: str, name: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO join_requests VALUES (?, ?, ?, ?, 'väntar')",
                        (user_id, chat_id, name, int(time.time())))
        self.db.commit()

    def join_request(self, user_id) -> tuple[str, str, str] | None:
        """(grupp, namn, status) för personens senaste ansökan."""
        return self.db.execute("SELECT chat_id, name, status FROM join_requests WHERE user_id = ? ORDER BY ts DESC LIMIT 1",
                               (user_id,)).fetchone()

    def recent_join_requests(self, limit: int = 30) -> list[tuple[int, str, int, str]]:
        """(användare, namn, när, status) för de senaste ansökningarna, nyast först."""
        return self.db.execute("SELECT user_id, name, ts, status FROM join_requests ORDER BY ts DESC LIMIT ?",
                               (limit,)).fetchall()

    def join_request_counts(self) -> dict[str, int]:
        return dict(self.db.execute("SELECT status, COUNT(*) FROM join_requests GROUP BY status").fetchall())

    def set_membership(self, user_id: int, chat_id: str, plan: str, days: float | None = None) -> int | None:
        """plan "provvecka" (går ut efter days dagar), "medlem" (går inte ut) eller "slut". Returnerar utgångstiden."""
        now = int(time.time())
        expires = now + int(days * 86400) if days else None
        self.db.execute("INSERT OR REPLACE INTO memberships VALUES (?, ?, ?, ?, ?, 0)", (user_id, chat_id, plan, now, expires))
        if plan == "provvecka":  # sparas för sig – finns kvar även när personen blivit medlem
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (f"trial:used:{user_id}", str(now)))
        self.db.commit()
        return expires

    def membership(self, user_id) -> tuple[str, str, int | None] | None:
        """(grupp, plan, går ut) för personen."""
        return self.db.execute("SELECT chat_id, plan, expires FROM memberships WHERE user_id = ? "
                               "ORDER BY started DESC LIMIT 1", (user_id,)).fetchone()

    def had_trial(self, user_id) -> bool:
        return bool(self.get_setting(f"trial:used:{user_id}"))

    def trials_to_warn(self, now: int, ahead: int = 86400) -> list[tuple[int, str, int, str]]:
        """Tidsbegränsade medlemskap (provvecka eller vunnet) som går ut inom ahead sekunder."""
        return self.db.execute("SELECT user_id, chat_id, expires, plan FROM memberships WHERE plan IN ('provvecka', 'vinst') "
                               "AND warned = 0 AND expires > ? AND expires - ? <= ?", (now, now, ahead)).fetchall()

    def expired_trials(self, now: int) -> list[tuple[int, str, str]]:
        return self.db.execute("SELECT user_id, chat_id, plan FROM memberships WHERE plan IN ('provvecka', 'vinst') "
                               "AND expires <= ?", (now,)).fetchall()

    def mark_trial_warned(self, user_id: int, chat_id: str) -> None:
        self.db.execute("UPDATE memberships SET warned = 1 WHERE user_id = ? AND chat_id = ?", (user_id, chat_id))
        self.db.commit()

    def pending_join_requests(self) -> list[tuple[int, str, int]]:
        """(användare, namn, när) för ansökningar som väntar, äldst först."""
        return self.db.execute("SELECT user_id, name, ts FROM join_requests WHERE status = 'väntar' ORDER BY ts").fetchall()

    def set_join_status(self, user_id, chat_id: str, status: str) -> None:
        self.db.execute("UPDATE join_requests SET status = ? WHERE user_id = ? AND chat_id = ?", (status, user_id, chat_id))
        self.db.commit()

    def referral_code(self, discord_user: str) -> str | None:
        row = self.db.execute("SELECT code FROM referral_codes WHERE discord_user = ?", (discord_user,)).fetchone()
        return row[0] if row else None

    def add_referral_code(self, discord_user: str) -> str:
        """Ny engångskod, t.ex. VIP50-K7Q2MX (eller den personen redan har)."""
        if existing := self.referral_code(discord_user):
            return existing
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # inga lättförväxlade tecken som O/0 och I/1
        while True:
            code = "VIP50-" + "".join(random.SystemRandom().choice(alphabet) for _ in range(6))
            try:
                self.db.execute("INSERT INTO referral_codes (discord_user, code, created) VALUES (?, ?, ?)",
                                (discord_user, code, int(time.time())))
                self.db.commit()
                return code
            except sqlite3.IntegrityError:
                continue  # samma kod fanns redan – slumpa igen

    def add_giveaway_code(self, discord_user: str, week: str) -> str:
        """Ny engångskod för en giveaway-vinnare, t.ex. GRATIS-K7Q2MX."""
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        while True:
            code = "GRATIS-" + "".join(random.SystemRandom().choice(alphabet) for _ in range(6))
            try:
                self.db.execute("INSERT INTO giveaway_codes (code, discord_user, week, created) VALUES (?, ?, ?, ?)",
                                (code, discord_user, week, int(time.time())))
                self.db.commit()
                return code
            except sqlite3.IntegrityError:
                continue

    def redeem_giveaway_code(self, code: str, telegram_user: int) -> bool:
        """Lös in koden. True om den gäller (oanvänd, eller redan använd av samma person)."""
        row = self.db.execute("SELECT used_by FROM giveaway_codes WHERE code = ?", (code.upper(),)).fetchone()
        if not row or (row[0] is not None and row[0] != telegram_user):
            return False
        if row[0] is None:
            self.db.execute("UPDATE giveaway_codes SET used_by = ?, used_at = ? WHERE code = ?",
                            (telegram_user, int(time.time()), code.upper()))
            self.db.commit()
        return True

    def redeem_referral_code(self, code: str, telegram_user: int) -> bool:
        """Lös in koden för den här personen. True om den gäller (oanvänd, eller redan hens)."""
        row = self.db.execute("SELECT used_by FROM referral_codes WHERE code = ?", (code.upper(),)).fetchone()
        if not row or (row[0] is not None and row[0] != telegram_user):
            return False
        if row[0] is None:
            self.db.execute("UPDATE referral_codes SET used_by = ?, used_at = ? WHERE code = ?",
                            (telegram_user, int(time.time()), code.upper()))
            self.db.commit()
        return True

    def discord_link_code(self, telegram_user: int) -> str:
        """Koden för att koppla personens Discord-konto (samma kod tills den använts)."""
        row = self.db.execute("SELECT code FROM discord_links WHERE telegram_user = ?", (telegram_user,)).fetchone()
        if row:
            return row[0]
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        while True:
            code = "DC-" + "".join(random.SystemRandom().choice(alphabet) for _ in range(6))
            try:
                self.db.execute("INSERT INTO discord_links (code, telegram_user, created) VALUES (?, ?, ?)",
                                (code, telegram_user, int(time.time())))
                self.db.commit()
                return code
            except sqlite3.IntegrityError:
                continue

    def claim_discord_link(self, code: str, discord_user: str) -> int | None:
        """Kopplar koden till Discord-kontot. Returnerar Telegram-användaren, eller None om koden inte gäller."""
        row = self.db.execute("SELECT telegram_user, discord_user FROM discord_links WHERE code = ?",
                              (code.upper(),)).fetchone()
        if not row or (row[1] and row[1] != discord_user):
            return None
        self.db.execute("UPDATE discord_links SET discord_user = ?, linked = ? WHERE code = ?",
                        (discord_user, int(time.time()), code.upper()))
        self.db.commit()
        return row[0]

    def discord_links(self) -> list[tuple[int, str]]:
        return self.db.execute("SELECT telegram_user, discord_user FROM discord_links "
                               "WHERE discord_user IS NOT NULL").fetchall()

    def remove_discord_link(self, telegram_user: int) -> None:
        self.db.execute("DELETE FROM discord_links WHERE telegram_user = ?", (telegram_user,))
        self.db.commit()

    def has_own_data(self, user_id) -> bool:
        """Har personen bevakningar eller följer annonser (sparade från när hen var med)?"""
        return self.db.execute("SELECT 1 FROM watches WHERE user_id = ? UNION SELECT 1 FROM follows WHERE user_id = ? "
                               "LIMIT 1", (user_id, user_id)).fetchone() is not None

    def members(self, chat_id: str) -> list[tuple[int, str]]:
        return self.db.execute("SELECT user_id, name FROM members WHERE chat_id = ? ORDER BY ts DESC", (chat_id,)).fetchall()

    def deal_info(self, item_id: int) -> tuple | None:
        """(märke, titel, pris, pris inkl. köparskydd, säljvärde) för ett fynd boten skickat."""
        return self.db.execute("SELECT brand, title, price, total, resale FROM deals WHERE item_id = ? "
                               "ORDER BY ts DESC LIMIT 1", (item_id,)).fetchone()

    def record_sale(self, user_id: int, name: str, item_id: int, sold: float, bought: float, ts: int | None = None) -> float:
        profit = sold - bought
        self.db.execute("INSERT OR REPLACE INTO sales VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (user_id, name, item_id, sold, bought, profit, ts or int(time.time())))
        self.db.commit()
        return profit

    def leaderboard(self, since: int, until: int | None = None, limit: int = 5) -> list[tuple]:
        """(person, namn, vinst, antal) – mest vinst först."""
        return self.db.execute(
            "SELECT user_id, (SELECT name FROM sales s2 WHERE s2.user_id = s.user_id ORDER BY ts DESC LIMIT 1), "
            "SUM(profit), COUNT(*) FROM sales s WHERE ts >= ? AND ts < ? GROUP BY user_id ORDER BY SUM(profit) DESC "
            "LIMIT ?", (since, until or 2 ** 62, limit)).fetchall()

    MAX_FOLLOWS = 20  # per person

    def add_follow(self, user_id: int, item_id: int, title: str, price: float | None) -> None:
        now = int(time.time())
        self.db.execute("INSERT OR REPLACE INTO follows VALUES (?, ?, ?, ?, ?, ?)", (user_id, item_id, title, price, now, now))
        self.db.commit()

    def follows(self, user_id: int) -> list[tuple]:
        """(annons, titel, pris) – personens följda annonser."""
        return self.db.execute("SELECT item_id, title, price FROM follows WHERE user_id = ? ORDER BY created",
                               (user_id,)).fetchall()

    def remove_follows(self, user_id: int, item_ids: list[int] | None = None) -> int:
        if item_ids is None:
            cur = self.db.execute("DELETE FROM follows WHERE user_id = ?", (user_id,))
        else:
            cur = self.db.executemany("DELETE FROM follows WHERE user_id = ? AND item_id = ?", [(user_id, i) for i in item_ids])
        self.db.commit()
        return cur.rowcount

    def due_follows(self, limit: int, every: int = 1800) -> dict[int, list[tuple]]:
        """Följda annonser som är dags att kolla (äldst kollade först): annons -> [(person, titel, pris)]."""
        rows = self.db.execute("SELECT item_id, MIN(checked) FROM follows WHERE checked <= ? GROUP BY item_id "
                               "ORDER BY MIN(checked) LIMIT ?", (int(time.time()) - every, limit)).fetchall()
        return {item_id: self.db.execute("SELECT user_id, title, price FROM follows WHERE item_id = ?",
                                         (item_id,)).fetchall() for item_id, _ in rows}

    def follow_checked(self, item_id: int, price: float | None = None, gone: bool = False) -> None:
        if gone:
            self.db.execute("DELETE FROM follows WHERE item_id = ?", (item_id,))
        elif price is not None:
            self.db.execute("UPDATE follows SET checked = ?, price = ? WHERE item_id = ?", (int(time.time()), price, item_id))
        else:
            self.db.execute("UPDATE follows SET checked = ? WHERE item_id = ?", (int(time.time()), item_id))
        self.db.commit()

    def sent_with_brand(self) -> list[tuple]:
        """(chat, meddelande, märke, skickat) för skickade fynd som inte redan raderats, nyaste först."""
        return self.db.execute(
            "SELECT s.chat_id, s.message_id, (SELECT d.brand FROM deals d WHERE d.item_id = s.item_id LIMIT 1), s.ts "
            "FROM sent s WHERE COALESCE(s.status, '') != 'RADERAD' ORDER BY s.ts DESC").fetchall()

    def mark_deleted(self, chat_id: str, message_id: int) -> None:
        self.db.execute("UPDATE sent SET status = 'RADERAD' WHERE chat_id = ? AND message_id = ?", (chat_id, message_id))
        self.db.commit()

    # 23/12 2026 kl. 04.12–04.53: växelkursen ändrades och 200 gamla annonser skickades som prissänkta. De säger
    # inget om hur snabbt fynden säljs, så de räknas inte i statistiken och självjusteringen.
    NOT_ODD = "NOT (d.ts BETWEEN 1797995520 AND 1797997980)"

    def deal_outcomes(self, since: int) -> list[tuple]:
        """(sökning, märke, vinst, status, sekunder till såld) per fynd sedan since. Bara fynd vars inlägg finns
        kvar i sent – för de andra går det inte att veta om de såldes."""
        return self.db.execute(
            "SELECT d.search, d.brand, MAX(d.profit), "
            "(SELECT s.status FROM sent s WHERE s.item_id = d.item_id AND s.status IS NOT NULL "
            "ORDER BY s.status = 'SÅLD' DESC LIMIT 1), (SELECT MIN(s.sold_after) FROM sent s WHERE s.item_id = d.item_id AND s.status = 'SÅLD') "
            f"FROM deals d WHERE d.ts >= ? AND {self.NOT_ODD} AND EXISTS (SELECT 1 FROM sent s WHERE s.item_id = d.item_id) "
            "GROUP BY d.item_id", (since,)).fetchall()

    def search_outcomes(self, search: str, since: int, until: int) -> tuple[int, int, float | None]:
        """Sökningens fynd mellan since och until: (antal, sålda inom ett dygn, median till såld i sekunder).
        Annonser som säljaren tagit bort, och fynd vars inlägg inte finns kvar i sent, räknas inte – det går inte
        att veta om de såldes."""
        items = [r[0] for r in self.db.execute(
            f"SELECT DISTINCT item_id FROM deals d WHERE search = ? AND ts >= ? AND ts < ? AND {self.NOT_ODD} "
            "AND EXISTS (SELECT 1 FROM sent s WHERE s.item_id = d.item_id) AND NOT EXISTS "
            "(SELECT 1 FROM sent s WHERE s.item_id = d.item_id AND s.status = 'BORTTAGEN')", (search, since, until))]
        sold = sorted(r[0] for r in self.db.execute(
            f"SELECT MIN(sold_after) FROM sent WHERE status = 'SÅLD' AND sold_after IS NOT NULL AND sold_after <= 86400 "
            f"AND item_id IN ({','.join('?' * len(items))}) GROUP BY item_id", items)) if items else []
        return len(items), len(sold), (sold[(len(sold) - 1) // 2] if sold else None)

    def fast_value(self, since: int, until: int, within_s: int = 7200, at_least: int = 3) -> list[str]:
        """Sökningarna där mest vinst försvinner snabbt (sålt inom within_s), störst först."""
        return [r[0] for r in self.db.execute(
            "SELECT search FROM (SELECT d.search AS search, MAX(d.profit) AS profit FROM deals d WHERE d.ts >= ? AND d.ts < ? "
            "AND EXISTS (SELECT 1 FROM sent s WHERE s.item_id = d.item_id AND s.status = 'SÅLD' AND s.sold_after <= ?) "
            "GROUP BY d.search, d.item_id) GROUP BY search HAVING COUNT(*) >= ? ORDER BY SUM(profit) DESC",
            (since, until, within_s, at_least))]

    MAX_WATCHES = 10  # per person

    def add_watch(self, user_id: int, query: str, sizes: list[str], max_price: float | None = None,
                  mode: str | None = None) -> int:
        """Sparar en bevakning (en likadan med annat maxpris eller läge byts ut). Returnerar dess id."""
        same = [i for i, _, q, z in self.watches(user_id) if words(q) == words(query) and sorted(z) == sorted(sizes)]
        self.db.executemany("DELETE FROM watches WHERE id = ?", [(i,) for i in same])
        cur = self.db.execute("INSERT INTO watches (user_id, query, sizes, created, max_price, mode) VALUES (?, ?, ?, ?, ?, ?)",
                              (user_id, query, ",".join(sizes), int(time.time()), max_price, mode))
        self.db.execute("UPDATE watches SET active = 1 WHERE user_id = ?", (user_id,))  # boten får skriva igen
        self.db.commit()
        return cur.lastrowid

    def watch_modes(self) -> dict[int, str]:
        """Bevakning -> 'allt' eller 'fynd', för dem där personen har valt."""
        return dict(self.db.execute("SELECT id, mode FROM watches WHERE mode IS NOT NULL").fetchall())

    def set_watch_mode(self, user_id: int, watch_id: int, mode: str) -> bool:
        """Bara personens egen bevakning. "allt" kräver ett maxpris."""
        cur = self.db.execute("UPDATE watches SET mode = ? WHERE id = ? AND user_id = ? AND max_price IS NOT NULL",
                              (mode, watch_id, user_id))
        self.db.commit()
        return cur.rowcount > 0

    def watches(self, user_id: int | None = None) -> list[tuple]:
        """(id, person, sökord, storlekar) – en persons bevakningar, eller alla aktiva."""
        if user_id is None:
            rows = self.db.execute("SELECT id, user_id, query, sizes FROM watches WHERE active = 1 ORDER BY id")
        else:
            rows = self.db.execute("SELECT id, user_id, query, sizes FROM watches WHERE user_id = ? ORDER BY id", (user_id,))
        return [(i, u, q, [x for x in (z or "").split(",") if x]) for i, u, q, z in rows]

    def watch_max_prices(self, user_id: int | None = None) -> dict[int, float]:
        """Bevakning -> maxpris, för de bevakningar som har ett."""
        sql = "SELECT id, max_price FROM watches WHERE max_price IS NOT NULL" + (" AND user_id = ?" if user_id else "")
        return dict(self.db.execute(sql, (user_id,) if user_id else ()).fetchall())

    def watches_paused(self, user_id: int) -> bool:
        return bool(self.db.execute("SELECT 1 FROM watches WHERE user_id = ? AND active = 0 LIMIT 1", (user_id,)).fetchone())

    def resume_watches(self, user_id: int) -> None:
        """Personen skriver till boten igen (och är med i gruppen): skicka fynden igen."""
        self.db.execute("UPDATE watches SET active = 1 WHERE user_id = ? AND active = 0", (user_id,))
        self.db.commit()

    def remove_watches(self, user_id: int, watch_ids: list[int] | None = None) -> int:
        """Tar bort personens bevakningar (alla, eller de med de här id:na). Returnerar antalet."""
        if watch_ids is None:
            cur = self.db.execute("DELETE FROM watches WHERE user_id = ?", (user_id,))
        else:
            cur = self.db.executemany("DELETE FROM watches WHERE user_id = ? AND id = ?", [(user_id, i) for i in watch_ids])
        self.db.commit()
        return cur.rowcount

    def pause_watches(self, user_id: int) -> None:
        """Personen har stoppat boten: skicka inget förrän hen skriver /bevaka igen."""
        self.db.execute("UPDATE watches SET active = 0 WHERE user_id = ?", (user_id,))
        self.db.commit()

    def week_stats(self, since: int) -> dict:
        """Veckans siffror för veckorapporten."""
        q = self.db.execute
        best_per_item = "SELECT item_id, brand, title, price, url, MAX(profit) AS profit FROM deals WHERE ts >= ? GROUP BY item_id"
        deals = q(f"SELECT COUNT(*) FROM ({best_per_item})", (since,)).fetchone()[0]
        brand = q(f"SELECT brand, COUNT(*), SUM(profit) FROM ({best_per_item}) WHERE brand != '' "
                  "GROUP BY brand ORDER BY COUNT(*) DESC, SUM(profit) DESC LIMIT 1", (since,)).fetchone()
        best = q(f"SELECT brand, title, price, profit, url FROM ({best_per_item}) ORDER BY profit DESC LIMIT 1",
                 (since,)).fetchone()
        sent = q("SELECT COUNT(DISTINCT item_id) FROM sent WHERE ts >= ?", (since,)).fetchone()[0]
        sold = [r[0] for r in q("SELECT MIN(sold_after) FROM sent WHERE ts >= ? AND status = 'SÅLD' "
                                "GROUP BY item_id", (since,))]
        claims: dict = {}
        for (value,) in q("SELECT value FROM settings WHERE value != '' AND key IN ("
                          "SELECT 'claim:' || chat_id || ':' || message_id FROM sent WHERE ts >= ? UNION "
                          "SELECT 'claim:' || chat_id || ':item:' || item_id FROM sent WHERE ts >= ?)", (since, since)):
            who = json.loads(value)
            name, count = claims.get(who.get("id"), (who.get("name") or "Någon", 0))
            claims[who.get("id")] = (name, count + 1)
        timed = sorted(t for t in sold if t is not None)
        return {"deals": deals, "brand": brand, "best": best, "sent": sent, "sold": len(sold),
                "median_sold_after": timed[(len(timed) - 1) // 2] if timed else None,
                "top_claimer": max(claims.values(), key=lambda c: c[1]) if claims else None}

    def log_deal(self, deal: Deal) -> None:
        it = deal.item
        self.db.execute("UPDATE seen SET notified = 1 WHERE item_id = ?", (it.id,))
        self.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (it.id, int(time.time()), deal.search, it.brand, it.title, it.price,
                         it.total, deal.resale, deal.profit, it.url))
        if it.photo:
            self.db.execute("INSERT OR REPLACE INTO photos VALUES (?, ?, ?)", (it.id, it.photo, int(time.time())))
        self.db.commit()

    def is_initialized(self, name: str) -> bool:
        return self.db.execute("SELECT 1 FROM searches WHERE name = ?", (name,)).fetchone() is not None

    def initialized_before(self, name: str, ts: float) -> bool:
        row = self.db.execute("SELECT initialized FROM searches WHERE name = ?", (name,)).fetchone()
        return bool(row) and (row[0] or 0) < ts

    def searched_since(self, name: str, ts: float) -> bool:
        """Har sökningen sett någon annons sedan ts (alltså körts)?"""
        return self.db.execute("SELECT 1 FROM seen_by WHERE search = ? AND last_seen >= ? LIMIT 1",
                               (name, int(ts))).fetchone() is not None

    def set_initialized(self, name: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO searches VALUES (?, ?)", (name, int(time.time())))
        self.db.commit()

    SENT_DAYS = 45

    def prune(self, days: int = 90) -> None:
        cutoff = int(time.time()) - days * 86400
        self.db.execute("DELETE FROM seen WHERE last_seen < ?", (cutoff,))
        self.db.execute("DELETE FROM seen_by WHERE last_seen < ?", (cutoff,))
        # Statistiken räknar 30 dagar bakåt (plus ett dygn) – sålda fynd måste finnas kvar minst så länge.
        self.db.execute("DELETE FROM sent WHERE ts < ?", (int(time.time()) - self.SENT_DAYS * 86400,))
        self.db.execute("DELETE FROM bargains WHERE ts < ?", (cutoff,))
        self.db.execute("DELETE FROM photos WHERE ts < ?", (int(time.time()) - 14 * 86400,))
        # "🙋 Jag tar den" på fynd som inte längre finns kvar i sent.
        self.db.execute("DELETE FROM settings WHERE key LIKE 'claim:%' AND key NOT IN ("
                        "SELECT 'claim:' || chat_id || ':' || message_id FROM sent UNION "
                        "SELECT 'claim:' || chat_id || ':item:' || item_id FROM sent)")
        self.db.commit()


# --------------------------------------------------------------------------
# Legitcheck – riskbedömning av en annons ("är den äkta?")
# --------------------------------------------------------------------------
#
# Ingen bot kan se på bilder om ett plagg är äkta. Legitcheck väger ihop varningssignaler – priset jämfört
# med vad märket brukar kosta, säljarens omdömen, ord i annonsen och antal bilder – och lägger till
# märkets egen checklista ur legit_tips.yaml. Svarar på /legit och knappen "🔍 Legitcheck" i fynd-chatten.

_ITEM_URL = re.compile(r"/items/(\d+)")
_FAKE_WORDS = ["replica", "replika", "fake", "kopia", "dupe", "1:1", "aaa", "look alike", "podróbka", "nachbau"]
_WEAK_FAKE_WORDS = ["copy", "mirror", "inspired", "inspirerad"]  # ofta något annat: "inspired by the 90s"
# Fraser som innehåller kopie-ord utan att handla om plagget.
_HARMLESS = re.compile(r"(?<!\w)(?:fake fur|fake leather|fake suede|faux \w+|kopia (?:pa|av) (?:kvitto\w*|kvittot)"
                       r"|copy of (?:the |my )?receipt)(?!\w)")
_UNSURE_WORDS = ["vet ej om äkta", "vet inte om äkta", "vet inte om den är äkta", "okänd äkthet",
                 "not sure if real", "not sure if authentic", "no idea if real", "kan inte garantera äkthet"]
_PROOF_WORDS = ["kvitto", "kvittot", "receipt", "paragon", "certilogo", "qr", "qr-kod", "nfc",
                "äkthetsbevis", "äkthetscertifikat"]


@dataclass
class Listing:
    """Det legitcheck behöver från en annonssida."""
    id: int
    url: str
    title: str = ""
    brand: str = ""
    size: str = ""
    condition: str = ""
    description: str = ""
    photos: int = 0
    price: float | None = None          # säljarens pris i kronor (Vinted räknar om utländska priser)
    seller_reviews: int | None = None
    seller_rating: float | None = None  # 0–1
    business: bool = False
    catalog_ids: list[int] = field(default_factory=list)  # kategorierna från Herr ner till annonsens
    verification_offered: bool = False  # Vinted erbjuder äkthetskontroll för annonsen
    reserved: bool = False
    status: str = ""                    # Vinteds statusrad, t.ex. "Såld"

    @property
    def sold(self) -> bool:
        return fold(self.status) in ("sald", "sold")


def listing_photos(body: str, item_id: int) -> list[str]:
    """Annonsens egna bilder, huvudbilden först. Listan ligger direkt efter annonsens id på sidan; delen "gallery" är ofta
    bara en hänvisning dit. Andra bilder på sidan (säljarens profilbild, liknande annonser) räknas aldrig."""
    if "self.__next_f.push" in body:
        body = "".join(json.loads(m.group(1)) for m in _NEXT_F.finditer(body))
    own, decoder = re.compile(rf'"(?:item_)?id":\s*"?{int(item_id)}\b'), json.JSONDecoder()
    for m in re.finditer(r'"photos":\s*(?=\[)', body):
        if not own.search(body, max(0, m.start() - 1000), m.start()):
            continue
        try:
            photos, _ = decoder.raw_decode(body, m.end())
        except ValueError:
            continue
        photos = [p for p in photos if isinstance(p, dict) and re.match(r"https://images\d*\.vinted\.net/", str(p.get("url") or ""))]
        if photos:
            return [p["url"] for p in sorted(photos, key=lambda p: not p.get("is_main"))]
    return []


def parse_listing(body: str, base_url: str, item_id: int) -> Listing | None:
    """Läser en annonssida (RSC eller HTML). None om sidan inte känns igen."""
    if "self.__next_f.push" in body:
        body = "".join(json.loads(m.group(1)) for m in _NEXT_F.finditer(body))
    decoder = json.JSONDecoder()
    plugins: dict[str, dict] = {}  # sidans delar: "attributes", "description", "user_info_header" …
    for m in re.finditer(r'\{"data":', body):
        try:
            obj, _ = decoder.raw_decode(body, m.start())
        except ValueError:
            continue
        if isinstance(obj.get("name"), str) and isinstance(obj.get("data"), dict):
            plugins.setdefault(obj["name"], obj["data"])
    if "attributes" not in plugins and "user_info_header" not in plugins:
        return None
    pricing: dict = {}
    for m in re.finditer(r'\{"pricingServices":', body):
        try:
            obj, _ = decoder.raw_decode(body, m.start())
        except ValueError:
            continue
        if isinstance(obj.get("pricingServices"), dict) and "originalAskingAmount" in obj["pricingServices"]:
            pricing = obj["pricingServices"]
            break

    attrs = {a.get("code"): _txt((a.get("data") or {}).get("value"))
             for a in (plugins.get("attributes") or {}).get("attributes") or [] if isinstance(a, dict)}
    seller = plugins.get("user_info_header") or {}
    summary = (plugins.get("summary") or {}).get("lines") or []
    title = ""
    if summary and isinstance(summary[0], dict):
        title = _txt(next((e.get("value") for e in summary[0].get("elements") or [] if isinstance(e, dict)), ""))
    asking = pricing.get("originalAskingAmount") or {}
    crumbs = (plugins.get("breadcrumbs") or {}).get("breadcrumbs") or []
    rating = _amount(seller.get("feedback_reputation"))
    reviews = seller.get("feedback_count")
    return Listing(
        id=item_id,
        url=f"{base_url}/items/{item_id}",
        title=title or _txt((plugins.get("gallery") or {}).get("accessibility_label")),
        brand=attrs.get("brand", ""),
        size=attrs.get("size", ""),
        condition=attrs.get("status", ""),
        description=_txt((plugins.get("description") or {}).get("description")),
        photos=len(listing_photos(body, item_id)),
        price=_amount(asking) if asking.get("currencyCode") in ("SEK", None) else None,
        seller_reviews=int(reviews) if isinstance(reviews, (int, float)) else None,
        seller_rating=rating,
        business=bool(seller.get("business")),
        catalog_ids=list(dict.fromkeys(int(c) for crumb in crumbs if isinstance(crumb, dict)
                                       for c in re.findall(r"/catalog/(\d+)", str(crumb.get("url") or "")))),
        verification_offered=bool((pricing.get("services") or {}).get("itemVerification")),
        reserved=bool((plugins.get("ask_seller") or {}).get("is_reserved")),
        status=_txt((plugins.get("buyer_item_status") or {}).get("title")),
    )


def load_legit_tips(path: Path) -> dict:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}


def brand_tips(brand: str, tips: dict) -> dict:
    """Märkets checklista ur legit_tips.yaml (längsta matchande namn vinner), eller {}."""
    brand_words = words(brand)
    best: tuple[int, dict] = (0, {})
    for key, entry in (tips.get("brands") or {}).items():
        if not isinstance(entry, dict):
            continue
        for name in [key, *(entry.get("aliases") or [])]:
            key_words = tuple(words(str(name)))
            if len(key_words) > best[0] and contains_words(brand_words, key_words):
                best = (len(key_words), entry)
    return best[1]


_MISSING_AFTER = re.compile(r"^\s+(?:saknas|finns (?:ej|inte)|missing|not included)(?!\w)")


def _found(words_list: list[str], text: str, proof: bool = False) -> list[str]:
    """Orden som står i texten utan att vara nekade. proof: även "utan kvitto" och "kvitto saknas" räknas bort."""
    hits = []
    for word in words_list:
        for m in keyword_re(word).finditer(text):
            if negated(text, m.start(), ("utan", "without") if proof else ()):
                continue
            if proof and _MISSING_AFTER.search(text[m.end():]):
                continue
            hits.append(word)
            break
    return hits


def _listing_signals(listing: Listing) -> tuple[list[tuple[int, str]], list[str], list[str]]:
    """Säljaren, ord i annonsen och bilderna: (varningar med poäng, det som talar för, fake-ord)."""
    bad: list[tuple[int, str]] = []
    good: list[str] = []
    # Säljaren.
    reviews, rating = listing.seller_reviews, listing.seller_rating
    if reviews == 0:
        bad.append((2, "Säljaren har inga omdömen"))
    elif reviews is not None and reviews < 5:
        bad.append((1, f"Säljaren har bara {reviews} omdömen"))
    if reviews and reviews >= 5 and rating is not None and rating < 0.8:
        bad.append((2, f"Säljaren har lågt betyg ({rating * 5:.1f}/5)"))
    elif reviews and reviews >= 20 and rating is not None and rating >= 0.9:
        good.append(f"Säljaren har {reviews} omdömen, snitt {rating * 5:.1f}/5")

    # Ord i titel och beskrivning.
    # Meningsslut behålls (fold tar bort punkter): "Kvitto finns. Inte fake." är två påståenden.
    text = _HARMLESS.sub(" ", fold(re.sub(r"[.!?]+", " ; ", f"{listing.title} ; {listing.description}")))
    fake = _found(_FAKE_WORDS, text)
    if fake:
        bad.append((4, "Annonsen innehåller " + ", ".join(f"'{w}'" for w in fake)))
    elif weak := _found(_WEAK_FAKE_WORDS, text):
        bad.append((2, "Annonsen innehåller " + ", ".join(f"'{w}'" for w in weak) + " – kolla vad som menas"))
    if _found(_UNSURE_WORDS, text):
        bad.append((2, "Säljaren skriver att hen inte vet om plagget är äkta"))
    if not fake and (proof := _found(_PROOF_WORDS, text, proof=True)):
        bad.append((-1, ""))
        good.append("Säljaren nämner " + ", ".join(proof))

    # Bilder.
    if listing.photos < 3:
        bad.append((1, f"Bara {listing.photos} bild{'er' if listing.photos != 1 else ''}"))
    elif listing.photos >= 8:
        good.append(f"{listing.photos} bilder")

    return bad, good, fake


def is_mens(listing: "Listing", cfg: dict) -> bool:
    """Ligger annonsen under Vinteds kategori Herr? (Okänd kategori räknas som ja.)"""
    root = cfg.get("mens_catalog")
    return not root or not listing.catalog_ids or int(root) in listing.catalog_ids


def risk_line(listing: Listing) -> str:
    """Kort kopierisk för ett fynd: säljaren, orden i annonsen och bilderna. Priset räknas inte här –
    att det är lågt vet man redan, och märkets kopiegräns har en egen varning i fyndet."""
    bad, good, fake = _listing_signals(listing)
    score = max(sum(points for points, _ in bad), 4 if fake else 0)
    level = "🔴 Säljare & annons: hög risk" if score >= 4 else (
        "🟡 Säljare & annons: medel risk" if score >= 2 else "🟢 Säljare & annons: låg risk")
    reviews, rating = listing.seller_reviews, listing.seller_rating
    facts = []
    if reviews == 0:
        facts.append("inga omdömen")
    elif reviews is not None:
        stars = f" ({rating * 5:.1f}/5)".replace(".", ",") if rating is not None and reviews >= 5 else ""
        facts.append(f"{reviews} omdöme{'n' if reviews != 1 else ''}{stars}")
    facts.append(f"{listing.photos} bild{'er' if listing.photos != 1 else ''}")
    facts += [why[0].lower() + why[1:] for points, why in bad if points > 0 and why.startswith(("Annonsen", "Säljaren skriver"))]
    facts += [g[0].lower() + g[1:] for g in good if g.startswith("Säljaren nämner")]
    line = f"{level} – " + ", ".join(facts)
    if listing.verification_offered:
        line += " · 🛡 äkthetskontroll finns"
    if listing.reserved:
        line += " · ⏳ reserverad"
    return line


def legit_check(listing: Listing, searches: list[Search], tips: dict) -> Message:
    """Riskbedömning av annonsen: varningssignaler, det som talar för, och märkets checklista."""
    bad: list[tuple[int, str]] = []
    good: list[str] = []
    brand = listing.brand or "märket"

    # Priset jämfört med vad märket brukar säljas för i samma kategori (säljvärdet i config.yaml).
    # Den sökning vars kategori ligger djupast i annonsens kategoriväg gäller, och märkets egen regel
    # går före "övriga märken".
    rule, best = None, (-1, False)
    for s in searches:
        r = s.rule_for(listing.brand)
        depth = max((listing.catalog_ids.index(c) for c in s.catalog_ids if c in listing.catalog_ids), default=-1)
        if r and not r.skip and depth >= 0 and (depth, r is not s.other_brands) > best:
            rule, best = r, (depth, r is not s.other_brands)
    if rule and listing.price:
        ratio = listing.price / rule.resale
        if rule.suspicious_below and listing.price < rule.suspicious_below:
            bad.append((3, f"Priset ({money(listing.price)} kr) är under gränsen där kopior är vanliga för "
                           f"{brand} ({money(rule.suspicious_below)} kr)"))
        elif ratio < 0.4:
            bad.append((2, f"Priset är {1 - ratio:.0%} under vad {brand} brukar säljas för (~{money(rule.resale)} kr)"))
        elif ratio < 0.6:
            bad.append((1, f"Priset är {1 - ratio:.0%} under vad {brand} brukar säljas för (~{money(rule.resale)} kr)"))
        elif ratio >= 0.9:
            good.append(f"Priset ligger i nivå med vad {brand} brukar säljas för (~{money(rule.resale)} kr)")
        if ratio < 0.6 and fold(listing.condition) == fold("Ny med prislapp"):
            bad.append((1, "Ny med prislapp men långt under normalpris"))

    more_bad, more_good, fake = _listing_signals(listing)
    bad += more_bad
    good += more_good

    score = max(sum(points for points, _ in bad), 4 if fake else 0)  # säger annonsen själv "replica" är risken hög
    level = "🔴 Hög" if score >= 4 else ("🟡 Medel" if score >= 2 else "🟢 Låg")
    price = f" – {money(listing.price)} kr" if listing.price else ""
    lines = [" · ".join(x for x in (listing.title, listing.size, listing.condition) if x),
             f"Risk för kopia: {level}", ""]
    warnings = [why for points, why in bad if points > 0]
    if warnings:
        lines += ["⚠️ Varningssignaler"] + [f"• {w}" for w in warnings]
    if good:
        lines += ["✅ Talar för"] + [f"• {g}" for g in good]
    if listing.verification_offered:
        lines.append("🛡 Vinted erbjuder äkthetskontroll för den här annonsen – välj den när du köper.")
    if listing.sold:
        lines.append("❌ Annonsen är redan såld.")
    elif listing.reserved:
        lines.append("⏳ Annonsen är reserverad.")

    entry = brand_tips(listing.brand, tips)
    checklist = list(entry.get("tips") or [])[:5] or list(tips.get("general") or [])[:4]
    if checklist:
        lines += ["", f"📋 Be säljaren om bilder och kolla ({brand if entry else 'allmänt'})"]
        lines += [f"• {t}" for t in checklist]
    official = entry.get("official") or {}
    if official.get("url"):
        lines.append(f"🔗 {official.get('name') or 'Officiell kontroll'}: {official['url']}"
                     + (f" – {official['how']}" if official.get("how") else ""))
    if entry and tips.get("general"):
        lines += ["", "ℹ️ " + str(tips["general"][0])]
    lines += ["", "Boten kan inte se på bilderna om plagget är äkta. Det här är en riskbedömning, "
                  "inte en garanti."]
    return Message(f"🔍 Legitcheck: {listing.brand or 'okänt märke'}{price}", lines, listing.url)


_WATCH_SIZE = re.compile(r"x{0,3}s|m|x{0,4}l|[2-5]xl|\d{1,2}|w\d{2}(?:l\d{2})?|l\d{2}", re.I)


def _watch_size(part: str) -> str | None:
    """Storleken som Vinted skriver den: "W32L32" -> "w32", "3XL" -> "xxxl", "L32" (längd) -> None."""
    part = part.lower()
    if m := re.fullmatch(r"(w\d{2})l\d{2}", part):
        return m.group(1)
    if m := re.fullmatch(r"([2-5])xl", part):
        return "x" * int(m.group(1)) + "l"
    return None if re.fullmatch(r"l\d{2}", part) else part


def parse_watch(arg: str) -> tuple[str, list[str]] | None:
    """"Moncler L" -> ("Moncler", ["l"]), "Stone Island M/L" -> ("Stone Island", ["m", "l"]). None om sökord saknas."""
    tokens = arg.split()
    sizes: list[str] = []
    if len(tokens) > 1 and (parts := [x for x in re.split(r"[,/]", tokens[-1]) if x]) and \
            all(_WATCH_SIZE.fullmatch(x) for x in parts):
        sizes = [z for z in dict.fromkeys(_watch_size(x) for x in parts) if z]
        if not sizes:
            return None  # bara längd ("L32") – säg till hellre än att spara något som aldrig matchar
        tokens.pop()
        if len(tokens) > 1 and fold(tokens[-1]) in ("stl", "storlek", "size", "str"):
            tokens.pop()
    query = " ".join(tokens).strip()
    if not words(query) or len(query) > 40 or _WATCH_SIZE.fullmatch(query):  # "/bevaka L" saknar märke
        return None
    return query, sizes


def split_max_price(arg: str) -> tuple[str, float | None]:
    """"Colmar L max 800" -> ("Colmar L", 800). Även "under 800" och "<800"."""
    m = re.search(r"(?:^|\s)(?:max|maxpris|under|<)\s*(\d{2,6})\s*(?:kr|sek)?\s*$", arg, re.I)
    if not m:
        return arg, None
    return arg[:m.start()].strip(), float(m.group(1))


_WATCH_ALL = re.compile(r"(?:^|\s)(?:allt|alla annonser|alla)(?=\s|$)", re.I)


def split_watch_all(arg: str) -> tuple[str, bool]:
    """"Nudie allt max 200" -> ("Nudie max 200", True): personen vill ha alla annonser, inte bara bra fynd."""
    found = _WATCH_ALL.search(arg)
    return (_WATCH_ALL.sub(" ", arg, count=1).strip(), True) if found else (arg, False)


def watch_wants_all(mode: str | None, max_price: float | None, covered: bool) -> bool:
    """Alla annonser upp till maxpriset, eller bara dem som boten bedömer som fynd? Har personen inte valt: märken i
    gruppen ger bara fynden, och märken som boten söker efter själv ger allt upp till maxpriset."""
    return bool(max_price) and (mode == "allt" or (mode is None and not covered))


def watch_mode_buttons(watch_id: int, number: int | None = None) -> list[dict]:
    before = f"{number}. " if number else ""
    return [{"text": f"{before}📦 Allt under maxpriset", "callback_data": f"watch:allt:{watch_id}"},
            {"text": f"{before}🎯 Bara bra fynd", "callback_data": f"watch:fynd:{watch_id}"}]


@dataclass(frozen=True)
class Garment:
    """Ett plagg som man kan bevaka utan märke: "stickade tröjor". Säljarna skriver "sweter", "strik" eller bara
    "Tommy Hilfiger", så orden i titeln räcker inte – Vinteds egna kategorier avgör."""
    name: str
    pattern: re.Pattern                 # hur plagget skrivs (fold-ad text), i bevakningar och titlar
    catalogs: tuple[int, ...]
    exclude: re.Pattern | None = None   # annat som ligger i samma kategorier


# Kategorierna under Herr på vinted.se, december 2026. Det mest bestämda plagget först.
GARMENTS = [Garment(name, re.compile(rf"\b(?:{pattern})\b"), catalogs, re.compile(no) if no else None)
            for name, pattern, catalogs, no in (
    ("stickade tröjor", r"(?:\w*stickad[ea]?|stickat|sticka)(?: (?:troj(?:a|or|an)|plagg|sweaters?))?|stick(?:e|ade)?troj(?:a|or)|"
                        r"knit(?:ted|wear)?(?: (?:sweaters?|jumpers?))?|strik(?:troje)?|neule|sweter|swetry",
     (1811, 1813, 1814, 1815, 1825, 264, 265, 266),
     r"bluza|kaptur|hood|huv(?:a|troj)|haettetroj|sweat ?shirt|college|crew ?sweat|fleece|polar|t ?shirt|tee\b|dres|koszulka|huppari"),
    ("koftor", r"kof(?:ta|tor|tan)|cardigans?", (266,), None),
    ("hoodies", r"hoodies?|(?:huv|luv)troj(?:a|or)|sweat ?shirts?|collegetroj(?:a|or)", (267, 1812), None),
    ("pikétröjor", r"pike(?:er|troj(?:a|or))?", (5492,), None),
    ("tröjor", r"troj(?:a|or)|sweaters?|jumpers?", (79,), None),
    ("dunjackor", r"dunjack(?:a|or)|puffers?|puffer ?jack(?:a|or|et)", (2536,), None),
    ("jeansjackor", r"jeansjack(?:a|or)", (1224,), None),
    ("bomberjackor", r"bomber(?:jack(?:a|or))?", (1223,), None),
    ("fleecejackor", r"fleecejack(?:a|or)", (1858,), None),
    ("vindjackor", r"vindjack(?:a|or)", (2551,), None),
    ("västar", r"vast(?:ar)?", (2553,), None),
    ("kappor", r"kapp(?:a|or)|(?:over)?rock(?:ar)?", (2051,), None),
    ("jackor", r"jack(?:a|or)", (1206,), None),
    ("jeans", r"jeans", (257,), None),
    ("mjukisbyxor", r"mjukis(?:byx(?:a|or))?|joggers?", (1821,), None),
    ("chinos", r"chinos?", (1820,), None),
    ("byxor", r"byx(?:a|or)", (34,), None),
    ("shorts", r"shorts", (80,), None),
    ("skjortor", r"skjort(?:a|or)", (536,), None),
    ("t-shirts", r"t ?shirt(?:s|ar)?|tees?|tisha", (77,), None),
    ("kavajer", r"kavaj(?:er)?|blazers?", (1786,), None),
    ("skor", r"skor", (1231,), None))]
_JEANS_BRANDS = re.compile(r"\b(?:tommy|armani|versace|trussardi|calvin klein) jeans\b")  # märken, inte plagget jeans


def split_garment(query: str) -> tuple[Garment | None, str]:
    """"Superdry hoodies" -> (hoodies, "superdry"), "stickad tröja" -> (stickade tröjor, ""), "Moncler" -> (None, "moncler")."""
    text = " ".join(words(query))
    if not _JEANS_BRANDS.search(text):
        for garment in GARMENTS:
            if m := garment.pattern.search(text):
                return garment, " ".join((text[:m.start()] + " " + text[m.end():]).split())
    return None, text


def _stem(word: str) -> str:
    """"svarta", "svart" -> samma ord. Bara längre ord, så att korta märkesnamn inte blandas ihop."""
    return re.sub(r"t?[ae]?$", "", word) if len(word) >= 5 else word


def has_words(query: str, item: Item) -> bool:
    found = {_stem(w) for w in words(f"{item.brand} {item.title}")}
    return all(_stem(w) in found for w in words(query))


def watch_matches(query: str, sizes: list[str], item: Item, garment: Garment | None = None) -> bool:
    """Alla sökorden finns i märket eller titeln, och (om storlek angetts) storleken stämmer. Plagget får stå på ett
    annat sätt än i bevakningen. garment: annonsen kommer från plaggets kategorier, då behöver det inte stå alls."""
    kind, rest = split_garment(query)
    if garment:
        if not has_words(rest, item) or (garment.exclude and garment.exclude.search(" ".join(words(item.title)))):
            return False
    elif not has_words(query, item) and not (
            kind and has_words(rest, item) and kind.pattern.search(" ".join(words(item.title)))):
        return False
    if not sizes:
        return True
    have = set(words(item.size))
    have |= {t[1:] for t in have if re.fullmatch(r"w\d+", t)}  # "W32" räknas som 32 (men inte längden L32)
    return any(fold(x) in have for x in sizes)


def watch_label(query: str, sizes: list[str], max_price: float | None = None) -> str:
    return (query + (f" ({', '.join(x.upper() for x in sizes)})" if sizes else "")
            + (f", max {money(max_price)} kr" if max_price else ""))


def covered_by_group(query: str, searches: list[Search]) -> bool:
    """Bevakar gruppen redan märket? Annars söker boten efter det själv (privat bevakning).
    En modellsökning (t.ex. Nike Shox) täcker bara bevakningar som nämner modellen – inte "Nike Dunk"."""
    q = squash(query)
    return any((r := s.rule_for(query)) and not r.skip and r is not s.other_brands
               and (not s.require or any(k in q for k in s.require)) for s in searches)


@dataclass
class PrivateSearch:
    """En egen sökning åt en eller flera bevakningar som letar efter samma sak."""
    key: str
    query: str                          # texten som söks på Vinted
    garment: Garment | None = None
    cap: float | None = None            # bara plagg, inget märke: sök direkt med maxpriset
    people: list[tuple] = field(default_factory=list)   # (person, bevakning, storlekar, maxpris, läge)


def private_search(query: str, max_price: float | None, wants_all: bool) -> PrivateSearch:
    garment, rest = split_garment(query)
    if not garment or not (rest or wants_all):  # "bra fynd" utan märke: då säger mittpriset i hela kategorin ingenting
        return PrivateSearch(" ".join(words(query)), query)
    if rest:
        return PrivateSearch(f"plagg {garment.name}: {rest}", rest, garment)
    return PrivateSearch(f"plagg {garment.name}: max {max_price:g}", "", garment, max_price)


def private_searches(store: "Store", searches: list[Search]) -> dict[str, PrivateSearch]:
    """Bevakningarna som boten behöver söka efter själv. De andra får gruppens fynd."""
    maxes, modes, found = store.watch_max_prices(), store.watch_modes(), {}
    for watch_id, user_id, query, sizes in store.watches():
        covered, mode, max_price = covered_by_group(query, searches), modes.get(watch_id), maxes.get(watch_id)
        wants_all = watch_wants_all(mode, max_price, covered)
        if not covered or wants_all:  # märken i gruppen: bara för "allt"
            new = private_search(query, max_price, wants_all)
            found.setdefault(new.key, new).people.append((user_id, query, sizes, max_price, mode))
    return found


# Alla kommandon på ett ställe: menyn i Telegram, /hjalp och fliken 🤖 Kommandon byggs av den här listan.
# (kommando i menyn, så som det skrivs, vad det gör). "privat" = i chatten med boten, "grupp" = i fliken General.
COMMANDS: dict[str, list[tuple[str, str, str]]] = {
    "privat": [
        ("meny", "/meny", "Visa knapparna"),
        ("bevaka", "/bevaka Moncler L max 900", "Få annonser i ett märke direkt till dig"),
        ("bevakningar", "/bevakningar", "Dina bevakningar – byt mellan 📦 allt och 🎯 bara bra fynd"),
        ("sluta", "/sluta 2", "Ta bort bevakning nr 2 (eller /sluta alla)"),
        ("folj", "/följ + länk", "Få besked när en annons sänks i pris eller säljs"),
        ("bokforing", "/bokforing", "Din bokföring: vinst, marginal och lager"),
        ("foljer", "/följer", "Annonserna du följer"),
        ("avfolj", "/avfölj 2", "Sluta följa annons nr 2"),
    ],
    "båda": [
        ("pris", "/pris Moncler Maya", "Vad plagget kostar på Vinted just nu"),
        ("legit", "/legit + länk", "Riskbedömning av en annons – äkta eller kopia?"),
        ("sald", "/sald 1200 450", "Räkna in din vinst: såld för, köpt för"),
        ("topplista", "/topplista", "Månadens vinsttopplista"),
        ("hjalp", "/hjalp", "Alla kommandon"),
    ],
    "konto": [
        ("discord", "/discord", "Kod som ger dig rollen 💎 VIP i vår Discord"),
        ("prenumeration", "/prenumeration", "Ändra kort eller avsluta (om du betalar med kort)"),
    ],
    "ägare": [
        ("ansokningar", "/ansokningar", "Ansökningar som väntar"),
        ("lank", "/lank", "Ansökningslänken"),
        ("betalinfo", "/betalinfo", "Vad man ska betala och hur"),
        ("nylank", "/nylank namn", "Ny inbjudan till en köpare från Discord"),
        ("aterkalla", "/aterkalla namn", "Återkalla en köpares inbjudan"),
        ("aterstall", "/aterstall", "Lägg upp fynd och infotexter igen"),
        ("tiktok", "/tiktok konto", "Statistik över dina TikTok-videor"),
    ],
}


# Knapparna längst ner i den privata chatten: (text, vad den gör). Samma ord används i länkarna från gruppens flikar.
MENU = [[("🔔 Ny bevakning", "bevaka"), ("📋 Mina bevakningar", "bevakningar")],
        [("💰 Prischeck", "pris"), ("🔍 Legitcheck", "legit")],
        [("👀 Följ annons", "folj"), ("📌 Jag följer", "foljer")],
        [("📒 Bokföring", "bokforing"), ("💸 Sålt ett plagg", "sald")],
        [("🏆 Topplista", "topplista"), ("⚙️ Mer", "mer")]]
OWNER_MENU = [("📥 Ansökningar", "ansokningar")]
CLOSE_MENU = [("✖️ Stäng menyn", "stang")]
MENU_ACTIONS = {label: action for row in MENU + [OWNER_MENU, CLOSE_MENU] for label, action in row}
# Knappar som väntar på att man skriver något: vad boten ber om.
MENU_ASKS = {
    "pris": ("💰 Prischeck", "Vilket plagg? Skriv märke och modell, t.ex. Moncler Maya."),
    "legit": ("🔍 Legitcheck", "Klistra in länken till Vinted-annonsen."),
    "folj": ("👀 Följ en annons", "Klistra in länken till Vinted-annonsen, så säger jag till när priset sänks eller den säljs."),
    "bevaka": ("✍️ Annat märke", "Skriv märket eller plagget, t.ex. Carhartt eller Nike Dunk."),
    "maxpris": ("✍️ Eget maxpris", "Skriv ditt maxpris i kronor, t.ex. 650."),
}


def menu_keyboard(owner: bool = False) -> dict:
    rows = MENU[:-1] + [MENU[-1] + (OWNER_MENU if owner else []), CLOSE_MENU]
    return {"keyboard": [[{"text": label} for label, _ in row] for row in rows], "resize_keyboard": True, "is_persistent": True,
            "input_field_placeholder": "Tryck på en knapp eller klistra in en länk"}


def menu_links(username: str, *actions: str) -> list[list[dict]]:
    """Länkknappar i gruppens flikar som öppnar boten privat, direkt på rätt sak (två per rad)."""
    if not username:
        return []
    labels = {action: label for label, action in MENU_ACTIONS.items()} | {"meny": "🤖 Öppna boten"}
    links = [{"text": labels[a], "url": f"https://t.me/{username}?start={a}"} for a in actions]
    return [links[i:i + 2] for i in range(0, len(links), 2)]


def command_menus(owner: str = "") -> list[dict]:
    """Menyn som visas när man skriver /: bara det som fungerar där man är (Telegrams "scopes")."""
    def menu(*groups: str) -> str:
        return json.dumps([{"command": c, "description": d} for g in groups for c, _, d in COMMANDS[g]], ensure_ascii=False)
    private = menu("privat", "båda", "konto")
    menus = [{"commands": private},
             {"commands": private, "scope": json.dumps({"type": "all_private_chats"})},
             {"commands": menu("båda"), "scope": json.dumps({"type": "all_group_chats"})}]
    if owner.isdigit():
        menus.append({"commands": menu("privat", "båda", "konto", "ägare"),
                      "scope": json.dumps({"type": "chat", "chat_id": int(owner)})})
    return menus


def command_lines(group: str) -> list[str]:
    return [f"<code>{escape(example, quote=False)}</code>\n{escape(what, quote=False)}" for _, example, what in COMMANDS[group]]


def commands_text(cfg: dict) -> str:
    """Fliken 🤖 Kommandon."""
    price = cfg.get("price_topic")
    return "\n".join([
        "<b>🤖 Styr boten med knappar</b>",
        "Du behöver inte kunna några kommandon. Tryck på en knapp här under, så öppnas boten privat – tryck <b>Starta</b> "
        "första gången. Knapparna finns sedan längst ner i chatten med boten, och det du får där ser bara du.",
        "",
        "🔔 <b>Ny bevakning</b> – välj märke, storlek och maxpris, så får du annonserna direkt",
        "💰 <b>Prischeck</b> – vad ett plagg kostar på Vinted just nu",
        "🔍 <b>Legitcheck</b> – klistra in en länk och få risken för kopia",
        "👀 <b>Följ annons</b> – besked när priset sänks eller den säljs",
        "📒 <b>Bokföring</b> – skriv in köp och försäljningar, så räknar boten ut din vinst, marginal och vad du har i lager",
        "💸 <b>Sålt ett plagg</b> – bokför det, och visa det på topplistan om du vill",
        "",
        "💡 Klistra in en Vinted-länk till boten, så får du välja vad du vill göra med den.",
        "✖️ Är knapparna i vägen? Tryck <b>Stäng menyn</b>. De kommer tillbaka när du skriver /meny.",
        "",
        "<b>Vill du hellre skriva?</b>",
        "<blockquote expandable><b>Privat till boten</b>"] + command_lines("privat") + [
        "\n<b>I General eller privat</b>"] + command_lines("båda") + [
        "\n<b>Ditt konto (privat)</b>"] + command_lines("konto") + ["</blockquote>",
        "",
        "<b>Så skriver du en bevakning</b>",
        "<blockquote expandable>"
        "<code>/bevaka Moncler</code> – märket, alla storlekar\n"
        "<code>/bevaka Moncler M/L</code> – bara dina storlekar\n"
        "<code>/bevaka Carhartt max 600</code> – vilket märke som helst. Finns det inte i gruppen söker boten efter det åt dig\n"
        "<code>/bevaka Nudie allt max 200</code> – <b>alla</b> nya annonser upp till priset, inte bara bra fynd\n\n"
        "📦 <b>Allt</b> = varje ny annons upp till ditt maxpris\n"
        "🎯 <b>Bara bra fynd</b> = det boten bedömer ligger klart under vanligt pris\n"
        "Byt när du vill med knapparna i /bevakningar. Du kan ha 10 bevakningar.</blockquote>",
    ] + (["", f"I fliken <b>{escape(str(price), quote=False)}</b> behövs inget kommando – skriv bara plagget."] if price else []))


def commands_help(private: bool, topic: str = "") -> str:
    """Svaret på /hjalp (och Starta): allt i privat chatt, i gruppen bara det som skrivs där."""
    if private:
        return "\n".join([
            "<b>🤖 Hej! Vad vill du göra?</b>",
            "Tryck på en knapp längst ner – du behöver inte skriva några kommandon.",
            "",
            "🔔 <b>Ny bevakning</b> – få annonser i ditt märke, din storlek och ditt pris",
            "💰 <b>Prischeck</b> – vad ett plagg kostar just nu",
            "🔍 <b>Legitcheck</b> – risken för att en annons är en kopia",
            "👀 <b>Följ annons</b> – besked när priset sänks eller den säljs",
            "📒 <b>Bokföring</b> – din vinst, marginal och ditt lager, bara för dig",
            "💸 <b>Sålt ett plagg</b> – räkna in din vinst",
            "",
            "Du kan också bara klistra in en Vinted-länk. Syns inga knappar? Tryck på rutan med fyra prickar bredvid textfältet.",
            "",
            "<b>Alla kommandon</b>",
            "<blockquote expandable>" + "\n".join(command_lines("privat") + command_lines("båda") + command_lines("konto"))
            + "</blockquote>"])
    return "\n".join(["<b>🤖 Kommandon i gruppen</b>"] + command_lines("båda")
                     + ["", "Bevakningar skrivs privat till mig"
                        + (f". Alla kommandon finns i fliken <b>{escape(topic, quote=False)}</b>." if topic else ".")])


def watch_help(username: str = "") -> Message:
    bot = f"@{username}" if username else "boten"
    return Message("🔔 Egna bevakningar", [
        "Få fynd i ett visst märke (och storlek) privat, direkt när de kommer:",
        "/bevaka Moncler – alla Moncler-fynd",
        "/bevaka Stone Island L – bara storlek L (flera: M/L)",
        "/bevaka stickade tröjor allt max 150 – ett plagg utan märke går också",
        "/bevaka Colmar L max 800 – vilket märke som helst, med maxpris",
        "/bevaka Nudie allt max 200 – ALLA annonser upp till priset, inte bara det jag bedömer som bra fynd",
        "Märken som inte finns i gruppen söker jag efter själv och skickar bara till dig.",
        "/bevakningar – visa dina bevakningar",
        "/sluta 2 – ta bort nummer 2 (eller /sluta alla)",
        "",
        f"Du behöver ha tryckt Starta hos {bot} en gång, så att den får skriva till dig.",
    ], "", buttons=[])


def _thread_of(msg: dict) -> int | None:
    """Ämnet (forumtråden) ett meddelande ligger i, om gruppen har Ämnen."""
    thread = msg.get("message_thread_id") if isinstance(msg, dict) and msg.get("is_topic_message") else None
    return int(thread) if isinstance(thread, int) else None


def month_start(now: datetime) -> datetime:
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def leaderboard_message(store: "Store", cfg: dict, now: datetime | None = None) -> Message:
    now = now or datetime.now(STOCKHOLM)
    rows = store.leaderboard(int(month_start(now).timestamp()))
    medals = ["🥇", "🥈", "🥉", "4.", "5."]
    lines = [f"{medals[i]} {name} – {'+' if profit >= 0 else ''}{money(profit)} kr ({count} sålda)"
             for i, (_, name, profit, count) in enumerate(rows)] or ["Ingen har rapporterat något än den här månaden."]
    return Message("🏆 Månadens topplista", lines + ["", "Sålt vidare? Svara på fyndet med /sald och priset, t.ex. /sald 1200."],
                   "", buttons=[])


def sell_text_message(listing: "Listing | None", info: tuple | None, url: str) -> Message:
    """Färdig annonstext för att sälja ett fynd vidare."""
    brand = (listing.brand if listing else "") or (info[0] if info else "") or ""
    title = (listing.title if listing else "") or (info[1] if info else "") or ""
    size = listing.size if listing else ""
    condition = listing.condition if listing else ""
    head = title if fold(brand) and fold(brand) in fold(title) else f"{brand} {title}".strip()
    head = head[:60] + (f" – stl {size}" if size else "")
    lines = ["Titel:", head, "", "Beskrivning:",
             f"{title}{'.' if title and not title.endswith('.') else ''}"]
    if size or condition:
        lines.append(" · ".join(x for x in (f"Storlek {size}" if size else "", f"Skick: {condition}" if condition else "") if x))
    lines += ["Fler bilder eller mått? Skriv gärna!", "Skickas inom 1–2 dagar."]
    if info and info[4]:
        lines += ["", f"Prisförslag: {money(round(float(info[4]), -1))} kr (vad liknande brukar säljas för)."]
    lines += ["", "Ta egna bilder i dagsljus – kopiera inte säljarens bilder."]
    return Message("📝 Säljtext", lines, url, buttons=[[{"text": "Öppna fyndet", "url": url}]])


def chat_text() -> str:
    return "\n".join([
        "<b>💬 Snack</b>",
        "Här skriver alla fritt.",
        "",
        "• Fråga om något är äkta",
        "• Visa vad du köpt",
        "• Sälj eller byt med andra i gruppen",
        "",
        "Fynden ligger i sina egna flikar. Var schysst mot varandra. 🙌",
    ])


def price_text() -> str:
    return "\n".join([
        "<b>💰 Prischeck</b>",
        "Skriv märke och modell här, så svarar boten vad det kostar på Vinted just nu.",
        "",
        "<b>Prova</b>",
        "<code>Moncler Maya</code>",
        "<code>Stone Island tröja</code>",
        "<code>Nudie Grim Tim</code>",
        "",
        "<b>Du får</b>",
        "• medianpris och vanligt prisintervall",
        "• vad du bör sätta för att sälja snabbt",
        "",
        "💡 Färre ord ger fler annonser att jämföra med. Inget kommando behövs.",
    ])


def wins_text() -> str:
    return "\n".join([
        "<b>🏆 Vinster</b>",
        "Visa vad du tjänat! Skärmdump på det sålda plagget + vad du köpte och sålde för.",
        "",
        "<b>Kom med på topplistan</b>",
        "<code>/sald 1200 450</code>\nSåld för 1 200, köpt för 450",
        "<code>/sald 1200</code>\nSom svar på fyndet – då räknar boten ut resten",
        "<code>/topplista</code>\nMånadens bästa",
        "",
        "<b>📒 Håll koll på allt du tjänar</b>",
        "I bokföringen hos boten ser du vinst, marginal och lager. Den är privat – bara du ser den.",
        "",
        "Bara vinster här – frågor och snack i 💬 Snack. 🙌",
    ])


def resell_text() -> str:
    text = "\n".join([
        "<b>📈 Resell Guide</b>",
        "Så köper du rätt och säljer snabbt. Tryck på en ruta för att läsa hela.",
        "",
        "<b>🛒 Köp rätt</b>",
        "• Var snabb – de bästa fynden säljs på minuter. Slå på ljud för flikarna du gillar.",
        "• Kolla äktheten först: tryck <b>🔍 Legitcheck</b> och be säljaren om bilder på etiketter och tvättlapp.",
        "• Räkna med frakt och köparskydd – vinsten i fynden är redan räknad efter dem.",
        "• Storlek M och L säljs snabbast. XS och XXL tar ofta längre tid.",
        "• Kolla <b>📊 Statistik</b> för vilka märken som går snabbast, och <b>💰 Prischeck</b> innan du köper "
        "något som inte kommit i gruppen.",
        "• Lägg ett bud 10–15 % under – många säljare tackar ja, särskilt på äldre annonser.",
        "",
        "<b>📸 Sälj bra</b>",
        "• Bilder i dagsljus mot en ljus vägg: fram, bak, etiketter, tvättlapp, detaljer och eventuella fel.",
        "• Titel: märke + modell + plagg + storlek, t.ex. <i>Moncler Maya dunjacka herr L</i>.",
        "• Skriv mått (axlar, bröst, längd) och ärligt skick – det ger färre frågor och returer.",
        "• Sätt pris med <b>💰 Prischeck</b>: strax under medianen säljer snabbt. Knappen <b>📝 Säljtext</b> under "
        "varje fynd ger en färdig annonstext.",
        "• Har det inte sålts på en vecka: sänk 5–10 % – de som sparat annonsen får ett meddelande.",
        "• Söndag kväll är det flest köpare på Vinted. Skicka paketet inom ett dygn efter köpet.",
        "",
        "<b>👟 Skor</b>",
        "• Skor kopieras mest av allt: be om bilder på etiketten inuti skon, sulan och kartongen.",
        "• Tvätta sulor och snören innan du fotar – rena skor säljs snabbare och dyrare.",
        "• Skriv EU-storlek och längden i cm. Kartong och extra snören höjer priset.",
        "",
        "<b>🍂 Tänk på säsongen</b>",
        "Dunjackor och tjocka jackor säljs dyrast oktober–januari – köp gärna på våren och sommaren när de är "
        "billiga. Kängor säljs bäst på hösten, sneakers på våren. Jeans, tröjor och skjortor säljs hela året.",
        "",
        "<b>⚠️ Undvik</b>",
        "• Betala aldrig utanför Vinted (Swish, länkar i chatten) – då försvinner köparskyddet.",
        "• Fynd med 🔴 kopierisk eller ⚠️ misstänkt lågt pris utan bra bilder på etiketterna.",
        "• Tryck <i>Jag har ett problem</i> på Vinted inom 2 dagar efter leveransen om något inte stämmer.",
        "",
        "<b>💸 Bra att veta om skatt</b>",
        "Vinted rapporterar till Skatteverket den som säljer minst 30 saker eller för minst 2 000 euro per år. "
        "Säljer du regelbundet med vinst kan det räknas som näringsverksamhet – läs mer hos Skatteverket.",
    ])
    # Rubriken syns, resten av avsnittet fälls ut – annars är texten en lång vägg i mobilen.
    head, *parts = text.split("\n\n")
    folded = [title + "\n<blockquote expandable>" + rest + "</blockquote>"
              for title, _, rest in (part.partition("\n") for part in parts)]
    return "\n\n".join([head] + folded)


def welcome_text(cfg: dict | None = None) -> str:
    commands = (cfg or {}).get("commands_topic")
    return "\n".join([
        "<b>👋 Välkommen till VintedSnipes!</b>",
        "Underprisade märkesplagg från Vinted, dygnet runt – att köpa billigt och sälja vidare med vinst.",
        "",
        "<b>Kom igång på en minut</b>",
        "1️⃣ Läs <b>📖 Start här</b> – så fungerar flikarna och fynden.",
        "2️⃣ Tryck på <b>🤖 Öppna boten</b> här under och sedan <b>Starta</b>.",
        "3️⃣ Tryck på <b>🔔 Ny bevakning</b> och välj ditt märke, din storlek och ditt maxpris – inga kommandon behövs.",
        "4️⃣ Stäng av ljudet för flikar du inte vill ha (håll inne på fliken → Stäng av).",
        "",
        "<b>Tre regler</b>",
        "🙋 Tryck <b>Jag tar den</b> innan du köper, så att inte två köper samma plagg.",
        "💳 Betala alltid med <b>Köp nu</b> på Vinted – aldrig Swish eller länkar i chatten.",
        "🔍 Kolla äktheten innan du köper.",
        "",
    ] + ([f"Alla kommandon finns i <b>{escape(str(commands), quote=False)}</b>."] if commands else [])
      + ["Lycka till med fynden! 🔥"])


# Flikarnas ikoner (ur Telegrams egna uppsättning – finns inte den första tas nästa). Märkesflikarna lämnas som de är, så att de skiljer sig från resten.
TOPIC_ICONS = {"👋 Välkommen": "🎉", "📖 Start här": "📚"}
TOPIC_ICON_KEYS = {"commands_topic": "🤖", "chat_topic": "💬 🗣", "stats_topic": "📊 📈", "price_topic": "💰", "resell_topic": "🎓",
                   "wins_topic": "🏆", "summary_topic": "⭐ 🔝"}


def topic_icons(cfg: dict) -> dict[str, str]:
    icons = dict(TOPIC_ICONS) if cfg.get("info_topics", True) else {}
    icons.update({str(cfg[key]): icon for key, icon in TOPIC_ICON_KEYS.items() if cfg.get(key)})
    return icons | {str(name): "🔥" for name in cfg.get("topics") or {}}


# Hur märkena visas i listor och flikar: sökningarnas märkesnycklar -> namn (alias -> huvudnamnet).
BRAND_NAMES = {"Abercrombie": "Abercrombie & Fitch", "Nudie": "Nudie Jeans", "Burberrys": "Burberry",
               "AMI": "Ami Paris", "Maison Martin Margiela": "Maison Margiela", "Converse x Rick Owens": "Rick Owens"}


def brand_name(label: str) -> str:
    """Märkets namn i listor och flikar: "Nudie" -> "Nudie Jeans", "Burberrys" -> "Burberry"."""
    return BRAND_NAMES.get(label, label)


def brand_tab(label: str, cfg: dict) -> str:
    """Märkesflikens namn: märkets namn, eller en flik som sällsynta märken delar (brand_groups)."""
    return str((cfg.get("brand_groups") or {}).get(label) or brand_name(label))


def fetch_range(search: Search) -> str:
    """Det som avgör vilka annonser en sökning hämtar: sökord, kategorier och prisspann."""
    return json.dumps([search.query, sorted(search.catalog_ids), search.price_floor(), search.price_cap()])


def deal_brand(search: Search, item_brand: str, cfg: dict) -> str | None:
    """Märkesfliken ett fynd hör till. None för "övriga märken" i en bred sökning."""
    rule = search.rule_for(item_brand)
    if not rule or rule.skip or rule is search.other_brands:
        return None
    return brand_tab(rule.label, cfg)


def brand_topics(searches: list[Search], cfg: dict) -> list[str]:
    """Märkesflikarna: en per märke som gruppen bevakar, i bokstavsordning (tom lista om de är avstängda)."""
    if not cfg.get("brand_topics"):
        return []
    taken = {fold(str(t)) for t in cfg.get("topics") or {}}  # en flik som redan heter så används inte två gånger
    names = {brand_tab(r.label, cfg) for s in searches for r in s.all_rules() if r is not s.other_brands}
    return sorted((n for n in names if fold(n) not in taken), key=fold)


def discord_brand_channel(brand: str) -> str:
    """Discord-kanalen för ett märke: "C.P. Company" -> "cp-company", "Arc'teryx" -> "arcteryx"."""
    return re.sub(r"[^a-z0-9]+", "-", fold(brand)).strip("-")[:100] or "märke"


def stats_text(rows: list[tuple], searches: list[Search], cfg: dict, today: str) -> str:
    """Flikens statistik i procent: hur stor andel av fynden som säljs per märke och typ av plagg, hur snabbt och
    med hur stor vinst. rows: (sökning, märke, vinst, status, sekunder till såld) per fynd de senaste 30 dagarna."""
    by_name = {s.name: s for s in searches}
    brands: dict[str, dict] = {}
    kinds: dict[str, dict] = {}
    for search, brand, profit, status, after in rows:
        rule = by_name[search].rule_for(brand) if search in by_name else None
        label = rule.label if rule and rule.label != "övriga märken" else brand
        kind = topic_for(by_name[search].tags, cfg) if search in by_name else None
        for group, key in ((brands, brand_name(label)), (kinds, kind)):
            if not key:
                continue
            b = group.setdefault(key, {"deals": 0, "sold": [], "profit": []})
            b["deals"] += 1
            if status == "SÅLD" and after is not None:
                b["sold"].append(after)
                b["profit"].append(profit)

    def median(xs):
        xs = sorted(xs)
        return xs[(len(xs) - 1) // 2]

    def pct(b) -> int:
        return round(100 * len(b["sold"]) / b["deals"])

    def facts(b) -> str:
        out = f"{pct(b)} % sålda ({len(b['sold'])} av {b['deals']})"
        if b["sold"]:
            out += f" · hälften {within(median(b['sold']))} · ≈ +{money(sum(b['profit']) / len(b['profit']))} kr"
        return out

    e = lambda t: escape(t, quote=False)
    medals = ["🥇", "🥈", "🥉"] + [f"{n}." for n in range(4, 16)]
    lines = ["<b>📊 Det här säljs bäst</b>",
             "Bland gruppens fynd de senaste 30 dagarna – uppdateras varje dag.", ""]
    total = sum(b["deals"] for b in brands.values())
    sold = [t for b in brands.values() for t in b["sold"]]
    profits = [x for b in brands.values() for x in b["profit"]]
    if not total:
        return "\n".join(lines + ["Inga fynd än – statistiken kommer när de första fynden har hunnit säljas."])
    lines.append(f"<b>{total} fynd, varav {len(sold)} sålda ({len(sold) * 100 // total} %).</b>")
    if sold:
        lines.append(f"Hälften av de sålda såldes {within(median(sold))}, med ≈ +{money(sum(profits) / len(profits))} kr "
                     "i snittvinst.")
    ranked = sorted(((n, b) for n, b in brands.items() if b["deals"] >= 3), key=lambda x: (-pct(x[1]), -x[1]["deals"], x[0]))
    sold_some = {n: b for n, b in brands.items() if len(b["sold"]) >= 2}
    sections = [
        ("👕 Per typ av plagg", [f"• {e(n)} – {facts(b)}" for n, b in
                                 sorted(kinds.items(), key=lambda x: (-pct(x[1]), x[0]))]),
        ("🏆 Störst andel sålda (minst 3 fynd)", [f"{medals[i]} {e(n)} – {facts(b)}" for i, (n, b) in enumerate(ranked[:15])]),
        ("⚡ Säljs snabbast", [f"{medals[i]} {e(n)} – hälften {within(median(b['sold']))} ({pct(b)} % sålda)"
                             for i, (n, b) in enumerate(sorted(sold_some.items(), key=lambda x: median(x[1]["sold"]))[:5])]),
        ("💰 Störst vinst per sålt fynd", [f"{medals[i]} {e(n)} – ≈ +{money(sum(b['profit']) / len(b['profit']))} kr "
                                         f"({pct(b)} % sålda)" for i, (n, b) in enumerate(
                                             sorted(sold_some.items(), key=lambda x: -sum(x[1]["profit"]) / len(x[1]["profit"]))[:5])]),
        ("🐢 Blir oftast liggande", [f"• {e(n)} – {facts(b)}" for n, b in sorted(
            ((n, b) for n, b in brands.items() if b["deals"] >= 4), key=lambda x: (pct(x[1]), -x[1]["deals"]))[:3]]),
    ]
    for title, items in sections:
        if items:
            lines += ["", f"<b>{title}</b>"] + items
    lines += ["", f"<i>Senast uppdaterad {today}. \"Såld\" = annonsen försvann från Vinted efter att fyndet "
                  "postades här. Vinsten är en uppskattning.</i>"]
    text = "\n".join(lines)
    while len(text) > 4000 and len(ranked) > 5:  # Telegram tillåter 4096 tecken
        ranked = ranked[:-1]
        text = "\n".join(l for l in lines if not l.startswith(f"{medals[len(ranked)]} ") or "%" not in l)
    return text


def brands_by_topic(searches: list[Search], cfg: dict) -> dict[str, dict[str, bool]]:
    """Flik -> {märke: söks extra ofta}, direkt ur config.yaml (guiderna i Telegram och Discord)."""
    topics: dict[str, dict[str, bool]] = {}
    for search in searches:
        brands = topics.setdefault(topic_for(search.tags, cfg) or "Övrigt", {})
        if search.require:  # en modell, t.ex. "Nike Shox" – inte alla skor från Nike
            brands[search.name] = brands.get(search.name, False) or search.hot
            continue
        for rule in search.all_rules():
            name = brand_name(rule.label)
            if name and rule.label != "övriga märken":
                brands[name] = brands.get(name, False) or search.hot
    return {t: dict(sorted(b.items(), key=lambda x: fold(x[0]))) for t, b in topics.items()}


def guide_text(searches: list[Search], cfg: dict) -> str:
    """Hur gruppen fungerar, med märkeslistan direkt ur config.yaml (uppdateras när den ändras)."""
    e = lambda t: escape(str(t), quote=False)  # noqa: E731
    brands = [f"<b>{e(t)}:</b> " + e(", ".join(n + (" ⚡" if hot else "") for n, hot in b.items()))
              for t, b in brands_by_topic(searches, cfg).items()]
    summary, quiet = cfg.get("summary_topic") or "⭐ Dagens bästa", cfg.get("quiet_hours")
    tabs = [f"<b>{e(' · '.join(cfg.get('topics') or {}))}</b>\nFynden, sorterade efter plagg"]
    if cfg.get("brand_topics"):
        tabs.append("<b>Märkena</b> (Moncler, Barbour …)\nSamma fynd, ett märke per flik, utan ljud")
    tabs.append(f"<b>{e(summary)}</b>\nDygnets fem bästa kl. {cfg.get('daily_summary_hour') or 20}, veckorapport på söndagar")
    for key, what in (("price_topic", "Skriv ett plagg och få vad det kostar"),
                      ("stats_topic", "Vilka märken som säljs snabbast, mest och med störst vinst"),
                      ("resell_topic", "Köpa rätt, fota och sälja snabbt"),
                      ("wins_topic", "Medlemmarnas vinster och topplistan"),
                      ("commands_topic", "Knapparna till boten, och allt du kan skriva")):
        if cfg.get(key):
            tabs.append(f"<b>{e(cfg[key])}</b>\n{what}")
    more = []
    if isinstance(quiet, list) and len(quiet) == 2:
        more.append(f"🌙 Mellan kl. {quiet[0]} och {quiet[1]} kommer fynden utan ljud.")
    if cfg.get("auto_tune", True):
        more.append("🎯 Boten lär sig: märken som blir liggande kräver större vinst, och märken som säljs på minuter söks "
                    "oftare. ⚡ / 🐢 i ett fynd visar hur ofta liknande fynd har sålts inom ett dygn.")
    more += ["🧹 Fynd-flikarna är bara för fynd – annat som skrivs där tas bort. Prata i General eller 💬 Snack.",
             "📦 Du har 2 dagar efter leveransen att trycka <i>Jag har ett problem</i> på Vinted om något inte stämmer."]
    return "\n".join([
        "<b>📖 Så fungerar gruppen</b>",
        "Boten söker igenom Vinted dygnet runt och lägger upp plagg som går att sälja vidare med vinst.",
        "",
        "<b>Flikarna</b>",
        "<blockquote expandable>" + "\n".join(tabs) + "</blockquote>",
        "",
        "<b>Så läser du ett fynd</b>",
        "🔥 <b>Moncler – 900 kr (≈ +1 100 kr)</b>\nPriset, och uppskattad vinst efter köparskydd och frakt",
        "🟢🟡🔴 Kopierisk · ⚠️ Misstänkt lågt pris",
        "⚡ Säljs snabbt · 📉 Prissänkt · ❌ Redan såld",
        "",
        "<b>Knapparna</b>",
        "🔍 <b>Legitcheck</b> – risken för kopia och vad du ska be säljaren fota",
        "🙋 <b>Jag tar den</b> – visar att du köper (tryck igen om du ångrar dig)",
        "📝 <b>Säljtext</b> – färdig annonstext med prisförslag, privat till dig",
        "",
        "<b>Märken som bevakas</b> (⚡ = söks extra ofta)",
        "<blockquote expandable>" + "\n".join(brands) + "</blockquote>",
        "Saknar du ett märke? Tryck <b>🔔 Ny bevakning</b> här under, så söker boten efter det bara åt dig.",
        "",
        "<b>Bra att veta</b>",
        "<blockquote expandable>" + "\n".join(more) + "</blockquote>",
    ])


def legit_help() -> Message:
    return Message("🔍 Legitcheck", [
        "Skriv /legit följt av en länk till en Vinted-annons, eller svara på ett fynd med /legit.",
        "Du kan också trycka på knappen 🔍 Legitcheck under ett fynd.",
        "Boten väger ihop pris, säljarens omdömen, ord i annonsen och antal bilder, och visar vad du ska "
        "kolla för just det märket. Den kan inte se på bilderna om plagget är äkta.",
    ], "https://www.vinted.se/")


def item_id_in(value) -> int | None:
    """Annons-id ur en länk, ett meddelande eller ett knappsvar."""
    if isinstance(value, str):
        if m := _ITEM_URL.search(value) or re.fullmatch(r"\s*(?:legit:)?(\d{6,})\s*", value):
            return int(m.group(1))
        return None
    if not isinstance(value, dict):
        return None
    texts = [value.get("text"), value.get("caption")]
    texts += [e.get("url") for e in (value.get("entities") or []) + (value.get("caption_entities") or [])
              if isinstance(e, dict)]
    for row in ((value.get("reply_markup") or {}).get("inline_keyboard") or []):
        texts += [b.get("url") or b.get("callback_data") for b in row if isinstance(b, dict)]
    for text in texts:
        if isinstance(text, str) and (m := _ITEM_URL.search(text) or re.fullmatch(r"legit:(\d+)", text)):
            return int(m.group(1))
    return None


class LegitListener(BookMenu):
    """Lyssnar på Telegram (long polling) och svarar på /legit och knappen "🔍 Legitcheck".

    Körs i en egen tråd medan boten söker. Bara fynd-chatten, ägarens privata chatt och medlemmarnas privata chattar får svar.
    """

    message, tz = Message, STOCKHOLM  # till bokföringens sidor

    def __init__(self, token: str, db_path: Path, cfg: dict, searches: list[Search], tips: dict,
                 fixed_chat: str | None = None, api=None, client=None):
        self.token, self.db_path, self.cfg = token, db_path, cfg
        self.searches, self.tips, self.fixed_chat = searches, tips, fixed_chat
        self.api = api or telegram_api
        self.client = client or VintedClient(cfg["domain"], cfg["currency"], cfg["impersonate"])
        self.client.retries, self.client.timeout = 0, 20.0
        self.offset: int | None = None
        self.recent: list[float] = []            # när kontrollerna gjordes – skydd mot spam
        self.last_by_user: dict = {}
        self.username = ""                       # bottens användarnamn, för /legit@annanbot
        self.errors = 0                          # fel i rad från Telegram – väntar längre och längre
        self.members: dict = {}                  # person -> (är med i gruppen, när det kollades)
        self._menu_closed: set[str] = set()      # privata chatter där knapparna längst ner är stängda
        self._owner_id = ""                      # ägaren får en egen knapp i menyn
        self.last_command: dict = {}             # person -> senaste /bevaka m.fl. (spamskydd)
        self.admins: dict = {}                   # person -> (är admin i gruppen, när det kollades)
        self.clean_warned = False
        self.locked_hint: dict = {}              # person -> när hen senast fick "Bara för medlemmar"
        self.stripe_client: "Stripe | None" = None
        self.next_stripe = 0.0

    def stripe(self) -> "Stripe | None":
        """Stripe för kortbetalning, om STRIPE_SECRET_KEY finns."""
        if self.stripe_client is None and stripe_key():
            self.stripe_client = Stripe(stripe_key(), self.cfg)
        return self.stripe_client

    def card_line(self, store: "Store", user_id, discount: bool = False) -> list[str]:
        """Raden med personens egen kortbetalningslänk (tom lista utan Stripe eller om Stripe krånglar)."""
        stripe = self.stripe()
        if not stripe or not isinstance(user_id, int):
            return []
        try:
            url = stripe.checkout_link(store, f"tg:{user_id}", discount)
        except (NotifyError, OSError) as e:
            log.warning("Stripe: kunde inte skapa en betallänk (%s)", getattr(e, "status", type(e).__name__))
            return []
        if not url:
            return []
        return [f'💳 <b>Eller betala med kort / Apple Pay</b> – {stripe.price_text()}' + (" (första månaden halva priset)"
                if discount else "") + f', avsluta när du vill: <a href="{escape(url)}">Betala här</a>. '
                "Då släpps du in direkt, utan skärmdump."]

    def stripe_check(self, store: "Store") -> int:
        """Betalningar med kort som gått igenom: släpp in direkt (Telegram) eller ge en inbjudan (Discord)."""
        stripe = self.stripe()
        if not stripe:
            return 0
        handled = 0
        for who, session in stripe.paid_sessions(store):
            try:
                self.stripe_paid(who, session, store)
            except Exception as e:  # glöm den inte – försök igen nästa gång, och säg till ägaren en gång
                log.warning("Stripe: kunde inte hantera en betalning (%s)", getattr(e, "status", type(e).__name__))
                fails = store.update_json(f"stripe:pending:{session['id']}", fails=1 + int(json.loads(
                    store.get_setting(f"stripe:pending:{session['id']}") or "{}").get("fails") or 0))["fails"]
                if fails == 3:
                    self.to_applications(store, "sendMessage", {"parse_mode": "HTML", "text":
                        "<b>⚠️ En kortbetalning har gått igenom, men jag kan inte släppa in köparen</b>\n"
                        "Kolla att boten är admin i gruppen med rätten <b>Bjuda in användare via länk</b>. "
                        "Jag försöker igen tills det går."})
                continue
            stripe.handled(store, who, session["id"])
            handled += 1
        return handled

    def stripe_member(self, user_id: int, group: str, sub: dict, store: "Store", name: str = "") -> None:
        store.set_membership(user_id, group, "stripe")
        store.set_setting(f"stripe:sub:{user_id}", json.dumps(sub))
        if (store.join_request(user_id) or ("", "", ""))[2] == "väntar":
            store.set_join_status(user_id, group, "insläppt")
        self.send_html(user_id, "<b>✅ Välkommen som VIP!</b>\nBetalningen gick igenom och du är med i gruppen – fynden "
                                "kommer i flikarna. Läs gärna fliken Start här först.\nKnapparna till boten finns här under. "
                                "Ändra eller avsluta prenumerationen: ⚙️ Mer › 💳 Prenumeration", menu=True)
        self.to_applications(store, "sendMessage", {"parse_mode": "HTML", "text":
            f"<b>💳 Ny prenumeration</b>\n{self.mention(user_id, name or 'Någon')} betalade med kort och släpptes in "
            "automatiskt."})
        log.info("Stripe: en ny medlem betalade med kort och släpptes in")

    def stripe_paid(self, who: str, session: dict, store: "Store") -> None:
        sub = {"sub": session.get("subscription"), "customer": session.get("customer")}
        group = self.group_chat(store)
        kind, _, ident = who.partition(":")
        if kind == "tg" and ident.isdigit() and group:
            user_id = int(ident)
            try:
                self.tg("approveChatJoinRequest", {"chat_id": group, "user_id": user_id})
            except NotifyError as e:
                if "USER_ALREADY_PARTICIPANT" not in (e.description or ""):
                    # ingen väntande ansökan: en inbjudan som bara den här personen kan använda
                    link = (self.tg("createChatInviteLink", {"chat_id": group, "name": f"stripe:{user_id}",
                                                             "creates_join_request": True}) or {}).get("invite_link")
                    if not link:
                        raise ValueError("ingen inbjudan")
                    store.set_setting(f"stripe:link:stripe:{user_id}", json.dumps({**sub, "telegram": user_id}))
                    self.send_html(user_id, f"<b>✅ Betalningen gick igenom!</b>\nGå med här: {escape(str(link))}")
                    return
            name = (store.join_request(user_id) or ("", "", ""))[1]
            self.stripe_member(user_id, group, sub, store, name)
        elif kind == "dc" and group:
            name = f"stripe:{str(session.get('id', ''))[-12:]}"
            link = (self.tg("createChatInviteLink", {"chat_id": group, "name": name,
                                                     "creates_join_request": True}) or {}).get("invite_link")
            if not link:
                raise ValueError("ingen inbjudan")
            store.set_setting(f"stripe:link:{name}", json.dumps({**sub, "discord": ident}))
            key = f"dpay:user:{ident}"
            state = store.update_json(key, status="godkänd", link=link, notify=True)
            self.to_applications(store, "sendMessage", {"parse_mode": "HTML", "text":
                f"<b>💳 Ny prenumeration från Discord</b>\n{escape(str(state.get('name') or 'Någon'), quote=False)} "
                "betalade med kort och får en inbjudan till gruppen automatiskt."})
            log.info("Stripe: en köpare från Discord betalade med kort")

    def stripe_join(self, req: dict, store: "Store") -> bool:
        """Ansökan via en inbjudan från en kortbetalning: släpp in direkt. True = hanterat här."""
        name = str((req.get("invite_link") or {}).get("name") or "")
        user_id = (req.get("from") or {}).get("id")
        raw = store.get_setting(f"stripe:link:{name}") if name.startswith("stripe:") else None
        if not raw or not isinstance(user_id, int):
            return False
        group = str((req.get("chat") or {}).get("id", ""))
        info = json.loads(raw)
        try:
            self.tg("approveChatJoinRequest", {"chat_id": group, "user_id": user_id})
        except NotifyError as e:
            if "USER_ALREADY_PARTICIPANT" not in (e.description or ""):
                log.warning("Stripe: kunde inte släppa in en betalande medlem (%s)", e.status)
                return False
        store.set_setting(f"stripe:link:{name}", "")
        try:
            self.tg("revokeChatInviteLink", {"chat_id": group, "invite_link": (req.get("invite_link") or {}).get("invite_link")})
        except (NotifyError, OSError):
            pass  # länken gäller en person – stängs om det går
        user = req.get("from") or {}
        store.add_join_request(user_id, group, str(user.get("first_name") or user.get("username") or "Någon")[:30])
        self.stripe_member(user_id, group, {"sub": info.get("sub"), "customer": info.get("customer")}, store,
                           str(user.get("first_name") or ""))
        return True

    def subscription_command(self, chat: str, user_id, store: "Store") -> None:
        """/prenumeration: länk till Stripes sida där man ändrar kort eller avslutar."""
        sub = json.loads(store.get_setting(f"stripe:sub:{user_id}") or "{}")
        stripe = self.stripe()
        if not sub.get("customer") or not stripe:
            self.send_html(chat, "Du har ingen kortprenumeration. Har du betalat på annat sätt: hör av dig till ägaren.")
            return
        try:
            url = stripe.portal_link(str(sub["customer"]))
        except (NotifyError, OSError) as e:
            log.warning("Stripe: kunde inte öppna kundportalen (%s) – slå på den under Stripe › Inställningar › "
                        "Kundportal", getattr(e, "status", type(e).__name__))
            url = None
        if url:
            self.send_html(chat, f"<b>💳 Din prenumeration</b>\nÄndra kort eller avsluta här: <a href=\"{escape(url)}\">"
                                 "Öppna</a>\nAvslutar du är du med till slutet av perioden du betalat för.")
        else:
            self.send_html(chat, "Det gick inte att öppna prenumerationen just nu – hör av dig till ägaren.")

    def run(self, until: float | None = None) -> None:
        """Lyssnar tills time.monotonic() når until (None = för alltid)."""
        store = Store(self.db_path)  # egen anslutning, eftersom lyssnaren har en egen tråd
        try:
            try:
                me = self.api(self.token, "getMe", None, timeout=10)
                self.username = str(me.get("username") or "") if isinstance(me, dict) else ""
                if self.username:
                    store.set_setting("bot:username", self.username)  # till länkknapparna i gruppens flikar
            except TelegramError:
                pass
            try:  # visas i Telegrams kommandomeny när man skriver /
                for menu in command_menus(self.owner(store)):
                    self.api(self.token, "setMyCommands", menu, timeout=10)
                self.describe_bot(store)
            except TelegramError:
                pass
            try:
                self.revoke_from_config(store)
                self.resend_from_config(store)
            except Exception as e:  # får aldrig stoppa lyssnandet
                log.warning("Kunde inte återkalla inbjudningar (%s)", type(e).__name__)
            while True:
                left = None if until is None else until - time.monotonic() - 5
                if left is not None and left < 1:
                    break  # (timeout 0 skulle bli en snabb loop mot Telegram)
                self.poll(store, 25 if left is None else int(min(25, left)))
            self.confirm()
        except Exception:
            log.exception("Legitcheck: oväntat fel – slutar lyssna")
        finally:
            store.db.close()

    ABOUT = ("Jag hittar underprisade märkesplagg på Vinted dygnet runt och skickar dem till VintedSnipes-gruppen. "
             "Som medlem får du egna bevakningar, prischeck och legitcheck här. Tryck Starta för att börja.")

    def describe_bot(self, store: "Store") -> None:
        """Texten som visas i en tom chatt med boten. Bara en gång, och bara om ägaren inte skrivit en egen."""
        if store.get_setting("bot:described"):
            return
        have = self.api(self.token, "getMyDescription", {}, timeout=10)
        if isinstance(have, dict) and not have.get("description"):
            self.api(self.token, "setMyDescription", {"description": self.ABOUT}, timeout=10)
        store.set_setting("bot:described", "1")

    def poll(self, store: "Store", wait: int = 0) -> None:
        if time.monotonic() >= self.next_stripe:  # kortbetalningar – var 20:e sekund medan boten lyssnar
            self.next_stripe = time.monotonic() + 20
            self.stripe_check(store)
        params: dict = {"timeout": max(0, wait)}
        if self.offset is not None:
            params["offset"] = self.offset  # bekräftar det som redan hanterats
        try:
            updates = self.api(self.token, "getUpdates", params, timeout=max(0, wait) + 15) or []
        except TelegramError as e:
            # 409: någon annan lyssnar på samma bot just nu (t.ex. boten körs även på en egen dator).
            self.errors += 1
            if self.errors == 1:
                log.warning("Legitcheck: Telegram svarade inte (%s) – försöker igen", e.description or e.code)
            time.sleep(30 if e.code == 409 else min(60, 5 * 2 ** (self.errors - 1)))
            return
        if self.errors:
            log.info("Legitcheck: kontakt med Telegram igen")
            self.errors = 0
        if not updates:
            return
        self.offset = max(int(u.get("update_id", 0)) for u in updates) + 1
        if not self.fixed_chat:
            discover_telegram_chat(self.token, store, self.cfg, self.api, updates=updates)  # /vinted, ny grupp …
        handled = json.loads(store.get_setting("legit:handled") or "[]")
        for update in updates:
            if update.get("update_id") in handled:
                continue  # redan besvarad i en tidigare körning
            try:
                self.handle(update, store)
            except Exception:
                log.exception("Legitcheck: kunde inte svara")
            handled = (handled + [update.get("update_id")])[-300:]
            store.set_setting("legit:handled", json.dumps(handled))  # direkt, ifall körningen tar slut mitt i

    def confirm(self) -> None:
        """Säger till Telegram att allt hittills är hanterat, så att nästa körning inte svarar igen."""
        if self.offset is not None:
            try:
                self.api(self.token, "getUpdates", {"offset": self.offset, "timeout": 0}, timeout=20)
            except TelegramError:
                pass

    def allowed_chats(self, store: "Store") -> set[str]:
        key = telegram_chat_key(self.token)
        return {c for c in (self.fixed_chat, store.get_setting(key), store.get_setting(key + ":private")) if c}

    def members_only(self, chat: str, user_id, store: "Store") -> None:
        """Svar till den som inte är med i gruppen: boten är bara för medlemmar (högst en gång i minuten)."""
        now = time.monotonic()
        if now - self.locked_hint.get(user_id, -1e9) < 60:
            return
        self.locked_hint[user_id] = now
        group = self.group_chat(store)
        link = store.get_setting(f"join:link:{group}") if group else ""
        self.send_html(chat, "\n".join(
            ["<b>🔒 Bara för medlemmar</b>",
             "Botens funktioner – fynd, bevakningar, prischeck och legitcheck – är bara för medlemmar i gruppen."]
            + ([f"Ansök här: {escape(link, quote=False)}"] if link else [])))

    def group_chat(self, store: "Store") -> str | None:
        return next((str(c) for c in (self.fixed_chat, store.get_setting(telegram_chat_key(self.token)))
                     if c and str(c).startswith("-")), None)

    def owner(self, store: "Store") -> str:
        """Ägarens användar-id (den som kopplade boten), eller "" om det inte är känt."""
        key = telegram_chat_key(self.token)
        return store.get_setting(key + ":owner") or store.get_setting(key + ":private") or ""  # privat chatt-id = användar-id

    def is_member(self, store: "Store", user_id) -> bool:
        """Är personen med i fynd-gruppen? Då får hen använda boten även i sin privata chatt."""
        group = self.group_chat(store)
        if not group or not isinstance(user_id, int):
            return False
        known, when = self.members.get(user_id, (False, -1e9))
        if time.monotonic() - when < 600:
            return known
        try:
            info = self.api(self.token, "getChatMember", {"chat_id": group, "user_id": user_id}, timeout=10)
            known = member_status_ok(info)
        except TelegramError:
            known = False
        self.members[user_id] = (known, time.monotonic())
        return known

    def handle(self, update: dict, store: "Store") -> None:
        allowed = self.allowed_chats(store)
        if isinstance(update.get("chat_join_request"), dict):  # någon tryckte på ansökningslänken
            self.join_request(update["chat_join_request"], store)
            return
        query = update.get("callback_query")
        if isinstance(query, dict):  # knapparna under ett fynd
            msg = query.get("message") or {}
            chat = str((msg.get("chat") or {}).get("id", ""))
            data = str(query.get("data") or "")
            if data.startswith("join:"):  # ✅ Släpp in / ❌ Neka under en ansökan
                self.join_decision(query, data, store)
                return
            if data.startswith("dpay:"):  # ✅ Godkänn / ❌ Neka under en betalning från Discord
                self.discord_pay_decision(query, data, store)
                return
            if data.startswith("ttg:"):  # ✅ Godkänn / 🔁 Dra ny vinnare i TikTok-giveawayen
                self.giveaway_decision(query, data, store)
                return
            if data.startswith(("m:", "b:", "k:")):  # knapparna i den privata menyn
                self.menu_button(query, msg, chat, data, store)
                return
            if data.startswith("watch:"):  # 📦 Allt / 🎯 Bara bra fynd under en egen bevakning
                self.watch_mode(query, data, store)
                return
            if chat in allowed and chat.startswith("-"):
                store.remember_member(chat, query.get("from"))
            if data.startswith("claim:") and chat in allowed:
                self.claim(query, msg, chat, store)
                return
            m = re.fullmatch(r"(legit|sell):(\d+)", data)
            item_id = int(m.group(2)) if m else None
            private = (msg.get("chat") or {}).get("type") == "private"
            ok = item_id and (chat in allowed or (private and self.is_member(store, (query.get("from") or {}).get("id"))))
            if ok and m.group(1) == "sell":
                self.sell_text(item_id, query, chat, store, private)
                return
            self.answer(query, "Kollar annonsen …" if ok else "")
            if ok:
                self.check(item_id, chat, msg.get("message_id"), (query.get("from") or {}).get("id"), _thread_of(msg))
            return
        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        text = str(msg.get("text") or "").strip()
        parts = text.split(maxsplit=1)
        command, _, addressee = (parts[0].lower().partition("@") if text.startswith("/") else ("", "", ""))
        chat = str((msg.get("chat") or {}).get("id", ""))
        if chat in allowed and chat.startswith("-"):  # vilka som finns i gruppen, för /alla
            store.remember_member(chat, msg.get("from"))
            for joined in msg.get("new_chat_members") or []:
                store.remember_member(chat, joined)
                if isinstance(joined, dict) and (store.join_request(joined.get("id")) or ("", "", ""))[2] == "väntar":
                    store.set_join_status(joined.get("id"), chat, "insläppt")  # släppt in direkt i Telegram
                elif isinstance(joined, dict):
                    self.joined_without_request(joined, msg.get("from") or {}, store)
            if isinstance(left := msg.get("left_chat_member"), dict):
                store.forget_member(chat, left.get("id"))
        if addressee and self.username and addressee != self.username.lower():
            return  # kommandot gäller en annan bot i gruppen
        if command == "/help" and not addressee:
            return  # vanligt kommando för andra botar – svara bara på /help@dennabot
        private = (msg.get("chat") or {}).get("type") == "private"
        user_id = (msg.get("from") or {}).get("id")
        self._owner_id = self.owner(store)
        if private:
            self.menu_state(chat, store, command)
        if private and command and command != "/start" and isinstance(user_id, int):
            store.set_setting(f"flow:{user_id}", "")  # ett kommando avbryter det som knapparna väntade på
        if private and command in ("/lank", "/länk", "/betalinfo", "/tiktok") and str(user_id) == self.owner(store):
            self.owner_command(command, parts[1] if len(parts) > 1 else "", chat, store)
            return
        if command in ("/aterkalla", "/återkalla") and str(user_id) == self.owner(store) \
                and (private or chat not in allowed):  # inte i fyndgruppen
            name = parts[1].strip() if len(parts) > 1 else ""
            self.send_html(chat, "\n".join(self.revoke_purchase(name, store)) if name else
                           "Skriv namnet på köparen från Discord, t.ex. <code>/aterkalla Molscho</code>")
            return
        if command in ("/nylank", "/nylänk") and str(user_id) == self.owner(store) \
                and (private or chat not in allowed):  # inte i fyndgruppen
            name = parts[1].strip() if len(parts) > 1 else ""
            self.send_html(chat, "\n".join(self.resend_purchase(name, store)) if name else
                           "Skriv namnet på köparen från Discord, t.ex. <code>/nylank Molscho</code>")
            return
        if command in ("/ansokningar", "/ansökningar") and str(user_id) == self.owner(store) \
                and (private or chat not in allowed):  # inte i fyndgruppen – där ser alla medlemmar
            self.applications_command(chat, private, store, parts[1] if len(parts) > 1 else "")
            return
        if private and command in ("/aterstall", "/återställ") and str(user_id) == self.owner(store):
            store.set_setting("restore:requested", "1")
            self.send_html(chat, "<b>♻️ Återställning beställd</b>\nInom ungefär 10 minuter lägger jag upp osålda "
                                 "fynd från de senaste 48 timmarna igen och skriver infotexterna i flikarna på nytt.")
            return
        if private and self.applicant_message(msg, chat, user_id, store):
            return
        if private and self.trial_payment(msg, chat, user_id, store):
            return
        if private and isinstance(user_id, int) and GIFT_CODE.search(text):
            if self.is_member(store, user_id):
                self.send_html(chat, "🎉 Du är redan medlem – ge koden till en vän! Den fungerar för den som ansöker "
                                     "till gruppen och skriver koden till mig.")
            else:
                group = self.group_chat(store)
                link = store.get_setting(f"join:link:{group}") if group else ""
                self.send_html(chat, "🎁 För att använda koden: ansök först via länken"
                               + (f" {escape(link, quote=False)}" if link else "") + " och skriv sedan koden här.")
            return
        if private and command in ("/prenumeration", "/avsluta"):
            self.subscription_command(chat, user_id, store)
            return
        if private and command == "/discord":
            if self.is_member(store, user_id):
                code = store.discord_link_code(user_id)
                self.send_html(chat, "\n".join([
                    "<b>💎 Koppla Discord</b>",
                    f"Din kod: <code>{code}</code>",
                    "Klistra in koden i kanalen <b>#verifiera</b> i vår Discord, så får du rollen 💎 VIP och "
                    "tillgång till #vip-snack. Koden fungerar för ett Discord-konto."]))
            else:
                self.members_only(chat, user_id, store)
            return
        if command in ("/alla", "/everyone", "/all") and chat in allowed and chat.startswith("-"):
            self.tag_everyone(msg, chat, store, parts[1] if len(parts) > 1 else "")
            return
        command = {"/sålt": "/sald", "/salt": "/sald", "/sålde": "/sald", "/följ": "/folj", "/följer": "/foljer",
                   "/avfölj": "/avfolj", "/bokföring": "/bokforing", "/bok": "/bokforing"}.get(command, command)
        if private and not command and self.menu_text(text, msg, chat, user_id, store):
            return
        known = ("/legit", "/hjalp", "/help", "/meny", "/bevaka", "/bevakningar", "/sluta", "/start",
                 "/pris", "/sald", "/topplista", "/folj", "/foljer", "/avfolj", "/bokforing")
        if not private and chat in allowed and self.in_deal_topic(msg, chat, store) and command not in ("/legit", "/sald"):
            # Fynd-flikarna är bara för fynd (svar på ett fynd med /legit eller /sald hör hemma där).
            if not self.remove_from_deal_topic(msg, chat, store, is_command=command in known):
                return
            msg = {k: v for k, v in msg.items() if k not in ("message_thread_id", "is_topic_message")}  # svara i General
        if not command and not private and chat in allowed and self.in_price_topic(msg, chat, store):
            now = time.monotonic()
            if now - self.last_command.get(user_id, -1e9) >= 3:  # skydd mot spam
                self.last_command[user_id] = now
                self.price_check(text, chat, msg.get("message_id"), user_id, _thread_of(msg))
            return
        if command not in known:
            return
        if command == "/start" and (not private or (chat in allowed and len(parts) < 2)):
            return  # ägarens /start sköts av discover_telegram_chat
        if chat not in allowed and not (private and self.is_member(store, user_id)):
            # Bara medlemmar får använda boten. Undantag: den som lämnat gruppen får städa bort sina gamla
            # bevakningar och följningar (/bevakningar, /sluta, /foljer, /avfolj).
            own_only = private and command in ("/bevakningar", "/sluta", "/foljer", "/avfolj")
            if not (own_only and store.has_own_data(user_id)):
                if private:
                    self.members_only(chat, user_id, store)
                return
        thread = _thread_of(msg)
        if not private and command in ("/bevaka", "/bevakningar", "/sluta", "/folj", "/foljer", "/avfolj", "/bokforing"):
            now = time.monotonic()
            if now - self.last_command.get(user_id, -1e9) < 3:
                return
            self.last_command[user_id] = now
            book = command == "/bokforing"
            start = f"https://t.me/{self.username}?start={'bokforing' if book else 'bevaka'}" if self.username else None
            self.reply(chat, msg.get("message_id"), Message("📒 Din bokföring är privat" if book else "🔔 Bevakningar skrivs privat", [
                f"Skriv {command} privat till {'@' + self.username if self.username else 'boten'} i stället – "
                + ("där är det bara du som ser siffrorna." if book else "då får du fynden där och gruppen hålls ren.")], "",
                buttons=[[{"text": "Öppna boten", "url": start}]] if start else []), thread)
            return
        if command in ("/bevaka", "/bevakningar", "/sluta", "/start"):
            now = time.monotonic()
            if now - self.last_command.get(user_id, -1e9) < 3:
                return  # samma person skickade nyss ett kommando – skydd mot spam i gruppen
            self.last_command[user_id] = now
            self.watch_command(command, parts[1] if len(parts) > 1 else "", msg, chat, store, thread, private)
            return
        if command in ("/folj", "/foljer", "/avfolj"):
            now = time.monotonic()
            if now - self.last_command.get(user_id, -1e9) < 3:
                return
            self.last_command[user_id] = now
            self.follow_command(command, parts[1] if len(parts) > 1 else "", msg, chat, store, thread, private)
            return
        if command in ("/pris", "/sald", "/topplista"):
            now = time.monotonic()
            if now - self.last_command.get(user_id, -1e9) < 3:
                return
            self.last_command[user_id] = now
            arg = parts[1] if len(parts) > 1 else ""
            if command == "/pris":
                self.price_check(arg, chat, msg.get("message_id"), user_id, thread)
            elif command == "/sald":
                self.report_sale(arg, msg, chat, store, thread)
            else:
                self.reply(chat, msg.get("message_id"), leaderboard_message(store, self.cfg), thread)
            return
        if command == "/bokforing":
            self.book_open(user_id, chat, store)
            return
        if command != "/legit":  # /hjalp
            self.send_html(chat, commands_help(private, str(self.cfg.get("commands_topic") or "")),
                           None if private else menu_links(self.username, "meny", "bevaka"), thread=thread,
                           reply_to=msg.get("message_id"), menu=private)
            return
        item_id = item_id_in(parts[1] if len(parts) > 1 else "") or item_id_in(msg.get("reply_to_message"))
        if not item_id:
            self.reply(chat, msg.get("message_id"), legit_help(), thread)
            return
        self.check(item_id, chat, msg.get("message_id"), (msg.get("from") or {}).get("id"), thread)

    # ---- Ansökningar: länken -> skärmdump på betalningen -> ägaren släpper in ----

    def tg(self, method: str, payload: dict):
        """Anropar Telegram. Kastar NotifyError (med Telegrams förklaring) eller OSError."""
        res = http_post_json(f"https://api.telegram.org/bot{self.token}/{method}", payload)
        return res.get("result") if isinstance(res, dict) else res

    def send_html(self, chat, text: str, buttons: list | None = None, thread: int | None = None, reply_to=None,
                  menu: bool = False) -> bool:
        payload: dict = {"chat_id": chat, "text": text[:4096], "parse_mode": "HTML",
                         "link_preview_options": {"is_disabled": True}}
        if thread:
            payload["message_thread_id"] = thread
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        elif menu and str(chat) not in self._menu_closed:
            payload["reply_markup"] = menu_keyboard(bool(self._owner_id) and str(chat) == self._owner_id)
        try:
            self.tg("sendMessage", payload)
            return True
        except (NotifyError, OSError):
            return False

    def join_buttons(self, user_id: int) -> list:
        if not self.cfg.get("trial_days"):
            return [[{"text": "✅ Släpp in", "callback_data": f"join:ok:{user_id}"},
                     {"text": "❌ Neka", "callback_data": f"join:no:{user_id}"}]]
        return [[{"text": "✅ Medlemskap", "callback_data": f"join:ok:{user_id}"},
                 {"text": "🧪 Provvecka", "callback_data": f"join:trial:{user_id}"}],
                [{"text": "❌ Neka", "callback_data": f"join:no:{user_id}"}]]

    @staticmethod
    def mention(user_id, name: str, username: str = "") -> str:
        link = f'<a href="tg://user?id={user_id}">{escape(name, quote=False)}</a>'
        return link + (f" (@{escape(username, quote=False)})" if username else "")

    def pay_steps(self, store: "Store") -> list[str]:
        pay = pay_text(self.cfg, (store.get_setting("join:payinfo") or "").strip())
        first = f"1. Betala: {escape(pay, quote=False)}" if pay else "1. Betala enligt instruktionerna du fått från ägaren."
        steps = [first, "2. Skicka en <b>skärmdump på betalningen</b> här i chatten.",
                 "När betalningen är kollad släpps du in direkt och får ett meddelande här."]
        if days := self.cfg.get("trial_days"):
            steps.append(f"🧪 Vill du testa först? <b>Provvecka: {money(float(self.cfg.get('trial_price') or 49))} kr "
                         f"för {days} dagar</b> – skriv \"provvecka\" med skärmdumpen.")
        steps.append("🎟️ Har du en rabattkod (VIP50-…)? Skriv den här först, så betalar du halva priset.")
        return steps

    def applications_chat(self, store: "Store") -> str:
        """Dit ansökningarna skickas: chatten där ägaren skrev /ansokningar, annars ägarens privata chatt."""
        return store.get_setting("join:admin_chat") or self.owner(store)

    def to_applications(self, store: "Store", method: str, payload: dict) -> bool:
        """Skickar till ansökningschatten – går det inte (t.ex. boten borttagen därifrån) till ägaren privat."""
        targets = [c for c in dict.fromkeys([self.applications_chat(store), self.owner(store)]) if c]
        for target in targets:
            try:
                self.tg(method, {**payload, "chat_id": target})
                return True
            except (NotifyError, OSError) as e:
                if target == store.get_setting("join:admin_chat"):
                    log.warning("Ansökan: kunde inte skriva i ansökningschatten (%s) – skickar till ägaren privat",
                                getattr(e, "status", type(e).__name__))
        return False

    def applications_command(self, chat: str, private: bool, store: "Store", arg: str = "") -> None:
        """/ansokningar: i en grupp gör det gruppen till ansökningschatt; överallt visas väntande ansökningar.
        /ansokningar alla: de senaste 30 ansökningarna med status."""
        if fold(arg.strip()) in ("alla", "all", "historik", "gamla"):
            self.application_history(chat, store)
            return
        if not private and store.get_setting("join:admin_chat") != chat:
            store.set_setting("join:admin_chat", chat)
            self.send_html(chat, "<b>📥 Ansökningschatt</b>\nNya ansökningar och skärmdumpar på betalningar kommer hit "
                                 "från och med nu – med knapparna ✅ Släpp in och ❌ Neka. Fynd och bevakningar kommer "
                                 "inte hit. Skriv /ansokningar här när du vill se alla som väntar.")
        pending = store.pending_join_requests()
        if not pending:
            self.send_html(chat, "📥 Inga ansökningar väntar just nu.\nGamla ansökningar: /ansokningar alla")
            return
        lines = [f"<b>📥 {len(pending)} {'ansökan väntar' if len(pending) == 1 else 'ansökningar väntar'}</b>"]
        buttons = []
        for user_id, name, ts in pending[:20]:
            when = datetime.fromtimestamp(ts, STOCKHOLM).strftime("%d/%m %H:%M")
            lines.append(f"• {self.mention(user_id, name)} – {when}")
            buttons += [[{**b, "text": f"{b['text']} – {name[:16]}"} for b in row] if n == 0 else row
                        for n, row in enumerate(self.join_buttons(user_id))]
        lines += ["", "Gamla ansökningar: /ansokningar alla"]
        self.send_html(chat, "\n".join(lines), buttons)

    JOIN_ICONS = {"väntar": "⏳", "insläppt": "✅", "nekad": "❌", "borta": "👻"}

    def application_history(self, chat: str, store: "Store") -> None:
        rows = store.recent_join_requests(30)
        if not rows:
            self.send_html(chat, "📥 Inga ansökningar än.")
            return
        counts = store.join_request_counts()
        total = sum(counts.values())
        lines = [f"<b>📜 Ansökningar – de senaste {len(rows)} av {total}</b>",
                 " · ".join(f"{self.JOIN_ICONS.get(k, '•')} {k} {n}" for k, n in sorted(counts.items(), key=lambda kv: -kv[1])),
                 ""]
        for user_id, name, ts, status in rows:
            when = datetime.fromtimestamp(ts, STOCKHOLM).strftime("%d/%m %H:%M")
            discount = " 🎟️ halva priset" if store.get_setting(f"join:discount:{user_id}") else ""
            plan = ""
            if (membership := store.membership(user_id)) and status == "insläppt":
                plan = {"provvecka": f" · 🧪 provvecka till {datetime.fromtimestamp(membership[2] or 0, STOCKHOLM):%-d/%-m}",
                        "vinst": f" · 🎁 vinst till {datetime.fromtimestamp(membership[2] or 0, STOCKHOLM):%-d/%-m}",
                        "slut": " · ⏹ tidsgränsen slut", "medlem": " · ⬆️ medlem"}.get(membership[1], "")
            lines.append(f"{self.JOIN_ICONS.get(status, '•')} {when} – {self.mention(user_id, name)} ({status}){discount}{plan}")
        lines += ["", "⏳ väntar · ✅ insläppt · ❌ nekad · 👻 drog tillbaka ansökan", "Väntande med knappar: /ansokningar"]
        self.send_html(chat, "\n".join(lines)[:4096])

    def joined_without_request(self, joined: dict, adder: dict, store: "Store") -> bool:
        """Någon kom in i gruppen utan att ägaren godkänt en ansökan (t.ex. via en direktlänk): säg till ägaren."""
        owner, user_id = self.owner(store), joined.get("id")
        if not self.cfg.get("join_requests", True) or not owner or joined.get("is_bot") \
                or owner in (str(user_id), str(adder.get("id"))):
            return False
        if (store.join_request(user_id) or ("", "", ""))[2] == "insläppt" or store.membership(user_id):
            return False
        name = escape(str(joined.get("first_name") or "Någon")[:60], quote=False)
        how = "gick med via en direktlänk" if adder.get("id") in (None, user_id) else "lades till av en annan medlem"
        try:
            self.send_html(owner, f"<b>🔔 Ny medlem utan ansökan</b>\n{name} {how}.\n\n"
                                  "Har du nyss godkänt ett köp i Discord är det troligen den personen. Annars: öppna gruppen › "
                                  "Inbjudningslänkar och återkalla länken som använts.")
        except (NotifyError, OSError) as e:
            log.warning("Kunde inte säga till ägaren om en ny medlem (%s)", getattr(e, "status", type(e).__name__))
            return False
        return True

    def join_request(self, req: dict, store: "Store") -> None:
        """Någon har ansökt via länken: be om skärmdump på betalningen och säg till ägaren."""
        chat = str((req.get("chat") or {}).get("id", ""))
        user = req.get("from") or {}
        user_id = user.get("id")
        if not self.cfg.get("join_requests", True) or chat != self.group_chat(store) or not isinstance(user_id, int) \
                or user.get("is_bot"):
            return
        if self.stripe_join(req, store):
            return
        name = str(user.get("first_name") or user.get("username") or "Någon")[:30]
        store.add_join_request(user_id, chat, name)
        title = escape(str((req.get("chat") or {}).get("title") or "gruppen"), quote=False)
        # Telegram låter boten skriva till den som ansöker (via user_chat_id) en kort stund efter ansökan.
        reached = self.send_html(req.get("user_chat_id") or user_id, "\n".join(
            [f"<b>👋 Tack för din ansökan till {title}!</b>", "", "Så här går du med:"] + self.pay_steps(store)
            + self.card_line(store, user_id)))
        log.info("Ny ansökan till gruppen%s", "" if reached else " (kunde inte skriva till personen)")
        if self.owner(store):
            lines = ["<b>🆕 Ny ansökan</b>", self.mention(user_id, name, str(user.get("username") or ""))]
            lines.append("Jag har bett hen skicka en skärmdump på betalningen – den kommer hit." if reached else
                         "⚠️ Jag kunde inte skriva till hen – skriv själv och be om betalning.")
            if store.had_trial(user_id):
                lines.append("🧪 Har haft provvecka förut – bara fullt medlemskap nu.")
            self.to_applications(store, "sendMessage", {
                "text": "\n".join(lines), "parse_mode": "HTML", "link_preview_options": {"is_disabled": True},
                "reply_markup": {"inline_keyboard": self.join_buttons(user_id)}})

    def applicant_message(self, msg: dict, chat: str, user_id, store: "Store") -> bool:
        """Privat meddelande från någon som väntar på att släppas in. True = hanterat här."""
        row = store.join_request(user_id) if isinstance(user_id, int) else None
        if not row or row[2] != "väntar" or str(user_id) == self.owner(store):
            return False
        group, name, _ = row
        if self.is_member(store, user_id):
            store.set_join_status(user_id, group, "insläppt")  # redan med (insläppt på annat sätt)
            return False
        now = time.monotonic()
        if now - self.last_command.get(user_id, -1e9) < 3:
            return True  # spamskydd
        self.last_command[user_id] = now
        image = "photo" in msg or str((msg.get("document") or {}).get("mime_type") or "").startswith(("image/", "application/pdf"))
        if not image:
            gift = GIFT_CODE.search(str(msg.get("text") or msg.get("caption") or ""))
            if gift and store.redeem_giveaway_code(gift.group(0), user_id):
                self.redeem_prize(chat, user_id, group, name, gift.group(0).upper(), store, msg.get("from") or {})
                return True
            if gift:
                self.send_html(chat, "Den giveaway-koden finns inte eller är redan använd av någon annan.")
                return True
            said = str(msg.get("text") or msg.get("caption") or "")
            code = REFERRAL_CODE.search(said)
            if code and store.redeem_referral_code(code.group(0), user_id):
                store.set_setting(f"join:discount:{user_id}", code.group(0).upper())
                self.send_html(chat, "\n".join(["<b>🎟️ Rabattkoden gäller!</b>",
                                                f"Du betalar <b>halva priset</b> för VIP: <b>{reduced_price(self.cfg)} kr</b>. "
                                                "Betala och skicka en skärmdump på betalningen här."]
                                               + self.card_line(store, user_id, True)))
            elif store.get_setting(f"join:discount:{user_id}") and (code or CODE_ATTEMPT.search(said)):
                self.send_html(chat, "🎟️ Din rabattkod är redan registrerad – betala halva priset och skicka en "
                                     "skärmdump här.")
            elif code or CODE_ATTEMPT.search(said):
                store.set_setting(f"join:badcode:{user_id}", "1")
                self.send_html(chat, bad_code_text(self.cfg))
            else:
                self.send_html(chat, "\n".join(["<b>📸 Skärmdump på betalningen</b>"] + self.pay_steps(store)
                                                + self.card_line(store, user_id,
                                                                 bool(store.get_setting(f"join:discount:{user_id}")))))
            return True
        owner = self.owner(store)
        user = msg.get("from") or {}
        said = str(msg.get("caption") or "")
        if (code := REFERRAL_CODE.search(said)) and store.redeem_referral_code(code.group(0), user_id):
            store.set_setting(f"join:discount:{user_id}", code.group(0).upper())  # koden skrevs på skärmdumpen
        discount = store.get_setting(f"join:discount:{user_id}")
        tried = not discount and bool(store.get_setting(f"join:badcode:{user_id}") or code or CODE_ATTEMPT.search(said))
        wants_trial = bool(re.search(r"prov", said, re.I))
        caption = "\n".join([f"<b>💸 Betalning från</b> {self.mention(user_id, name, str(user.get('username') or ''))}"]
                            + expected_payment(self.cfg, discount, tried)
                            + (["🧪 Vill ha <b>provvecka</b>"] if wants_trial else [])
                            + (["⚠️ Har haft provvecka förut"] if store.had_trial(user_id) else [])
                            + ([f"💬 {escape(said[:200], quote=False)}"] if said and not wants_trial else [])
                            + ["Släpp in?"])
        if not owner or not self.to_applications(store, "copyMessage", {
                "from_chat_id": chat, "message_id": msg.get("message_id"), "caption": caption, "parse_mode": "HTML",
                "reply_markup": {"inline_keyboard": self.join_buttons(user_id)}}):
            log.warning("Ansökan: kunde inte skicka skärmdumpen till ägaren")
            self.send_html(chat, "Något gick fel när skärmdumpen skulle skickas – försök igen om en stund.")
            return True
        self.send_html(chat, "<b>✅ Tack!</b>\nSkärmdumpen är skickad. Du får ett meddelande här när du är insläppt."
                       + ("\n\n" + bad_code_text(self.cfg) if tried and (code or CODE_ATTEMPT.search(said)) else ""))
        return True

    def redeem_prize(self, chat: str, user_id: int, group: str, name: str, code: str, store: "Store",
                     user: dict) -> None:
        """Giltig giveaway-kod i ansökan: släpp in direkt, utan betalning, och säg till ägaren."""
        who = self.mention(user_id, name, str(user.get("username") or ""))
        try:
            self.tg("approveChatJoinRequest", {"chat_id": group, "user_id": user_id})
        except (NotifyError, OSError) as e:
            if "USER_ALREADY_PARTICIPANT" not in str(getattr(e, "description", "")):
                log.warning("Giveaway: kunde inte släppa in vinnaren automatiskt (%s)", getattr(e, "status", type(e).__name__))
                self.send_html(chat, "<b>🎁 Koden gäller!</b>\nJag kunde inte släppa in dig automatiskt – ägaren har fått "
                                     "besked och släpper in dig.")
                self.to_applications(store, "sendMessage", {
                    "text": f"<b>🎁 Giveaway-vinst</b>\n{who} har en giltig kod ({code}) men kunde inte släppas in "
                            "automatiskt. Släpp in?", "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": self.join_buttons(user_id)}})
                return
        store.set_join_status(user_id, group, "insläppt")
        days = self.cfg.get("giveaway_days")
        expires = store.set_membership(user_id, group, "vinst" if days else "medlem", days or None)
        until = datetime.fromtimestamp(expires, STOCKHOLM).strftime("%-d/%-m") if expires else ""
        self.send_html(chat, "\n".join([
            "<b>🎉 Grattis – du är insläppt!</b>",
            (f"Ditt vunna medlemskap gäller till <b>{until}</b>. " if until else "")
            + "Fynden kommer i flikarna – läs gärna fliken Start här först."]
            + (["Vill du fortsätta efter det: betala för medlemskap och skicka skärmdumpen här."] if until else [])), menu=True)
        self.to_applications(store, "sendMessage", {
            "text": f"<b>🎁 Giveaway-vinst inlöst</b>\n{who} använde koden {code} och släpptes in automatiskt"
                    + (f" (till {until})." if until else "."), "parse_mode": "HTML"})
        log.info("Giveaway: en vinnare löste in sin kod och släpptes in")

    def trial_payment(self, msg: dict, chat: str, user_id, store: "Store") -> bool:
        """Skärmdump från någon som har provvecka: skickas till ägaren för uppgradering till medlemskap."""
        membership = store.membership(user_id) if isinstance(user_id, int) else None
        image = "photo" in msg or str((msg.get("document") or {}).get("mime_type") or "").startswith(("image/", "application/pdf"))
        if not membership or membership[1] not in ("provvecka", "vinst") or not image:
            return False
        user = msg.get("from") or {}
        name = str(user.get("first_name") or user.get("username") or "Någon")[:30]
        after = "sin giveaway-vinst" if membership[1] == "vinst" else "provveckan"
        caption = "\n".join([f"<b>⬆️ Vill bli medlem efter {after}</b>",
                             self.mention(user_id, name, str(user.get("username") or "")), "Uppgradera?"])
        ok = self.to_applications(store, "copyMessage", {
            "from_chat_id": chat, "message_id": msg.get("message_id"), "caption": caption, "parse_mode": "HTML",
            "reply_markup": {"inline_keyboard": [[{"text": "⬆️ Gör till medlem", "callback_data": f"join:upgrade:{user_id}"},
                                                  {"text": "❌ Neka", "callback_data": f"join:keep:{user_id}"}]]}})
        self.send_html(chat, "<b>✅ Tack!</b>\nSkärmdumpen är skickad – du får ett meddelande här när du är medlem."
                       if ok else "Något gick fel när skärmdumpen skulle skickas – försök igen om en stund.")
        return True

    def upgrade_decision(self, query: dict, action: str, user_id: int, store: "Store") -> None:
        membership = store.membership(user_id)
        if not membership:
            self.answer(query, "Hittar inget medlemskap.")
            return
        group, plan, _ = membership
        if action == "upgrade" and plan in ("provvecka", "vinst", "slut"):
            store.set_membership(user_id, group, "medlem")
            if plan == "slut":  # provveckan hann gå ut: släpp in igen
                try:
                    self.tg("unbanChatMember", {"chat_id": group, "user_id": user_id, "only_if_banned": True})
                except (NotifyError, OSError):
                    pass
            self.send_html(user_id, "<b>✅ Nu är du medlem!</b>\nTack – ditt medlemskap är uppgraderat och går inte ut.")
            label = "⬆️ Uppgraderad till medlem"
        elif action == "keep":
            self.send_html(user_id, "<b>Betalningen godkändes inte.</b>\nHör av dig till ägaren om du tror att det är fel.")
            label = "❌ Nekad – medlemskapet gäller som förut"
        else:
            label = "Redan medlem"
        self.answer(query, label)
        msg = query.get("message") or {}
        try:
            self.tg("editMessageReplyMarkup", {"chat_id": (msg.get("chat") or {}).get("id"), "message_id": msg.get("message_id"),
                                               "reply_markup": {"inline_keyboard": [[{"text": label, "callback_data": "join:klar"}]]}})
        except (NotifyError, OSError):
            pass

    def join_decision(self, query: dict, data: str, store: "Store") -> None:
        """Ägaren tryckte ✅ Släpp in eller ❌ Neka."""
        upgrade = re.fullmatch(r"join:(upgrade|keep):(\d+)", data)
        if upgrade:
            if str((query.get("from") or {}).get("id")) != self.owner(store):
                self.answer(query, "Bara ägaren kan göra det.")
                return
            self.upgrade_decision(query, upgrade.group(1), int(upgrade.group(2)), store)
            return
        m = re.fullmatch(r"join:(ok|no|trial):(\d+)", data)
        if not m:
            self.answer(query, "")
            return
        if str((query.get("from") or {}).get("id")) != self.owner(store):
            self.answer(query, "Bara ägaren kan släppa in.")
            return
        user_id, approve, trial = int(m.group(2)), m.group(1) in ("ok", "trial"), m.group(1) == "trial"
        row = store.join_request(user_id)
        if not row:
            self.answer(query, "Hittar inte ansökan.")
            return
        group, name, status = row
        if status == "väntar":
            try:
                self.tg("approveChatJoinRequest" if approve else "declineChatJoinRequest",
                        {"chat_id": group, "user_id": user_id})
                status = "insläppt" if approve else "nekad"
            except NotifyError as e:
                why = e.description or ""
                if "USER_ALREADY_PARTICIPANT" in why:
                    status = "insläppt"
                elif "HIDE_REQUESTER_MISSING" in why:
                    status = "borta"  # ansökan är återkallad eller redan hanterad i Telegram
                else:
                    self.answer(query, "Telegram sa nej – boten behöver rätten 'Bjuda in användare' i gruppen.")
                    return
            except OSError:
                self.answer(query, "Kunde inte nå Telegram – försök igen.")
                return
            store.set_join_status(user_id, group, status)
            days = self.cfg.get("trial_days") if trial else None
            if status == "insläppt":
                expires = store.set_membership(user_id, group, "provvecka" if days else "medlem", days or None)
            if status == "insläppt" and days:
                until = datetime.fromtimestamp(expires, STOCKHOLM).strftime("%-d/%-m kl. %H:%M")
                self.send_html(user_id, "\n".join([
                    "<b>✅ Välkommen till din provvecka!</b>",
                    f"Du är med i gruppen till <b>{until}</b> – fynden kommer i flikarna. Läs gärna fliken Start här först.",
                    "Vill du fortsätta efter det: betala för medlemskap och skicka skärmdumpen här, så förlänger jag."]), menu=True)
            elif status in ("insläppt", "nekad"):
                self.send_html(user_id, "<b>✅ Välkommen!</b>\nDu är nu med i gruppen – fynden kommer i flikarna. "
                               "Läs gärna fliken Start här först.\n\nKnapparna till boten finns här under – börja med 🔔 Ny bevakning."
                               if status == "insläppt" else
                               "<b>Din ansökan godkändes inte.</b>\nHör av dig till ägaren om du tror att det är fel.",
                               menu=status == "insläppt")
            if status == "insläppt" and days:
                status = "insläppt (provvecka)"
        label = {"insläppt": f"✅ {name} är insläppt", "insläppt (provvecka)": f"🧪 {name} har provvecka",
                 "nekad": f"❌ {name} är nekad", "borta": f"Ansökan från {name} finns inte längre"}.get(status, status)
        self.answer(query, label)
        msg = query.get("message") or {}
        try:  # byt knapparna mot hur det gick, så att samma ansökan inte hanteras två gånger
            self.tg("editMessageReplyMarkup", {"chat_id": (msg.get("chat") or {}).get("id"),
                                               "message_id": msg.get("message_id"), "reply_markup": {
                                                   "inline_keyboard": [[{"text": label, "callback_data": "join:klar"}]]}})
        except (NotifyError, OSError):
            pass

    def revoke_purchase(self, name: str, store: "Store") -> list[str]:
        """Återkallar inbjudan till gruppen för ett VIP-köp från Discord (namnet räcker delvis). Köparen får veta
        det i köptråden och kan betala resten och skicka en ny skärmdump där."""
        query, lines = fold(name), []
        group = self.group_chat(store)
        for key, raw in store.settings_starting_with("dpay:user:"):
            try:
                state = json.loads(raw or "{}")
            except ValueError:
                continue
            who = str(state.get("name") or "")
            if not query or query not in fold(who):
                continue
            link, revoked = state.get("link"), False
            if link and group:
                try:
                    self.tg("revokeChatInviteLink", {"chat_id": group, "invite_link": link})
                    revoked = True
                except (NotifyError, OSError) as e:
                    log.warning("Kunde inte återkalla inbjudan (%s)", getattr(e, "status", type(e).__name__))
            now = int(time.time())  # since: tråden läses igen, även om köpet är äldre än PURCHASE_DAYS
            store.update_json(key, status="betalar", notify=True, revoked=True, link=None, had_link=bool(link),
                              last_revoked=now, since=now)
            log.info("Discord-köp: återkallade en inbjudan")
            lines.append(f"🚫 <b>{escape(who, quote=False)}</b>: " + (
                "inbjudan är återkallad – länken fungerar inte längre." if revoked else
                "hade ingen inbjudan än – köpet är stoppat." if not link else
                "kunde <b>inte</b> återkalla länken (boten behöver rätten Bjuda in användare)."))
        if not lines:
            return [f"Hittade inget köp från Discord med namnet <b>{escape(name, quote=False)}</b>."]
        return lines + ["", "Köparen får veta det i köptråden och kan betala resten och skicka en ny skärmdump där. "
                            "Har hen redan gått med i gruppen: ta bort hen i Telegram (gruppens medlemmar › Ta bort)."]

    def resend_purchase(self, name: str, store: "Store") -> list[str]:
        """Ny inbjudan till gruppen för ett VIP-köp från Discord: den gamla länken återkallas, en ny som fungerar
        en gång skapas och köparen får den i köptråden."""
        query, lines = fold(name), []
        group = self.group_chat(store)
        for key, raw in store.settings_starting_with("dpay:user:"):
            try:
                state = json.loads(raw or "{}")
            except ValueError:
                continue
            who = str(state.get("name") or "")
            if not query or query not in fold(who):
                continue
            old = state.get("link")
            if old and group:
                try:
                    self.tg("revokeChatInviteLink", {"chat_id": group, "invite_link": old})
                except (NotifyError, OSError):
                    pass  # redan återkallad eller använd
            try:
                link = (self.tg("createChatInviteLink", {"chat_id": group, "name": "Discord-VIP", "member_limit": 1,
                                                         "expire_date": int(time.time()) + 7 * 86400}) or {}).get("invite_link") \
                    if group else None
            except (NotifyError, OSError):
                link = None
            if not link:
                lines.append(f"⚠️ <b>{escape(who, quote=False)}</b>: kunde <b>inte</b> skapa en ny inbjudan "
                             "(boten behöver rätten Bjuda in användare).")
                continue
            store.update_json(key, status="godkänd", link=link, notify=True, revoked=False, resent=int(time.time()))
            log.info("Discord-köp: skickade en ny inbjudan")
            lines.append(f"🔗 <b>{escape(who, quote=False)}</b>: ny inbjudan skapad (fungerar en gång, i 7 dagar) – "
                         "den skickas i köptråden i Discord inom någon minut. Den gamla länken fungerar inte längre.")
        return lines or [f"Hittade inget köp från Discord med namnet <b>{escape(name, quote=False)}</b>."]

    def resend_from_config(self, store: "Store") -> None:
        """Engångsåtgärd: köpare i resend_invites i config.yaml får en ny inbjudan (en gång per namn)."""
        for name in self.cfg.get("resend_invites") or []:
            done = f"resend:done:{fold(str(name))}"
            if store.get_setting(done):
                continue
            lines = self.resend_purchase(str(name), store)
            store.set_setting(done, str(int(time.time())))
            if self.owner(store):
                self.to_applications(store, "sendMessage", {"text": "\n".join(lines), "parse_mode": "HTML"})

    def revoke_from_config(self, store: "Store") -> None:
        """Engångsåtgärd: köpare i revoke_invites i config.yaml får sin inbjudan återkallad (en gång per namn)."""
        for name in self.cfg.get("revoke_invites") or []:
            done = f"revoke:done:{fold(str(name))}"
            if store.get_setting(done):
                continue
            lines = self.revoke_purchase(str(name), store)
            store.set_setting(done, str(int(time.time())))
            if self.owner(store):
                self.to_applications(store, "sendMessage", {"text": "\n".join(lines), "parse_mode": "HTML"})

    def discord_pay_decision(self, query: dict, data: str, store: "Store") -> None:
        """Ägaren godkände eller nekade en VIP-betalning från #köp-vip i Discord. Godkänd: en inbjudan till
        gruppen som fungerar en gång. Discord-lyssnaren skriver svaret i köparens tråd."""
        m = re.fullmatch(r"dpay:(ok|no):(\d+)", data)
        if not m:
            self.answer(query, "")
            return
        if str((query.get("from") or {}).get("id")) != self.owner(store):
            self.answer(query, "Bara ägaren kan godkänna.")
            return
        key = f"dpay:user:{m.group(2)}"
        state = json.loads(store.get_setting(key) or "{}")
        name = str(state.get("name") or "Köparen")
        if state.get("status") != "väntar":
            self.answer(query, "Redan hanterad.")
            return
        if m.group(1) == "ok":
            group = self.group_chat(store)
            try:
                link = (self.tg("createChatInviteLink", {"chat_id": group, "name": "Discord-VIP", "member_limit": 1,
                                                         "expire_date": int(time.time()) + 7 * 86400}) or {}).get("invite_link")
            except (NotifyError, OSError):
                link = None
            if not group or not link:
                self.answer(query, "Kunde inte skapa en inbjudan – boten behöver rätten 'Bjuda in användare'.")
                return
            store.update_json(key, status="godkänd", link=link, notify=True)
            label = f"✅ {name} godkänd – inbjudan skickas i Discord"
        else:
            store.update_json(key, status="nekad", notify=True)
            label = f"❌ {name} nekad"
        log.info("Discord-köp: %s", "godkänt" if m.group(1) == "ok" else "nekat")
        self.answer(query, label)
        msg = query.get("message") or {}
        try:
            self.tg("editMessageReplyMarkup", {"chat_id": (msg.get("chat") or {}).get("id"),
                                               "message_id": msg.get("message_id"), "reply_markup": {
                                                   "inline_keyboard": [[{"text": label, "callback_data": "dpay:klar"}]]}})
        except (NotifyError, OSError):
            pass

    def giveaway_decision(self, query: dict, data: str, store: "Store") -> None:
        """Ägaren har kollat vinnarens skärmdump. Bot.tiktok_giveaway delar ut koden eller drar en ny nästa körning."""
        m = re.fullmatch(r"ttg:(ok|no):(\d+)", data)
        if not m or str((query.get("from") or {}).get("id")) != self.owner(store):
            self.answer(query, "Bara ägaren kan godkänna." if m else "")
            return
        waiting = any(s.get("status") == "kollas" and s.get("winner") == m[2]
                      for k, v in store.settings_starting_with("ttg:2") for s in [json.loads(v)])
        if not waiting or store.get_setting("ttg:svar"):
            self.answer(query, "Redan hanterad.")
            return
        store.set_setting("ttg:svar", f"{m[1]}:{m[2]}")
        label = "✅ Godkänd – koden skickas inom en kvart" if m[1] == "ok" else "🔁 En ny vinnare dras inom en kvart"
        self.answer(query, label)
        msg = query.get("message") or {}
        try:
            self.tg("editMessageReplyMarkup", {"chat_id": (msg.get("chat") or {}).get("id"), "message_id": msg.get("message_id"),
                                               "reply_markup": {"inline_keyboard": [[{"text": label, "callback_data": "ttg:klar"}]]}})
        except (NotifyError, OSError):
            pass

    def owner_command(self, command: str, arg: str, chat: str, store: "Store") -> None:
        """/lank – ansökningslänken. /betalinfo text – vad den som ansöker ska betala och hur.
        /tiktok konto – vems videor statistiken i tiktok-video/ ska läsa."""
        if command == "/tiktok":
            name = re.sub(r"^(https?://)?(www\.|m\.)?tiktok\.com/", "", arg.strip(), flags=re.I)
            name = re.split(r"[/?\s]", name, maxsplit=1)[0].lstrip("@").lower()
            if name == "av":
                store.set_setting("tiktok:account", "")
                self.send_html(chat, "📊 Jag läser inte av ditt TikTok-konto längre. Videorna fortsätter komma.")
            elif re.fullmatch(r"[a-z0-9._]{2,24}", name):
                store.set_setting("tiktok:account", name)
                self.send_html(chat, f"<b>📊 TikTok: @{name}</b>\nNär nästa video görs läser jag av hur dina videor går, och på "
                                     "söndagskvällar skickar jag en rapport. Profilen måste vara öppen. Stoppa med /tiktok av")
            else:
                current = store.get_setting("tiktok:account")
                self.send_html(chat, (f"<b>📊 TikTok: @{current}</b>\nByt konto med" if current else
                                      "<b>📊 TikTok-statistik</b>\nSkriv ditt kontonamn så här:")
                               + " <code>/tiktok ditt-kontonamn</code>")
            return
        if command == "/betalinfo":
            arg = arg.strip()[:500]
            if arg:
                store.set_setting("join:payinfo", arg)
            current = store.get_setting("join:payinfo") or ""
            if not current:
                self.send_html(chat, "<b>💳 Betalinfo</b>\nSkriv vad den som ansöker ska betala och hur, t.ex.\n"
                               "/betalinfo Swisha 99 kr till 070-123 45 67 och skriv ditt Telegram-namn")
                return
            self.send_html(chat, "\n".join(["<b>💳 Betalinfo sparad</b>" if arg else "<b>💳 Betalinfo</b>",
                                            "Så här ser det ut för den som ansöker:", ""] + self.pay_steps(store) +
                                           ["", "Ändra med /betalinfo och ny text."]))
            return
        group = self.group_chat(store)
        if not group:
            self.send_html(chat, "Boten är inte kopplad till någon grupp än.")
            return
        key = f"join:link:{group}"
        link = store.get_setting(key) or ""
        if not link or arg.strip().lower() == "ny":
            try:
                res = self.tg("createChatInviteLink", {"chat_id": group, "name": "Ansökan", "creates_join_request": True})
                link = str((res or {}).get("invite_link") or "")
            except (NotifyError, OSError):
                link = ""
            if not link:
                self.send_html(chat, "<b>🔗 Kunde inte skapa länken</b>\nGör boten till admin i gruppen med rätten "
                               "<b>Bjuda in användare via länk</b> och skriv /lank igen.")
                return
            store.set_setting(key, link)
        pay = store.get_setting("join:payinfo")
        self.send_html(chat, "\n".join([
            "<b>🔗 Ansökningslänk</b>", escape(link, quote=False), "",
            "Dela länken. Den som trycker på den skickar en ansökan, och jag ber hen om en skärmdump på betalningen. "
            "Skärmdumpen kommer hit med knapparna ✅ Släpp in och ❌ Neka.",
            "", f"💳 Betalinfo: {escape(pay, quote=False)}" if pay else
            "💳 Betalinfo saknas – skriv t.ex. /betalinfo Swisha 99 kr till 070-123 45 67",
            "", "Viktigt: ta bort gruppens gamla länkar (och sätt på <i>Godkänn nya medlemmar</i> om gruppen är "
            "offentlig), annars kan folk gå med utan att betala. /lank ny gör en ny ansökningslänk."]))

    def is_admin(self, chat: str, user_id) -> bool:
        known, when = self.admins.get(user_id, (False, -1e9))
        if time.monotonic() - when < 600:
            return known
        try:
            info = self.api(self.token, "getChatMember", {"chat_id": chat, "user_id": user_id}, timeout=10)
            known = isinstance(info, dict) and info.get("status") in ("creator", "administrator")
        except TelegramError:
            known = True  # osäkert: ta hellre inte bort något
        self.admins[user_id] = (known, time.monotonic())
        return known

    def in_deal_topic(self, msg: dict, chat: str, store: "Store") -> bool:
        """Skrev en vanlig medlem något i en av fynd-flikarna?"""
        thread, user = _thread_of(msg), msg.get("from") or {}
        if not self.cfg.get("clean_deal_topics", True) or not thread or user.get("is_bot") or msg.get("sender_chat"):
            return False
        if not any(k in msg for k in ("text", "caption", "photo", "video", "sticker", "animation", "document", "voice")):
            return False  # händelser som "gick med i gruppen"
        names = [str(n) for n in self.cfg.get("topics") or {}] + brand_topics(self.searches, self.cfg)
        if self.cfg.get("summary_topic"):
            names.append(str(self.cfg["summary_topic"]))
        threads = {int(v) for n in names if (v := store.get_setting(f"topic:{chat}:{n}")) and v.isdigit()}
        return thread in threads and not self.is_admin(chat, user.get("id"))

    def in_price_topic(self, msg: dict, chat: str, store: "Store") -> bool:
        """Ett vanligt textmeddelande i fliken 💰 Prischeck (inte ett svar till någon annan)?"""
        name, thread = self.cfg.get("price_topic"), _thread_of(msg)
        if not name or not thread or not str(msg.get("text") or "").strip() or (msg.get("from") or {}).get("is_bot"):
            return False
        reply = msg.get("reply_to_message") or {}
        if reply and "forum_topic_created" not in reply and not (reply.get("from") or {}).get("is_bot"):
            return False  # svar till en annan medlem – ett samtal, ingen fråga till boten
        saved = store.get_setting(f"topic:{chat}:{name}") or ""
        return saved.isdigit() and int(saved) == thread

    def remove_from_deal_topic(self, msg: dict, chat: str, store: "Store", is_command: bool) -> bool:
        """Tar bort meddelandet ur fynd-fliken. True = det var ett kommando som ska besvaras (i General)."""
        api = f"https://api.telegram.org/bot{self.token}"
        try:
            http_post_json(f"{api}/deleteMessage", {"chat_id": chat, "message_id": msg.get("message_id")})
        except (NotifyError, OSError) as e:
            if not self.clean_warned:
                self.clean_warned = True
                log.warning("Kunde inte ta bort ett meddelande i en fynd-flik (%s) – boten behöver rätten "
                            "'Ta bort meddelanden'.", e.description if isinstance(e, NotifyError) else type(e).__name__)
            return False
        if is_command:
            return True
        user = msg.get("from") or {}
        key = f"hint:{user.get('id')}"
        if time.time() - float(store.get_setting(key) or 0) < 3600:
            return False  # nyss tillsagd – tjata inte
        store.set_setting(key, str(int(time.time())))
        name = escape(str(user.get("first_name") or "Hej")[:20], quote=False)
        snack = store.get_setting(f"topic:{chat}:{self.cfg.get('chat_topic')}") if self.cfg.get("chat_topic") else None
        payload = {"chat_id": chat, "parse_mode": "HTML", "text":
                   f'<a href="tg://user?id={user.get("id")}">{name}</a>: fynd-flikarna är bara för fynd, så jag tog bort '
                   "ditt meddelande där. Skriv här i stället – kommandon som /pris i General, och bevakningar privat till mig."}
        if snack and snack.isdigit():
            payload["message_thread_id"] = int(snack)
        try:
            http_post_json(f"{api}/sendMessage", payload)
        except (NotifyError, OSError):
            pass
        return False

    def tag_everyone(self, msg: dict, chat: str, store: "Store", text: str) -> None:
        """/alla text – bara för gruppens admins: skickar texten och nämner alla medlemmar boten känner till."""
        user_id = (msg.get("from") or {}).get("id")
        try:
            info = self.api(self.token, "getChatMember", {"chat_id": chat, "user_id": user_id}, timeout=10)
        except TelegramError:
            return
        if not isinstance(info, dict) or info.get("status") not in ("creator", "administrator"):
            return  # bara admins får tagga alla
        reply_to = msg.get("reply_to_message") or {}
        text = text.strip() or str(reply_to.get("text") or reply_to.get("caption") or "").strip()
        thread = _thread_of(msg)
        if not text:
            self.reply(chat, msg.get("message_id"), Message("📣 Tagga alla", [
                "Skriv /alla och ditt meddelande, t.ex. /alla Nytt i gruppen ikväll!",
                "Eller svara på ett meddelande med /alla."], "", buttons=[]), thread)
            return
        people = [(uid, name) for uid, name in store.members(chat) if uid != user_id]
        mentions = [f'<a href="tg://user?id={uid}">{escape(name, quote=False)}</a>' for uid, name in people]
        chunks = [mentions[i:i + 40] for i in range(0, len(mentions), 40)] or [[]]  # Telegram tar högst ~50 per meddelande
        for n, chunk in enumerate(chunks):
            body = (f"📣 {escape(text, quote=False)}\n\n" if n == 0 else "") + " ".join(chunk)
            payload = {"chat_id": chat, "text": body[:4096], "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
            if thread:
                payload["message_thread_id"] = thread
            try:
                http_post_json(f"https://api.telegram.org/bot{self.token}/sendMessage", payload)
            except (NotifyError, OSError) as e:
                log.warning("Kunde inte tagga alla (%s)", getattr(e, "status", type(e).__name__))
                return
        log.info("Taggade %d medlemmar", len(people))

    def _budget(self, user) -> bool:
        """Delad spärr för allt som anropar Vinted: högst 30 per 10 minuter, en per person och 5 s."""
        now = time.monotonic()
        if user is not None and now - self.last_by_user.get(user, -1e9) < 5:
            return False
        self.recent = [t for t in self.recent if now - t < 600]
        if len(self.recent) >= 30:
            return False
        self.last_by_user[user] = now
        self.recent.append(now)
        return True

    def price_check(self, query: str, chat: str, reply_to, user, thread: int | None) -> None:
        """/pris Moncler Maya – vad liknande plagg kostar på Vinted just nu."""
        lines, search_url = self.price_lines(query, user, "Skriv /pris och vad du letar efter, t.ex. /pris Moncler "
                                                         "Maya eller /pris Stone Island tröja.")
        buttons = [[{"text": "Se annonserna på Vinted", "url": search_url}]] if search_url else []
        self.reply(chat, reply_to, Message("💰 Pris", lines, search_url, buttons=buttons), thread)

    def price_lines(self, query: str, user, usage: str) -> tuple[list[str], str]:
        """(svarsrader, länk till sökningen på Vinted – "" om ingen sökning gjordes)."""
        query = query.strip()[:60]
        search_url = f"https://www.{self.cfg['domain']}/catalog?search_text={urllib.parse.quote(query)}"
        if not words(query):
            return [usage], ""
        if not self._budget(user):
            return ["Många frågor just nu – vänta en minut."], ""
        catalogs = sorted({c for s in self.searches for c in s.catalog_ids})
        search = build_search({"name": "pris", "query": query, "catalog": catalogs, "resale": 1,
                               "max_price": 1_000_000, "min_profit": 0}, self.cfg)
        wanted = words(query)
        prices: list[float] = []
        try:
            for page in (1, 2):
                if page > 1:
                    time.sleep(random.uniform(1.5, 3))
                items = self.client.fetch(search, page, price_cap=False, retries=1)
                found = set()
                prices += [i.price for i in items
                           if (found := set(words(f"{i.brand} {i.title}"))) and all(w in found for w in wanted)]
                if len(items) < 50:
                    break
        except FetchError:
            return ["Vinted svarar inte just nu – försök igen om en stund."], search_url
        log.info("Pris: svarade på en fråga")
        if len(prices) < 5:
            return [f"Hittade för få annonser för \"{query}\" ({len(prices)} st) för att säga något säkert.",
                    "Prova med färre ord, t.ex. bara märket och modellen."], search_url
        q1, med, q3 = statistics.quantiles(prices, n=4)
        return [f"\"{query}\" just nu på Vinted: {len(prices)} annonser",
                f"Median {money(med)} kr – hälften ligger mellan {money(q1)} och {money(q3)} kr.",
                f"Vill du sälja snabbt: sätt runt {money(round(med * 0.9, -1))} kr.",
                "Det här är annonspriser – det som faktiskt säljs går ofta 10–20 % lägre."], search_url

    def sell_text(self, item_id: int, query: dict, chat: str, store: "Store", private: bool) -> None:
        """Knappen "📝 Säljtext": en färdig annonstext för att sälja plagget vidare, privat till den som trycker."""
        user = query.get("from") or {}
        info = store.deal_info(item_id)
        listing = None
        if self._budget(user.get("id")):
            try:
                body = self.client.fetch_listing_page(item_id)
                listing = parse_listing(body, self.client.base, item_id) if body else None
            except FetchError:
                pass
        if not info and not listing:
            self.answer(query, "Hittade inte fyndet – det kan vara borttaget.")
            return
        msg = sell_text_message(listing, info, f"https://www.{self.cfg['domain']}/items/{item_id}")
        target = chat if private else str(user.get("id"))
        if self.reply(target, None, msg):
            self.answer(query, "" if private else "Skickade säljtexten privat ✉️")
        else:
            self.answer(query, f"Tryck Starta hos @{self.username or 'boten'} först, så skickar jag texten privat.")

    def report_sale(self, arg: str, msg: dict, chat: str, store: "Store", thread: int | None) -> None:
        """/sald 1200 (svar på fyndet) eller /sald 1200 400 (såld för, köpt för)."""
        user = msg.get("from") or {}
        numbers = [float(n) for n in re.findall(r"(?<![\w/.-])\d{1,6}(?![\w/.-])", arg)]
        item_id = item_id_in(arg) or item_id_in(msg.get("reply_to_message")) or 0
        info = store.deal_info(item_id) if item_id else None
        books = Books(store.db, user.get("id"))
        mine = books.in_stock(item_id) if item_id else None
        help_msg = Message("🏆 Sålt vidare?", [
            "Svara på fyndet med /sald och priset du sålde för, t.ex. /sald 1200.",
            "Eller skriv vad du sålde och köpte för: /sald 1200 400."], "", buttons=[])
        if not numbers or not isinstance(user.get("id"), int):
            self.reply(chat, msg.get("message_id"), help_msg, thread)
            return
        sold = numbers[0]
        if len(numbers) > 1:
            bought = numbers[1]
        elif mine:  # bokfört köp: det personen verkligen betalade
            bought = mine["bought"]
        elif info:
            bought = float(info[3]) + float(self.cfg["shipping_estimate"])  # pris inkl. köparskydd + frakt
        else:
            self.reply(chat, msg.get("message_id"), help_msg, thread)
            return
        name = str(user.get("first_name") or user.get("username") or "Någon")[:20]
        board_id = item_id or -int(time.time())
        profit = store.record_sale(user["id"], name, board_id, sold, bought)
        books.reported(board_id, deal_title(info[0], info[1]) if info else "Plagg", sold, bought)
        start = month_start(datetime.now(STOCKHOLM))
        board = store.leaderboard(int(start.timestamp()), limit=100)
        place = next((n for n, row in enumerate(board, 1) if row[0] == user["id"]), None)
        total = next((row[2] for row in board if row[0] == user["id"]), profit)
        what = f" på {info[0]}" if info and info[0] else ""
        lines = [f"{'Snyggt' if profit > 0 else 'Noterat'}, {name}! {'+' if profit >= 0 else ''}{money(profit)} kr{what}.",
                 f"Din vinst den här månaden: {money(total)} kr" + (f" – plats {place} i /topplista." if place else ".")]
        self.reply(chat, msg.get("message_id"), Message("🏆 Sålt!", lines, "", buttons=[]), thread)
        wins = store.get_setting(f"topic:{chat}:{self.cfg.get('wins_topic')}") if self.cfg.get("wins_topic") else None
        if profit > 0 and chat.startswith("-") and wins and wins.isdigit() and int(wins) != thread:
            self.reply(chat, None, Message("🎉 Ny vinst", [  # syns i Vinster-fliken också
                f"{name} sålde{what or ' ett plagg'} för {money(sold)} kr – +{money(profit)} kr i vinst!"], "", buttons=[]),
                int(wins))

    def follow_command(self, command: str, arg: str, msg: dict, chat: str, store: "Store",
                       thread: int | None, private: bool) -> None:
        """/följ länk, /följer och /avfölj 2 (eller alla)."""
        user = msg.get("from") or {}
        user_id, reply_to = user.get("id"), msg.get("message_id")
        if not isinstance(user_id, int):
            return
        mine = store.follows(user_id)
        if command == "/foljer":
            self.reply(chat, reply_to, self.follow_list(user_id, store, private), thread)
            return
        if command == "/avfolj":
            if fold(arg.strip()) in ("alla", "all"):
                removed = store.remove_follows(user_id)
            else:
                numbers = {int(x) for x in re.findall(r"\d+", arg)}
                removed = store.remove_follows(user_id, [f[0] for n, f in enumerate(mine, 1) if n in numbers]) if numbers else 0
            text = f"Slutade följa {removed} annons{'er' if removed != 1 else ''}." if removed else \
                "Skriv /avfolj och numret från /foljer, t.ex. /avfolj 2 (eller /avfolj alla)."
            self.reply(chat, reply_to, Message("👀 Följda annonser", [text], "", buttons=[]), thread)
            return
        item_id = item_id_in(arg) or item_id_in(msg.get("reply_to_message"))
        if not item_id:
            self.reply(chat, reply_to, Message("👀 Följ en annons", [
                "Skriv /följ och klistra in länken till en Vinted-annons (eller svara på ett fynd med /följ).",
                "Du får ett privat meddelande när priset sänks eller när den blir såld."], "", buttons=[]), thread)
            return
        if len(mine) >= store.MAX_FOLLOWS and item_id not in {f[0] for f in mine}:
            self.reply(chat, reply_to, Message("👀 Följda annonser", [
                f"Du följer redan {store.MAX_FOLLOWS} annonser – ta bort någon under 📌 Jag följer först."], "", buttons=[]), thread)
            return
        title, price = "", None
        if self._budget(user_id):
            try:
                body = self.client.fetch_listing_page(item_id)
                listing = parse_listing(body, self.client.base, item_id) if body else None
            except FetchError:
                body, listing = "", None
            if body is None or (listing and listing.sold):
                self.reply(chat, reply_to, Message("👀 Följ en annons", ["Annonsen är redan såld eller borttagen."],
                                                   "", buttons=[]), thread)
                return
            if listing:
                title, price = " ".join(x for x in (listing.brand, listing.title) if x)[:80], listing.price
        url = f"https://www.{self.cfg['domain']}/items/{item_id}"
        confirm = Message("👀 Du följer annonsen", [title or url, (f"Pris nu: {money(price)} kr. " if price else "") +
                                                     "Du får ett meddelande här när priset sänks eller när den blir såld.",
                                                     "Visa alla eller sluta: 📌 Jag följer"], url)
        if not private and not self.reply(str(user_id), None, confirm):
            start = f"https://t.me/{self.username}?start=folj" if self.username else None
            self.reply(chat, reply_to, Message("👀 Följ en annons", [
                f"Tryck Starta hos {'@' + self.username if self.username else 'boten'} först, så att den får skriva "
                "till dig privat – skriv sedan /följ igen."], "",
                buttons=[[{"text": "Starta boten", "url": start}]] if start else []), thread)
            return
        store.add_follow(user_id, item_id, title, price)
        if private:
            self.reply(chat, reply_to, confirm, thread)
        else:
            name = str(user.get("first_name") or "")[:20]
            self.reply(chat, reply_to, Message("👀 Följer", [f"Klart{', ' + name if name else ''}! Du får besked privat."],
                                               "", buttons=[]), thread)

    def watch_command(self, command: str, arg: str, msg: dict, chat: str, store: "Store",
                      thread: int | None, private: bool) -> None:
        """/bevaka, /bevakningar och /sluta. Svaren innehåller aldrig någon annans bevakningar."""
        user = msg.get("from") or {}
        user_id, reply_to = user.get("id"), msg.get("message_id")
        if not isinstance(user_id, int) or command == "/start":
            action = fold(arg.strip())  # länkknapparna i gruppens flikar: t.me/boten?start=pris
            if private and action in MENU_ACTIONS.values():
                self.menu_action(action, user, chat, store)
            elif private:
                self.send_html(chat, commands_help(True), menu=True)
            else:
                self.reply(chat, reply_to, watch_help(self.username), thread)
            return
        mine = store.watches(user_id)
        if private and store.watches_paused(user_id) and self.is_member(store, user_id):
            store.resume_watches(user_id)  # skriver till boten igen – då får den skriva tillbaka
        if command == "/bevakningar":
            self.reply(chat, reply_to, self.watch_list(user_id, store, private), thread)
            return
        if command == "/sluta":
            if fold(arg.strip()) in ("alla", "all"):
                removed = store.remove_watches(user_id)
            else:
                numbers = {int(x) for x in re.findall(r"\d+", arg)}
                removed = store.remove_watches(user_id, [w[0] for n, w in enumerate(mine, 1) if n in numbers]) if numbers else 0
            text = f"Tog bort {removed} bevakning{'ar' if removed != 1 else ''}." if removed else \
                "Skriv /sluta och numret från /bevakningar, t.ex. /sluta 2 (eller /sluta alla)."
            self.reply(chat, reply_to, Message("🔔 Bevakningar", [text], "", buttons=[]), thread)
            return
        arg, everything = split_watch_all(arg)
        arg, max_price = split_max_price(arg)
        parsed = parse_watch(arg)
        if not parsed:
            self.reply(chat, reply_to, watch_help(self.username), thread)
            return
        if everything and not max_price:
            self.reply(chat, reply_to, Message("🔔 Bevakningar", [
                "Skriv också ett maxpris när du vill ha alla annonser, annars blir det för många.",
                f"T.ex. /bevaka {watch_label(parsed[0], [])} allt max 200"], "", buttons=[]), thread)
            return
        self.save_watch(parsed[0], parsed[1], max_price, "allt" if everything else None, user, chat, store, thread, private, reply_to)

    def save_watch(self, query: str, sizes: list[str], max_price: float | None, mode: str | None, user: dict, chat: str,
                   store: "Store", thread: int | None = None, private: bool = True, reply_to=None) -> None:
        """Sparar bevakningen och berättar vad den ger – från /bevaka eller från knapparna."""
        user_id = user["id"]
        if len([w for w in store.watches(user_id) if (words(w[2]), sorted(w[3])) != (words(query), sorted(sizes))]) >= store.MAX_WATCHES:
            self.reply(chat, reply_to, Message("🔔 Bevakningar", [
                f"Du har redan {store.MAX_WATCHES} bevakningar – ta bort en under 📋 Mina bevakningar först."], "", buttons=[]), thread)
            return
        label = watch_label(query, sizes, max_price)
        covered = covered_by_group(query, self.searches)
        if watch_wants_all(mode, max_price, covered):
            how = f"du får alla nya annonser som kostar högst {money(max_price)} kr, privat här."
        elif covered:
            how = ("du får gruppens fynd här, privat, direkt när de kommer"
                   + (f" – de som kostar högst {money(max_price)} kr." if max_price else "."))
        else:
            how = ("märket finns inte i gruppen, så jag söker efter det själv och skickar annonser hit – bara till dig – "
                   "som ligger klart under vanligt pris.")
        lines = [f"{label}: {how}"]
        if max_price and not mode:  # inte valt än
            lines += ["", "Välj vad du vill ha:", "📦 Allt = varje ny annons upp till maxpriset",
                      "🎯 Bara bra fynd = det jag bedömer ligger klart under vanligt pris"]
        confirm = Message("🔔 Bevakning sparad", lines + ["", "Ändra eller ta bort: 📋 Mina bevakningar"], "", buttons=[])
        if private:
            watch_id = store.add_watch(user_id, query, sizes, max_price, mode)
            if max_price and not mode:
                confirm.buttons = [[b] for b in watch_mode_buttons(watch_id)]
            self.reply(chat, reply_to, confirm, thread)
            return
        # I gruppen: se först till att boten får skriva privat till personen.
        if not self.reply(str(user_id), None, confirm):
            start = f"https://t.me/{self.username}?start=bevaka" if self.username else None
            self.reply(chat, reply_to, Message("🔔 Bevakningar", [
                f"Tryck Starta hos {'@' + self.username if self.username else 'boten'} först, så att den får skriva "
                "till dig privat – skriv sedan /bevaka igen."], "",
                buttons=[[{"text": "Starta boten", "url": start}]] if start else []), thread)
            return
        store.add_watch(user_id, query, sizes, max_price, mode)
        name = str(user.get("first_name") or "")[:20]
        self.reply(chat, reply_to, Message("🔔 Bevakning sparad", [
            f"Klart{', ' + name if name else ''}! Du får {label} privat."], "", buttons=[]), thread)

    def watch_list(self, user_id: int, store: "Store", private: bool = True) -> Message:
        mine, maxes, modes = store.watches(user_id), store.watch_max_prices(user_id), store.watch_modes()
        lines, buttons = [], []
        for n, (i, _, q, z) in enumerate(mine, 1):
            covered = covered_by_group(q, self.searches)
            line = f"{n}. {watch_label(q, z, maxes.get(i))}" + ("" if covered else " (privat sökning)")
            row = []
            if maxes.get(i):
                everything = watch_wants_all(modes.get(i), maxes[i], covered)
                line += " – 📦 allt" if everything else " – 🎯 bara bra fynd"
                row.append({"text": f"{n}. Byt till 🎯" if everything else f"{n}. Byt till 📦",
                            "callback_data": f"watch:{'fynd' if everything else 'allt'}:{i}"})
            buttons.append(row + [{"text": f"🗑 Ta bort {n}", "callback_data": f"watch:bort:{i}"}])
            lines.append(line)
        if any(maxes.get(i) for i, *_ in mine):
            lines += ["", "📦 allt = varje ny annons upp till maxpriset", "🎯 bara bra fynd = det som ligger klart under vanligt pris"]
        if any(not maxes.get(i) for i, *_ in mine):
            lines += ["", "Vill du ha ALLA nya annonser i ett märke? Gör bevakningen igen med ett maxpris och välj 📦 Allt."]
        if store.watches_paused(user_id):
            lines.append("⏸ Pausade – skriv till mig privat för att få fynden igen.")
        return Message("🔔 Dina bevakningar", lines or ["Du har inga bevakningar än."], "",
                       buttons=buttons + [[{"text": "🔔 Ny bevakning", "callback_data": "m:bevaka"}]] if private else [])

    def follow_list(self, user_id: int, store: "Store", private: bool = True) -> Message:
        mine = store.follows(user_id)
        lines = [f"{n}. {title or 'Annons'} – {money(price) + ' kr' if price else 'pris okänt'}"
                 for n, (_, title, price) in enumerate(mine, 1)] or ["Du följer inga annonser än."]
        buttons = [{"text": f"🗑 Ta bort {n}", "callback_data": f"m:bort:{item}"} for n, (item, *_) in enumerate(mine, 1)]
        return Message("👀 Annonser du följer", lines, "",
                       buttons=[buttons[i:i + 2] for i in range(0, len(buttons), 2)]
                       + [[{"text": "👀 Följ en annons till", "callback_data": "m:folj"}]] if private else [])

    # ---- Knapparna i den privata chatten: allt går att göra utan att skriva kommandon ----

    FLOW_TTL = 3600       # så länge väntar boten på svar efter en knapptryckning
    BRANDS_PER_PAGE = 15
    LETTER_SIZES, WAIST_SIZES = ["XS", "S", "M", "L", "XL", "XXL"], ["28", "29", "30", "31", "32", "33", "34", "36", "38"]
    SHOE_SIZES = ["40", "41", "42", "43", "44", "45", "46"]
    MAX_PRICES = [100, 150, 200, 300, 400, 500, 700, 1000, 1500, 2000]

    def flow(self, user_id: int, store: "Store") -> dict:
        state = json.loads(store.get_setting(f"flow:{user_id}") or "{}")
        return state if time.time() - state.get("ts", 0) < self.FLOW_TTL else {}

    def set_flow(self, user_id: int, store: "Store", **state) -> None:
        store.set_setting(f"flow:{user_id}", json.dumps({**state, "ts": int(time.time())}, ensure_ascii=False) if state else "")

    def run_command(self, text: str, user: dict, chat: str, store: "Store") -> None:
        """Kör ett vanligt kommando åt den som tryckte på en knapp – med samma kontroller som när man skriver det."""
        self.last_command.pop(user.get("id"), None)  # knappar trycks tätt; spamskyddet gäller det man skriver
        self.handle({"message": {"chat": {"id": int(chat), "type": "private"}, "from": user, "text": text}}, store)

    def ask(self, what: str, user: dict, chat: str, store: "Store", **state) -> None:
        self.set_flow(user["id"], store, ask=what, **state)
        title, text = MENU_ASKS[what]
        self.reply(chat, None, Message(title, [text], "", buttons=[[{"text": "✖️ Avbryt", "callback_data": "b:avbryt"}]]))

    def close_menu(self, chat: str, store: "Store") -> None:
        """Tar bort knapparna längst ner. De kommer tillbaka med /meny – även efter att boten startat om."""
        store.set_setting(f"menu:closed:{chat}", "1")
        self._menu_closed.add(chat)
        try:
            self.tg("sendMessage", {"chat_id": chat, "parse_mode": "HTML", "reply_markup": {"remove_keyboard": True},
                                    "text": "<b>✖️ Menyn är stängd</b>\nTryck på /meny när du vill ha tillbaka knapparna. "
                                            "Dina bevakningar fortsätter som vanligt."})
        except (NotifyError, OSError):
            pass

    def menu_state(self, chat: str, store: "Store", command: str = "") -> None:
        """Är knapparna stängda i den privata chatten? /meny och /start öppnar dem igen."""
        closed = bool(store.get_setting(f"menu:closed:{chat}"))
        if closed and command in ("/meny", "/start"):
            store.set_setting(f"menu:closed:{chat}", "")
            closed = False
        (self._menu_closed.add if closed else self._menu_closed.discard)(chat)

    def menu_action(self, action: str, user: dict, chat: str, store: "Store") -> None:
        user_id = user.get("id")
        if not isinstance(user_id, int):
            return
        self.set_flow(user_id, store)
        if action == "stang":
            self.close_menu(chat, store)
        elif action in ("bevakningar", "foljer", "topplista", "ansokningar", "discord", "prenumeration", "lank", "betalinfo", "hjalp"):
            self.run_command("/" + action, user, chat, store)
        elif not self.is_member(store, user_id) and str(user_id) != self.owner(store):
            self.run_command("/hjalp", user, chat, store)  # inte medlem: samma svar som för kommandon
        elif action == "bevaka":
            self.reply(chat, None, self.brand_page(0))
        elif action == "bokforing":
            self.book_open(user_id, chat, store)
        elif action == "sald":
            self.book_sell(user_id, chat, store)
        elif action == "mer":
            rows = [[{"text": "💎 Koppla Discord", "callback_data": "m:discord"}, {"text": "💳 Prenumeration", "callback_data": "m:prenumeration"}],
                    [{"text": "❓ Hjälp", "callback_data": "m:hjalp"}]]
            if str(user_id) == self.owner(store):
                rows.insert(0, [{"text": "🔗 Ansökningslänk", "callback_data": "m:lank"}, {"text": "💰 Betalinfo", "callback_data": "m:betalinfo"}])
            self.reply(chat, None, Message("⚙️ Mer", ["Vad vill du göra?"], "", buttons=rows))
        elif action in MENU_ASKS:
            self.ask(action, user, chat, store)

    def menu_text(self, text: str, msg: dict, chat: str, user_id, store: "Store") -> bool:
        """Vanlig text i den privata chatten: en menyknapp, svaret på en fråga, en länk eller ett plagg. True = hanterat."""
        user = msg.get("from") or {}
        if not isinstance(user_id, int) or not text:
            return False
        if text in MENU_ACTIONS:
            self.menu_action(MENU_ACTIONS[text], user, chat, store)
            return True
        if not self.is_member(store, user_id) and str(user_id) != self.owner(store):
            return False
        state = self.flow(user_id, store)
        what = state.pop("ask", None)
        if what in ("kop", "koppris") and (link := item_id_in(text)):
            self.set_flow(user_id, store)
            self.book_buy(link, user_id, chat, store)
            return True
        if what in self.BOOK_ASKS:
            self.book_text(what, state, text, user_id, chat, store)
            return True
        if what in ("legit", "folj") and not item_id_in(text):
            self.reply(chat, None, Message(MENU_ASKS[what][0], ["Jag hittar ingen Vinted-länk där. Kopiera länken från annonsen "
                                                                "(Dela › Kopiera länk) och klistra in den här."], "", buttons=[]))
            return True
        if what in ("pris", "legit", "folj"):
            self.set_flow(user_id, store)
            self.run_command(f"/{what} {text}", user, chat, store)
            return True
        if what == "maxpris":
            price = re.search(r"\d{2,6}", text.replace(" ", ""))
            if not price or not state.get("q"):
                self.reply(chat, None, Message("✍️ Eget maxpris", ["Skriv bara en siffra, t.ex. 650."], "", buttons=[]))
                return True
            state["max"] = int(price.group(0))
            self.next_step(state, user, chat, store)
            return True
        if what == "bevaka":
            rest, everything = split_watch_all(text)
            rest, max_price = split_max_price(rest)
            parsed = parse_watch(rest)
            if not parsed:
                self.reply(chat, None, Message("✍️ Annat märke", ["Skriv ett märke eller plagg, högst 40 tecken."], "", buttons=[]))
                return True
            state = {"q": parsed[0], "sizes": parsed[1]}
            if parsed[1]:
                state["sized"] = True
            if max_price:
                state["max"] = max_price
            if everything and max_price:
                state["mode"] = "allt"
            self.next_step(state, user, chat, store)
            return True
        if item_id := item_id_in(text):
            self.reply(chat, None, Message("🔗 Vad vill du göra med annonsen?", ["Välj här under."], "", buttons=[
                [{"text": "🔍 Legitcheck", "callback_data": f"legit:{item_id}"}, {"text": "👀 Följ", "callback_data": f"m:foljid:{item_id}"}],
                [{"text": "📝 Säljtext", "callback_data": f"sell:{item_id}"}, {"text": "🛒 Köpt", "callback_data": f"k:d:{item_id}"}]]))
            return True
        if words(text) and len(text) <= 40:
            self.set_flow(user_id, store, text=text)
            self.reply(chat, None, Message(f"🔎 {text}", ["Vad vill du göra?"], "", buttons=[
                [{"text": "💰 Kolla priset", "callback_data": "m:fripris"}, {"text": "🔔 Bevaka", "callback_data": "m:fribevaka"}]]))
            return True
        return False

    def watch_brands(self) -> list[str]:
        """Märkena att välja bland: de som söks extra ofta först, sedan i bokstavsordning."""
        shared = {str(v) for v in (self.cfg.get("brand_groups") or {}).values()}  # flikar som flera märken delar
        hot = {n for b in brands_by_topic(self.searches, self.cfg).values() for n, h in b.items() if h}
        return sorted((b for b in brand_topics(self.searches, self.cfg) if b not in shared), key=lambda b: (b not in hot, fold(b)))

    def brand_page(self, page: int) -> Message:
        brands, size = self.watch_brands(), self.BRANDS_PER_PAGE
        pages = max(1, -(-len(brands) // size))
        page = max(0, min(page, pages - 1))
        shown = [{"text": b, "callback_data": f"b:m:{b}"[:60]} for b in brands[page * size:(page + 1) * size]]
        rows = [shown[i:i + 3] for i in range(0, len(shown), 3)]
        nav = ([{"text": "◀️ Fler", "callback_data": f"b:p:{page - 1}"}] if page else []) + (
            [{"text": "Fler ▶️", "callback_data": f"b:p:{page + 1}"}] if page < pages - 1 else [])
        return Message("🔔 Ny bevakning", ["Steg 1 – vilket märke? Finns det inte här trycker du på Annat märke."], "",
                       buttons=rows + ([nav] if nav else []) + [[{"text": "✍️ Annat märke", "callback_data": "b:x"},
                                                                 {"text": "✖️ Avbryt", "callback_data": "b:avbryt"}]])

    def size_page(self, state: dict) -> Message:
        """Storlekarna som passar märket: jeans har midjemått, skor skostorlekar, resten bokstäver."""
        kinds = {t for t, b in brands_by_topic(self.searches, self.cfg).items() if state["q"] in b}
        tags = {t: " ".join(fold(x) for x in v or []) for t, v in (self.cfg.get("topics") or {}).items()}
        jeans, shoes = {t for t in kinds if "jeans" in tags.get(t, "")}, {t for t in kinds if "skor" in tags.get(t, "")}
        groups = []
        if not kinds or kinds - jeans - shoes:
            groups.append([(x, x.lower()) for x in self.LETTER_SIZES])
        if not kinds or jeans:
            groups.append([(f"W{x}", x) for x in self.WAIST_SIZES])
        if not kinds or shoes:
            groups.append([(x, x) for x in self.SHOE_SIZES])
        rows = []
        for group in groups:
            keys = [{"text": ("✅ " if value in state["sizes"] else "") + label, "callback_data": f"b:s:{value}"} for label, value in group]
            rows += [keys[i:i + 5 if len(keys) != 6 else i + 3] for i in range(0, len(keys), 5 if len(keys) != 6 else 3)]
        done = f"➡️ Klar ({len(state['sizes'])} valda)" if state["sizes"] else "➡️ Alla storlekar"
        return Message(f"🔔 {state['q']}", ["Steg 2 – vilka storlekar? Tryck på en eller flera, och sedan på knappen längst ner."], "",
                       buttons=rows + [[{"text": done, "callback_data": "b:s:klar"}], [{"text": "✖️ Avbryt", "callback_data": "b:avbryt"}]])

    def step_page(self, state: dict) -> Message | None:
        """Nästa fråga för bevakningen, eller None när allt är valt."""
        if not state.get("sized"):
            return self.size_page(state)
        label = watch_label(state["q"], state["sizes"], state.get("max"))
        cancel = [{"text": "✖️ Avbryt", "callback_data": "b:avbryt"}]
        if "max" not in state:
            prices = [{"text": f"{money(p)} kr", "callback_data": f"b:r:{p}"} for p in self.MAX_PRICES]
            return Message(f"🔔 {label}", ["Steg 3 – vad är det mesta du vill betala?"], "",
                           buttons=[prices[i:i + 3] for i in range(0, len(prices), 3)]
                           + [[{"text": "✍️ Skriv eget", "callback_data": "b:r:eget"}, {"text": "Inget maxpris", "callback_data": "b:r:0"}], cancel])
        if state["max"] and not state.get("mode"):
            return Message(f"🔔 {label}", ["Steg 4 – vad vill du få?", "",
                                          "📦 Allt = varje ny annons upp till maxpriset. Det kan bli många.",
                                          "🎯 Bara bra fynd = det som ligger klart under vanligt pris."], "",
                           buttons=[[{"text": "📦 Allt", "callback_data": "b:l:allt"}, {"text": "🎯 Bara bra fynd", "callback_data": "b:l:fynd"}], cancel])
        return None

    def next_step(self, state: dict, user: dict, chat: str, store: "Store", edit=None) -> None:
        """Visar nästa steg (i samma meddelande om man tryckte på en knapp), eller sparar bevakningen."""
        if page := self.step_page(state):
            self.set_flow(user["id"], store, **state)
            self.edit_or_reply(chat, edit, page)
            return
        self.set_flow(user["id"], store)
        if edit:
            self.edit_or_reply(chat, edit, Message(f"🔔 {watch_label(state['q'], state['sizes'], state.get('max') or None)}", ["Sparar …"], "", buttons=[]))
        self.save_watch(state["q"], state["sizes"], state.get("max") or None, state.get("mode"), user, chat, store)

    def edit_or_reply(self, chat: str, message_id, page: Message) -> None:
        if message_id:
            try:
                self.tg("editMessageText", {"chat_id": chat, "message_id": message_id, "parse_mode": "HTML",
                                            "text": f"<b>{escape(page.title)}</b>\n" + "\n".join(escape(x) for x in page.lines),
                                            "reply_markup": {"inline_keyboard": page.buttons or []}})
                return
            except NotifyError as e:
                if "not modified" in e.description.lower():
                    return
            except OSError:
                pass
        self.reply(chat, None, page)

    def menu_button(self, query: dict, msg: dict, chat: str, data: str, store: "Store") -> None:
        """Knapparna under menyns meddelanden: m: = en sak att göra, b: = stegen i en ny bevakning."""
        user, message_id = query.get("from") or {}, msg.get("message_id")
        user_id = user.get("id")
        if not isinstance(user_id, int) or chat != str(user_id):  # bara i den egna privata chatten
            self.answer(query, "")
            return
        self._owner_id = self.owner(store)
        self.menu_state(chat, store)
        kind, _, value = data[2:].partition(":")
        if data.startswith("m:"):
            if kind == "bort":
                removed = store.remove_follows(user_id, [int(value)]) if value.isdigit() else 0
                self.answer(query, "Du följer den inte längre" if removed else "Den är redan borttagen")
                self.edit_or_reply(chat, message_id, self.follow_list(user_id, store))
                return
            self.answer(query, "")
            text = self.flow(user_id, store).get("text")
            if kind == "foljid" and value.isdigit():
                self.run_command(f"/folj https://www.{self.cfg['domain']}/items/{value}", user, chat, store)
            elif kind in ("fripris", "fribevaka") and not text:
                self.menu_action("pris" if kind == "fripris" else "bevaka", user, chat, store)
            elif kind == "fripris":
                self.run_command(f"/pris {text}", user, chat, store)
            elif kind == "fribevaka":
                self.set_flow(user_id, store, ask="bevaka")
                self.menu_text(text, {"from": user}, chat, user_id, store)
            else:
                self.menu_action(kind, user, chat, store)
            return
        if not self.is_member(store, user_id) and str(user_id) != self.owner(store):
            self.answer(query, "Bara för medlemmar i gruppen.")
            return
        if data.startswith("k:"):
            self.book_button(data, query, user, chat, message_id, store)
            return
        self.answer(query, "")
        state = self.flow(user_id, store)
        state.pop("ask", None)
        if kind == "avbryt":
            self.set_flow(user_id, store)
            self.edit_or_reply(chat, message_id, Message("✖️ Avbrutet", ["Tryck på en knapp längst ner när du vill göra något annat."], "", buttons=[]))
        elif kind == "p":
            self.edit_or_reply(chat, message_id, self.brand_page(int(value) if value.isdigit() else 0))
        elif kind == "x":
            self.ask("bevaka", user, chat, store)
        elif kind == "m":
            self.next_step({"q": value, "sizes": []}, user, chat, store, edit=message_id)
        elif not state.get("q"):  # knapparna är gamla
            self.edit_or_reply(chat, message_id, self.brand_page(0))
        elif kind == "s":
            if value == "klar":
                state["sized"] = True
            else:
                state["sizes"] = [x for x in state["sizes"] if x != value] if value in state["sizes"] else state["sizes"] + [value]
            self.next_step(state, user, chat, store, edit=message_id)
        elif kind == "r" and value == "eget":
            self.ask("maxpris", user, chat, store, **{k: v for k, v in state.items() if k != "ts"})
        elif kind == "r":
            self.next_step({**state, "max": int(value) if value.isdigit() else 0}, user, chat, store, edit=message_id)
        elif kind == "l" and value in ("allt", "fynd"):
            self.next_step({**state, "mode": value}, user, chat, store, edit=message_id)

    def watch_mode(self, query: dict, data: str, store: "Store") -> None:
        """📦 Allt / 🎯 Bara bra fynd under en egen bevakning."""
        user_id = (query.get("from") or {}).get("id")
        if (gone := re.fullmatch(r"watch:bort:(\d+)", data)) and isinstance(user_id, int):
            removed = store.remove_watches(user_id, [int(gone.group(1))])
            self.answer(query, "Borttagen" if removed else "Den är redan borttagen")
            self.edit_or_reply(str(user_id), (query.get("message") or {}).get("message_id"), self.watch_list(user_id, store))
            return
        m = re.fullmatch(r"watch:(allt|fynd):(\d+)", data)
        if not m or not store.set_watch_mode(user_id, int(m.group(2)), m.group(1)):
            self.answer(query, "Bevakningen finns inte längre – skriv /bevakningar.")
            return
        (_, _, q, sizes), = [w for w in store.watches(user_id) if w[0] == int(m.group(2))]
        max_price = store.watch_max_prices(user_id)[int(m.group(2))]
        everything = m.group(1) == "allt"
        self.answer(query, "📦 Allt" if everything else "🎯 Bara bra fynd")
        self.reply(str(user_id), None, Message("📦 Du får allt" if everything else "🎯 Du får bara bra fynd", [
            f"{watch_label(q, sizes, max_price)}: "
            + (f"varje ny annons som kostar högst {money(max_price)} kr. Det kan bli många." if everything else
               "bara det jag bedömer ligger klart under vanligt pris.")], "", buttons=[]))

    def claim(self, query: dict, msg: dict, chat: str, store: "Store") -> None:
        """"🙋 Jag tar den": första som trycker får fyndet, samma person kan släppa det igen."""
        user = query.get("from") or {}
        name = str(user.get("first_name") or user.get("username") or "Någon")[:20]
        # Gäller annonsen, inte inlägget: samma fynd kan ligga både i plaggets och i märkets flik.
        item = str(query.get("data") or "").partition(":")[2]
        key = f"claim:{chat}:item:{item}" if item.isdigit() else f"claim:{chat}:{msg.get('message_id')}"
        old_key = f"claim:{chat}:{msg.get('message_id')}"  # sparat så före märkesflikarna
        current = json.loads(store.get_setting(key) or store.get_setting(old_key) or "null")
        if current and current.get("id") != user.get("id"):
            self.answer(query, f"{current.get('name', 'Någon')} har redan tagit den.")
            return
        if current:
            store.set_setting(key, "")
            store.set_setting(old_key, "")
            label, note = "🙋 Jag tar den", "Du släppte den."
        else:
            store.set_setting(key, json.dumps({"id": user.get("id"), "name": name}, ensure_ascii=False))
            label, note = f"🙋 {name} tar den", "Den är din – köp den på Vinted innan någon annan gör det!"
        self.answer(query, note)
        rows = [[dict(b, text=label) if str(b.get("callback_data", "")).startswith("claim:") else b for b in row]
                for row in ((msg.get("reply_markup") or {}).get("inline_keyboard") or [])]
        copies = store.unsold_messages(chat, int(item)) if item.isdigit() else []
        for message_id in dict.fromkeys([msg.get("message_id")] + copies):
            try:
                http_post_json(f"https://api.telegram.org/bot{self.token}/editMessageReplyMarkup", {
                    "chat_id": chat, "message_id": message_id, "reply_markup": {"inline_keyboard": rows}})
            except NotifyError as e:
                log.warning("Kunde inte uppdatera knappen (%s)", e.description if not QUIET else e.status)
            except OSError as e:
                log.warning("Kunde inte nå Telegram (%s)", e)

    def check(self, item_id: int, chat: str, reply_to, user, thread: int | None = None) -> None:
        msg = self.legit_message(item_id, user)
        if msg:
            self.reply(chat, reply_to, msg, thread)

    def legit_message(self, item_id: int, user) -> Message | None:
        """Legitcheckens svar för annonsen (None = samma person frågade nyss – svara inte alls)."""
        now = time.monotonic()
        if user is not None and now - self.last_by_user.get(user, -1e9) < 5:
            return None  # samma person tryckte flera gånger
        self.recent = [t for t in self.recent if now - t < 600]
        url = f"https://www.{self.cfg['domain']}/items/{item_id}"
        if len(self.recent) >= 30:
            return Message("🔍 Legitcheck", ["Många kontroller just nu – vänta några minuter."], url)
        self.last_by_user[user] = now
        self.recent.append(now)
        try:
            body = self.client.fetch_listing_page(item_id)
        except Blocked:
            return Message("🔍 Legitcheck", ["Vinted svarar inte just nu – försök igen om en stund."], url)
        except FetchError as e:
            return Message("🔍 Legitcheck", [f"Kunde inte hämta annonsen ({e})."], url)
        listing = parse_listing(body, self.client.base, item_id) if body else None
        if listing is None:
            return Message("🔍 Legitcheck", ["Hittade inte annonsen – den kan vara såld eller borttagen."], url)
        log.info("Legitcheck: svarade på en kontroll")
        return legit_check(listing, self.searches, self.tips)

    def reply(self, chat: str, reply_to, msg: Message, thread: int | None = None) -> bool:
        text = f"<b>{escape(msg.title)}</b>\n" + "\n".join(escape(line) for line in msg.lines)
        buttons = msg.buttons if msg.buttons is not None else [[{"text": "Öppna på Vinted", "url": msg.url}]]
        payload: dict = {"chat_id": chat, "text": text[:4096], "parse_mode": "HTML",
                         "link_preview_options": {"is_disabled": True}}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        elif not str(chat).startswith("-") and str(chat) not in self._menu_closed:  # privat: knapparna längst ner hänger med
            payload["reply_markup"] = menu_keyboard(bool(self._owner_id) and str(chat) == self._owner_id)
        if reply_to:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if thread:
            payload["message_thread_id"] = thread  # svara i samma ämne
        try:
            http_post_json(f"https://api.telegram.org/bot{self.token}/sendMessage", payload)
            return True
        except NotifyError as e:  # bara Telegrams förklaring – hela svaret kan innehålla chatt-id
            if e.status != 403:  # 403: personen har inte startat boten – vanligt, och sköts av den som frågar
                log.warning("Legitcheck: kunde inte svara i Telegram (%s)", e.description if not QUIET else e.status)
        except OSError as e:
            log.warning("Legitcheck: kunde inte nå Telegram (%s)", e)
        return False

    def send_file(self, chat: str, filename: str, data: bytes, caption: str) -> bool:
        try:
            http_post_file(f"https://api.telegram.org/bot{self.token}/sendDocument", {"chat_id": chat, "caption": caption},
                           "document", filename, data, "text/csv")
            return True
        except (NotifyError, OSError) as e:
            log.warning("Kunde inte skicka en fil i Telegram (%s)", getattr(e, "status", type(e).__name__))
            return False

    def answer(self, query: dict, text: str) -> None:
        try:
            self.api(self.token, "answerCallbackQuery", {"callback_query_id": query.get("id"), "text": text}, timeout=10)
        except TelegramError:
            pass  # för gammal knapptryckning – svaret kommer ändå som meddelande


class DiscordListener:
    """Boten i Discord, medan den kör: gratis prischeck i #prischeck och legitcheck i #legit-check (några per
    person och dag, sedan hänvisning till VIP), och en välkomsthälsning när någon går med i servern.

    Discord skickar inte meddelanden till boten utan en ständig anslutning, så kanalerna läses var 5:e sekund.
    Kräver att "Message Content Intent" är påslagen för boten, annars är meddelandena tomma."""

    PER_DAY = 3
    REFERRALS = 5        # så många som ska gå med via ens inbjudan för halva priset på VIP
    INVITE_CHECK = 60    # sekunder mellan kollarna av serverns inbjudningar

    def __init__(self, token: str, db_path: Path, cfg: dict, searches: list[Search], tips: dict | None = None,
                 api=None, client=None):
        self.token, self.db_path, self.cfg = token, db_path, cfg
        self.api = api or discord_api
        self.helper = LegitListener("", db_path, cfg, searches, tips or {}, client=client)  # samma som i Telegram
        self.channels: dict[str, str | None] = {}
        self.warned_empty = False
        self.guild_id: str | None = None
        self.next_invites = 0.0
        self.next_gate = 0.0
        self.join_link = ""  # ansökningslänken (/lank), läses från databasen
        self.vip_cache: dict = {}
        self.telegram: "LegitListener | None" = None  # för att skicka köp till ägaren i Telegram
        self.next_threads = 0.0
        self.next_roles = 0.0
        self.role_counts: dict[str, int] = {}  # reaktioner per emoji i #välj-roller vid förra kollen

    ROLES_CHECK = 1800       # sekunder mellan kollarna av alla valda roller, även utan ändrat antal

    def run(self, until: float | None = None) -> None:
        store = Store(self.db_path)  # egen anslutning, eftersom lyssnaren har en egen tråd
        try:
            while until is None or time.monotonic() < until - 10:
                try:
                    if self.poll(store) is False:
                        return
                except NotifyError as e:
                    log.warning("Discord: Discord svarade %s", e.status)
                    time.sleep(30)
                except OSError:
                    time.sleep(15)
                except sqlite3.OperationalError as e:  # databasen upptagen – försök igen i stället för att sluta lyssna
                    log.warning("Discord: databasen svarade inte (%s) – försöker igen", e)
                    store.db.rollback()
                    time.sleep(5)
                time.sleep(5)
        except Exception:
            log.exception("Discord: oväntat fel – slutar lyssna")
        finally:
            store.db.close()

    def channel(self, store: "Store", role: str) -> str | None:
        """Kanal-id för "prischeck", "legit-check" eller "welcome" (serverns kanal för systemmeddelanden)."""
        if role not in self.channels:
            key = "discord:channel:" + role
            found = store.get_setting(key)
            if not found and role == "welcome":
                guild = self.guild()
                info = self.api(self.token, "GET", f"/guilds/{guild}") if guild else None
                found = str((info or {}).get("system_channel_id") or "") or None
            elif not found:
                name = str(self.cfg.get(f"discord_{role.replace('-', '_')}_channel") or role)
                found = discord_channel(self.token, name, os.environ.get("DISCORD_GUILD_ID"), api=self.api)
            if found:
                store.set_setting(key, found)
            self.channels[role] = found
        return self.channels[role]

    def guild(self) -> str | None:
        if self.guild_id is None:
            guilds = self.api(self.token, "GET", "/users/@me/guilds") or []
            self.guild_id = os.environ.get("DISCORD_GUILD_ID") or (str(guilds[0]["id"]) if len(guilds) == 1 else "")
        return self.guild_id or None

    def poll(self, store: "Store") -> bool:
        """Svarar på nya meddelanden. False = boten har inga kanaler att lyssna på."""
        active = [r for r in ("prischeck", "legit-check", "bjud-in", "verifiera", "vip-säljhjälp", "köp-vip", "support",
                              "welcome")
                  if self.channel(store, r)]
        if not active:
            log.info("Discord: hittar varken #prischeck eller #legit-check – kör Bygg Discord-servern.")
            return False
        if time.monotonic() >= self.next_invites:
            self.next_invites = time.monotonic() + self.INVITE_CHECK
            if self.cfg.get("discord_referrals", True):
                self.check_invites(store)
            self.sync_reaction_roles(store)
        for role in active:
            channel = self.channels[role]
            key = f"discord:last:{role}"
            last = store.get_setting(key)
            if not last:  # första gången: svara bara på det som skrivs från och med nu
                newest = self.api(self.token, "GET", f"/channels/{channel}/messages?limit=1") or []
                store.set_setting(key, str(newest[0]["id"]) if newest else "0")
                continue
            messages = self.api(self.token, "GET", f"/channels/{channel}/messages?after={last}&limit=20") or []
            for message in sorted(messages, key=lambda m: int(m["id"])):
                store.set_setting(key, str(message["id"]))  # direkt, så att inget besvaras två gånger
                if (message.get("author") or {}).get("bot"):
                    continue
                if role == "welcome":
                    if message.get("type") == 7:  # "X gick med i servern"
                        self.welcome(message, channel, store)
                    continue
                text = str(message.get("content") or "").strip()
                if role == "köp-vip":  # vad som helst (även bara en bild) öppnar köptråden
                    self.buy_vip(message, channel, store)
                    continue
                if role == "support":  # vad som helst öppnar en ticket
                    self.open_ticket(message, channel, store)
                    continue
                if not text:
                    if not (message.get("attachments") or message.get("embeds")) and not self.warned_empty:
                        self.warned_empty = True
                        log.warning("Discord: meddelandena är tomma – slå på Message Content Intent för boten "
                                    "(Developer Portal › Bot › Privileged Gateway Intents).")
                    continue
                self.answer(role, message, text, channel, store)
        if time.monotonic() >= self.next_gate:
            self.next_gate = time.monotonic() + self.GATE_CHECK
            self.sync_gate(store)
        if time.monotonic() >= self.next_threads:
            self.next_threads = time.monotonic() + self.THREAD_CHECK
            self.check_purchases(store)
            self.check_presses(store)
        return True

    # ---- Läs guiden först: ✅ under guiden i #guide låser upp resten av servern ----

    GATE_CHECK = 15          # sekunder mellan kollarna av ✅ under guiden

    def sync_gate(self, store: "Store") -> int:
        """Ger rollen ✅ Medlem till alla som reagerat med ✅ under guiden. Rollen tas aldrig bort igen."""
        channel, guild = self.channel(store, "guide"), self.guild()
        if not channel or not guild:
            return 0
        message = store.get_setting("discord:gate:message")
        if not message:
            pins = self.api(self.token, "GET", f"/channels/{channel}/pins") or []
            gate = next((m for m in pins if (m.get("author") or {}).get("bot") and GATE_MARK in discord_text(m)), None)
            if not gate:
                return 0
            message = str(gate["id"])
            store.set_setting("discord:gate:message", message)
        role = self.member_role(store)
        if not role:
            return 0
        users, after = [], "0"
        try:
            while True:
                page = self.api(self.token, "GET", f"/channels/{channel}/messages/{message}/reactions/"
                                                   f"{urllib.parse.quote(GATE_EMOJI)}?limit=100&after={after}") or []
                users += [str(u["id"]) for u in page if not u.get("bot")]
                if len(page) < 100:
                    break
                after = str(page[-1]["id"])
        except NotifyError as e:
            if e.status == 404:
                store.set_setting("discord:gate:message", "")  # meddelandet borttaget – leta igen
                return 0
            raise
        done = set(json.loads(store.get_setting("discord:gate:done") or "[]"))
        new = [u for u in users if u not in done]
        for user in new:
            try:
                self.api(self.token, "PUT", f"/guilds/{guild}/members/{user}/roles/{role}")
            except NotifyError as e:
                if e.status != 404:  # 404: har lämnat servern
                    raise
            done.add(user)
        if new:
            store.set_setting("discord:gate:done", json.dumps(sorted(done)))
            log.info("Discord: släppte in %d som läst guiden.", len(new))
        return len(new)

    def member_role(self, store: "Store") -> str | None:
        """Id för rollen ✅ Medlem (sparas)."""
        role, guild = store.get_setting("discord:member_role"), self.guild()
        if not role and guild and (role := discord_role(self.token, guild, DISCORD_MEMBER_ROLE, api=self.api)):
            store.set_setting("discord:member_role", role)
        return role or None

    def let_in(self, message: dict, channel: str, store: "Store") -> bool:
        """Någon tryckte på ✅ Jag har läst guiden: ge rollen direkt, så att resten av servern syns."""
        user, guild, role = str(message["author"]["id"]), self.guild(), self.member_role(store)
        if not guild or not role:
            return False
        self.api(self.token, "PUT", f"/guilds/{guild}/members/{user}/roles/{role}")
        done = set(json.loads(store.get_setting("discord:gate:done") or "[]"))
        if user not in done:
            store.set_setting("discord:gate:done", json.dumps(sorted(done | {user})))
            log.info("Discord: släppte in 1 som läst guiden.")
        return True

    # ---- 💳 och 🎫 under de fästa inläggen: samma sak som att skriva i kanalen ----

    def check_presses(self, store: "Store") -> int:
        """Den som trycker på emojin under det fästa inlägget får sin köptråd eller ticket. Trycket tas bort, så att
        man kan trycka igen – och så att samma tryck aldrig räknas två gånger."""
        done = 0
        for role, emoji, start in (("köp-vip", BUY_EMOJI, self.buy_vip), ("support", TICKET_EMOJI, self.open_ticket)):
            channel = self.channel(store, role)
            if not channel:
                continue
            key = f"discord:press:{role}"
            message = store.get_setting(key)
            if not message:
                pins = self.api(self.token, "GET", f"/channels/{channel}/pins") or []
                ours = [m for m in pins if (m.get("author") or {}).get("bot") and emoji in discord_text(m)]
                if not ours:
                    continue
                message = min((str(m["id"]) for m in ours), key=int)
                store.set_setting(key, message)
            path = f"/channels/{channel}/messages/{message}/reactions/{urllib.parse.quote(emoji)}"
            try:
                users = self.api(self.token, "GET", f"{path}?limit=100") or []
            except NotifyError as e:
                if e.status == 404:
                    store.set_setting(key, "")  # inlägget borttaget – leta igen
                    continue
                raise
            for user in users:
                if user.get("bot"):
                    continue
                try:
                    self.api(self.token, "DELETE", f"{path}/{user['id']}")
                except NotifyError as e:
                    log.warning("Discord: kunde inte ta bort ett tryck på knappen (%s)", e.status)
                    continue  # annars skulle samma tryck räknas om och om igen
                start({"author": user}, channel, store)
                done += 1
        return done

    # ---- Köp VIP i Discord (#köp-vip → privat tråd → skärmdump till ägaren i Telegram) ----

    THREAD_CHECK = 15        # sekunder mellan kollarna av köptrådarna
    PURCHASE_DAYS = 7        # en tråd som inte fått någon skärmdump på så här länge slutar läsas

    def telegram_helper(self) -> "LegitListener | None":
        if self.telegram is None:
            token = clean_token(os.environ.get("TELEGRAM_BOT_TOKEN"))
            if token:
                self.telegram = LegitListener(token, self.db_path, self.cfg, [], {},
                                              fixed_chat=os.environ.get("TELEGRAM_CHAT_ID") or None)
        return self.telegram

    def buy_vip(self, message: dict, channel: str, store: "Store") -> str | None:
        """Någon tryckte på knappen eller skrev i #köp-vip: öppna en privat tråd (bara personen och ägaren ser den)
        med pris och betalning. Ger trådens id."""
        author = message.get("author") or {}
        user, name = str(author.get("id")), str(author.get("global_name") or author.get("username") or "Någon")[:40]
        if message.get("id"):  # (inget meddelande om personen tryckte på emojin)
            try:  # kanalen ska vara tom – bara den fästa förklaringen
                self.api(self.token, "DELETE", f"/channels/{channel}/messages/{message['id']}")
            except NotifyError:
                pass
        key = f"dpay:user:{user}"
        state = json.loads(store.get_setting(key) or "{}")
        if state.get("thread") and state.get("status") in ("betalar", "väntar"):
            try:
                self.api(self.token, "POST", f"/channels/{state['thread']}/messages", {
                    "content": f"<@{user}> din köptråd är här 👇", "allowed_mentions": {"users": [user]}})
                return str(state["thread"])
            except NotifyError:
                pass  # tråden är borttagen – gör en ny
        thread = self.api(self.token, "POST", f"/channels/{channel}/threads", {
            "name": f"VIP – {name}"[:90], "type": 12, "invitable": False, "auto_archive_duration": 10080})
        thread_id = str((thread or {}).get("id") or "")
        if not thread_id:
            return None
        self.api(self.token, "PUT", f"/channels/{thread_id}/thread-members/{user}")
        owner_added = self.add_owner(thread_id, store)
        pay = pay_text(self.cfg, (store.get_setting("join:payinfo") or "").strip())
        lines = [f"💎 **Köp VIP** – <@{user}>, den här tråden ser bara du och ägaren.", ""]
        if card := self.card_link(store, user):
            lines += [card, "", "**Eller Swish:**"]
        lines += [f"**1. Betala:** {pay}" if pay else "**1. Betala** enligt instruktionerna från ägaren.",
                  "**2. Skicka en skärmdump** på betalningen här i tråden.",
                  "**3.** När betalningen är godkänd får du en inbjudan till Telegram-gruppen här – där kommer fynden.",
                  "", "🎟️ Har du en rabattkod (VIP50-…)? Skriv den här först, så betalar du halva priset."]
        sent = self.api(self.token, "POST", f"/channels/{thread_id}/messages", {
            "content": "\n".join(lines)[:2000], "allowed_mentions": {"users": [user]}})
        store.set_setting(key, json.dumps({"thread": thread_id, "name": name, "status": "betalar",
                                           "last": str((sent or {}).get("id") or "0"), "since": int(time.time()),
                                           "owner_added": owner_added}, ensure_ascii=False))
        log.info("Discord-köp: öppnade en köptråd")
        return thread_id

    def owner_id(self, store: "Store") -> str | None:
        """Discord-id för serverns ägare (sparas), så att ägaren kan läggas till i de privata trådarna."""
        saved = store.get_setting("discord:owner")
        if saved:
            return saved
        guild = self.guild()
        owner = str((self.api(self.token, "GET", f"/guilds/{guild}") or {}).get("owner_id") or "") if guild else ""
        if owner:
            store.set_setting("discord:owner", owner)
        return owner or None

    def add_owner(self, thread: str, store: "Store") -> bool:
        """Lägger till ägaren i en privat tråd – annars syns den inte i ägarens kanallista."""
        try:
            owner = self.owner_id(store)
            if not owner:
                return False
            self.api(self.token, "PUT", f"/channels/{thread}/thread-members/{owner}")
            return True
        except NotifyError as e:
            log.warning("Discord: kunde inte lägga till ägaren i tråden (%s)", e.status)
            return False

    def thread_link(self, thread) -> str | None:
        guild = self.guild()
        return f"https://discord.com/channels/{guild}/{thread}" if guild and thread else None

    # ---- Support: #support → privat ticket-tråd med ägaren, besked i Telegram ----

    def open_ticket(self, message: dict, channel: str, store: "Store") -> str | None:
        """Någon tryckte på knappen eller skrev i #support: en privat tråd som bara personen och ägaren ser. Det som
        skrevs flyttas dit. Ger trådens id."""
        author = message.get("author") or {}
        user, name = str(author.get("id")), str(author.get("global_name") or author.get("username") or "Någon")[:40]
        text = str(message.get("content") or "").strip()
        files = [str(a.get("url")) for a in message.get("attachments") or [] if a.get("url")]
        if message.get("id"):  # (inget meddelande om personen tryckte på emojin)
            try:  # kanalen ska vara tom – bara den fästa förklaringen
                self.api(self.token, "DELETE", f"/channels/{channel}/messages/{message['id']}")
            except NotifyError:
                pass
        question = "\n".join(([f"> {line}" for line in text.splitlines()[:15]] if text else []) + files[:4])[:1500]
        key = f"ticket:user:{user}"
        state = json.loads(store.get_setting(key) or "{}")
        if state.get("thread"):
            try:  # redan en ticket: fortsätt i den
                self.api(self.token, "POST", f"/channels/{state['thread']}/messages", {
                    "content": f"<@{user}> skrev i #support:\n{question}" if question else f"<@{user}> din ticket är här 👇",
                    "allowed_mentions": {"users": [user]}})
                if question:  # bara ett nytt tryck på knappen är inget att meddela ägaren om
                    self.notify_ticket(state["thread"], name, text, store, new=False)
                return str(state["thread"])
            except NotifyError:
                pass  # tråden är borttagen – gör en ny
        number = int(store.get_setting("ticket:count") or 0) + 1
        store.set_setting("ticket:count", str(number))
        thread = self.api(self.token, "POST", f"/channels/{channel}/threads", {
            "name": f"Ticket #{number} – {name}"[:90], "type": 12, "invitable": False, "auto_archive_duration": 10080})
        thread_id = str((thread or {}).get("id") or "")
        if not thread_id:
            return None
        self.api(self.token, "PUT", f"/channels/{thread_id}/thread-members/{user}")
        self.add_owner(thread_id, store)
        self.api(self.token, "POST", f"/channels/{thread_id}/messages", {
            "content": "\n".join([f"🎫 **Ticket #{number}** – <@{user}>, den här tråden ser bara du och ägaren.", ""]
                                 + ([f"**Din fråga:**\n{question}", ""] if question else [])
                                 + ["Beskriv gärna problemet så noga du kan (skicka bilder om det hjälper). "
                                    "Ägaren svarar här så snart som möjligt."])[:2000],
            "allowed_mentions": {"users": [user]}})
        store.set_setting(key, json.dumps({"thread": thread_id, "name": name, "number": number,
                                           "since": int(time.time())}, ensure_ascii=False))
        self.notify_ticket(thread_id, name, text, store, new=True, number=number)
        log.info("Discord: öppnade en support-ticket")
        return thread_id

    # ---- Partnerskap: knappen i #partnerskap → formulär → privat tråd med ägaren, besked i Telegram ----

    def open_partner(self, message: dict, channel: str, store: "Store") -> str | dict | None:
        """Någon skickade formuläret i #partnerskap (message["form"]: tiktok, followers, idea). Ger trådens id, eller
        ett svar till personen om uppgifterna inte räcker."""
        author, form = message.get("author") or {}, message.get("form") or {}
        user, name = str(author.get("id")), str(author.get("global_name") or author.get("username") or "Någon")[:40]
        account, followers = tiktok_name(form.get("tiktok")), follower_count(form.get("followers"))
        if not account or followers is None:
            wrong = "TikTok-namnet, t.ex. @namn" if not account else "antalet följare med siffror, t.ex. 850"
            return {"content": f"Jag kunde inte läsa {wrong}. Tryck på knappen och försök igen."}
        if followers <= PARTNER_FOLLOWERS:
            return {"content": f"Tack för intresset! Partnerskap är för dig med över {PARTNER_FOLLOWERS} följare på TikTok. "
                               "Kom gärna tillbaka när du har nått dit."}
        idea = str(form.get("idea") or "").strip()[:1000]
        shown = f"{followers:,}".replace(",", " ")
        facts = [f"**TikTok:** <https://www.tiktok.com/@{account}>", f"**Följare:** {shown}"] + (
            ["**Idé:**"] + [f"> {line}" for line in idea.splitlines()[:15]] if idea else [])
        key = f"partner:user:{user}"
        state = json.loads(store.get_setting(key) or "{}")
        if state.get("thread"):
            try:  # redan en tråd: fortsätt i den
                self.api(self.token, "POST", f"/channels/{state['thread']}/messages", {
                    "content": "\n".join([f"<@{user}> din partnertråd är här 👇", ""] + facts)[:2000],
                    "allowed_mentions": {"users": [user]}})
                return str(state["thread"])
            except NotifyError:
                pass  # tråden är borttagen – gör en ny
        thread = self.api(self.token, "POST", f"/channels/{channel}/threads", {
            "name": f"Partner – {name}"[:90], "type": 12, "invitable": False, "auto_archive_duration": 10080})
        thread_id = str((thread or {}).get("id") or "")
        if not thread_id:
            return None
        self.api(self.token, "PUT", f"/channels/{thread_id}/thread-members/{user}")
        self.add_owner(thread_id, store)
        self.api(self.token, "POST", f"/channels/{thread_id}/messages", {
            "content": "\n".join([f"🤝 **Partnerskap** – <@{user}>, den här tråden ser bara du och ägaren.", ""] + facts
                                 + ["", "Ägaren svarar här så snart som möjligt."])[:2000],
            "allowed_mentions": {"users": [user]}})
        store.set_setting(key, json.dumps({"thread": thread_id, "name": name, "since": int(time.time())}, ensure_ascii=False))
        log.info("Discord: en ny partnerförfrågan")
        tg = self.telegram_helper()
        if tg and tg.owner(store):
            lines = [f"<b>🤝 Ny partnerförfrågan</b> från {escape(name, quote=False)}",
                     f'TikTok: <a href="https://www.tiktok.com/@{account}">@{account}</a>, uppger {shown} följare']
            if idea:
                lines.append(f"💬 {escape(idea[:300], quote=False)}")
            if link := self.thread_link(thread_id):
                lines.append(f'<a href="{escape(link)}">Öppna i Discord</a>')
            tg.to_applications(store, "sendMessage", {"text": "\n".join(lines), "parse_mode": "HTML",
                                                      "link_preview_options": {"is_disabled": True}})
        return thread_id

    def notify_ticket(self, thread: str, name: str, text: str, store: "Store", new: bool, number: int = 0) -> None:
        """Besked till ägarens ansökningschatt i Telegram med en länk direkt till ticketen."""
        tg = self.telegram_helper()
        if not tg or not tg.owner(store):
            return
        link = self.thread_link(thread)
        lines = [(f"<b>🎫 Ny support-ticket #{number}</b> från " if new else "<b>🎫 Nytt i ticketen</b> från ")
                 + escape(name, quote=False)]
        if text:
            lines.append(f"💬 {escape(text[:300], quote=False)}")
        if link:
            lines.append(f'<a href="{escape(link)}">Öppna i Discord</a>')
        tg.to_applications(store, "sendMessage", {"text": "\n".join(lines), "parse_mode": "HTML",
                                                  "link_preview_options": {"is_disabled": True}})

    def card_link(self, store: "Store", user: str, discount: bool = False) -> str:
        """Kortbetalning via Stripe för den här personen (tom text utan Stripe)."""
        key = stripe_key()
        if not key:
            return ""
        stripe = Stripe(key, self.cfg)
        try:
            url = stripe.checkout_link(store, f"dc:{user}", discount)
        except (NotifyError, OSError) as e:
            log.warning("Stripe: kunde inte skapa en betallänk (%s)", getattr(e, "status", type(e).__name__))
            return ""
        if not url:
            return ""
        return (f"💳 **Betala med kort / Apple Pay** – {stripe.price_text()}" + (" (första perioden halva priset)" if discount
                else "") + f", avsluta när du vill: <{url}>\nDå får du inbjudan till Telegram-gruppen här direkt, utan skärmdump.")

    def check_purchases(self, store: "Store") -> None:
        """Läser köptrådarna (skärmdumpar, rabattkoder) och skriver ägarens beslut i dem."""
        failed = None
        for key, raw in store.settings_starting_with("dpay:user:"):
            try:
                state, before = json.loads(raw or "{}"), json.loads(raw or "{}")
            except ValueError:
                continue
            user, thread = key.rsplit(":", 1)[1], state.get("thread")
            if not thread:
                continue
            old = time.time() - int(state.get("since") or 0) > self.PURCHASE_DAYS * 86400
            try:
                if state.get("notify"):
                    self.purchase_result(user, state, store)
                elif old and state.get("status") == "betalar":
                    state["status"] = "gammal"
                elif not old and state.get("status") in ("betalar", "väntar"):  # (gamla som väntar: ägaren kan
                    if not state.get("owner_added"):                             # fortfarande godkänna dem)
                        state["owner_added"] = self.add_owner(thread, store)  # äldre trådar: lades inte till förr
                    self.read_purchase_thread(user, state, before, store)
                else:
                    continue
            except NotifyError as e:
                if e.status in (403, 404):  # tråden är borttagen
                    if state.get("notify") and state.get("status") == "godkänd":
                        self.thread_gone(state, store)
                    state.update(status="borta", notify=False)
                else:
                    failed = failed or e  # nytt försök nästa gång – men de andra köparna ska inte behöva vänta
            except OSError as e:
                failed = failed or e
            self.save_purchase(user, state, before, store)
        if failed:
            raise failed

    def save_purchase(self, user: str, state: dict, before: dict, store: "Store") -> None:
        """Sparar det som ändrats i köpet sedan before. Har ägaren under tiden godkänt, nekat eller återkallat i
        Telegram gäller ägarens beslut – annars skulle det skrivas över och köparen aldrig få svar."""
        key = f"dpay:user:{user}"
        fresh = json.loads(store.get_setting(key) or "{}")
        decision = ("status", "link", "notify", "revoked", "resent", "last_revoked", "had_link")
        decided = any(fresh.get(k) != before.get(k) for k in decision)
        for k in set(before) | set(state):
            if state.get(k) == before.get(k) or (decided and k in decision):
                continue
            if k in state:
                fresh[k] = state[k]
            else:
                fresh.pop(k, None)
        store.set_setting(key, json.dumps(fresh, ensure_ascii=False))
        for d in (state, before):
            d.clear()
            d.update(fresh)

    def thread_gone(self, state: dict, store: "Store") -> None:
        """Köpet är godkänt men köptråden är borttagen: ge ägaren länken, så att köparen ändå kan få den."""
        tg = self.telegram_helper()
        if tg:
            tg.to_applications(store, "sendMessage", {"parse_mode": "HTML", "link_preview_options": {"is_disabled": True},
                "text": f"<b>⚠️ Kunde inte skicka inbjudan till {escape(str(state.get('name') or 'köparen'), quote=False)}</b>\n"
                        "Köptråden i Discord är borttagen. Skicka länken själv (den fungerar en gång):\n"
                        f"{escape(str(state.get('link')), quote=False)}"})

    def purchase_result(self, user: str, state: dict, store: "Store") -> None:
        if state.get("revoked") and state.get("status") == "betalar":
            text = "\n".join([
                (f"🚫 <@{user}> inbjudan till Telegram-gruppen är **återkallad** – betalningen stämmer inte med priset."
                 if state.get("had_link") else
                 f"🚫 <@{user}> betalningen kan inte godkännas – den stämmer inte med priset."),
                f"VIP kostar **{vip_price(self.cfg)} kr**. Halva priset gäller bara med en giltig rabattkod (VIP50-…).",
                "Swisha resterande belopp och skicka en **skärmdump** här i tråden, så får du en ny inbjudan."])
        elif state.get("status") == "godkänd":
            verify = self.channels.get("verifiera") or self.channel(store, "verifiera")
            text = "\n".join([
                f"✅ <@{user}> betalningen är godkänd – välkommen som 💎 VIP!",
                f"👉 Gå med i Telegram-gruppen här (länken fungerar en gång): {state.get('link')}",
                "Fynden kommer där dygnet runt. Vill du ha 💎 VIP-rollen här också: skriv **/discord** privat till "
                "Telegram-boten och klistra in koden i " + (f"<#{verify}>." if verify else "#verifiera.")])
        else:
            text = (f"<@{user}> betalningen kunde inte godkännas. Svara här om något blev fel, så tittar ägaren på det.")
        self.api(self.token, "POST", f"/channels/{state['thread']}/messages",
                 {"content": text, "allowed_mentions": {"users": [user]}})
        state["notify"] = False
        log.info("Discord-köp: skrev beslutet i köptråden")

    def read_purchase_thread(self, user: str, state: dict, before: dict, store: "Store") -> None:
        messages = self.api(self.token, "GET", f"/channels/{state['thread']}/messages?after={state.get('last') or 0}&limit=20") or []
        for message in sorted(messages, key=lambda m: int(m["id"])):
            if state.get("status") not in ("betalar", "väntar"):
                return  # ägaren bestämde sig medan tråden lästes
            state["last"] = str(message["id"])
            author = message.get("author") or {}
            if author.get("bot") or str(author.get("id")) != user:
                continue  # ägarens egna svar i tråden lämnas ifred
            text = str(message.get("content") or "")
            images = [a for a in message.get("attachments") or []
                      if str(a.get("content_type") or "").startswith(("image/", "application/pdf"))]
            code = REFERRAL_CODE.search(text)
            if images and code and not state.get("discount") and store.redeem_referral_code(code.group(0), -int(user)):
                state["discount"] = code.group(0).upper()  # koden skrevs tillsammans med skärmdumpen
            elif not state.get("discount") and (code or CODE_ATTEMPT.search(text)):
                state["badcode"] = True
            if images:
                if self.forward_payment(user, state, images[0], text, store):
                    state["status"] = "väntar"
                    reply = "✅ Tack! Skärmdumpen är skickad till ägaren. Du får svar här när den är kollad."
                    if not state.get("discount") and (code or CODE_ATTEMPT.search(text)):
                        reply += "\n\n" + bad_code_text(self.cfg, "**", "**")
                else:
                    reply = "Något gick fel när skärmdumpen skulle skickas – försök igen om en stund."
            elif state.get("discount") and (code or CODE_ATTEMPT.search(text)):
                reply = "🎟️ Din rabattkod är redan registrerad – betala halva priset och skicka skärmdumpen här."
            elif code and store.redeem_referral_code(code.group(0), -int(user)):
                state["discount"] = code.group(0).upper()
                state.pop("badcode", None)
                reply = (f"🎟️ Rabattkoden gäller – du betalar **halva priset: {reduced_price(self.cfg)} kr**. "
                         "Betala och skicka skärmdumpen här.")
                if card := self.card_link(store, user, discount=True):
                    reply += "\n" + card
            elif code or CODE_ATTEMPT.search(text):
                reply = bad_code_text(self.cfg, "**", "**")
            elif state.get("status") == "väntar":
                continue  # skärmdumpen är redan skickad – vanligt snack
            else:
                reply = "📸 Skicka en **skärmdump** (bild) på betalningen här i tråden."
            self.save_purchase(user, state, before, store)  # före svaret – annars läses meddelandet om vid ett fel
            self.api(self.token, "POST", f"/channels/{state['thread']}/messages", {
                "content": reply, "message_reference": {"message_id": str(message["id"]), "fail_if_not_exists": False},
                "allowed_mentions": {"parse": []}})

    def forward_payment(self, user: str, state: dict, image: dict, text: str, store: "Store") -> bool:
        """Skärmdumpen till ägarens ansökningschatt i Telegram, med ✅ Godkänn och ❌ Neka."""
        tg = self.telegram_helper()
        if not tg or not tg.owner(store):
            log.warning("Discord-köp: hittar inte ägaren i Telegram – kan inte skicka skärmdumpen")
            return False
        name = str(state.get("name") or "Någon")
        caption = "\n".join([f"<b>💸 VIP-köp från Discord:</b> {escape(name, quote=False)}"]
                            + expected_payment(self.cfg, state.get("discount"), bool(state.get("badcode")))
                            + (["🔁 Nytt försök – du återkallade/stoppade köparens förra betalning"]
                               if state.get("revoked") else [])
                            + ([f"💬 {escape(text[:200], quote=False)}"] if text.strip() else [])
                            + ([f'🧵 <a href="{escape(link)}">Öppna köptråden i Discord</a>']
                               if (link := self.thread_link(state.get("thread"))) else [])
                            + ["Godkänn? Köparen får då en inbjudan till gruppen i Discord."])
        buttons = {"inline_keyboard": [[{"text": "✅ Godkänn", "callback_data": f"dpay:ok:{user}"},
                                        {"text": "❌ Neka", "callback_data": f"dpay:no:{user}"}]]}
        url = str(image.get("url") or "")
        if tg.to_applications(store, "sendPhoto", {"photo": url, "caption": caption, "parse_mode": "HTML",
                                                   "reply_markup": buttons}):
            log.info("Discord-köp: skickade en skärmdump till ägaren")
            return True
        return tg.to_applications(store, "sendMessage", {  # t.ex. en pdf: länken i stället
            "text": caption + f"\n📎 <a href=\"{escape(url)}\">Skärmdumpen</a>", "parse_mode": "HTML",
            "reply_markup": buttons})

    def welcome(self, message: dict, channel: str, store: "Store | None" = None) -> None:
        user = str((message.get("author") or {}).get("id"))
        if store:
            self.forget_roles(user, store)
        mentions = {name: self.channels.get(name) for name in ("prischeck", "legit-check")}
        lines = [f"👋 Välkommen <@{user}>!",
                 "Läs reglerna och säg hej i #snack."]
        if mentions["prischeck"]:
            lines.append(f"💰 Prova gratis prischeck i <#{mentions['prischeck']}> – skriv bara ett plagg.")
        if mentions["legit-check"]:
            lines.append(f"🔍 Osäker på om något är äkta? Klistra in Vinted-länken i <#{mentions['legit-check']}>.")
        weekly = self.cfg.get("giveaway", True) and (self.cfg.get("giveaway_new", True) or store and store.get_setting("giveaway:message"))
        tiktok = store and any(json.loads(v).get("status") == "öppen" for _, v in store.settings_starting_with("ttg:2"))
        if store and (weekly or tiktok) and (giveaway := self.channel(store, "giveaway")):
            lines.append(f"🎁 Var med i {'vår' if tiktok else 'veckans'} giveaway i <#{giveaway}> – vinn VIP!")
        self.api(self.token, "POST", f"/channels/{channel}/messages", {
            "content": "\n".join(lines), "allowed_mentions": {"users": [user]},
            "message_reference": {"message_id": str(message["id"]), "fail_if_not_exists": False}})
        log.info("Discord: hälsade en ny medlem välkommen")

    def forget_roles(self, user: str, store: "Store") -> None:
        """Den som lämnar servern förlorar sina roller. Kommer hen tillbaka ska ✅ Medlem och de valda rollerna delas
        ut igen – annars tror boten att det redan är gjort, och personen blir utelåst."""
        for key in ["discord:gate:done"] + [k for k, _ in store.settings_starting_with("discord:react:")]:
            known = json.loads(store.get_setting(key) or "[]")
            if user in known:
                store.set_setting(key, json.dumps([u for u in known if u != user]))
                self.next_roles = 0.0  # läs alla reaktioner igen, även om antalet är detsamma

    def is_vip(self, store: "Store", user: str) -> bool:
        """Har personen rollen 💎 VIP? (kollas högst var 10:e minut per person)"""
        known, when = self.vip_cache.get(user, (False, -1e9))
        if time.monotonic() - when < 600:
            return known
        guild = self.guild()
        role = store.get_setting("discord:vip_role") or (discord_role(self.token, guild, api=self.api) if guild else None)
        known = False
        if guild and role:
            store.set_setting("discord:vip_role", role)
            try:
                member = self.api(self.token, "GET", f"/guilds/{guild}/members/{user}") or {}
                known = role in [str(r) for r in member.get("roles") or []]
            except NotifyError:
                known = False
        self.vip_cache[user] = (known, time.monotonic())
        return known

    def sell_help(self, message: dict, text: str, channel: str, store: "Store") -> None:
        """#vip-säljhjälp: Vinted-länk → färdig annonstext med prisförslag."""
        user = str((message.get("author") or {}).get("id"))
        item_id = item_id_in(text)
        if not item_id:
            reply = "Klistra in en Vinted-länk (vinted.se/items/…) så gör jag en annonstext."
        else:
            listing = None
            if self.helper._budget(("sälj", user)):
                try:
                    body = self.helper.client.fetch_listing_page(item_id)
                    listing = parse_listing(body, self.helper.client.base, item_id) if body else None
                except FetchError:
                    pass
            info = store.deal_info(item_id)
            if not listing and not info:
                reply = "Hittade inte annonsen – den kan vara borttagen. Prova igen om en stund."
            else:
                msg = sell_text_message(listing, info, f"https://www.{self.cfg['domain']}/items/{item_id}")
                text_lines = [line for line in msg.lines]
                reply = "**📝 Säljtext** – kopiera och klistra in:\n```\n" + "\n".join(text_lines)[:1800] + "\n```"
        self.api(self.token, "POST", f"/channels/{channel}/messages", {
            "content": reply, "allowed_mentions": {"parse": []},
            "message_reference": {"message_id": str(message["id"]), "fail_if_not_exists": False}})

    # ---- Roller man väljer själv i #välj-roller ----

    def sync_reaction_roles(self, store: "Store") -> int:
        """Ger rollen till dem som reagerat med emojin och tar bort den från dem som tagit bort sin reaktion."""
        channel, guild = self.channel(store, "välj-roller"), self.guild()
        if not channel or not guild:
            return 0
        pins = self.api(self.token, "GET", f"/channels/{channel}/pins") or []
        message = next((m for m in pins if (m.get("author") or {}).get("bot")), None)
        if not message:
            return 0
        role_ids = {r.get("name"): str(r["id"]) for r in self.api(self.token, "GET", f"/guilds/{guild}/roles") or []}
        changes = 0
        # Inlägget visar hur många som tryckt på varje emoji. Läs bara vilka det är när antalet ändrats (och alla en
        # gång i halvtimmen) – annars säger Discord ifrån för att anropen är för många. Reaktionerna följer inte med
        # i listan över fästa inlägg, så inlägget måste hämtas för sig.
        full = self.api(self.token, "GET", f"/channels/{channel}/messages/{message['id']}")
        known = isinstance(full, dict) and bool(full.get("id"))
        counts = {str((r.get("emoji") or {}).get("name")): int(r.get("count") or 0) for r in (full.get("reactions") or [] if known else [])}
        everything = not known or time.monotonic() >= self.next_roles
        if everything:
            self.next_roles = time.monotonic() + self.ROLES_CHECK
        for emoji, name in REACTION_ROLES.items():
            role = role_ids.get(name)
            if not role or not (everything or self.role_counts.get(emoji) != counts.get(emoji, 0)):
                continue
            path = f"/channels/{channel}/messages/{message['id']}/reactions/{urllib.parse.quote(emoji)}?limit=100"
            users = page = self.api(self.token, "GET", path) or []
            while len(page) == 100:  # Discord ger högst 100 åt gången
                page = self.api(self.token, "GET", f"{path}&after={page[-1]['id']}") or []
                users = users + page
            now = {str(u["id"]) for u in users if not u.get("bot")}
            key = f"discord:react:{emoji}"
            before = set(json.loads(store.get_setting(key) or "[]"))
            for user in now - before:
                try:
                    self.api(self.token, "PUT", f"/guilds/{guild}/members/{user}/roles/{role}")
                except NotifyError as e:
                    if e.status != 404:
                        raise
                    continue  # har lämnat servern men reaktionen finns kvar – de andra ska få sina roller ändå
                changes += 1
            for user in before - now:
                try:
                    self.api(self.token, "DELETE", f"/guilds/{guild}/members/{user}/roles/{role}")
                except NotifyError:
                    pass  # personen har lämnat servern
                changes += 1
            store.set_setting(key, json.dumps(sorted(now)))
            self.role_counts[emoji] = counts.get(emoji, 0)
        if changes:
            log.info("Discord: uppdaterade %d valda roller.", changes)
        return changes

    # ---- VIP-rollen: kod från /discord i Telegram ----

    def verify(self, message: dict, text: str, channel: str, store: "Store") -> None:
        user = str((message.get("author") or {}).get("id"))
        code = re.search(r"\bDC-[A-Z0-9]{6}\b", text, re.I)
        try:  # koden ska inte ligga kvar synlig för andra
            self.api(self.token, "DELETE", f"/channels/{channel}/messages/{message['id']}")
        except NotifyError:
            pass
        guild = self.guild()
        role = store.get_setting("discord:vip_role") or (discord_role(self.token, guild, api=self.api) if guild else None)
        if code and role and store.claim_discord_link(code.group(0), user) is not None:
            store.set_setting("discord:vip_role", role)
            self.api(self.token, "PUT", f"/guilds/{guild}/members/{user}/roles/{role}")
            discord_set_vip_nick(self.token, guild, user, True, api=self.api)
            reply = f"✅ <@{user}> är nu **💎 VIP**! Välkommen till VIP-snacket."
            log.info("Discord: en VIP-medlem kopplade sitt konto")
        elif not role:
            reply = "VIP-rollen finns inte än – be ägaren köra Bygg Discord-servern."
            log.warning("Discord: hittar ingen roll som heter %s – kör Bygg Discord-servern.", DISCORD_VIP_ROLE)
        else:
            log.info("Discord: en kod i #verifiera stämde inte (%s)", "ingen kod i meddelandet" if not code else
                     "okänd eller redan använd av någon annan")
            reply = (f"<@{user}> koden stämmer inte. Skriv **/discord** privat till Telegram-boten för att få din kod "
                     "(bara för VIP-medlemmar).")
        self.api(self.token, "POST", f"/channels/{channel}/messages",
                 {"content": reply, "allowed_mentions": {"users": [user]}})

    # ---- Bjud in 5 → halva priset på VIP ----

    def invite_counts(self, store: "Store") -> dict[str, int]:
        return invite_counts(store)

    def check_invites(self, store: "Store") -> list[str]:
        """Läser serverns inbjudningar och ger rabattkod till dem som nått REFERRALS. Returnerar nya vinnare."""
        guild = self.guild()
        if not guild:
            return []
        self.join_link = next((v for _, v in store.settings_starting_with("join:link:")), "")
        for invite in self.api(self.token, "GET", f"/guilds/{guild}/invites") or []:
            inviter = str((invite.get("inviter") or {}).get("id") or "")
            key = f"discord:invite:{invite.get('code')}"
            owner, _, seen = (store.get_setting(key) or ":0").partition(":")
            seen = int(seen or 0)
            if (invite.get("inviter") or {}).get("bot"):
                inviter = owner  # en länk som boten gjort åt en medlem, se my_link
            if not inviter:
                continue
            # Inbjudningar som tas bort eller går ut försvinner ur listan – det sparade antalet ligger kvar.
            store.set_setting(key, f"{inviter}:{max(seen, int(invite.get('uses') or 0))}")
        winners = []
        for inviter, count in self.invite_counts(store).items():
            if count >= self.REFERRALS and not store.referral_code(inviter):
                code = store.add_referral_code(inviter)
                winners.append(inviter)
                self.send_code(inviter, code)
                if role := discord_role(self.token, guild, DISCORD_INVITER_ROLE, api=self.api):
                    try:
                        self.api(self.token, "PUT", f"/guilds/{guild}/members/{inviter}/roles/{role}")
                    except NotifyError:
                        pass
                if channel := self.channels.get("bjud-in"):
                    self.api(self.token, "POST", f"/channels/{channel}/messages", {
                        "content": f"🎉 <@{inviter}> har bjudit in {self.REFERRALS} personer och får VIP för "
                                   "**halva priset**! Bjud in du också – skriv något här för att se hur många du har.",
                        "allowed_mentions": {"users": [inviter]}})
                log.info("Discord: en medlem nådde %d inbjudningar och fick en rabattkod.", self.REFERRALS)
        return winners

    def send_code(self, user: str, code: str) -> bool:
        """Skickar rabattkoden privat. False om personen inte tar emot privata meddelanden."""
        link = f"\n👉 Ansök här: <{self.join_link}>" if self.join_link else ""
        try:
            dm = self.api(self.token, "POST", "/users/@me/channels", {"recipient_id": user})
            self.api(self.token, "POST", f"/channels/{dm['id']}/messages", {"content": (
                f"🎉 **Grattis!** {self.REFERRALS} personer har gått med via din inbjudan.\n"
                f"Din rabattkod för VIP – **halva priset**: `{code}`\n"
                "Ansök till Telegram-gruppen och skriv koden till boten innan du betalar. Koden fungerar en gång."
                + link)})
            return True
        except (NotifyError, KeyError, TypeError):
            return False

    def my_link(self, message: dict, channel: str, store: "Store") -> dict | None:
        """Någon tryckte på 🔗 Hämta min länk: en egen inbjudningslänk som aldrig går ut. Boten skapar den, och den som
        tryckte sparas som ägare, så att de som går med räknas till hen. Ger svaret (syns bara för personen)."""
        user = str(message["author"]["id"])
        key = f"discord:mylink:{user}"
        code = store.get_setting(key)
        if code:
            try:
                self.api(self.token, "GET", f"/invites/{code}")
            except NotifyError as e:
                if e.status != 404:
                    raise
                code = None  # länken är borttagen – gör en ny
        if not code:
            # Länken går till #guide, den enda kanalen som den som är ny ser.
            made = self.api(self.token, "POST", f"/channels/{self.channel(store, 'guide') or channel}/invites",
                            {"max_age": 0, "max_uses": 0, "unique": True}) or {}
            code = str(made.get("code") or "")
            if not code:
                return None
            store.set_setting(f"discord:invite:{code}", f"{user}:0")
            store.set_setting(key, code)
            log.info("Discord: gjorde en inbjudningslänk åt en medlem")
        url, count, reward = f"https://discord.gg/{code}", self.invite_counts(store).get(user, 0), store.referral_code(user)
        return {"content": url, "embeds": [{"title": "🔗 Din egen inbjudningslänk", "color": DISCORD_GOLD, "description": "\n".join([
            "**Mobil:** håll fingret på länken här ovanför och välj kopiera.",
            f"**Dator:** peka på rutan och tryck på kopieringssymbolen.\n```\n{url}\n```",
            f"🎟️ Din rabattkod för VIP: `{reward}`" if reward else
            f"📨 **{min(count, self.REFERRALS)} av {self.REFERRALS}** har gått med. När alla {self.REFERRALS} är med får du "
            "VIP för halva priset."])}]}

    def invite_status(self, message: dict, channel: str, store: "Store") -> None:
        user = str((message.get("author") or {}).get("id"))
        count = self.invite_counts(store).get(user, 0)
        if store.referral_code(user):
            sent = self.send_code(user, store.referral_code(user))
            lines = ["🎟️ Du har redan fått din rabattkod – " + ("jag skickade den igen i ett privat meddelande."
                     if sent else "men jag kan inte skicka privata meddelanden till dig. Slå på *Tillåt direktmeddelanden "
                     "från servermedlemmar* (högerklicka servern › Integritetsinställningar) och skriv här igen.")]
        else:
            left = self.REFERRALS - count
            lines = [f"📨 Du har bjudit in **{count} av {self.REFERRALS}** som gått med.",
                     f"Bjud in {left} till så får du **VIP för halva priset**!",
                     "Så gör du: tryck på **Hämta min länk** under det fästa inlägget här och skicka länken till "
                     "kompisar. Bara de som går med via *din* länk räknas."]
        self.api(self.token, "POST", f"/channels/{channel}/messages", {
            "content": "\n".join(lines),
            "message_reference": {"message_id": str(message["id"]), "fail_if_not_exists": False},
            "allowed_mentions": {"parse": []}})

    def answer(self, role: str, message: dict, text: str, channel: str, store: "Store") -> None:
        user = str((message.get("author") or {}).get("id"))
        self.join_link = next((v for _, v in store.settings_starting_with("join:link:")), "")
        if role == "verifiera":
            self.verify(message, text, channel, store)
            return
        if role == "vip-säljhjälp":
            self.sell_help(message, text, channel, store)
            return
        if role == "köp-vip":
            self.buy_vip(message, channel, store)
            return
        if role == "support":
            self.open_ticket(message, channel, store)
            return
        if role == "bjud-in":
            now = time.monotonic()
            if now - self.helper.last_by_user.get(("bjud-in", user), -1e9) >= 5:  # spamskydd
                self.helper.last_by_user[("bjud-in", user)] = now
                self.invite_status(message, channel, store)
            return
        item_id = item_id_in(text) if role == "legit-check" else None
        if role == "legit-check" and not item_id:
            return  # vanligt snack eller bilder – det svarar medlemmarna på
        today = datetime.now(STOCKHOLM).date().isoformat()
        key = f"discord:{'legit' if item_id else 'pris'}:{today}:{user}"
        vip = self.is_vip(store, user)
        used = 0 if vip else int(store.get_setting(key) or 0)
        what = "legitcheckar" if item_id else "prischeckar"
        link = next((v for _, v in store.settings_starting_with("join:link:")), "")
        upsell = f"Obegränsat – och fynden direkt i mobilen – i VIP: <{link}>" if link else "Obegränsat i VIP."
        left_text = lambda n: "_♾️ Obegränsat för 💎 VIP_" if vip else f"_{self.PER_DAY - n} gratis kvar idag. {upsell}_"
        if used >= self.PER_DAY:
            if used > self.PER_DAY:
                return  # redan tillsagd idag
            title, lines = ("🔍 Legitcheck" if item_id else "💰 Prischeck"), [
                f"Du har använt dina {self.PER_DAY} gratis {what} idag – nya i morgon.", upsell]
            store.set_setting(key, str(used + 1))
        elif item_id:
            msg = self.helper.legit_message(item_id, user)
            if not msg:
                return
            title, lines = msg.title, msg.lines + [f"🔗 <{msg.url}>"]
            used += 1
            if not vip:
                store.set_setting(key, str(used))
            lines.append(left_text(used))
        else:
            title = "💰 Prischeck"
            lines, url = self.helper.price_lines(text, user,
                                                 "Skriv märke och modell, t.ex. Moncler Maya eller Stone Island tröja.")
            if url:
                used += 1
                if not vip:
                    store.set_setting(key, str(used))
                lines = lines + [f"🔗 <{url}>", left_text(used)]
        self.api(self.token, "POST", f"/channels/{channel}/messages", {
            "content": (f"**{title}**\n" + "\n".join(lines))[:2000],
            "message_reference": {"message_id": str(message["id"]), "fail_if_not_exists": False},
            "allowed_mentions": {"parse": []}})


RESELL_TIPS = [
    "Fota plaggen i dagsljus mot en ljus vägg – bilder säljer mer än text.",
    "Ta alltid bild på etiketten och tvättlappen. Köpare letar efter dem för att se att plagget är äkta.",
    "Titeln ska innehålla märke, modell, plagg och storlek, t.ex. \"Stone Island tröja herr L\".",
    "Skriv mått: axlar, bröst och längd. Färre frågor och färre returer.",
    "Söndag kväll är det flest köpare på Vinted – lägg upp då.",
    "Har det inte sålts på en vecka: sänk priset 5–10 %. De som sparat annonsen får ett meddelande.",
    "Lägg ett bud 10–15 % under på äldre annonser – många säljare tackar ja.",
    "Storlek M och L säljs snabbast. Var försiktig med att köpa XS och XXL för att sälja vidare.",
    "Dunjackor säljs dyrast oktober–januari. Köp dem på våren och sommaren när ingen vill ha dem.",
    "Betala aldrig utanför Vinted – då försvinner köparskyddet.",
    "Kolla säljarens omdömen innan du köper dyra märken. Få omdömen + lågt pris = var extra försiktig.",
    "Be säljaren om fler bilder om något saknas: etiketter, dragkedja, knappar och sömmar.",
    "Tryck \"Jag har ett problem\" inom 2 dagar efter leveransen om något inte stämmer.",
    "Skicka paketet inom ett dygn – snabba säljare får bättre omdömen och säljer mer.",
    "Ånga eller stryk plaggen innan du fotar dem – skrynkliga plagg ser billigare ut.",
    "Paketköp: köp flera plagg från samma säljare och be om ett paketpris – du sparar frakten.",
    "Skriv ärligt om fel och fläckar. Det ger bättre omdömen och färre returer.",
    "Använd sökord köparna skriver, t.ex. \"vintage\", \"y2k\", \"oversized\" eller modellnamnet.",
    "Spara sökningar på Vinted för dina favoritmärken – då får du en notis vid nya annonser.",
    "Kolla vad samma plagg faktiskt sålts för innan du sätter pris, inte bara vad andra begär.",
    "Rena, nytvättade plagg luktar inte – det märks i omdömena.",
    "Byt ut slitna snören och knappar på billiga fynd – det kan höja värdet mycket.",
    "Jeans: skriv midja och innerbenslängd (t.ex. W32 L32) – det är det köparna söker på.",
    "Lägg upp flera plagg samtidigt – köpare som gillar en sak tittar på resten av din garderob.",
    "Räkna med frakt och köparskydd när du räknar vinst – små marginaler äts lätt upp.",
    "Märken med starka logotyper (Stone Island, Moncler, Ralph Lauren) kopieras ofta – kolla extra noga.",
    "Sälj säsongens plagg först: jackor på hösten, shorts och linne på våren.",
    "Svara snabbt på frågor – den som svarar först säljer oftast.",
    "Håll koll på vad du köpt och sålt för – då vet du vilka märken som faktiskt ger vinst.",
    "Var inte rädd att tacka nej till låga bud – rätt köpare kommer om priset är rimligt.",
]


# --------------------------------------------------------------------------
# Själva bevakningen
# --------------------------------------------------------------------------

class Bot:
    def __init__(self, cfg: dict, searches: list[Search], client, store: Store | None,
                 notifiers: list, dry_run: bool = False, time_budget: float | None = None,
                 queue_undelivered: bool = False):
        self.cfg = cfg
        self.searches = searches
        self.client = client
        self.store = store
        self.notifiers = notifiers
        self.dry_run = dry_run
        self.time_budget = time_budget
        # Köa fynd som inte kom fram även när ingen kanal gick att bygga just nu (t.ex. ingen Telegram-chatt
        # hittades), så länge någon kanal är inställd.
        self.queue_undelivered = queue_undelivered
        self.shown: set[int] = set()
        # Spärrar Vinted under en körning med tidsgräns: vänta så här länge och fortsätt (högst
        # block_pauses gånger per varv) i stället för att avsluta – om tidsgränsen räcker till det.
        self.block_cooldown = 0.0
        self.block_pauses = 2
        self._cycle_started, self._inspect_off = time.monotonic(), False  # för kopierisk-kollen
        self.spare_end: float | None = None  # i molnet: sök toppmärkena igen fram till dess (monotonic)
        self.cycle_blocked: bool | None = None  # spärrade Vinted det senaste varvet?
        self._discord_missing: set[str] = set()  # Discord-kanaler som inte finns – leta inte vid varje fynd

    def _pause(self) -> None:
        low, high = self.cfg["delay_between_searches"]
        time.sleep(random.uniform(low, high))

    STALE_AFTER = 86400  # en sökning som inte körts på ett dygn börjar om tyst (t.ex. ett återanvänt namn)

    def fresh_start(self, search: Search) -> str | None:
        """Ska sökningen bara spara annonserna som redan finns, utan notiser? Första gången, när det som hämtas
        har ändrats (t.ex. högre maxpris – annars kommer alla äldre annonser i det nya prisspannet på en gång)
        och när sökningen inte körts på länge. None = kör som vanligt."""
        if not self.store.is_initialized(search.name):
            return "första körningen"
        saved = self.store.get_setting(f"range:{search.name}")
        if saved:
            return None if saved == fetch_range(search) else "sökningen har ändrats"
        since = time.time() - self.STALE_AFTER
        if self.store.initialized_before(search.name, since) and not self.store.searched_since(search.name, since):
            return "sökningen har inte körts på länge"
        return None

    def run_search(self, search: Search) -> int:
        why = None if self.dry_run else self.fresh_start(search)
        first_run = why is not None
        silent = first_run and not self.cfg["notify_on_first_run"]
        found = 0
        for page in range(1, int(self.cfg["max_pages"]) + 1):
            if page > 1:
                self._pause()
            items = self.client.fetch(search, page)
            new = 0
            still_there, rates = [], {}
            for item in items:
                prev = None if self.dry_run else self.store.seen_price(item.id, search.name)
                dropped = prev is not None and price_cut(prev, item.price)
                if prev is not None and not dropped:
                    still_there.append(item.id)
                    if not price_cut(item.price, prev):  # bara växelkursen: följ med, så att det inte läggs på hög
                        rates[item.id] = item.price
                    continue
                new += prev is None
                if not self.dry_run:
                    self.store.mark_seen(item.id, item.price, search.name)
                    if self.store.was_notified(item.id):
                        continue  # redan skickad, av den här eller en annan sökning
                if silent:
                    continue
                deal, reason = evaluate(item, search, self.cfg)
                if deal is None:
                    log.debug("  – %s | %s %.0f kr: %s", item.title[:50], item.brand, item.price, reason)
                    if reason.startswith(("vinst", "ROI")):  # för lite vinst för att sälja vidare – men kanske billigt
                        self.maybe_bargain(item, search)
                    continue
                if self.dry_run:
                    if item.id in self.shown:
                        continue  # samma annons i två sökningar visas en gång
                    self.shown.add(item.id)
                if dropped:
                    deal.price_drop_from = prev
                listing, gone = self.inspect(deal)
                if gone:
                    log.debug("  – %s: redan såld eller borttagen", item.title[:50])
                    continue
                if listing:
                    deal.risk = risk_line(listing)
                self.notify(deal, topic_for(search.tags, self.cfg))
                found += 1
            if still_there:
                self.store.touch(search.name, still_there, rates)
            # Var alla annonser på sidan nya kan fler ha tillkommit sedan förra varvet – bläddra vidare.
            if self.dry_run or silent or not items or new < len(items):
                break
        if first_run:
            self.store.set_initialized(search.name)
            if silent:
                log.info("%s: %s – befintliga annonser sparade, notiser kommer för nya", search.name, why)
        if not self.dry_run:
            self.store.set_setting(f"range:{search.name}", fetch_range(search))
        return found

    def inspect(self, deal: Deal) -> tuple["Listing | None", bool]:
        """Hämtar fyndets annonssida för kopierisken: (annonsen, redan såld/borttagen)."""
        if self.dry_run or not self.cfg.get("deal_risk", True) or not hasattr(self.client, "fetch_listing_page"):
            return None, False
        if self._inspect_off or (self.time_budget and time.monotonic() - self._cycle_started >= self.time_budget):
            return None, False
        self._pause()  # ett anrop till hos Vinted – samma lugna tempo som mellan sökningarna
        try:
            body = self.client.fetch_listing_page(deal.item.id)
            if body is None:
                return None, True
            listing = parse_listing(body, self.client.base, deal.item.id)
        except Exception as e:  # även Blocked: fyndet skickas ändå, utan kopierisk
            if isinstance(e, Blocked):
                self._inspect_off = True  # Vinted spärrar – inga fler annonssidor det här varvet
            log.debug("Kunde inte hämta annonsen för kopierisken (%s)", type(e).__name__)
            return None, False
        if listing and not is_mens(listing, self.cfg):
            log.debug("  – %s: inte ett herrplagg (kategori %s)", deal.item.title[:50], listing.catalog_ids[:2])
            return listing, True  # dam- eller barnplagg som hamnat i sökningen – skicka inte
        return listing, bool(listing and listing.sold)

    def notify(self, deal: Deal, topic: str | None = None) -> None:
        msg = deal_message(deal, self.cfg)
        msg.topic = topic
        line, slow = self.demand(deal.search)
        if line:
            at = next((i for i, text in enumerate(msg.lines) if text.startswith("🔎")), len(msg.lines))
            msg.lines.insert(at, line)
        msg.silent = msg.silent or slow  # det som sällan säljs kommer utan ljud, så att ljudet betyder något
        if not QUIET:
            print_message(msg)
        if self.dry_run:
            return
        self.store.log_deal(deal)
        if (self.notifiers or self.queue_undelivered) and not self._deliver(msg):
            self.store.add_pending(msg)  # skickas igen nästa körning
        brand = self.brand_of(deal)
        if brand and brand != topic:
            self.send_brand_copy(msg, brand)
        for channel in ["vip-fynd"] + ([discord_brand_channel(brand)] if brand else []):
            if channel in self._discord_missing:
                continue
            try:  # VIP i Discord får fyndet direkt i #vip-fynd, och i märkets egen kanal
                if self.discord_post(channel, msg) is False and os.environ.get("DISCORD_BOT_TOKEN"):
                    self._discord_missing.add(channel)  # ingen sådan kanal – leta inte vid varje fynd
            except Exception as e:
                log.warning("Discord: kunde inte skicka fyndet till #%s (%s)", channel if not QUIET else "kanalen",
                            type(e).__name__)
        try:
            self.notify_watchers(deal, msg)
        except Exception as e:  # bevakningarna får aldrig stoppa sökningarna
            log.warning("Kunde inte skicka bevakningar (%s)", type(e).__name__)

    def demand(self, search: str) -> tuple[str | None, bool]:
        """Hur sökningens fynd har sålts den senaste månaden: (raden i fyndet, säljs det sällan?)."""
        if not self.store:
            return None, False
        until = int(time.time()) - 86400  # fynd som hunnit få ett dygn på sig
        deals, sold, median = self.store.search_outcomes(search, until - 30 * 86400, until)
        if deals < 8:
            return None, False
        share = sold / deals
        if share < 0.2:
            return f"🐢 Säljs långsamt: {sold} av {deals} liknande fynd såldes inom ett dygn – pruta gärna", True
        if share >= 0.5 and median is not None:
            return f"⚡ Går fort: {round(share * 100)} % av liknande fynd såldes inom ett dygn, ofta {within(median)}", False
        return f"📊 {round(share * 100)} % av liknande fynd såldes inom ett dygn", False

    def brand_of(self, deal: Deal) -> str | None:
        """Märkesfliken fyndet ska till också, om märkesflikarna är påslagna."""
        if not self.cfg.get("brand_topics"):
            return None
        search = next((s for s in self.searches if s.name == deal.search), None)
        return deal_brand(search, deal.item.brand, self.cfg) if search else None

    def send_brand_copy(self, msg: Message, brand: str) -> None:
        """Samma fynd i märkets flik i Telegram, utan ljud – bara om fliken finns (aldrig i General)."""
        copy = replace(msg, lines=list(msg.lines), topic=brand, silent=True, topic_only=True)
        for notifier in self.notifiers:
            if isinstance(notifier, TelegramNotifier):
                try:
                    notifier._deliver(copy)
                except Exception as e:  # kopian får aldrig stoppa något annat
                    if self.keep_for_later(copy, e):
                        continue
                    log.warning("Telegram: kunde inte lägga fyndet i märkesfliken (%s)", type(e).__name__)

    def keep_for_later(self, msg: Message, e: Exception, chat: str | None = None) -> bool:
        """Nåddes inte Telegram: spara meddelandet, så skickas det nästa körning."""
        if not self.store or not never_arrived(e):
            return False
        self.store.add_pending(replace(msg, chat=chat))
        log.info("Telegram nåddes inte (%s) – skickar meddelandet nästa körning.", type(e).__name__)
        return True

    def notify_watchers(self, deal: Deal, msg: Message, bargain: bool = False) -> int:
        """Skickar fyndet privat till dem som bevakar märket/storleken (/bevaka). bargain: ett billigt plagg med liten vinst –
        bara till bevakningar med maxpris (de är många, och den som inte satt något pris väntar sig fynd med vinst)."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if not tg or not self.store:
            return 0
        matches: dict[int, list[str]] = {}
        maxes, modes, private_names = self.store.watch_max_prices(), self.store.watch_modes(), set()
        for watch_id, user_id, query, sizes in self.store.watches():
            max_price = maxes.get(watch_id)
            if not watch_matches(query, sizes, deal.item) or str(user_id) == str(tg.chat_id) \
                    or (max_price and deal.item.price > max_price) or (bargain and not max_price):
                continue  # fel plagg, för dyrt, eller ägaren som får det redan
            if watch_wants_all(modes.get(watch_id), max_price, covered_by_group(query, self.searches)):
                name = f"privat:{private_search(query, max_price, True).key}"  # får allt genom den privata sökningen – inte samma två gånger
                if self.store.seen_price(deal.item.id, name) is not None and not deal.price_drop_from:
                    continue
                private_names.add(name)
            matches.setdefault(user_id, []).append(watch_label(query, sizes, max_price))
        for name in private_names:
            self.store.mark_seen(deal.item.id, deal.item.price, name)
        sent = 0
        for user_id, labels in matches.items():
            try:
                if not tg.is_member(user_id):
                    self.store.pause_watches(user_id)  # har lämnat gruppen
                    continue
                private = Message(f"🔔 {msg.title}", [f"🔔 Din bevakning: {', '.join(labels)}"] + msg.lines,
                                  msg.url, msg.photo, item_id=msg.item_id)
                tg.send_private(str(user_id), private)
                sent += 1
            except NotifyError as e:
                if e.status == 403 or "chat not found" in e.description.lower():
                    self.store.pause_watches(user_id)  # har stoppat boten – inga fler försök
                if self.keep_for_later(private, e, str(user_id)):
                    sent += 1
                    continue
                log.warning("Kunde inte skicka en bevakning (%s)", e.status)
            except Exception as e:  # ett konstigt fel för en person får inte stoppa de andra
                if self.keep_for_later(private, e, str(user_id)):
                    sent += 1
                    continue
                log.warning("Kunde inte skicka en bevakning (%s)", type(e).__name__)
        return sent

    def _deliver(self, msg: Message) -> bool:
        delivered = False
        for notifier in self.notifiers:
            try:
                notifier.send(msg)
                delivered = True
            except Exception as e:
                log.warning("Kunde inte skicka via %s: %s", notifier.name, e)
        return delivered

    def flush_pending(self) -> None:
        """Skickar notiser som inte kom fram vid en tidigare körning (högst ett dygn gamla)."""
        if self.dry_run or not self.store:
            return
        waiting = self.store.pending()
        if not self.notifiers:
            return
        if waiting:
            log.info("Skickar %d notis(er) som inte kom fram förra gången.", len(waiting))
        for pid, msg in waiting:
            if msg.chat:
                if self.send_waiting_private(msg):
                    self.store.delete_pending(pid)
            elif self._deliver(msg):
                self.store.delete_pending(pid)  # annars nytt försök nästa körning (högst ett dygn)

    def send_waiting_private(self, msg: Message) -> bool:
        """En medlems bevakning som inte kom fram. False = försök igen nästa körning."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        try:
            if tg and tg.is_member(int(msg.chat)):
                tg.send_private(msg.chat, msg)
        except Exception as e:
            return not never_arrived(e)
        return True

    def _run_search_or_wait(self, search: Search, started: float) -> int:
        while True:
            try:
                return self.run_search(search)
            except Blocked as e:
                left = self.time_budget - (time.monotonic() - started) if self.time_budget else 0.0
                if not self.block_cooldown or self._pauses_left <= 0 or left < self.block_cooldown + 30:
                    raise
                self._pauses_left -= 1
                log.info("Vinted nekade anropet (%s) – väntar %g s och fortsätter.", e, self.block_cooldown)
                time.sleep(self.block_cooldown)

    def run_cycle(self) -> int:
        """Ett varv, och kom ihåg om Vinted spärrade det (för larmen till ägaren)."""
        try:
            total = self._run_cycle()
        except Blocked:
            self.cycle_blocked = True
            raise
        self.cycle_blocked = False
        return total

    def _run_cycle(self) -> int:
        """Ett varv genom sökningarna. Med tidsgräns avbryts varvet när tiden är slut, och nästa
        varv börjar där det här slutade – så att varje körning i molnet ryms inom en debiterad minut."""
        started = time.monotonic()  # tidsgränsen räknar även in fynd som skickas om
        self._cycle_started, self._inspect_off = started, False
        self.apply_tuning()
        self.apply_market()
        self._pauses_left = self.block_pauses
        for notifier in self.notifiers:
            if isinstance(notifier, TelegramNotifier):
                notifier.new_run()
                if not self.dry_run:
                    try:
                        self.remove_unwatched_deals(notifier)
                        self.maybe_restore(notifier)
                        notifier.prepare_topics(self.topic_names())
                        notifier.post_info(self.info_pages(), buttons=self.info_buttons(), locked={"👋 Välkommen", "📖 Start här",
                                                                      str(self.cfg.get("commands_topic") or ""),
                                                                      str(self.cfg.get("stats_topic") or ""),
                                                                      str(self.cfg.get("resell_topic") or "")})
                        notifier.set_icons(topic_icons(self.cfg))
                    except Exception as e:  # ämnena får aldrig stoppa sökningarna
                        log.warning("Telegram: kunde inte förbereda ämnena (%s) – fortsätter", type(e).__name__)
        try:
            self.flush_pending()
        except Exception:
            log.exception("Kunde inte skicka om väntande fynd – fortsätter med sökningarna")
        n = len(self.searches)
        rotate = bool(self.time_budget and self.store)
        start_at = int(self.store.get_setting("next_search") or 0) % n if rotate else 0
        order = [(s, False) for s in self.searches[start_at:] + self.searches[:start_at]]
        # Toppmärkena (hot: true) körs en extra gång, ett halvt varv från den vanliga sökningen: de bästa
        # fynden säljs på minuter. (Ligger den vanliga sent i varvet kommer den extra före.)
        half = n // 2
        extra = [(pos + half if pos < half else pos - half, s) for pos, (s, _) in enumerate(order) if s.hot]
        for at, search in sorted(extra, key=lambda e: e[0], reverse=True):  # bakifrån, så att platserna står kvar
            order.insert(at, (search, True))
        total = done = 0
        try:
            for i, (search, extra) in enumerate(order):
                if i:
                    if self.time_budget and time.monotonic() - started >= self.time_budget:
                        log.info("Tidsgränsen (%g s) nådd – %d sökningar tas först nästa körning.",
                                 self.time_budget, n - done)
                        break
                    self._pause()
                if not extra:
                    done += 1
                try:
                    found = self._run_search_or_wait(search, started)
                except Blocked:
                    done -= not extra  # försök med samma sökning först nästa gång
                    raise
                except FetchError as e:
                    log.warning("%s: %s", search.name, e)
                    continue
                except Exception:
                    log.exception("%s: oväntat fel – hoppar över sökningen det här varvet", search.name)
                    continue
                total += found
                if found:  # bara antal – inga annonser, så det går bra även i publika loggar
                    log.info("%s: %d fynd", search.name, found)
        finally:
            if rotate:
                self.store.set_setting("next_search", str((start_at + done) % n))
        # Sålt-kollen får köra en minut efter tidsgränsen: i molnet lyssnar boten ändå på
        # Telegram ett par minuter till, så det tar ingen tid från sökningarna.
        deadline = started + self.time_budget + 60 if self.time_budget else None
        for check, what in ((self.check_sold, "om fynden är sålda"), (self.check_follows, "de följda annonserna"),
                            (self.check_private_watches, "de privata bevakningarna")):
            try:
                check(deadline=deadline)
            except Blocked:
                break  # Vinted spärrar just nu – kollas nästa varv
            except Exception:
                log.exception("Kunde inte kolla %s", what)
        try:
            self.use_spare_time()
        except Blocked:
            pass  # Vinted spärrar – nästa körning tar vid
        except Exception:
            log.exception("Kunde inte använda den lediga tiden")
        return total

    def use_spare_time(self) -> int:
        """Tiden som blir över innan körningen slutar (i molnet lyssnar boten ändå på Telegram):
        toppmärkena (hot: true) söks igen och de privata bevakningarna kollas. Samma lugna tempo mot Vinted."""
        hot = [s for s in self.searches if s.hot]
        if not self.spare_end or self.dry_run:
            return 0
        self.measure_market()
        if not hot:
            return 0
        rounds = found = 0
        while time.monotonic() + 30 < self.spare_end:
            for search in hot:
                if time.monotonic() + 15 >= self.spare_end:
                    break
                self._pause()
                try:
                    found += self.run_search(search)
                except Blocked:
                    raise
                except FetchError:
                    continue
            rounds += 1
            self.check_private_watches(deadline=self.spare_end)
        if rounds:
            log.info("Sökte toppmärkena %d gånger till i den lediga tiden (%d fynd).", rounds, found)
        return found

    MARKET_EVERY = 3 * 86400   # sekunder mellan mätningarna av en sökning
    MARKET_MIN = 25            # så många annonser krävs för att lita på medianen
    MARKET_FLOOR = 0.7         # säljvärdet sänks aldrig under så här stor del av config.yaml

    def measure_market(self, limit: int = 2, now: float | None = None) -> list[str]:
        """Kollar vad märkena annonseras för just nu, ett par sökningar per körning. Ligger säljvärdet i config.yaml
        högre sänks det till annonspriset – annars lovar fynden större vinst än vad som går att få."""
        if not self.store or self.dry_run or not self.cfg.get("market_check", True):
            return []
        now = time.time() if now is None else now
        checked = lambda s: float(self.store.get_setting(f"market:ts:{s.name}") or 0)  # noqa: E731
        due = sorted((s for s in self.searches if now - checked(s) >= self.MARKET_EVERY), key=checked)
        done = []
        for search in due[:limit]:
            if self.spare_end and time.monotonic() + 30 >= self.spare_end:
                break
            self._pause()
            try:
                measured = asking_prices(self.client.fetch(search, 1, price_cap=False), search)
            except Blocked:
                raise
            except FetchError:
                self.store.set_setting(f"market:ts:{search.name}", str(int(now - self.MARKET_EVERY + 3600)))  # om en timme
                continue
            saved = json.loads(self.store.get_setting(f"market:{search.name}") or "{}")
            for label, (median, count) in measured.items():
                if count >= self.MARKET_MIN:  # jämna ut mot förra mätningen
                    saved[label] = round((median + saved[label]) / 2 if label in saved else median)
            self.store.set_setting(f"market:{search.name}", json.dumps(saved, ensure_ascii=False))
            self.store.set_setting(f"market:ts:{search.name}", str(int(now)))
            done.append(search.name)
        if done:
            self.apply_market()
            lowered = sum(r.resale < r.base_resale for s in self.searches for r in s.all_rules())
            log.info("Kollade annonspriserna för %d sökningar; %d säljvärden är sänkta just nu.", len(done), lowered)
        return done

    def apply_market(self) -> None:
        """Säljvärdet = config.yaml, men aldrig högre än vad märket annonseras för just nu."""
        for search in self.searches:
            saved = {}
            if self.store and self.cfg.get("market_check", True):
                saved = json.loads(self.store.get_setting(f"market:{search.name}") or "{}")
            for rule in search.all_rules():
                if rule.base_resale is None:
                    rule.base_resale = rule.resale
                asking = saved.get(rule.label)
                rule.resale = min(rule.base_resale, max(asking, self.MARKET_FLOOR * rule.base_resale)) if asking \
                    else rule.base_resale

    def topic_names(self) -> list[str]:
        names = list(self.info_pages()) + [str(name) for name in self.cfg.get("topics") or {}]
        hour = self.cfg.get("daily_summary_hour")
        if hour is not None and hour is not False and self.cfg.get("summary_topic"):
            names.append(str(self.cfg["summary_topic"]))
        return names + [b for b in brand_topics(self.searches, self.cfg) if b not in names]

    def maybe_restore(self, tg: "TelegramNotifier") -> int:
        """Lägger upp gruppens meddelanden igen om ägaren bett om det (/aterstall) eller restore_messages ändrats."""
        if not self.store:
            return 0
        wanted = str(self.cfg.get("restore_messages") or "")
        requested = self.store.get_setting("restore:requested")
        if not requested and (not wanted or self.store.get_setting("restore:done") == wanted):
            return 0
        self.store.set_setting("restore:requested", "")
        if wanted:
            self.store.set_setting("restore:done", wanted)
        return self.restore_messages(tg)

    def restore_messages(self, tg: "TelegramNotifier", hours: int = 48, limit: int = 30, pause: float = 3.0) -> int:
        """Telegram kan inte ångra raderade meddelanden, men boten har sparat texten i det den skickat:
        infotexterna skrivs igen (nästa post_info) och osålda fynd från de senaste timmarna skickas om – tyst."""
        chat = str(tg.chat_id)
        for key, _ in self.store.settings_starting_with(f"info:{chat}:"):
            self.store.set_setting(key, "")  # infotexterna skrivs igen och fästs
        rows = self.store.db.execute(
            "SELECT s.item_id, MIN(s.ts), s.html, s.url, MAX(d.search) FROM sent s LEFT JOIN deals d ON d.item_id = s.item_id "
            "WHERE s.chat_id = ? AND s.ts >= ? AND s.status IS NULL GROUP BY s.item_id ORDER BY MIN(s.ts) LIMIT ?",
            (chat, int(time.time()) - hours * 3600, limit)).fetchall()
        by_name = {s.name: s for s in self.searches}
        old = {item: [mid for (mid,) in self.store.db.execute(
            "SELECT message_id FROM sent WHERE chat_id = ? AND item_id = ?", (chat, item))] for item, *_ in rows}
        sent = 0
        tg.silent = True
        try:
            for n, (item_id, _, html, url, search) in enumerate(rows):
                parts = [unescape(re.sub(r"<[^>]+>", "", line)) for line in str(html or "").split("\n")]
                if not parts or not parts[0]:
                    continue
                topic = topic_for(by_name[search].tags, self.cfg) if search in by_name else None
                if n:
                    time.sleep(pause)  # Telegram tillåter ungefär 20 meddelanden i minuten i en grupp
                try:
                    tg.send(Message(parts[0], parts[1:], url, item_id=item_id, topic=topic))
                except Exception as e:
                    log.warning("Återställning: kunde inte skicka ett fynd (%s)", type(e).__name__)
                    continue
                for message_id in old[item_id]:
                    self.store.mark_deleted(chat, message_id)  # det gamla inlägget finns inte längre
                sent += 1
        finally:
            tg.silent = False
        log.info("Återställning: lade upp %d fynd igen och skriver infotexterna på nytt.", sent)
        owner = tg.fallback_chat
        if owner:
            try:
                tg.send_private(owner, Message("♻️ Återställt", [
                    f"Jag lade upp {sent} osålda fynd från de senaste {hours} timmarna igen (utan ljud, utan bild) "
                    "och skrev infotexterna i flikarna på nytt.",
                    "Meddelanden som medlemmarna skrivit går inte att få tillbaka – Telegram sparar inte raderade "
                    "meddelanden."], "", buttons=[]))
            except Exception:
                pass
        return sent

    def remove_unwatched_deals(self, tg: "TelegramNotifier", limit: int = 100) -> int:
        """Tar bort inlägg med fynd i märken som inte bevakas längre (märket borttaget ur config.yaml)."""
        if not self.store or not self.cfg.get("remove_unwatched_deals", True):
            return 0

        def watched(brand: str) -> bool:
            return any((r := s.rule_for(brand)) and not r.skip for s in self.searches)

        removed = failed = too_old = 0
        reason = ""
        for chat, message_id, brand, ts in self.store.sent_with_brand():
            if brand is None or watched(brand):
                continue
            if time.time() - (ts or 0) > 47 * 3600:  # Telegram låter bara boten ta bort inlägg yngre än 48 timmar
                too_old += 1
                self.store.mark_deleted(chat, message_id)
                continue
            if removed + failed >= limit:
                break
            try:
                why = tg.delete_message(chat, message_id)
            except (NotifyError, OSError, http.client.HTTPException):
                continue  # tillfälligt fel – nytt försök nästa varv
            if why:
                failed, reason = failed + 1, reason or why
            else:
                removed += 1
            self.store.mark_deleted(chat, message_id)  # försök inte igen
        if removed or failed or too_old:
            log.info("Tog bort %d inlägg med märken som inte bevakas längre; %d var för gamla (över 48 timmar)%s.",
                     removed, too_old, f", {failed} nekades av Telegram ({reason})" if failed else "")
        return removed

    def info_pages(self) -> dict[str, str]:
        """Text (HTML) för flikarna "👋 Välkommen" och "📖 Start här"."""
        if not self.cfg.get("info_topics", True):
            return {}
        pages = {"👋 Välkommen": welcome_text(self.cfg), "📖 Start här": guide_text(self.searches, self.cfg)}
        if commands := self.cfg.get("commands_topic"):
            pages[str(commands)] = commands_text(self.cfg)
        if chat := self.cfg.get("chat_topic"):
            pages[str(chat)] = chat_text()
        if (stats := self.cfg.get("stats_topic")) and self.store:
            pages[str(stats)] = self.stats_page()
        if price := self.cfg.get("price_topic"):
            pages[str(price)] = price_text()
        if resell := self.cfg.get("resell_topic"):
            pages[str(resell)] = resell_text()
        if wins := self.cfg.get("wins_topic"):
            pages[str(wins)] = wins_text()
        return pages

    def info_buttons(self) -> dict[str, list]:
        """Länkknappar under infotexterna: öppnar boten privat, direkt på rätt sak."""
        name = (self.store.get_setting("bot:username") if self.store else "") or ""
        rows = {"👋 Välkommen": ("meny", "bevaka"), "📖 Start här": ("meny", "bevaka"),
                self.cfg.get("commands_topic"): ("bevaka", "bevakningar", "pris", "legit", "folj", "foljer", "bokforing", "sald"),
                self.cfg.get("resell_topic"): ("bevaka", "pris"), self.cfg.get("wins_topic"): ("bokforing", "sald", "topplista")}
        return {str(topic): menu_links(name, *actions) for topic, actions in rows.items() if topic and name}

    def maybe_bargain(self, item: Item, search: Search) -> bool:
        """Plagg klart under vanligt pris som inte räcker för att sälja vidare: bara privat till dem som bevakar märket
        med ett maxpris, aldrig i gruppen."""
        if self.dry_run or not self.store:
            return False
        relaxed = replace(search, min_profit=-1e9, min_roi_percent=-1e9)
        deal, _ = evaluate(item, relaxed, self.cfg)  # samma märke, storlek, ord och skick som vanligt – utan vinstkravet
        if deal is None or deal.resale <= 0 or item.price > float(self.cfg.get("bargain_share") or 0.6) * deal.resale:
            return False
        if self.store.db.execute("SELECT 1 FROM bargains WHERE item_id = ?", (item.id,)).fetchone():
            return False
        if not self.notify_watchers(deal, bargain_message(deal), bargain=True):
            return False
        self.store.db.execute("INSERT OR IGNORE INTO bargains VALUES (?, ?)", (item.id, int(time.time())))
        self.store.db.commit()
        return True

    def stats_page(self, now: datetime | None = None) -> str:
        """Statistikfliken räknas om en gång per dag (så att inlägget bara redigeras då)."""
        now = now or datetime.now(STOCKHOLM)
        today = now.date().isoformat()
        day = f"{today}:v2"  # v2: statistiken i procent – räknas om direkt när formatet ändras
        cached = self.store.get_setting("stats:text")
        if cached and self.store.get_setting("stats:day") == day:
            return cached
        rows = self.store.deal_outcomes(int(now.timestamp()) - 30 * 86400)
        text = stats_text(rows, self.searches, self.cfg, now.strftime("%-d/%-m"))
        self.store.set_setting("stats:text", text)
        self.store.set_setting("stats:day", day)
        return text

    def check_sold(self, max_checks: int = 8, deadline: float | None = None) -> int:
        """Kollar äldre fynd igen och ändrar dem till "❌ SÅLD" i Telegram när plaggen är sålda."""
        tg = [n for n in self.notifiers if isinstance(n, TelegramNotifier)]
        if self.dry_run or not self.store or not tg or not hasattr(self.client, "fetch_listing_page"):
            return 0
        rows = self.store.due_sold_checks(limit=max_checks)
        items: dict[int, list[tuple]] = {}
        for row in rows:
            items.setdefault(row[2], []).append(row)
        marked = 0
        for i, (item_id, messages) in enumerate(list(items.items())[:max_checks]):
            if i:
                if deadline and time.monotonic() >= deadline:
                    break
                self._pause()
            try:
                body = self.client.fetch_listing_page(item_id)
            except Blocked:
                raise  # Vinted spärrar – sluta kolla det här varvet
            except FetchError as e:
                log.debug("Kunde inte kolla om ett fynd är sålt: %s", e)
                continue  # nytt försök nästa varv
            done = True
            try:
                listing = parse_listing(body, self.client.base, item_id) if body else None
                status = "BORTTAGEN" if body is None else ("SÅLD" if listing and listing.sold else None)
                for chat, message_id, _, kind, html, url, sent_at in (messages if status else []):
                    label = f"{status} {within(time.time() - sent_at)}" if status == "SÅLD" else status
                    try:
                        tg[0].mark_sold(chat, message_id, kind, html, url, label)
                    except Exception as e:  # bara Telegrams förklaring – hela svaret kan innehålla chatt-id
                        done = done and not temporary_error(e)  # tillfälligt fel: försök igen nästa varv
                        log.warning("Kunde inte markera ett fynd som sålt: %s",
                                    e.description if isinstance(e, NotifyError) else type(e).__name__)
            except Exception as e:  # oväntad annonssida: räkna kollen, så att den inte stoppar de andra
                log.warning("Kunde inte kolla om ett fynd är sålt (%s)", type(e).__name__)
                status = None
            if not done:
                continue
            marked += bool(status)
            self.store.sold_checked(item_id, status)
            if status == "SÅLD":
                try:
                    self.teaser(item_id, min(m[6] for m in messages), str(tg[0].chat_id))
                except Exception as e:  # smakprovet får aldrig stoppa kollarna
                    log.warning("Discord: kunde inte skicka smakprovet (%s)", type(e).__name__)
        if marked:
            log.info("Markerade %d fynd som sålda.", marked)
        return marked

    TEASERS_PER_DAY = 12

    def discord_post(self, name: str, msg: "Message") -> bool:
        """Skickar till Discord-kanalen med det namnet via boten (DISCORD_BOT_TOKEN). False = ingen kanal/token."""
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        if not token or not self.store:
            return False
        key = "discord:channel:" + name
        channel = self.store.get_setting(key) or discord_channel(token, name, os.environ.get("DISCORD_GUILD_ID"))
        if not channel:
            return False
        self.store.set_setting(key, channel)
        try:
            discord_api(token, "POST", f"/channels/{channel}/messages", discord_payload(msg))
        except NotifyError as e:
            if e.status == 404:
                self.store.set_setting(key, "")  # kanalen borttagen – leta igen nästa gång
            raise
        return True

    def discord_channel_id(self, token: str, name: str) -> str | None:
        """Id för Discord-kanalen med det namnet (sparas, så att den inte letas upp varje gång)."""
        key = "discord:channel:" + name
        channel = self.store.get_setting(key) or discord_channel(token, name, os.environ.get("DISCORD_GUILD_ID"))
        if channel:
            self.store.set_setting(key, channel)
        return channel

    GIVEAWAY_EMOJI = "🎉"
    GIVEAWAY_BONUS_MAX = 20  # extra lotter för inbjudningar, högst

    SUBSCRIPTION_EVERY = 6 * 3600  # sekunder mellan kollarna av kortprenumerationerna

    def check_subscriptions(self, now: float | None = None) -> list[str]:
        """Kortprenumerationer som avslutats eller inte betalats: personen tas bort ur gruppen (kan gå med igen)."""
        key = stripe_key()
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if not key or self.dry_run or not self.store or not tg:
            return []
        now = now or time.time()
        if now - float(self.store.get_setting("stripe:checked") or 0) < self.SUBSCRIPTION_EVERY:
            return []
        self.store.set_setting("stripe:checked", str(int(now)))
        stripe, removed = Stripe(key, self.cfg), []
        for setting, raw in self.store.settings_starting_with("stripe:sub:"):
            info = json.loads(raw or "{}")
            if not info.get("sub"):
                continue
            user_id = int(setting.rsplit(":", 1)[1])
            try:
                status = (stripe.api(key, "GET", f"/v1/subscriptions/{info['sub']}") or {}).get("status")
            except NotifyError as e:
                if e.status != 404:
                    log.warning("Stripe: kunde inte kolla en prenumeration (%s)", e.status)
                    continue
                status = "canceled"
            if status not in STRIPE_ENDED:
                continue
            row = self.store.membership(user_id)
            chat = row[0] if row else str(tg.chat_id)
            try:  # "kick": bannlys och häv direkt, så att personen kan gå med igen
                http_post_json(f"{tg.api}/banChatMember", {"chat_id": chat, "user_id": user_id})
                http_post_json(f"{tg.api}/unbanChatMember", {"chat_id": chat, "user_id": user_id, "only_if_banned": True})
            except NotifyError as e:
                why = e.description.lower()
                if not any(t in why for t in ("is an administrator", "chat owner", "not found")):
                    log.warning("Stripe: kunde inte ta bort en medlem (%s)", e.status)
                    continue
            except OSError:
                continue
            self.store.set_membership(user_id, chat, "slut")
            self.store.set_setting(setting, "")
            link = self.store.get_setting(f"join:link:{chat}") or ""
            try:
                tg.send_private(str(user_id), Message("💳 Din prenumeration har slutat", [
                    "Du är inte längre med i gruppen. Tack för att du var med!",
                    "Vill du komma tillbaka: ansök igen" + (f" – {link}" if link else ".")], "", buttons=[]))
            except Exception:
                pass
            removed.append(str(user_id))
        if removed:
            log.info("Stripe: tog bort %d vars prenumeration slutat.", len(removed))
            if tg.fallback_chat:
                try:
                    tg.send_private(tg.fallback_chat, Message("💳 Prenumerationer som slutat", [
                        f"{len(removed)} medlem(mar) slutade betala och togs bort ur gruppen."], "", buttons=[]))
                except Exception:
                    pass
        return removed

    VIP_COUNT_EVERY = 1800  # sekunder – Discord tillåter bara två namnbyten per kanal och tio minuter

    def vip_member_count(self) -> int | None:
        """Antal medlemmar i Telegram-gruppen, utan admins (ägaren och botar)."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if not tg or not str(tg.chat_id).startswith("-"):
            return None
        total = (http_post_json(f"{tg.api}/getChatMemberCount", {"chat_id": tg.chat_id}) or {}).get("result")
        admins = (http_post_json(f"{tg.api}/getChatAdministrators", {"chat_id": tg.chat_id}) or {}).get("result") or []
        return max(0, int(total) - len(admins)) if isinstance(total, int) else None

    def discord_vip_count(self, now: float | None = None) -> int | None:
        """Visar hur många VIP-medlemmar gruppen har i namnet på kanalen "💎 VIP-medlemmar: …" i Discord."""
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        if not token or self.dry_run or not self.store:
            return None
        now = now or time.time()
        if now - float(self.store.get_setting("discord:vipcount:at") or 0) < self.VIP_COUNT_EVERY:
            return None
        self.store.set_setting("discord:vipcount:at", str(int(now)))
        count = self.vip_member_count()
        if count is None:
            return None
        try:
            self.vip_count_in_guide(token, count)
        except NotifyError as e:
            log.warning("Discord: kunde inte uppdatera antalet i #guide (%s)", e.status)
        channel = self.store.get_setting("discord:channel:vipcount")
        if not channel:
            guild = discord_guild(token)
            found = [c for c in (discord_api(token, "GET", f"/guilds/{guild}/channels") if guild else None) or []
                     if str(c.get("name") or "").startswith(VIP_COUNT_PREFIX)]
            if not found:
                return count  # ingen räknarkanal – kör Bygg Discord-servern
            channel = str(found[0]["id"])
            self.store.set_setting("discord:channel:vipcount", channel)
        name = f"{VIP_COUNT_PREFIX}: {count}"
        if self.store.get_setting("discord:vipcount:name") != name:
            try:
                discord_api(token, "PATCH", f"/channels/{channel}", {"name": name})
            except NotifyError as e:
                if e.status == 404:
                    self.store.set_setting("discord:channel:vipcount", "")  # kanalen borttagen
                raise
            self.store.set_setting("discord:vipcount:name", name)
            log.info("Discord: VIP-medlemmar: %d", count)
        return count

    def vip_count_in_guide(self, token: str, count: int) -> bool:
        """Byter siffran på raden "💎 Just nu … VIP-medlemmar" i den fästa guiden i #guide."""
        channel = self.discord_channel_id(token, "guide")
        if not channel:
            return False
        for msg in discord_api(token, "GET", f"/channels/{channel}/pins") or []:
            if (msg.get("author") or {}).get("bot") and VIP_COUNT_LINE.search(discord_text(msg)):
                if edit := discord_edited(msg, lambda text: VIP_COUNT_LINE.sub(vip_count_text(count), text, count=1)):
                    discord_api(token, "PATCH", f"/channels/{channel}/messages/{msg['id']}", edit)
                return True
        return False

    def discord_giveaway(self, now: datetime | None = None) -> str | None:
        """Veckans giveaway i #giveaway: man reagerar med 🎉, varje inbjuden vän under veckan ger en extra lott.
        På söndag kl. 20 dras en vinnare, som får en engångskod för medlemskap, och en ny giveaway startar."""
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        if not token or self.dry_run or not self.store or not self.cfg.get("giveaway", True):
            return None
        now = now or datetime.now(STOCKHOLM)
        name = str(self.cfg.get("discord_giveaway_channel") or "giveaway")
        if not self.cfg.get("giveaway_new", True) and not self.store.get_setting("giveaway:message"):
            self.remove_giveaway_from_guide(token)
            return None  # den sista är dragen
        channel = self.discord_channel_id(token, name)
        if not channel and self.store.get_setting("giveaway:message"):
            return self.cancel_giveaway()
        if not channel:
            if "giveaway" not in self._discord_missing:
                self._discord_missing.add("giveaway")
                log.info("Discord-giveaway: ingen kanal #giveaway – kör Bygg Discord-servern.")
            return None
        result = []
        message = self.store.get_setting("giveaway:message")
        if message and now.timestamp() >= float(self.store.get_setting("giveaway:ends") or 0):
            try:
                result.append(self.draw_giveaway(token, channel, message))
            except NotifyError as e:
                if e.status != 404:
                    raise
                # Kanalen eller inlägget är borttaget. Finns en ny kanal med samma namn är inlägget ändå borta.
                self.store.set_setting("discord:channel:" + name, "")
                return self.cancel_giveaway()
        if not self.store.get_setting("giveaway:message") and self.cfg.get("giveaway_new", True):
            try:
                self.start_giveaway(token, channel, now)
            except NotifyError as e:
                if e.status == 404:
                    self.store.set_setting("discord:channel:giveaway", "")  # kanalen borttagen – leta igen
                raise
            result.append("ny giveaway startad")
        if result:
            log.info("Discord-giveaway: %s.", ", ".join(result))
        return ", ".join(result) or None

    def cancel_giveaway(self) -> str:
        """Kanalen eller inlägget är borttaget, så ingen kan dras: avsluta och säg till ägaren (en gång)."""
        self.store.set_setting("giveaway:message", "")
        log.info("Discord-giveaway: kanalen eller inlägget är borttaget – avslutad utan dragning.")
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if tg and tg.fallback_chat:
            try:
                tg.send_private(tg.fallback_chat, Message("🎁 Giveawayen kunde inte dras", [
                    "Kanalen #giveaway eller inlägget finns inte längre i Discord, så jag kan inte se vilka som var med.",
                    "Ingen vinnare har dragits och ingen kod har skickats. Giveawayen är avslutad."], "", buttons=[]))
            except Exception as e:
                log.warning("Kunde inte säga till ägaren om giveawayen (%s)", type(e).__name__)
        return "avslutad utan dragning"

    def remove_giveaway_from_guide(self, token: str) -> bool:
        """Den sista giveawayen är klar: ta bort den ur guiden i Discord, så att ingen letar efter den. En gång."""
        if self.store.get_setting("giveaway:guide_done"):
            return False
        channel, changed = self.discord_channel_id(token, "guide"), False
        for msg in (discord_api(token, "GET", f"/channels/{channel}/messages?limit=50") or []) if channel else []:
            text = str(msg.get("content") or "")
            new = GIVEAWAY_IN_GUIDE.sub(".", text)
            if (msg.get("author") or {}).get("bot") and new != text:
                discord_api(token, "PATCH", f"/channels/{channel}/messages/{msg['id']}", {"content": new})
                changed = True
        self.store.set_setting("giveaway:guide_done", "1")
        return changed

    def start_giveaway(self, token: str, channel: str, now: datetime) -> str:
        draw = next_giveaway_draw(now)
        text = "\n".join([
            f"🎁 **VECKANS GIVEAWAY: {prize_text(self.cfg)}**",
            "",
            f"Tryck på {self.GIVEAWAY_EMOJI} under det här meddelandet för att vara med.",
            f"📨 Varje vän du bjuder in till servern den här veckan ger en extra lott (högst {self.GIVEAWAY_BONUS_MAX}).",
            f"⏰ Dragning **söndag {draw.day}/{draw.month} kl. {draw:%H:%M}**. Vinnaren får en kod privat av boten.",
            "",
            "Gratis att vara med – inget köp krävs.",
        ])
        msg = discord_api(token, "POST", f"/channels/{channel}/messages", {"content": text, "allowed_mentions": {"parse": []}})
        for method, path in (("PUT", f"/channels/{channel}/messages/{msg['id']}/reactions/"
                                     f"{urllib.parse.quote(self.GIVEAWAY_EMOJI)}/@me"),
                             ("PUT", f"/channels/{channel}/pins/{msg['id']}")):
            try:
                discord_api(token, method, path)
            except NotifyError:
                pass  # reaktionen och fästningen är bara en hjälp
        self.store.set_setting("giveaway:message", str(msg["id"]))
        self.store.set_setting("giveaway:ends", str(int(draw.timestamp())))
        self.store.set_setting("giveaway:snapshot", json.dumps(invite_counts(self.store)))
        return str(msg["id"])

    def giveaway_entrants(self, token: str, channel: str, message: str) -> tuple[dict[str, str], str | None, str]:
        """({id: namn} för alla som tryckt 🎉 utom botar och ägaren, serverns id, ägarens id)."""
        users: list[dict] = []
        after = None
        while True:  # alla som reagerat, 100 i taget
            page = discord_api(token, "GET", f"/channels/{channel}/messages/{message}/reactions/"
                                             f"{urllib.parse.quote(self.GIVEAWAY_EMOJI)}?limit=100"
                                             + (f"&after={after}" if after else "")) or []
            users += page
            if len(page) < 100:
                break
            after = page[-1]["id"]
        guild = discord_guild(token)
        owner = str((discord_api(token, "GET", f"/guilds/{guild}") or {}).get("owner_id") or "") if guild else ""
        return ({str(u["id"]): str(u.get("global_name") or u.get("username") or "Vinnaren") for u in users
                 if not u.get("bot") and str(u["id"]) != owner}, guild, owner)

    def pick_winner(self, token: str, guild: str | None, tickets: dict[str, int]) -> str | None:
        """Drar en av dem som är kvar i servern, viktat med antalet lotter."""
        rng = getattr(self, "rng", None) or random.SystemRandom()
        pool = dict(tickets)
        while pool and guild:
            pick = rng.choices(list(pool), weights=list(pool.values()))[0]
            try:
                discord_api(token, "GET", f"/guilds/{guild}/members/{pick}")
                return pick
            except NotifyError as e:
                if e.status != 404:
                    raise
                pool.pop(pick)  # har lämnat servern
        return None

    # ---- TikTok-giveaway: följ, gilla och reposta, tryck 🎉. Den som dras visar en skärmdump som ägaren godkänner ----

    def tiktok_giveaway(self, now: datetime | None = None) -> str | None:
        """En giveaway per datum i config (tiktok_giveaway: draw). Boten kan inte se vem som gillat eller repostat på
        TikTok, så vinnaren visar det i en privat tråd, och koden delas ut först när ägaren tryckt ✅ i Telegram."""
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        cfg = self.cfg.get("tiktok_giveaway")
        if not token or self.dry_run or not self.store or not cfg:
            return None
        now = now or datetime.now(STOCKHOLM)
        draw = datetime.strptime(str(cfg["draw"]), "%Y-%m-%d").replace(hour=20, tzinfo=STOCKHOLM)
        key = f"ttg:{draw:%Y-%m-%d}"
        state, result = json.loads(self.store.get_setting(key) or "{}"), None
        if not state:
            result = self.start_tiktok_giveaway(token, key, draw) if now < draw else None
        elif state["status"] == "öppen" and now >= draw:
            result = self.draw_tiktok_giveaway(token, key, state)
        elif state["status"] == "kollas":
            answer, _, winner = (self.store.get_setting("ttg:svar") or "").partition(":")
            if answer and winner == state["winner"]:
                self.store.set_setting("ttg:svar", "")
                if answer == "ok":
                    result = self.finish_tiktok_giveaway(token, key, state)
                else:
                    self.discord_say(token, state.get("thread"), "Vi kunde inte se att allt var gjort, så vi drar en ny "
                                                                 "vinnare. Tack för att du var med!")
                    state["out"].append(winner)
                    result = self.draw_tiktok_giveaway(token, key, state)
        if result:
            log.info("TikTok-giveaway: %s.", result)
        return result

    def discord_say(self, token: str, channel: str | None, text: str, user: str = "") -> bool:
        """Ett meddelande i en kanal eller tråd. Bara user pingas. False om det inte gick."""
        try:
            discord_api(token, "POST", f"/channels/{channel}/messages", {
                "content": text[:2000], "allowed_mentions": {"users": [user]} if user else {"parse": []}})
            return True
        except NotifyError as e:
            log.warning("TikTok-giveaway: kunde inte skriva i Discord (%s)", e.status)
            return False

    def tell_owner(self, title: str, lines: list[str], buttons: list | None = None) -> None:
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if tg and tg.fallback_chat:
            try:
                tg.send_private(tg.fallback_chat, Message(title, lines, "", buttons=buttons or []))
            except (NotifyError, OSError) as e:
                log.warning("TikTok-giveaway: kunde inte säga till ägaren (%s)", getattr(e, "status", type(e).__name__))

    def start_tiktok_giveaway(self, token: str, key: str, draw: datetime) -> str | None:
        channel = self.discord_channel_id(token, "giveaway")
        if not channel:
            log.info("TikTok-giveaway: ingen kanal #giveaway – kör Bygg Discord-servern.")
            return None
        account = self.store.get_setting("tiktok:account")
        if not account:
            log.info("TikTok-giveaway: inget TikTok-konto sparat, så inlägget får ingen länk.")
        day = ("måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag", "söndag")[draw.weekday()]
        us = f"[oss på TikTok](https://www.tiktok.com/@{account})" if account else "oss på TikTok"
        try:
            msg = discord_api(token, "POST", f"/channels/{channel}/messages", {"allowed_mentions": {"parse": []}, "embeds": [{
                "title": "🎁 Giveaway: vinn snipern i en månad", "color": DISCORD_GOLD, "description": "\n".join([
                    f"Priset är **{prize_text(self.cfg)}**: boten som skickar underprisade märkesplagg från Vinted "
                    "direkt i mobilen.",
                    "", "**Så är du med**",
                    f"1. Följ {us}", "2. Gilla vår senaste video", "3. Reposta samma video",
                    f"4. Tryck på {self.GIVEAWAY_EMOJI} här under",
                    "", f"⏰ Dragning **{day} {draw.day}/{draw.month} kl. {draw:%H:%M}**.",
                    "", "Den som dras visar en skärmdump på att allt är gjort innan vinsten delas ut, så låt ditt repost "
                    "ligga kvar tills dess.",
                    "Gratis att vara med, inget köp krävs. Giveawayen är inte kopplad till TikTok eller Discord."])}]})
        except NotifyError as e:
            if e.status == 404:
                self.store.set_setting("discord:channel:giveaway", "")  # kanalen borttagen – leta igen nästa körning
            raise
        self.store.set_setting(key, json.dumps({"status": "öppen", "channel": channel, "message": str(msg["id"]), "out": []}))
        for path in (f"/channels/{channel}/messages/{msg['id']}/reactions/{urllib.parse.quote(self.GIVEAWAY_EMOJI)}/@me",
                     f"/channels/{channel}/pins/{msg['id']}"):
            try:
                discord_api(token, "PUT", path)
            except NotifyError:
                pass  # reaktionen och fästningen är bara en hjälp
        return "startad"

    def draw_tiktok_giveaway(self, token: str, key: str, state: dict) -> str:
        """Drar en vinnare (en lott var), öppnar en privat tråd med hen i #support och ber ägaren kolla skärmdumpen."""
        try:
            names, guild, owner = self.giveaway_entrants(token, state["channel"], state["message"])
        except NotifyError as e:
            if e.status != 404:
                raise
            self.store.update_json(key, status="klar")
            self.tell_owner("🎁 TikTok-giveawayen kunde inte dras", ["Inlägget i #giveaway finns inte längre i Discord."])
            return "inlägget borttaget – avslutad utan dragning"
        winner = self.pick_winner(token, guild, {u: 1 for u in names if u not in state["out"]})
        if not winner:
            self.store.set_setting(key, json.dumps({**state, "status": "klar"}))
            self.close_tiktok_giveaway(token, state, "ingen vinnare")
            self.discord_say(token, state["channel"], "Giveawayen är slut. Det blev ingen vinnare den här gången.")
            self.tell_owner("🎁 TikTok-giveawayen är slut", [f"{len(names)} var med, men ingen vinnare finns att dra."])
            return "ingen att dra"
        thread = ""
        try:
            support = self.discord_channel_id(token, "support")  # i #giveaway får medlemmar inte skriva, inte ens i trådar
            thread = str(discord_api(token, "POST", f"/channels/{support}/threads", {
                "name": f"🎁 Giveaway – {names[winner]}"[:90], "type": 12, "invitable": False,
                "auto_archive_duration": 10080})["id"])
            for user in filter(None, (winner, owner)):
                discord_api(token, "PUT", f"/channels/{thread}/thread-members/{user}")
        except (NotifyError, KeyError, TypeError) as e:
            log.warning("TikTok-giveaway: kunde inte öppna vinnarens tråd (%s)", getattr(e, "status", type(e).__name__))
        self.store.set_setting(key, json.dumps({**state, "status": "kollas", "winner": winner, "name": names[winner],
                                                "thread": thread}, ensure_ascii=False))
        asked = bool(thread) and self.discord_say(token, thread, "\n".join([
            f"🎉 Grattis <@{winner}>, du drogs i giveawayen! Den här tråden ser bara du och ägaren.", "",
            "**Skicka skärmdumpar här inom 48 timmar** som visar att du följer oss på TikTok och att du har gillat och "
            "repostat videon.", f"När det är godkänt får du din kod till {prize_text(self.cfg)} här."]), winner)
        self.tell_owner("🎁 TikTok-giveawayen är dragen", [
            f"Vinnare: {names[winner]} (Discord). {len(names)} var med.",
            "Hen ska visa i sin tråd att hen följer, gillat och repostat. Tryck ✅ när det stämmer, så skickar jag koden. "
            "Tryck 🔁 om det inte stämmer eller om inget kommit inom 48 timmar, så drar jag en ny."
            if asked else "⚠️ Jag kunde inte skriva till vinnaren. Hör av dig själv i Discord, eller dra en ny."],
            [*([[{"text": "Öppna tråden", "url": f"https://discord.com/channels/{guild}/{thread}"}]] if thread else []),
             [{"text": "✅ Godkänn", "callback_data": f"ttg:ok:{winner}"},
              {"text": "🔁 Dra ny vinnare", "callback_data": f"ttg:no:{winner}"}]])
        return f"dragen ({len(names)} med)"

    def finish_tiktok_giveaway(self, token: str, key: str, state: dict) -> str:
        """Ägaren har godkänt: koden till vinnaren i tråden, och vinnaren presenteras i #giveaway."""
        winner, prize = state["winner"], prize_text(self.cfg)
        code = self.store.add_giveaway_code(winner, key)
        self.store.set_setting(key, json.dumps({**state, "status": "klar"}, ensure_ascii=False))  # koden delas ut en gång
        link = next((v for _, v in self.store.settings_starting_with("join:link:")), "")
        sent = self.discord_say(token, state.get("thread"), "\n".join([
            f"✅ Godkänt! <@{winner}>, du har vunnit **{prize}**.", f"Din kod: `{code}`",
            "Ansök till VIP-gruppen i Telegram och skriv koden till boten, så släpps du in direkt utan att betala."
            + (f"\n👉 Ansök här: <{link}>" if link else ""),
            "Koden fungerar en gång. Är du redan medlem kan du ge den till en vän."]), winner)
        self.close_tiktok_giveaway(token, state, f"vinnare: <@{winner}>")
        self.discord_say(token, state["channel"], f"🎉 Grattis <@{winner}>, du vann **{prize}**! Tack till alla som var med.", winner)
        self.tell_owner("🎁 Giveaway-vinsten är utdelad", [
            f"Vinnare: {state['name']} (Discord)", f"Kod: {code}",
            *([] if sent else ["⚠️ Jag kunde inte skriva koden i tråden, så ge den till vinnaren själv."])])
        return "vinsten utdelad"

    def close_tiktok_giveaway(self, token: str, state: dict, how: str) -> None:
        """Inlägget markeras som avslutat, så att ingen försöker gå med i efterhand."""
        path = f"/channels/{state['channel']}/messages/{state['message']}"
        try:
            embed = ((discord_api(token, "GET", path) or {}).get("embeds") or [{}])[0]
            discord_api(token, "PATCH", path, {"allowed_mentions": {"parse": []}, "embeds": [{
                "title": embed.get("title") or "🎁 Giveaway", "color": DISCORD_GOLD,
                "description": f"{embed.get('description') or ''}\n\n✅ **Avslutad** – {how}"[:4000]}]})
            discord_api(token, "DELETE", f"/channels/{state['channel']}/pins/{state['message']}")
        except NotifyError as e:
            log.warning("TikTok-giveaway: kunde inte markera inlägget som avslutat (%s)", e.status)

    def draw_giveaway(self, token: str, channel: str, message: str) -> str:
        """Drar en vinnare bland dem som reagerat (viktat med veckans inbjudningar). Dras aldrig två gånger."""
        names, guild, _ = self.giveaway_entrants(token, channel, message)
        entrants = list(names)
        before = json.loads(self.store.get_setting("giveaway:snapshot") or "{}")
        counts = invite_counts(self.store)
        tickets = {u: 1 + min(self.GIVEAWAY_BONUS_MAX, max(0, counts.get(u, 0) - int(before.get(u, 0)))) for u in entrants}
        winner = self.pick_winner(token, guild, tickets)
        code = self.store.add_giveaway_code(winner, datetime.now(STOCKHOLM).strftime("%G-v%V")) if winner else None
        self.store.set_setting("giveaway:message", "")  # klar – samma giveaway dras aldrig två gånger
        prize, link = prize_text(self.cfg), next((v for _, v in self.store.settings_starting_with("join:link:")), "")
        dm_ok = False
        if winner:
            try:
                dm = discord_api(token, "POST", "/users/@me/channels", {"recipient_id": winner})
                discord_api(token, "POST", f"/channels/{dm['id']}/messages", {"content": "\n".join(
                    [f"🎉 **Grattis – du vann veckans giveaway: {prize}!**",
                     f"Din kod: `{code}`",
                     "Ansök till VIP-gruppen i Telegram och skriv koden till boten – då släpps du in direkt, utan att "
                     "betala." + (f"\n👉 Ansök här: <{link}>" if link else ""),
                     "Koden fungerar en gång. Är du redan medlem kan du ge den till en vän."])})
                dm_ok = True
            except (NotifyError, KeyError, TypeError):
                pass
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if tg and tg.fallback_chat:  # ägaren får alltid veta – och koden, ifall vinnaren inte går att nå
            try:
                lines = ([f"Vinnare: {names[winner]} (Discord)", f"Kod: {code}"] if winner else ["Ingen var med."])
                lines.append(f"{len(entrants)} var med med totalt {sum(tickets.values())} lotter.")
                if winner and not dm_ok:
                    lines.append("⚠️ Jag kunde inte skicka koden privat till vinnaren – ge den själv.")
                tg.send_private(tg.fallback_chat, Message("🎁 Veckans giveaway är dragen", lines, "", buttons=[]))
            except Exception:
                pass
        try:
            if winner:
                discord_api(token, "POST", f"/channels/{channel}/messages", {
                    "content": f"🎉 Grattis <@{winner}>! Du vann **{prize}**. "
                               + ("Kolla dina privata meddelanden från boten." if dm_ok else
                                  "Skriv till en admin för att få din kod.")
                               + f"\n{len(entrants)} var med med totalt {sum(tickets.values())} lotter. "
                                 + (f"Ny giveaway startar nu – tryck {self.GIVEAWAY_EMOJI} på nästa inlägg!"
                                    if self.cfg.get("giveaway_new", True) else
                                    "Det här var den sista giveawayen – tack till alla som var med!"),
                    "allowed_mentions": {"users": [winner]}})
            else:
                discord_api(token, "POST", f"/channels/{channel}/messages", {
                    "content": (f"Ingen var med den här veckan – ny chans nu! Tryck {self.GIVEAWAY_EMOJI} på nästa inlägg."
                                if self.cfg.get("giveaway_new", True) else
                                "Ingen var med den här veckan. Det här var den sista giveawayen.")})
            old = discord_api(token, "GET", f"/channels/{channel}/messages/{message}") or {}
            discord_api(token, "PATCH", f"/channels/{channel}/messages/{message}", {
                "content": (str(old.get("content") or "") + "\n\n✅ **Avslutad**"
                            + (f" – vinnare: <@{winner}>" if winner else ""))[:2000],
                "allowed_mentions": {"parse": []}})
            discord_api(token, "DELETE", f"/channels/{channel}/pins/{message}")
        except NotifyError as e:
            log.warning("Discord-giveaway: kunde inte meddela vinnaren i kanalen (%s)", e.status)
        return f"dragen ({len(entrants)} med)" if winner else "dragen (ingen var med)"

    def check_trials(self, now: float | None = None) -> list[str]:
        """Provveckor: påminnelse ett dygn innan, och när den gått ut tas personen bort ur gruppen (kan ansöka igen)."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if self.dry_run or not self.store or not tg:
            return []  # (även när provveckan stängts av: de som redan har en går ut som de fått veta)
        now = int(now or time.time())
        done = []
        group = str(tg.chat_id)
        link = self.store.get_setting(f"join:link:{group}") or ""
        for user_id, chat, expires, plan in self.store.trials_to_warn(now):
            what = "Ditt vunna medlemskap" if plan == "vinst" else "Din provvecka"
            try:
                tg.send_private(str(user_id), Message(f"⏰ {what} slutar i morgon", [
                    f"Den går ut {datetime.fromtimestamp(expires, STOCKHOLM).strftime('%-d/%-m kl. %H:%M')}.",
                    "Vill du fortsätta få fynden? Betala för medlemskap och skicka en skärmdump på betalningen hit, "
                    "så uppgraderar jag dig innan den går ut."], "", buttons=[]))
            except Exception:
                pass  # personen kan ha stoppat boten – försök inte igen
            self.store.mark_trial_warned(user_id, chat)
            done.append("påminnelse")
        for user_id, chat, plan in self.store.expired_trials(now):
            try:  # "kick": bannlys och häv direkt, så att personen kan ansöka igen
                http_post_json(f"{tg.api}/banChatMember", {"chat_id": chat, "user_id": user_id})
                http_post_json(f"{tg.api}/unbanChatMember", {"chat_id": chat, "user_id": user_id, "only_if_banned": True})
            except NotifyError as e:
                why = e.description.lower()
                if not any(t in why for t in ("is an administrator", "chat owner", "not found")):
                    if not getattr(self, "_trial_warned", False):
                        self._trial_warned = True
                        log.warning("Provvecka: kunde inte ta bort en medlem (%s) – boten behöver rätten "
                                    "'Bannlysa användare' i gruppen.", e.status)
                    continue  # försök igen nästa varv
            except OSError:
                continue
            self.store.set_membership(user_id, chat, "slut")
            try:
                tg.send_private(str(user_id), Message(
                    "🎁 Ditt vunna medlemskap är slut" if plan == "vinst" else "🧪 Provveckan är slut", [
                        "Hoppas du gillade fynden! Du är inte längre med i gruppen.",
                        "Vill du fortsätta: ansök igen och betala för medlemskap" + (f" – {link}" if link else ".")],
                    "", buttons=[]))
            except Exception:
                pass
            done.append("vinst slut" if plan == "vinst" else "provvecka slut")
        if done:
            log.info("Provveckor: %s.", ", ".join(done))
        return done

    def discord_invite_board(self) -> bool:
        """Söndagar: veckans fem som bjudit in flest till Discord, i #bjud-in."""
        totals = invite_counts(self.store)
        before = json.loads(self.store.get_setting("discord:invites_snapshot") or "{}")
        week = sorted(((n - int(before.get(u, 0)), u) for u, n in totals.items()), reverse=True)
        week = [(n, u) for n, u in week if n > 0][:5]
        self.store.set_setting("discord:invites_snapshot", json.dumps(totals))
        if not week:
            return False
        medals = ["🥇", "🥈", "🥉", "4.", "5."]
        lines = [f"{m} <@{u}> – {n} {'ny' if n == 1 else 'nya'}" for m, (n, u) in zip(medals, week)]
        lines += ["", f"Bjud in {DiscordListener.REFERRALS} som går med → **VIP för halva priset**. "
                      "Skriv något i kanalen för att se hur många du har."]
        return self.discord_post("bjud-in", Message("📨 Veckans inbjudare", lines, ""))

    def discord_vip_check(self) -> int:
        """Ser till att kopplade VIP-medlemmar har rollen i Discord (ger den igen om den saknas) och tar bort den
        från dem som inte längre är med i Telegram-gruppen. Returnerar antalet borttagna."""
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        links = self.store.discord_links() if self.store else []
        if not token or not tg or not links:
            return 0
        guild = discord_guild(token)
        role = self.store.get_setting("discord:vip_role") or (discord_role(token, guild) if guild else None)
        if not guild or not role:
            return 0
        removed = 0
        for telegram_user, discord_user in links:
            try:
                info = http_post_json(f"{tg.api}/getChatMember", {"chat_id": tg.chat_id, "user_id": telegram_user})
            except (NotifyError, OSError):
                continue  # osäkert – försök igen i morgon
            if member_status_ok((info or {}).get("result") or {}):
                try:  # ofarligt om rollen redan finns – rättar till om den försvunnit eller aldrig kom fram
                    discord_api(token, "PUT", f"/guilds/{guild}/members/{discord_user}/roles/{role}")
                    discord_set_vip_nick(token, guild, discord_user, True)
                except NotifyError as e:
                    log.warning("Discord: kunde inte ge VIP-rollen (Discord svarade %s)%s", e.status,
                                " – flytta botens roll ovanför 💎 VIP under Serverinställningar › Roller"
                                if e.status == 403 else "")
                continue
            try:
                discord_api(token, "DELETE", f"/guilds/{guild}/members/{discord_user}/roles/{role}")
                discord_set_vip_nick(token, guild, discord_user, False)
            except NotifyError as e:
                if e.status != 404:  # 404: personen har lämnat Discord – ta bort kopplingen ändå
                    continue
            self.store.remove_discord_link(telegram_user)
            removed += 1
        if removed:
            log.info("Discord: tog bort VIP-rollen från %d som inte längre är med i Telegram-gruppen.", removed)
        return removed

    def discord_market_report(self, now: datetime) -> bool:
        """Måndagar i #vip-snack: veckans marknad bland fynden – vad som säljs snabbt, mest, bäst och vad som blir liggande."""
        week_start = int(now.timestamp()) - 7 * 86400
        this = self.store.deal_outcomes(week_start)
        if len(this) < 3:
            return False
        brands: dict[str, dict] = {}
        for _, brand, profit, status, sold_after in this:
            b = brands.setdefault(brand or "Okänt", {"n": 0, "sold": [], "profit": 0.0})
            b["n"] += 1
            b["profit"] += float(profit or 0)
            if status == "SÅLD" and sold_after:
                b["sold"].append(sold_after)
        prev = {brand or "Okänt": n for brand, n in self.store.db.execute(  # veckan innan
            "SELECT brand, COUNT(DISTINCT item_id) FROM deals WHERE ts >= ? AND ts < ? GROUP BY brand",
            (week_start - 7 * 86400, week_start))}

        def median(values):
            values = sorted(values)
            return values[(len(values) - 1) // 2]

        fast = sorted((median(b["sold"]), name) for name, b in brands.items() if len(b["sold"]) >= 2)[:3]
        most = sorted(((b["n"], name) for name, b in brands.items()), reverse=True)[:3]
        best = sorted(((b["profit"] / b["n"], name) for name, b in brands.items() if b["n"] >= 2), reverse=True)[:3]
        slow = [name for name, b in brands.items() if b["n"] >= 3 and len(b["sold"]) / b["n"] < 0.3][:3]
        rising = sorted(((b["n"] - prev.get(name, 0), name) for name, b in brands.items()), reverse=True)
        lines = [f"Veckans {len(this)} fynd i siffror:", ""]
        if fast:
            lines += ["⚡ **Säljs snabbast** – köp direkt när de dyker upp"]
            lines += [f"• {name} – hälften sålda {within(sec)}" for sec, name in fast] + [""]
        if most:
            lines += ["📦 **Flest fynd**"] + [f"• {name} – {n} st" for n, name in most] + [""]
        if best:
            lines += ["💰 **Störst snittvinst**"] + [f"• {name} – ≈ +{money(avg)} kr" for avg, name in best] + [""]
        if rising and rising[0][0] >= 2 and prev:
            lines += [f"📈 **Mer fynd än förra veckan:** {rising[0][1]} (+{rising[0][0]})", ""]
        if slow:
            lines += ["🐢 **Blir ofta liggande** – var försiktig: " + ", ".join(slow), ""]
        lines.append("Gäller fynden boten hittat – inte hela Vinted.")
        return self.discord_post("vip-snack", Message("📈 Veckans marknadsrapport", lines, ""))

    def discord_week(self, now: datetime) -> bool:
        """Söndagar: veckans tre största fynd som hann säljas, i #sålda-fynd."""
        since = int(now.timestamp()) - 7 * 86400
        rows = self.store.db.execute(
            "SELECT d.brand, d.title, d.price, d.resale, d.profit, MIN(s.sold_after) FROM deals d "
            "JOIN sent s ON s.item_id = d.item_id WHERE d.ts >= ? AND s.status = 'SÅLD' "
            "GROUP BY d.item_id ORDER BY d.profit DESC LIMIT 3", (since,)).fetchall()
        if not rows:
            return False
        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for medal, (brand, title, price, resale, profit, sold_after) in zip(medals, rows):
            lines.append(f"{medal} **{brand or 'Fynd'}** – {str(title or '')[:60]}")
            lines.append(f"Köpt {money(price)} kr · värd ca {money(resale)} kr · ≈ +{money(profit)} kr"
                         + (f" · sålt {within(sold_after)}" if sold_after else ""))
        link = next((v for _, v in self.store.settings_starting_with("join:link:")), "")
        if link:
            lines += ["", f"👉 Nästa vecka kan det vara du: {link}"]
        return self.discord_post(str(self.cfg.get("discord_teaser_channel") or "sålda-fynd"),
                                 Message("🏆 Veckans bästa fynd i VIP", lines, link or f"https://www.{self.cfg['domain']}/"))

    def discord_daily(self, now: datetime | None = None) -> list[str]:
        """Dagens resell-tips i #tips (på morgonen) och dagens siffror i #sålda-fynd (på kvällen)."""
        if self.dry_run or not self.store or not os.environ.get("DISCORD_BOT_TOKEN", "").strip():
            return []
        now = now or datetime.now(STOCKHOLM)
        today, get, put = now.date().isoformat(), self.store.get_setting, self.store.set_setting
        done = []
        if now.hour >= 8 and get("discord:tip:last") != today:
            put("discord:tip:last", today)
            tip = RESELL_TIPS[now.toordinal() % len(RESELL_TIPS)]
            if self.discord_post("tips", Message("💡 Dagens resell-tips", [tip], "")):
                done.append("tips")
        hour_key = f"{today}T{now.hour:02d}"
        if get("discord:vipcheck:last") != hour_key:  # en gång i timmen
            put("discord:vipcheck:last", hour_key)
            if self.discord_vip_check():
                done.append("VIP-kontroll")
        if now.weekday() == 0 and now.hour >= 8 and get("discord:market:last") != today:
            put("discord:market:last", today)
            if self.discord_market_report(now):
                done.append("marknadsrapporten")
        if now.weekday() == 6 and now.hour >= 8 and get("discord:invboard:last") != today:
            put("discord:invboard:last", today)
            if self.discord_invite_board():
                done.append("veckans inbjudare")
        hour = self.cfg.get("daily_summary_hour")
        hour = 20 if hour is None or hour is False else int(hour)
        if now.hour >= hour and get("discord:summary:last") != today:
            put("discord:summary:last", today)
            since = int(now.timestamp()) - 86400
            count, total = self.store.db.execute(
                "SELECT COUNT(DISTINCT item_id), COALESCE(SUM(profit), 0) FROM deals WHERE ts >= ?", (since,)).fetchone()
            if count:
                sold = self.store.db.execute("SELECT COUNT(DISTINCT item_id) FROM sent WHERE ts >= ? AND status = 'SÅLD'",
                                             (since,)).fetchone()[0]
                fastest = self.store.db.execute(
                    "SELECT d.brand, s.sold_after FROM sent s JOIN deals d ON d.item_id = s.item_id "
                    "WHERE s.ts >= ? AND s.sold_after IS NOT NULL ORDER BY s.sold_after LIMIT 1", (since,)).fetchone()
                link = next((v for _, v in self.store.settings_starting_with("join:link:")), "")
                lines = [f"VIP-boten hittade **{count} fynd** idag med möjlig vinst på totalt **{money(total)} kr**."]
                if sold:
                    lines.append(f"{sold} av dem var sålda redan samma dag.")
                if fastest and fastest[0]:
                    lines.append(f"Snabbast: {fastest[0]} – sålt {within(fastest[1])}.")
                if link:
                    lines += ["", f"👉 Få fynden direkt i mobilen: {link}"]
                if self.discord_post(str(self.cfg.get("discord_teaser_channel") or "sålda-fynd"),
                                     Message("📊 Dagens fynd i VIP", lines, link or f"https://www.{self.cfg['domain']}/")):
                    done.append("sammanfattning")
            # gratis-prischeckar från tidigare dagar behövs inte längre
            if now.weekday() == 6 and get("discord:week:last") != today and self.discord_week(now):
                put("discord:week:last", today)
                done.append("veckans bästa")

            for kind in ("pris", "legit"):
                self.store.db.execute("DELETE FROM settings WHERE key LIKE ? AND key NOT LIKE ?",
                                      (f"discord:{kind}:%", f"discord:{kind}:{today}:%"))
            self.store.db.commit()
        if done:
            log.info("Discord: skickade %s.", " och ".join(done))
        return done

    def teaser(self, item_id: int, sent_at: float, group: str, now: float | None = None) -> bool:
        """Smakprov i en gratis Discord-kanal: ett fynd som redan är sålt, med länk för att gå med.
        Kräver DISCORD_TEASER_WEBHOOK. Bara sålda fynd, så att ingen får fynden gratis."""
        hook = os.environ.get("DISCORD_TEASER_WEBHOOK") or str(self.cfg.get("discord_teaser_webhook") or "").strip()
        bot_token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        if not (hook or bot_token) or not self.store or self.dry_run:
            return False
        now = now or time.time()
        if now - sent_at > 86400:
            return False  # sålt efter mer än ett dygn – inget att visa upp
        row = self.store.db.execute("SELECT brand, title, price, resale, profit FROM deals WHERE item_id = ? "
                                    "ORDER BY ts DESC LIMIT 1", (item_id,)).fetchone()
        if not row or not row[4] or row[4] <= 0:
            return False
        key = f"teaser:{datetime.now(STOCKHOLM).date().isoformat()}"
        count = int(self.store.get_setting(key) or 0)
        if count >= self.TEASERS_PER_DAY:
            return False
        brand, title, price, resale, profit = row
        link = self.store.get_setting(f"join:link:{group}") or ""
        lines = [str(title or "")[:90],
                 f"Pris: {money(price)} kr · säljs för ca {money(resale)} kr",
                 f"Möjlig vinst: ≈ +{money(profit)} kr", "",
                 "Medlemmarna i Telegram-gruppen fick fyndet direkt när det lades upp."]
        if link:
            lines.append(f"👉 Få fynden direkt: {link}")
        msg = Message(f"❌ SÅLD {within(now - sent_at)} – {brand or 'Fynd'}", lines,
                      link or f"https://www.{self.cfg['domain']}/")
        if hook:
            DiscordNotifier(hook).send(msg)
        else:  # boten från "Bygg Discord-servern": skriv i kanalen #sålda-fynd
            channel = self.store.get_setting("discord:teaser_channel") or discord_channel(
                bot_token, str(self.cfg.get("discord_teaser_channel") or "sålda-fynd"), os.environ.get("DISCORD_GUILD_ID"))
            if not channel:
                log.warning("Discord: hittar ingen kanal som heter #sålda-fynd – kör Bygg Discord-servern.")
                return False
            self.store.set_setting("discord:teaser_channel", channel)
            try:
                discord_api(bot_token, "POST", f"/channels/{channel}/messages", {"embeds": [discord_embed(msg)]})
            except NotifyError as e:
                if e.status == 404:
                    self.store.set_setting("discord:teaser_channel", "")  # kanalen borttagen – leta igen nästa gång
                raise
        self.store.set_setting(key, str(count + 1))
        log.info("Discord: skickade ett smakprov.")
        return True

    def daily_summary(self, now: datetime | None = None) -> bool:
        """Skickar "Dagens 5 bästa fynd" en gång per dag, efter daily_summary_hour (svensk tid)."""
        hour = self.cfg.get("daily_summary_hour")
        if hour is None or hour is False or self.dry_run or not self.store or not self.notifiers:
            return False
        now = now or datetime.now(STOCKHOLM)
        today = now.date().isoformat()
        if now.hour < int(hour) or self.store.get_setting("summary:last") == today:
            return False
        rows = self.store.top_deals(int(now.timestamp()) - 86400)
        self.store.set_setting("summary:last", today)
        if not rows:
            return False
        lines, buttons = [], []
        for i, (brand, title, price, profit, url, search) in enumerate(rows, 1):
            lines.append(f"{i}. {brand or 'Okänt märke'} – {money(price)} kr (≈ +{money(profit)} kr) · {title[:60]}")
            buttons.append([{"text": f"{i}. {brand or 'Fynd'} – {money(price)} kr", "url": url}])
        msg = Message(f"⭐ Dagens {len(rows)} bästa fynd", lines + ["", "Tryck på en knapp för att öppna annonsen."],
                      f"https://www.{self.cfg['domain']}/", topic=self.cfg.get("summary_topic") or None, buttons=buttons)
        if not self._deliver(msg):
            self.store.set_setting("summary:last", "")  # försök igen nästa varv
            return False
        log.info("Skickade dagens bästa fynd.")
        return True

    def weekly_report(self, now: datetime | None = None) -> bool:
        """Veckorapport på söndagar efter daily_summary_hour (svensk tid), en gång per vecka."""
        hour = self.cfg.get("daily_summary_hour")
        if not self.cfg.get("weekly_report", True) or self.dry_run or not self.store or not self.notifiers:
            return False
        hour = 20 if hour is None or hour is False else int(hour)
        now = now or datetime.now(STOCKHOLM)
        year, week, _ = now.isocalendar()
        if now.weekday() != 6 or now.hour < hour or self.store.get_setting("weekly:last") == f"{year}-{week}":
            return False
        stats = self.store.week_stats(int(now.timestamp()) - 7 * 86400)
        self.store.set_setting("weekly:last", f"{year}-{week}")
        if not stats["deals"]:
            return False
        lines = [f"🔥 {stats['deals']} fynd den här veckan"]
        if stats["sent"]:
            line = f"❌ {stats['sold']} av {stats['sent']} såldes"
            if stats["median_sold_after"] is not None:
                line += f" – hälften av dem {within(stats['median_sold_after'])}"
            lines.append(line)
        if stats["brand"]:
            brand, count, profit = stats["brand"]
            lines.append(f"🏆 Flest fynd: {brand} ({count} st, ≈ +{money(profit)} kr sammanlagt)")
        buttons = None
        if stats["best"]:
            brand, title, price, profit, url = stats["best"]
            lines.append(f"💎 Största fyndet: {brand or 'Okänt märke'} – {money(price)} kr (≈ +{money(profit)} kr) · {title[:50]}")
            buttons = [[{"text": f"💎 {brand or 'Fynd'} – {money(price)} kr", "url": url}]]
        if stats["top_claimer"]:
            name, count = stats["top_claimer"]
            lines.append(f"🙋 Flest tagna fynd: {name} ({count} st)")
        msg = Message("📊 Veckans fynd", lines, f"https://www.{self.cfg['domain']}/",
                      topic=self.cfg.get("summary_topic") or None,
                      buttons=buttons or [[{"text": "Öppna Vinted", "url": f"https://www.{self.cfg['domain']}/"}]])
        if not self._deliver(msg):
            self.store.set_setting("weekly:last", "")  # försök igen nästa varv
            return False
        log.info("Skickade veckorapporten.")
        return True

    def monthly_leaderboard(self, now: datetime | None = None) -> bool:
        """Förra månadens vinsttopplista, den 1:a i månaden efter daily_summary_hour."""
        hour = self.cfg.get("daily_summary_hour")
        if self.dry_run or not self.store or not self.notifiers or hour is None or hour is False:
            return False
        now = now or datetime.now(STOCKHOLM)
        last_month = month_start(month_start(now) - timedelta(days=1))
        key = last_month.strftime("%Y-%m")
        if now.day != 1 or now.hour < int(hour) or self.store.get_setting("monthly:last") == key:
            return False
        self.store.set_setting("monthly:last", key)
        msg = leaderboard_message(self.store, self.cfg, last_month)
        if not self.store.leaderboard(int(last_month.timestamp()), int(month_start(now).timestamp())):
            return False
        msg.title = "🏆 Förra månadens topplista"
        msg.url, msg.topic = f"https://www.{self.cfg['domain']}/", self.cfg.get("summary_topic") or None
        msg.buttons = [[{"text": "Öppna Vinted", "url": msg.url}]]
        if not self._deliver(msg):
            self.store.set_setting("monthly:last", "")
            return False
        return True

    def run_offer(self, now: datetime | None = None) -> int:
        """Erbjudandet i config.yaml: ett inlägg till alla i Discord, och ett privat meddelande till dem som redan har
        ansökt i Telegram men inte är med. Var och en får det högst en gång, aldrig på natten."""
        now = now or datetime.now(STOCKHOLM)
        offer = current_offer(self.cfg, f"{now:%Y-%m-%d}")
        if self.dry_run or not self.store:
            return 0
        if not offer:
            self.end_offer(now)
            return 0
        if not 9 <= now.hour < 22:
            return 0
        key, base = f"offer:{offer['id']}", base_price(self.cfg)
        if not self.store.get_setting(key + ":start"):  # den som ansöker senare ser priset direkt i svaret
            self.store.set_setting(key + ":start", str(int(now.timestamp())))
            self.store.set_setting("offer:log", json.dumps({"price": offer["price"], "from": int(now.timestamp()),
                                                           "until": str(offer["until"])}))
        start, until = int(self.store.get_setting(key + ":start")), offer_until(offer)
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        if token and not self.store.get_setting(key + ":discord"):
            self.offer_to_discord(token, offer, key)
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        pay = pay_text(self.cfg, (self.store.get_setting("join:payinfo") or "").strip())
        if not tg or not pay:
            return 0
        sent = missed = 0
        for user_id, _, ts in self.store.pending_join_requests():
            mine = f"{key}:dm:{user_id}"
            if ts > start or self.store.get_setting(mine) or tg.is_member(user_id):
                continue
            self.store.set_setting(mine, "1")  # före: hellre missad än två gånger
            try:
                tg.send_private(str(user_id), Message(f"🎄 {offer['name'].capitalize()}: VIP för {offer['price']} kr", [
                    f"Du har ansökt till vår grupp med Vinted-fynd. Till och med {until} kostar VIP {offer['price']} kr "
                    f"i stället för {base} kr.", "",
                    "Så går du med:", f"1. {pay}", "2. Skicka en skärmdump på betalningen här i chatten.", "",
                    "Du släpps in när betalningen är kollad. Har du redan betalat behöver du inte göra något."], "", buttons=[]))
                sent += 1
            except Exception as e:
                missed += 1
                if never_arrived(e):
                    self.store.set_setting(mine, "")  # nytt försök nästa körning
            time.sleep(self.OFFER_PAUSE)
        if sent or missed:
            log.info("Erbjudandet: skickade privat till %d som ansökt (%d gick inte att nå).", sent, missed)
        return sent

    def end_offer(self, now: datetime) -> None:
        """Erbjudandet är slut eller borttaget ur config.yaml: tar bort inlägget i Discord och skriver upp när det slutade."""
        last = json.loads(self.store.get_setting("offer:log") or "{}")
        if not last or last.get("borta"):
            return
        if "to" not in last:
            last["to"] = int(now.timestamp())
            self.store.set_setting("offer:log", json.dumps(last))
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        channel = self.discord_channel_id(token, "vip-telegram") if token else None
        if not channel:
            return
        removed = 0
        try:
            for msg in discord_api(token, "GET", f"/channels/{channel}/messages?limit=100") or []:
                title = str(((msg.get("embeds") or [{}])[0] or {}).get("title") or "")
                if (msg.get("author") or {}).get("bot") and title.startswith(f"🎄 VIP för {last['price']} kr i stället"):
                    discord_api(token, "DELETE", f"/channels/{channel}/messages/{msg['id']}")
                    removed += 1
        except (NotifyError, OSError) as e:  # nytt försök nästa körning
            log.warning("Discord: kunde inte ta bort erbjudandet (%s)", getattr(e, "status", type(e).__name__))
            return
        self.store.set_setting("offer:log", json.dumps({**last, "borta": 1}))
        log.info("Erbjudandet är slut: tog bort %d inlägg i Discord.", removed)

    OFFER_PAUSE = 1.0

    def offer_to_discord(self, token: str, offer: dict, key: str) -> None:
        channel, buy = (self.discord_channel_id(token, n) for n in ("vip-telegram", "köp-vip"))
        if not channel or not buy:
            return
        self.store.set_setting(key + ":discord", "1")  # före: hellre missat än två @everyone
        try:
            discord_api(token, "POST", f"/channels/{channel}/messages", {
                "content": f"@everyone 🎄 {offer['name'].capitalize()}: VIP för {offer['price']} kr",
                "allowed_mentions": {"parse": ["everyone"]},
                "embeds": [{"title": f"🎄 VIP för {offer['price']} kr i stället för {base_price(self.cfg)} kr",
                            "color": DISCORD_GOLD, "description": "\n".join([
                                f"Erbjudandet gäller till och med **{offer_until(offer)}**.", "",
                                "• Fynden direkt i mobilen, med uträknad vinst och kopierisk",
                                "• Egna bevakningar på vilket märke som helst",
                                "• Prischeck och legitcheck utan gräns", "",
                                f"Gå till <#{buy}> och tryck på **Köp VIP**, så öppnas en privat tråd med hur du betalar."])}]})
        except (NotifyError, OSError) as e:
            if never_arrived(e):
                self.store.set_setting(key + ":discord", "")
            log.warning("Discord: kunde inte skriva om erbjudandet (%s)", getattr(e, "status", type(e).__name__))
            return
        log.info("Discord: skrev om erbjudandet.")

    def discord_news(self, item: dict, key: str, today: str) -> int:
        """En nyhet i en Discord-kanal. <#kanalnamn> i texten blir en länk till kanalen. Ingen pingas."""
        token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
        channel = self.discord_channel_id(token, str(item["discord"])) if token else None
        if not channel:
            return 0
        text = re.sub(r"<#([^\d>][^>]*)>", lambda m: f"<#{c}>" if (c := self.discord_channel_id(token, m[1])) else f"#{m[1]}",
                      str(item["text"]).strip())
        self.store.set_setting(key, today)  # före: hellre missad än två gånger
        try:
            discord_api(token, "POST", f"/channels/{channel}/messages", {
                "allowed_mentions": {"parse": []}, "embeds": [{"title": item["title"], "description": text, "color": DISCORD_GOLD}]})
        except (NotifyError, OSError) as e:
            if never_arrived(e):
                self.store.set_setting(key, "")  # nytt försök nästa körning
            log.warning("Kunde inte skriva en nyhet i Discord (%s)", getattr(e, "status", type(e).__name__))
            return 0
        log.info("Skrev en nyhet i Discord.")
        return 1

    def group_news(self, today: str | None = None) -> int:
        """Nyheter till gruppen (news i config.yaml): var och en skrivs en gång, senast den dag som står i until."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if self.dry_run or not self.store or not tg or not str(tg.chat_id).startswith("-"):
            return 0
        today, sent = today or f"{datetime.now(STOCKHOLM):%Y-%m-%d}", 0
        for item in self.cfg.get("news") or []:
            key = f"news:{item['id']}"
            if self.store.get_setting(key) or str(item["until"]) < today:
                continue
            if item.get("discord"):
                sent += self.discord_news(item, key, today)
                continue
            buttons = menu_links(self.store.get_setting("bot:username") or "", *(item.get("buttons") or []))
            self.store.set_setting(key, today)  # före: hellre missad än två gånger
            try:
                tg.send(Message(item["title"], str(item["text"]).strip().splitlines(), "", buttons=buttons,
                                topic=item.get("topic") or self.cfg.get("chat_topic") or None))
            except (NotifyError, OSError) as e:
                self.store.set_setting(key, "")  # nytt försök nästa körning
                log.warning("Kunde inte skriva en nyhet i gruppen (%s)", getattr(e, "status", type(e).__name__))
                continue
            sent += 1
            log.info("Skrev en nyhet i gruppen.")
        return sent

    TUNE_MIN, TUNE_MAX = 0.8, 1.25  # vinstgränsen kan bli 80–125 % av den i config.yaml
    TUNE_RARE = 28                  # färre fynd än så på två veckor (2 om dagen) = ett märke som får få fynd

    def apply_tuning(self) -> None:
        """Sätter varje sökings vinstgräns till config.yaml-värdet gånger den sparade justeringen."""
        for search in self.searches:
            if search.base_min_profit is None:
                search.base_min_profit = search.min_profit
            factor = 1.0
            if self.store and self.cfg.get("auto_tune", True):
                try:
                    factor = float(self.store.get_setting(f"tune:{search.name}") or 1)
                except ValueError:
                    pass
            search.min_profit = round(search.base_min_profit * min(self.TUNE_MAX, max(self.TUNE_MIN, factor)))
        chosen = json.loads(self.store.get_setting("tune:hot") or "[]") \
            if self.store and self.cfg.get("auto_tune", True) else []
        for search in self.searches:
            if search.base_hot is None:
                search.base_hot = search.hot
            search.hot = search.name in chosen if chosen else search.base_hot

    def auto_tune(self, now: datetime | None = None) -> list[str]:
        """En gång per dygn: fynd som sällan säljs inom ett dygn höjer sökningens vinstgräns (färre, bättre fynd);
        fynd som säljs på minuter sänker den lite (fler fynd i det som går åt). En höjd gräns går tillbaka mot
        config.yaml när fynden säljs bra igen, eller när den gett för få fynd för att säga något – annars fastnar
        den i taket. Märken med få fynd går tillbaka direkt: där får en höjd gräns fliken att stå tom.
        Väljer också vilka sökningar som ska köras extra ofta: där mest vinst försvinner snabbt."""
        if not self.cfg.get("auto_tune", True) or self.dry_run or not self.store:
            return []
        now = now or datetime.now(STOCKHOLM)
        today = now.date().isoformat() + ":v3"               # v3: lägre tak, och få fynd = tillbaka direkt – räkna om nu
        if self.store.get_setting("tune:last") == today:
            return []
        self.store.set_setting("tune:last", today)
        until = int(now.timestamp()) - 86400                 # fynd som hunnit få ett dygn på sig
        changed = []
        for search in self.searches:
            deals, sold, median = self.store.search_outcomes(search.name, until - 14 * 86400, until)
            key = f"tune:{search.name}"
            stored = float(self.store.get_setting(key) or 1)
            factor = min(self.TUNE_MAX, stored)
            new = factor
            if deals >= 5 and sold / deals < 0.2:
                new = min(self.TUNE_MAX, factor * 1.1)       # fynden blir liggande: kräv mer vinst
            elif sold >= 3 and sold / deals >= 0.6 and median is not None and median <= 1800:
                new = max(self.TUNE_MIN, factor * 0.95)      # allt går åt på minuter: släpp fram lite fler
                if factor > 1:
                    new = min(new, max(1.0, factor * 0.9))
            elif factor > 1 and deals < self.TUNE_RARE:
                new = 1.0                                    # få fynd som inte blir liggande: tillbaka direkt
            elif factor > 1 and sold / deals >= 0.35:
                new = max(1.0, factor * 0.9)                 # säljs bra: tillbaka mot config.yaml, lite i taget
            if abs(new - stored) > 1e-9:
                self.store.set_setting(key, f"{new:.3f}")
                changed.append(search.name)
        slots = [s.name for s in self.searches if (s.hot if s.base_hot is None else s.base_hot)]
        names = {s.name for s in self.searches}
        fast = [n for n in self.store.fast_value(until - 14 * 86400, until) if n in names]
        chosen = list(dict.fromkeys(fast + slots))[:len(slots)]  # lika många som i config.yaml – samma tempo
        self.store.set_setting("tune:hot", json.dumps(chosen, ensure_ascii=False))
        if chosen:
            log.info("Söks extra ofta: %s", ", ".join(chosen))
        self.apply_tuning()
        if changed:
            log.info("Justerade vinstgränsen för %d sökningar efter hur fynden säljs: %s", len(changed), ", ".join(changed))
        return changed

    PRIVATE_EVERY = 540    # varje privat bevakning söks ungefär var 10:e minut
    PRIVATE_DEAL = 0.6     # utan maxpris: högst 60 % av vad sökordet brukar kosta just nu

    PRIVATE_BURST = 15     # så många annonser per person och gång, sedan en länk till resten

    def more_on_vinted(self, tg: "TelegramNotifier", user_id: int, query: str, limit: float, looking: PrivateSearch) -> None:
        kinds = [("catalog[]", c) for c in looking.garment.catalogs] if looking.garment else []
        url = f"https://www.{self.cfg['domain']}/catalog?" + urllib.parse.urlencode(
            ([("search_text", looking.query)] if looking.query else []) + kinds
            + [("price_to", f"{limit:g}"), ("currency", self.cfg["currency"]), ("order", "newest_first")])
        try:
            tg.send_private(str(user_id), Message(f"🔔 Fler nya {query}", [
                f"Det kom fler än {self.PRIVATE_BURST} annonser på en gång. Resten ser du på Vinted."], url))
        except Exception as e:
            log.warning("Kunde inte skicka en privat bevakning (%s)", type(e).__name__)

    def no_hits(self, tg: "TelegramNotifier", key: str, people: list[tuple]) -> None:
        """Ingen av de nyaste annonserna har orden i bevakningen: säg till en gång, annars väntar man i onödan."""
        if self.store.get_setting(f"pw:tom:{key}"):
            return
        self.store.set_setting(f"pw:tom:{key}", str(int(time.time())))
        for user_id, query in dict.fromkeys((p[0], p[1]) for p in people):
            try:
                tg.send_private(str(user_id), Message(f"🔔 Inga träffar på \"{query}\" just nu", [
                    "Ingen av de nyaste annonserna på Vinted har alla de orden. Jag fortsätter leta, men du får troligen "
                    "fler träffar med färre ord: bara märket, eller märket och ett plagg (t.ex. Superdry hoodie).",
                    "Ändra under 📋 Mina bevakningar."], "", buttons=[]))
            except Exception as e:
                log.warning("Kunde inte skicka en privat bevakning (%s)", type(e).__name__)

    PRIVATE_STALE = 86400  # en bevakning som inte kollats på så här länge börjar om tyst

    def check_private_watches(self, max_queries: int = 10, deadline: float | None = None) -> int:
        """/bevaka för märken som gruppen inte bevakar: boten söker själv och skickar bra annonser privat.
        Inget av det postas i gruppen."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if self.dry_run or not self.store or not tg or not hasattr(self.client, "fetch"):
            return 0
        groups = private_searches(self.store, self.searches)
        now = time.time()
        due = sorted((float(self.store.get_setting(f"pw:last:{k}") or 0), k) for k in groups)
        due = [k for last, k in due if now - last >= self.PRIVATE_EVERY][:max_queries]
        catalogs = sorted({c for s in self.searches for c in s.catalog_ids})
        sent = 0
        for i, key in enumerate(due):
            if deadline and time.monotonic() >= deadline:
                break
            if i or self.searches:
                self._pause()
            name = f"privat:{key}"
            looking, people = groups[key], groups[key].people
            garment = looking.garment
            search = build_search({"name": name, "query": looking.query, "catalog": list(garment.catalogs) if garment else catalogs,
                                   "resale": 1, "max_price": looking.cap or 1_000_000, "min_profit": 0}, self.cfg)
            last = float(self.store.get_setting(f"pw:last:{key}") or 0)
            # Ny, eller återupptagen efter ett uppehåll: börja tyst, annars skickas gamla annonser som nya.
            first = not self.store.is_initialized(name) or 0 < last < now - self.PRIVATE_STALE
            try:
                items = self.client.fetch(search, 1, price_cap=bool(looking.cap))
                for page in range(2, 4):  # är allt på sidan nytt kan fler ha kommit – bläddra vidare
                    if first or not items or any(self.store.seen_price(it.id, name) is not None for it in items):
                        break
                    self._pause()
                    items += self.client.fetch(search, page, price_cap=bool(looking.cap))
            except Blocked:
                raise
            except FetchError:
                continue
            items = list({it.id: it for it in items}.values())
            self.store.set_setting(f"pw:last:{key}", str(int(now)))
            matching = [it for it in items if watch_matches(people[0][1], [], it, garment)]
            for it in items:  # även de som inte passar är sedda – annars bläddras det vidare i onödan varje gång
                if it not in matching and self.store.seen_price(it.id, name) is None:
                    self.store.mark_seen(it.id, it.price, name)
            if items and not matching:
                self.no_hits(tg, key, [p for p in people if tg.is_member(p[0])])
            elif matching:
                self.store.db.execute("DELETE FROM settings WHERE key = ?", (f"pw:tom:{key}",))
            items = matching
            prices = sorted(it.price for it in items)
            if len(prices) >= 8 and not looking.cap:
                self.store.set_setting(f"pw:median:{key}", str(prices[(len(prices) - 1) // 2]))
            median = float(self.store.get_setting(f"pw:median:{key}") or 0) or None
            many: dict[int, int] = {}  # person -> skickade den här gången
            for it in items:
                prev = self.store.seen_price(it.id, name)
                if prev is not None and not price_cut(prev, it.price):
                    self.store.touch(name, [it.id], {} if price_cut(it.price, prev) else {it.id: it.price})
                    continue
                self.store.mark_seen(it.id, it.price, name)
                if first:
                    continue  # första gången: bara spara det som redan finns
                told: set[int] = set()  # samma person kan ha flera bevakningar som passar (t.ex. två storlekar)
                for user_id, query, sizes, max_price, mode in people:
                    if user_id in told:
                        continue
                    if not tg.is_member(user_id):
                        self.store.pause_watches(user_id)  # har lämnat gruppen – bara för medlemmar
                        continue
                    good = median * self.PRIVATE_DEAL if median else None  # klart under vanligt pris
                    if mode == "fynd":
                        limit = min(max_price, good) if max_price and good else good
                    else:
                        limit = max_price or good
                    if not limit or it.price > limit or (prev is not None and prev <= limit):
                        continue  # för dyrt, eller redan skickad före prissänkningen
                    if mode == "allt":  # precis allt: bara orden, storleken och priset avgör
                        if not watch_matches(query, sizes, it, garment):
                            continue
                    else:
                        check = build_search({"name": name, "query": query, "catalog": catalogs,
                                              "resale": max(limit, median or 0) + 1, "max_price": limit, "min_profit": -1e9,
                                              "min_roi_percent": -1e9, "sizes": sizes}, self.cfg)
                        if not evaluate(it, check, self.cfg)[0]:
                            continue
                    told.add(user_id)
                    many[user_id] = many.get(user_id, 0) + 1
                    if many[user_id] > self.PRIVATE_BURST:
                        if many[user_id] == self.PRIVATE_BURST + 1:
                            self.more_on_vinted(tg, user_id, query, limit, looking)
                        continue
                    lines = [it.title, f"📏 {it.size or '–'} · {it.condition or 'okänt skick'}"]
                    if prev is not None:
                        lines.append(f"📉 Prissänkt från {money(prev)} kr")
                    if median and it.price < median:
                        lines.append(f"📊 \"{query}\" kostar runt {money(median)} kr på Vinted just nu "
                                     f"({round((1 - it.price / median) * 100)} % under)")
                    lines.append(f"🔔 Din privata bevakning: {watch_label(query, sizes, max_price)}")
                    msg = Message(f"🔔 {it.brand or query} – {money(it.price)} kr", lines, it.url, it.photo)
                    try:
                        tg.send_private(str(user_id), msg)
                        sent += 1
                    except NotifyError as e:
                        if e.status == 403 or "chat not found" in e.description.lower():
                            self.store.pause_watches(user_id)
                        if not self.keep_for_later(msg, e, str(user_id)):
                            log.warning("Kunde inte skicka en privat bevakning (%s)", e.status)
                    except Exception as e:
                        if self.keep_for_later(msg, e, str(user_id)):
                            continue
                        log.warning("Kunde inte skicka en privat bevakning (%s)", type(e).__name__)
            if first:
                self.store.set_initialized(name)
        return sent

    def check_follows(self, max_checks: int = 5, deadline: float | None = None) -> int:
        """Kollar annonser som medlemmar följer (/följ): prissänkt eller såld -> privat meddelande."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if self.dry_run or not self.store or not tg or not hasattr(self.client, "fetch_listing_page"):
            return 0
        told = 0
        for i, (item_id, people) in enumerate(self.store.due_follows(max_checks).items()):
            if i:
                if deadline and time.monotonic() >= deadline:
                    break
                self._pause()
            try:
                body = self.client.fetch_listing_page(item_id)
                listing = parse_listing(body, self.client.base, item_id) if body else None
            except Blocked:
                raise
            except Exception:
                continue  # nytt försök nästa varv
            url = f"https://www.{self.cfg['domain']}/items/{item_id}"
            gone = body is None or bool(listing and listing.sold)
            price = listing.price if listing else None
            for user_id, title, old in people:
                if not tg.is_member(user_id):
                    continue  # har lämnat gruppen – bara för medlemmar
                if gone:
                    msg = Message("❌ Annonsen du följer är såld", [title or "", "Den är borttagen från dina följda annonser."], url)
                elif price is not None and old is not None and price_cut(old, price):
                    msg = Message(f"📉 Prissänkt: {money(old)} → {money(price)} kr", [title or "",
                                  f"Sänkt med {money(old - price)} kr. Skynda dig om du vill ha den!"], url)
                else:
                    continue
                try:
                    tg.send_private(str(user_id), msg)
                    told += 1
                except Exception as e:  # personen har stoppat boten e.d.
                    log.warning("Kunde inte meddela en följare (%s)", getattr(e, "status", type(e).__name__))
            self.store.follow_checked(item_id, price, gone)
        return told

    ALARM_GAP = 40 * 60        # boten har stått still så här länge
    ALARM_BLOCKED = 3          # varv i rad som Vinted spärrat
    ALARM_NO_DEALS = 12 * 3600

    def owner_alarms(self, now: float | None = None) -> list[str]:
        """Privat meddelande till ägaren när något är fel: boten har stått still, Vinted spärrar den
        flera varv i rad, eller inga fynd har kommit på länge. Körs efter varje varv."""
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        if not self.cfg.get("owner_alarms", True) or self.dry_run or not self.store or not tg:
            return []
        owner = tg.fallback_chat or (None if str(tg.chat_id).startswith("-") else str(tg.chat_id))
        now = time.time() if now is None else now
        get, put = self.store.get_setting, self.store.set_setting
        clock = lambda ts: datetime.fromtimestamp(ts, STOCKHOLM).strftime("%H:%M")  # noqa: E731
        alarms: list[tuple[str, list[str]]] = []

        last_run = float(get("health:last_run") or 0)
        put("health:last_run", str(int(now)))
        if last_run and now - last_run > self.ALARM_GAP:
            alarms.append(("🚨 Boten stod still", [
                f"Ingen körning mellan kl. {clock(last_run)} och {clock(now)} ({within(now - last_run)[5:]}).",
                "Den är igång igen nu. Fynd som kom under tiden kan ha missats."]))

        if self.cycle_blocked is not None:
            blocked = int(get("health:blocked") or 0)
            if self.cycle_blocked:
                blocked += 1
                if blocked == self.ALARM_BLOCKED:
                    alarms.append(("🚨 Vinted spärrar boten", [
                        f"Vinted har nekat boten {blocked} varv i rad, så inga nya fynd kommer just nu.",
                        "Den försöker igen av sig själv – du får besked när det släpper."]))
            else:
                if blocked >= self.ALARM_BLOCKED:
                    alarms.append(("✅ Vinted släpper igenom boten igen", ["Sökningarna fungerar som vanligt."]))
                blocked = 0
            put("health:blocked", str(blocked))

        last_deal = self.store.db.execute("SELECT MAX(ts) FROM deals").fetchone()[0]
        if last_deal and now - last_deal > self.ALARM_NO_DEALS and now - float(get("health:no_deals") or 0) > 86400:
            put("health:no_deals", str(int(now)))
            alarms.append(("🚨 Inga fynd på länge", [
                f"Senaste fyndet kom för {within(now - last_deal)[5:]} sedan.",
                "Sökningarna körs, men inget går igenom filtren – vinstgränserna kan vara för höga."]))

        repo = os.environ.get("GITHUB_REPOSITORY")
        url = f"https://github.com/{repo}/actions" if repo else f"https://www.{self.cfg['domain']}/"
        sent = []
        for title, lines in alarms if owner else []:
            try:
                tg.send_private(owner, Message(title, lines, url, buttons=[[
                    {"text": "Öppna körningarna" if repo else "Öppna Vinted", "url": url}]]))
                sent.append(title)
            except Exception as e:
                log.warning("Kunde inte skicka larmet till ägaren (%s)", getattr(e, "status", type(e).__name__))
        if sent:
            log.info("Skickade %d larm till ägaren.", len(sent))
        return sent

    def try_daily_summary(self) -> None:
        """Dagens bästa och (på söndagar) veckorapporten – fel här får aldrig stoppa boten."""
        for report, what in ((self.daily_summary, "dagens bästa fynd"), (self.weekly_report, "veckorapporten"),
                             (self.monthly_leaderboard, "månadens topplista"), (self.group_news, "nyheterna till gruppen"), (self.run_offer, "erbjudandet"), (self.auto_tune, "självjusteringen"),
                             (self.owner_alarms, "larmen till ägaren"),
                             (self.discord_daily, "Discord-tipset och -sammanfattningen"),
                             (self.check_trials, "provveckorna"),
                             (self.discord_giveaway, "veckans giveaway"), (self.tiktok_giveaway, "TikTok-giveawayen"),
                             (self.discord_vip_count, "antalet VIP-medlemmar i Discord"),
                             (self.check_subscriptions, "kortprenumerationerna")):
            error = None
            try:
                report()
            except Exception as e:
                log.exception("Kunde inte skicka %s", what)
                error = e
            try:
                self.job_result(what, error)
            except Exception as e:  # t.ex. låst databas – resten av jobben ska köras ändå
                log.warning("Kunde inte spara hur det gick för %s (%s)", what, type(e).__name__)

    JOB_FAILS = 3   # körningar i rad som ett jobb får misslyckas innan ägaren får veta det

    def job_result(self, what: str, error: Exception | None) -> None:
        """Räknar fel i rad per jobb och säger till ägaren en gång när ett jobb slutat fungera."""
        if not self.store or self.dry_run or not self.cfg.get("owner_alarms", True):
            return
        key = f"health:job:{what}"
        fails = int(self.store.get_setting(key) or 0)
        if error is None:
            if not fails:
                return
            text = ("✅ Fungerar igen", [f"Jobbet \"{what}\" fungerar som vanligt igen."])
            self.store.set_setting(key, "0")
            tell = fails >= self.JOB_FAILS
        else:
            why = f"HTTP {error.status}" if isinstance(error, NotifyError) else type(error).__name__
            text = ("🚨 Något i boten har slutat fungera", [
                f"Jobbet \"{what}\" har misslyckats {fails + 1} gånger i rad ({why}).",
                "Resten av boten fungerar som vanligt. Du får besked när det fungerar igen."])
            self.store.set_setting(key, str(fails + 1))
            tell = fails + 1 == self.JOB_FAILS
        tg = next((n for n in self.notifiers if isinstance(n, TelegramNotifier)), None)
        owner = tg and (tg.fallback_chat or (None if str(tg.chat_id).startswith("-") else str(tg.chat_id)))
        if tell and owner:
            try:
                tg.send_private(owner, Message(*text, "", buttons=[]))
            except Exception as e:
                log.warning("Kunde inte skicka larmet till ägaren (%s)", getattr(e, "status", type(e).__name__))

    def run_forever(self) -> None:
        backoff = 0
        while True:
            try:
                found = self.run_cycle()
                backoff = 0
            except Blocked as e:
                backoff = min(max(backoff * 2, 60), 900)
                log.warning("Vinted nekade anropet (%s) – pausar %d s och försöker igen", e, backoff)
                self.try_daily_summary()  # behöver inte Vinted
                time.sleep(backoff)
                continue
            self.try_daily_summary()
            wait = float(self.cfg["interval_seconds"]) * random.uniform(0.8, 1.2)
            log.info("Varv klart: %d fynd. Nästa sökning om %d s.", found, wait)
            time.sleep(wait)


def calibrate(searches: list[Search], client: VintedClient, cfg: dict) -> None:
    """Visar medianpriset på aktuella annonser per märke, som stöd för 'resale'-värdena."""
    print("Annonspriser just nu (utan maxpris). Faktiska försäljningspriser ligger ofta 10–20 % lägre.\n")
    for i, search in enumerate(searches):
        prices: dict[str, list[float]] = {}
        rules = {r.label: r for r in search.all_rules()}
        for page in (1, 2):
            if i or page > 1:
                time.sleep(random.uniform(*cfg["delay_between_searches"]))
            try:
                items = client.fetch(search, page, price_cap=False)
            except FetchError as e:
                print(f"{search.name}: {e}")
                break
            for item in items:
                rule = search.rule_for(item.brand)
                if rule:
                    prices.setdefault(rule.label, []).append(item.price)
        print(search.name)
        for label, rule in rules.items():
            ps = prices.get(label, [])
            if len(ps) < 5:
                print(f"   {label:<22} för få annonser ({len(ps)})")
                continue
            q1, med, q3 = statistics.quantiles(ps, n=4)
            print(f"   {label:<22} n={len(ps):<3} median {money(med):>6} kr  (mitten-50 %: {money(q1)}–{money(q3)})"
                  f"   resale i config: {money(rule.resale)}  max_price: {money(rule.max_price)}")
        print()


# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    started = time.monotonic()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    ap = argparse.ArgumentParser(description="Bevakar Vinted efter underprisade märkesplagg och skickar notiser.")
    ap.add_argument("-c", "--config", default=str(HERE / "config.yaml"), help="konfigurationsfil (standard: config.yaml)")
    ap.add_argument("--db", help="SQLite-fil för sedda annonser (standard: vinted_bot.db bredvid configen)")
    ap.add_argument("--once", action="store_true", help="kör ett varv och avsluta (t.ex. från cron)")
    ap.add_argument("--dry-run", action="store_true", help="visa vad som matchar just nu – skickar och sparar inget")
    ap.add_argument("--kalibrera", "--calibrate", dest="calibrate", action="store_true",
                    help="visa aktuella medianpriser per märke")
    ap.add_argument("--test-notis", "--test-notify", dest="test_notify", action="store_true",
                    help="skicka en testnotis till alla inställda kanaler")
    ap.add_argument("--legit", metavar="LÄNK", help="legitcheck av en Vinted-annons: skriver ut riskbedömningen")
    ap.add_argument("--lyssna", "--listen", dest="listen", type=float, metavar="SEK",
                    help="med --once: svara på /legit i Telegram i högst SEK sekunder från start (utan --once: hela tiden)")
    ap.add_argument("--meddela", dest="say", metavar="TEXT",
                    help="skicka TEXT till notiskanalerna, t.ex. ett larm från GitHub Actions")
    ap.add_argument("--telegram", action="store_true",
                    help="koppla Telegram: kollar token, hittar ditt chat-id och sparar båda i .env")
    ap.add_argument("--bara", "--only", dest="only", metavar="TEXT", help="kör bara sökningar vars namn innehåller TEXT")
    ap.add_argument("--paus", "--delay", dest="pause", nargs=2, type=float, metavar=("MIN", "MAX"),
                    help="sekunder att vänta mellan anropen till Vinted (ersätter delay_between_searches)")
    ap.add_argument("--max-tid", "--time-budget", dest="time_budget", type=float, metavar="SEK",
                    help="påbörja inga nya sökningar efter SEK sekunder; nästa körning fortsätter där den slutade")
    ap.add_argument("--debug-dir", help="spara Vinteds råa svar i den här mappen (felsökning)")
    ap.add_argument("-v", "--verbose", action="store_true", help="visa varför annonser sorteras bort")
    ap.add_argument("--tyst", "--quiet", dest="quiet", action="store_true",
                    help="skriv inte ut fynd, chattnamn eller chat-id (för publika loggar, t.ex. GitHub Actions)")
    args = ap.parse_args(argv)
    global QUIET
    QUIET = args.quiet

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    config_path = Path(args.config).resolve()
    load_dotenv(config_path.parent / ".env")
    try:
        cfg, searches = load_config(config_path)
    except ConfigError as e:
        log.error("%s", e)
        return 2
    if args.pause:
        if not (all(math.isfinite(x) for x in args.pause) and 0 <= args.pause[0] <= args.pause[1]):
            log.error("--paus MIN MAX: ange två tal där 0 ≤ MIN ≤ MAX, t.ex. --paus 0.5 1.5")
            return 2
        cfg["delay_between_searches"] = list(args.pause)
    if args.time_budget is not None and not (math.isfinite(args.time_budget) and args.time_budget > 0):
        log.error("--max-tid SEK: ange ett positivt antal sekunder, t.ex. --max-tid 30")
        return 2
    if args.listen is not None and not (math.isfinite(args.listen) and args.listen > 0):
        log.error("--lyssna SEK: ange ett positivt antal sekunder, t.ex. --lyssna 540")
        return 2
    if args.only:
        searches = [s for s in searches if fold(args.only) in fold(s.name)]
        if not searches:
            log.error("Ingen sökning matchar '%s'", args.only)
            return 2

    if args.telegram:
        try:
            return telegram_setup(cfg, config_path.parent / ".env")
        except KeyboardInterrupt:
            print("\nAvbrutet.")
            return 1

    if args.test_notify:
        notifiers = build_notifiers(cfg)
        if not notifiers:
            log.error("Inga notiskanaler inställda – se README.md (Telegram, Discord eller ntfy).")
            return 1
        msg = Message("✅ Testnotis från Vinted-bevakaren", ["Fungerar! Här kommer fynden att dyka upp."],
                      f"https://www.{cfg['domain']}/")
        ok = True
        for n in notifiers:
            try:
                n.send(msg)
                log.info("Skickade testnotis via %s", n.name)
            except Exception as e:
                ok = False
                log.error("%s: %s", n.name, e)
                if isinstance(n, TelegramNotifier) and isinstance(e, NotifyError) and e.status in (400, 401, 403, 404):
                    log.error("Kontrollera token och chat-id med: python vinted_bot.py --telegram")
        return 0 if ok else 1

    if args.say:
        # Använder databasen, så att meddelandet hamnar i samma chatt som fynden.
        store = Store(Path(args.db) if args.db else config_path.parent / "vinted_bot.db")
        server, repo = os.environ.get("GITHUB_SERVER_URL"), os.environ.get("GITHUB_REPOSITORY")
        url = f"{server}/{repo}/actions" if server and repo else f"https://www.{cfg['domain']}/"
        sent = False
        for n in build_notifiers(cfg, store):
            try:
                n.send(Message(args.say, [], url))
                sent = True
            except Exception as e:
                log.error("%s: %s", n.name, e)
        return 0 if sent else 1

    debug_dir = Path(args.debug_dir) if args.debug_dir else None
    client = VintedClient(cfg["domain"], cfg["currency"], cfg["impersonate"], debug_dir)
    if args.legit:
        item_id = item_id_in(args.legit)
        if not item_id:
            log.error("--legit: ange en länk till en Vinted-annons (…/items/123456789-…)")
            return 2
        try:
            body = client.fetch_listing_page(item_id)
        except FetchError as e:
            log.error("Kunde inte hämta annonsen: %s", e)
            return 1
        listing = parse_listing(body, client.base, item_id) if body else None
        if listing is None:
            log.error("Hittade inte annonsen – den kan vara såld eller borttagen.")
            return 1
        print_message(legit_check(listing, searches, load_legit_tips(HERE / "legit_tips.yaml")))
        return 0
    if args.calibrate:
        calibrate(searches, client, cfg)
        return 0

    if args.dry_run:
        bot = Bot(cfg, searches, client, None, [], dry_run=True, time_budget=args.time_budget)
        try:
            found = bot.run_cycle()
        except Blocked as e:
            log.error("Vinted nekade anropet (%s). Vänta en stund och försök igen.", e)
            return 1
        log.info("Torrkörning klar: %d annonser skulle ha notifierats.", found)
        return 0

    db_path = Path(args.db) if args.db else config_path.parent / "vinted_bot.db"
    store = Store(db_path)
    store.prune()
    token, fixed_chat = telegram_settings(cfg)
    # Legitcheck: lyssna på Telegram medan boten kör – hela tiden i loop-läge, med --once bara med --lyssna.
    listen = bool(token) and (not args.once or args.listen is not None)
    notifiers = build_notifiers(cfg, store, legit_button=listen)
    if not notifiers:
        log.warning("Inga notiskanaler inställda – fynd skrivs bara ut här. Se README.md.")
    else:
        log.info("Notiser skickas via: %s", ", ".join(n.name for n in notifiers))
    log.info("Bevakar %d sökningar på %s.", len(searches), cfg["domain"])
    if args.once:
        # Schemalagd körning: hellre hoppa över en spärrad sökning än att vänta länge.
        client.retries, client.retry_wait, client.timeout = 1, (2.0, 4.0), 20.0
    configured = any(os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "DISCORD_WEBHOOK_URL", "NTFY_TOPIC")) or any(
        [((cfg.get("notify") or {}).get("telegram") or {}).get("bot_token"),
         (cfg.get("notify") or {}).get("discord_webhook"), (cfg.get("notify") or {}).get("ntfy_topic")])
    bot = Bot(cfg, searches, client, store, notifiers, time_budget=args.time_budget, queue_undelivered=configured)
    if args.once:
        bot.block_cooldown = 75.0  # bara om tidsgränsen räcker, se Bot._run_search_or_wait
    listener = buttons = None
    until = started + args.listen if args.once and args.listen else None
    if until:
        bot.spare_end = until - 45  # lämna tid till dagens bästa och att spara databasen
    if listen:
        listener = threading.Thread(
            target=LegitListener(token, db_path, cfg, searches, load_legit_tips(HERE / "legit_tips.yaml"),
                                 fixed_chat=fixed_chat or None).run,
            args=(until,), name="legitcheck", daemon=True)
        listener.start()
        log.info("Legitcheck: svarar på /legit i Telegram%s.", f" i {args.listen:g} s" if until else "")
        if discord_token := os.environ.get("DISCORD_BOT_TOKEN", "").strip():  # gratis prischeck i Discord
            threading.Thread(target=DiscordListener(discord_token, db_path, cfg, searches,
                                                    load_legit_tips(HERE / "legit_tips.yaml")).run, args=(until,),
                             name="discord", daemon=True).start()
            try:
                import discord_knappar
            except ImportError as e:  # utan websockets fungerar allt utom knapparna
                log.warning("Discord-knapparna är av (%s) – kör pip install -r requirements.txt", e)
            else:
                buttons = threading.Thread(target=discord_knappar.ButtonListener(
                    discord_token, db_path, DiscordListener(discord_token, db_path, cfg, searches)).run,
                    args=(until,), name="discord-knappar", daemon=True)
                buttons.start()
    try:
        if args.once:
            try:
                log.info("Klart: %d fynd.", bot.run_cycle())
            finally:
                bot.try_daily_summary()  # även när Vinted spärrar – sammanfattningen behöver inte Vinted
        else:
            bot.run_forever()
    except Blocked as e:
        if args.once:  # t.ex. schemalagd körning – nästa körning försöker igen
            log.warning("Vinted nekade anropet (%s) – försöker igen nästa körning.", e)
            return 0
        log.error("Vinted nekade anropet (%s).", e)
        return 1
    except KeyboardInterrupt:
        log.info("Avslutar.")
    finally:
        if listener and until:  # --once --lyssna: fortsätt svara på /legit tills tiden är slut
            listener.join(max(0.0, until - time.monotonic()) + 30)
            if buttons:  # hinner spara sessionen, så att nästa körning får trycken som kommer emellan
                buttons.join(max(0.0, until - time.monotonic()) + 10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
