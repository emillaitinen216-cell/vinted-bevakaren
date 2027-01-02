"""Tester för vinted_bot. Kör: python -m unittest -v"""
import http.client
import io
import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock
from pathlib import Path

import bokforing as bok
import discord_setup
import vinted_bot as vb

BASE = "https://www.vinted.se"


def product(item_id, title, brand, second_line, price, total=None, fee=None):
    p = {
        "id": item_id,
        "title": title,
        "url": f"/items/{item_id}-x",
        "price": {"amount": f"{price:.2f}", "currencyCode": "SEK"},
        "photos": [{"url": f"https://images1.vinted.net/{item_id}.webp"}],
        "user": {"id": 1, "photo": None, "isBusiness": False},
        "itemBox": {"firstLine": brand, "secondLine": second_line, "badge": "$undefined"},
    }
    if fee is not None:
        p["serviceFee"] = {"amount": f"{fee:.2f}", "currencyCode": "SEK"}
    if total is not None:
        p["totalItemPrice"] = {"amount": f"{total:.2f}", "currencyCode": "SEK"}
    return p


def rsc_payload(products):
    """Efterliknar Vinteds RSC-svar för katalogsidan."""
    entries = [{"id": p["id"], "productItem": p, "catalogTracking": {"contentSource": "search"}} for p in products]
    return ('0:["$","$L1",null,{}]\n'
            '5:["$","$L2",null,{"filters":{"catalogIds":[257]},"items":{"items":'
            + json.dumps(entries, ensure_ascii=False) + '},"general":{}}]\n')


def html_page(products):
    """Samma data inbäddad i HTML, uppdelad på två __next_f-chunkar."""
    text = rsc_payload(products)
    half = len(text) // 2
    chunks = [text[:half], text[half:]]
    scripts = "".join(f"<script>self.__next_f.push([1,{json.dumps(c)}])</script>" for c in chunks)
    return f"<!DOCTYPE html><html><body><script>self.__next_f.push([0])</script>{scripts}</body></html>"


SAMPLE = [
    product(101, "Nudie Grim Tim selvage", "Nudie Jeans", "46 | W29 · Mycket bra", 150, total=165),
    product(102, "Diesel Zatiny bootcut", "Diesel", "50 | W34 · Bra", 120, fee=13.5),
    product(103, "Jeans utan märke", "$undefined", "M", 50),
]


def make_cfg(**overrides):
    cfg = dict(vb.DEFAULTS)
    cfg["condition_multipliers"] = {vb.fold(k): v for k, v in vb.DEFAULTS["condition_multipliers"].items()}
    cfg["delay_between_searches"] = [0, 0]
    cfg["min_roi_percent"] = 0
    cfg.update(overrides)
    return cfg


def make_search(cfg, **raw):
    base = {"name": "Test", "query": "jeans", "catalog": [257], "max_price": 220, "min_profit": 100,
            "brands": {"nudie": 400}}
    base.update(raw)
    return vb.build_search(base, cfg)


def item(**kw):
    defaults = dict(id=1, title="Nudie jeans", brand="Nudie Jeans", size="46 | W30", condition="Mycket bra",
                    price=150, total=165, currency="SEK", url=f"{BASE}/items/1")
    defaults.update(kw)
    return vb.Item(**defaults)


class ParseTests(unittest.TestCase):
    def check_sample(self, items):
        self.assertEqual([i.id for i in items], [101, 102, 103])
        a, b, c = items
        self.assertEqual(a.brand, "Nudie Jeans")
        self.assertEqual((a.size, a.condition), ("46 | W29", "Mycket bra"))
        self.assertEqual((a.price, a.total, a.currency), (150.0, 165.0, "SEK"))
        self.assertEqual(a.url, f"{BASE}/items/101-x")
        self.assertEqual(a.photo, "https://images1.vinted.net/101.webp")
        self.assertEqual(b.total, 133.5)          # pris + serviceFee när totalpris saknas
        self.assertEqual(c.brand, "")             # "$undefined" blir tom sträng
        self.assertEqual((c.size, c.condition), ("M", ""))
        self.assertEqual(c.total, 50 + vb.buyer_fee(50))

    def test_rsc(self):
        self.check_sample(vb.parse_items(rsc_payload(SAMPLE), BASE))

    def test_html(self):
        self.check_sample(vb.parse_items(html_page(SAMPLE), BASE))

    def test_empty_result_and_unknown_format(self):
        self.assertEqual(vb.parse_items(rsc_payload([]), BASE), [])
        self.assertIsNone(vb.parse_items("<html><body>Vänta...</body></html>", BASE))

    def test_fallback_without_list_marker(self):
        text = "".join(json.dumps({"id": p["id"], "productItem": p}, separators=(",", ":")) for p in SAMPLE[:2])
        self.assertEqual([i.id for i in vb.parse_items(text, BASE)], [101, 102])

    def test_split_second_line(self):
        self.assertEqual(vb.split_second_line("46 | W29 · Mycket bra"), ("46 | W29", "Mycket bra"))
        self.assertEqual(vb.split_second_line("Ny med prislapp"), ("", "Ny med prislapp"))
        self.assertEqual(vb.split_second_line("XL"), ("XL", ""))
        self.assertEqual(vb.split_second_line(""), ("", ""))


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()

    def test_skip_wins_over_longer_brand_name(self):
        s = make_search(self.cfg, brands={"Ralph Lauren": 1000, "Chaps": "ignorera", "Burberry": 900,
                                          "Thomas Burberry": None})
        self.assertTrue(s.rule_for("Ralph Lauren Chaps").skip)
        self.assertTrue(s.rule_for("Thomas Burberry").skip)
        self.assertFalse(s.rule_for("Polo Ralph Lauren").skip)

    def test_exact_brand(self):
        s = make_search(self.cfg, brands={"Essentials": {"resale": 560, "exact": True}, "Fear of God": 560})
        self.assertEqual(s.rule_for("ESSENTIALS").label, "Essentials")
        self.assertIsNone(s.rule_for("Nike Sport Essentials"))
        self.assertIsNone(s.rule_for("Amazon Essentials"))
        self.assertEqual(s.rule_for("Fear of God Essentials").label, "Fear of God")

    def test_brand_matching(self):
        s = make_search(self.cfg, brands={"levis": 400, "cp company": 1800, "ralph lauren": 1000,
                                          "polo ralph lauren": 1100, "lee": 300, "fjallraven": 900, "nudie": 400})
        self.assertEqual(s.rule_for("Levi's").label, "levis")
        self.assertEqual(s.rule_for("C.P. Company").label, "cp company")
        self.assertEqual(s.rule_for("Polo Ralph Lauren").label, "polo ralph lauren")
        self.assertEqual(s.rule_for("Lauren Ralph Lauren").label, "ralph lauren")
        self.assertEqual(s.rule_for("Fjällräven").label, "fjallraven")
        self.assertEqual(s.rule_for("Nudie Jeans").label, "nudie")
        self.assertIsNone(s.rule_for("Fleece Factory"))   # "lee" ska inte matcha mitt i ett ord
        self.assertIsNone(s.rule_for(""))

    def test_nordic_letters_and_ignored_brands(self):
        s = make_search(self.cfg, brands={"Norrøna": 900, "Burberry": 1500, "Thomas Burberry": "ignorera",
                                          "Ralph Lauren": 800, "Lauren Ralph Lauren": None})
        self.assertEqual(s.rule_for("Norrona").label, "Norrøna")
        self.assertEqual(s.rule_for("NORRØNA").label, "Norrøna")
        self.assertTrue(s.rule_for("Thomas Burberry").skip)
        self.assertFalse(s.rule_for("Burberry").skip)
        self.assertTrue(s.rule_for("Lauren Ralph Lauren").skip)
        self.assertEqual(s.price_cap(), 220)                                   # undantagna räknas inte
        deal, reason = vb.evaluate(item(brand="Thomas Burberry", title="Burberry jacka"), s, self.cfg)
        self.assertIsNone(deal)
        self.assertIn("undantaget", reason)
        with self.assertRaises(vb.ConfigError):
            make_search(self.cfg, brands={"Chaps": "ignorera"})                 # bara undantag = fel

    def test_other_brands(self):
        s = make_search(self.cfg, resale=300)
        self.assertEqual(s.rule_for("H&M").label, "övriga märken")

    def test_config_errors(self):
        with self.assertRaises(vb.ConfigError):
            make_search(self.cfg, brands={})
        with self.assertRaises(vb.ConfigError):
            make_search(self.cfg, max_price=None)


class EvaluateTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg(shipping_estimate=49, sell_fee_percent=0)
        self.search = make_search(self.cfg, premium_keywords={"selvage": 100}, exclude_keywords=["replica"],
                                  suspicious_below=100)

    def test_negated_exclude_word_is_ignored(self):
        search = make_search(self.cfg, exclude_keywords=["kopia", "defekt", "fake"])
        self.assertIsNotNone(vb.evaluate(item(title="Nudie jeans äkta, ingen kopia"), search, self.cfg)[0])
        self.assertIsNotNone(vb.evaluate(item(title="Nudie not fake"), search, self.cfg)[0])
        self.assertIsNone(vb.evaluate(item(title="Nudie kopia"), search, self.cfg)[0])
        self.assertIsNone(vb.evaluate(item(title="Nudie defekt dragkedja"), search, self.cfg)[0])
        self.assertIsNone(vb.evaluate(item(title="ingen kopia? jo, kopia"), search, self.cfg)[0])
        self.assertIsNone(vb.evaluate(item(title="Nudie inte äkta utan kopia"), search, self.cfg)[0])
        self.assertIsNotNone(vb.evaluate(item(title="Nudie inte en kopia"), search, self.cfg)[0])
        self.assertIsNone(vb.evaluate(item(title="Nudie ingen, kopia"), search, self.cfg)[0])

    def test_profit_with_bonus(self):
        deal, reason = vb.evaluate(item(title="Nudie Grim Tim Selvage"), self.search, self.cfg)
        self.assertEqual(reason, "ok")
        self.assertEqual(deal.resale, 500)              # 400 + 100 för selvage
        self.assertEqual(deal.cost, 165 + 49)
        self.assertEqual(deal.profit, 500 - 214)
        self.assertAlmostEqual(deal.roi, 286 / 214)
        self.assertFalse(deal.suspicious)

    def test_condition_multiplier(self):
        deal, _ = vb.evaluate(item(condition="Ny med prislapp"), self.search, self.cfg)
        self.assertEqual(deal.resale, 500)              # 400 × 1.25
        deal, reason = vb.evaluate(item(condition="Tillfredsställande"), self.search, self.cfg)
        self.assertIsNone(deal)                         # 240 − 214 = 26 < 100
        self.assertIn("vinst", reason)

    def test_rejections(self):
        cases = {
            "pris": item(price=250, total=270),
            "bevakas inte": item(brand="H&M"),
            "replica": item(title="Nudie replica"),
        }
        for expected, it in cases.items():
            deal, reason = vb.evaluate(it, self.search, self.cfg)
            self.assertIsNone(deal)
            self.assertIn(expected, reason)

    def test_min_price(self):
        search = make_search(self.cfg, min_price=100, brands={"nudie": 400, "dondup": {"resale": 500, "min_price": 50}})
        self.assertEqual(search.price_floor(), 50)
        deal, reason = vb.evaluate(item(price=80, total=91.5), search, self.cfg)
        self.assertIsNone(deal)
        self.assertIn("utanför", reason)
        self.assertIsNotNone(vb.evaluate(item(brand="Dondup", price=80, total=91.5), search, self.cfg)[0])

    def test_size_filter(self):
        search = make_search(self.cfg, sizes=["W32", "M"])
        self.assertIsNone(vb.evaluate(item(size="46 | W30"), search, self.cfg)[0])
        self.assertIsNotNone(vb.evaluate(item(size="48 | W32"), search, self.cfg)[0])
        self.assertIsNotNone(vb.evaluate(item(size=""), search, self.cfg)[0])

    def test_suspicious_and_min_roi(self):
        deal, _ = vb.evaluate(item(price=60, total=70.5), self.search, self.cfg)
        self.assertTrue(deal.suspicious)
        cfg = make_cfg(min_roi_percent=500)
        search = make_search(cfg)
        deal, reason = vb.evaluate(item(), search, cfg)
        self.assertIsNone(deal)
        self.assertIn("ROI", reason)

    def test_message(self):
        deal, _ = vb.evaluate(item(price=60, total=70.5, title="Nudie selvage"), self.search, self.cfg)
        msg = vb.deal_message(deal, self.cfg)
        self.assertIn("Nudie Jeans", msg.title)
        self.assertIn("60 kr", msg.title)
        self.assertTrue(any("Misstänkt" in line for line in msg.lines))
        self.assertTrue(any("selvage (+100)" in line for line in msg.lines))
        self.assertEqual(msg.url, f"{BASE}/items/1")


class FakeClient:
    def __init__(self):
        self.pages = {}
        self.calls = []

    def fetch(self, search, page=1, price_cap=True):
        self.calls.append(page)
        return self.pages.get(page, [])


class FakeNotifier:
    name = "fake"

    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


class BotTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.search = make_search(self.cfg)
        self.client = FakeClient()
        self.notifier = FakeNotifier()
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.bot = vb.Bot(self.cfg, [self.search], self.client, self.store, [self.notifier])

    def test_first_run_is_silent_then_new_items_notify(self):
        self.client.pages = {1: [item(id=1), item(id=2)]}
        self.assertEqual(self.bot.run_search(self.search), 0)
        self.assertEqual(self.notifier.sent, [])

        self.client.pages = {1: [item(id=3), item(id=1), item(id=2)]}
        self.assertEqual(self.bot.run_search(self.search), 1)
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(self.client.calls[-1], 1)      # inte alla nya → ingen sida 2

    def test_changed_price_range_starts_over_silently(self):
        self.client.pages = {1: [item(id=1)]}
        self.bot.run_search(self.search)                          # första körningen
        wider = make_search(self.cfg, max_price=400)                # högre maxpris: fler äldre annonser hämtas
        self.client.pages = {1: [item(id=2, price=230, total=250), item(id=1)]}
        with self.assertLogs("vinted-bot", "INFO") as logs:
            self.assertEqual(self.bot.run_search(wider), 0)       # de äldre i det nya spannet: inga notiser
        self.assertIn("sökningen har ändrats", "\n".join(logs.output))
        self.client.pages = {1: [item(id=3), item(id=2, price=230, total=250), item(id=1)]}
        self.assertEqual(self.bot.run_search(wider), 1)           # sedan som vanligt
        self.assertEqual(self.bot.run_search(make_search(self.cfg, max_price=400, min_profit=50)), 0)  # bara vinstgränsen: ingen omstart

    def test_search_that_has_not_run_for_long_starts_over_silently(self):
        now = [1_000_000_000.0]
        with mock.patch.object(vb.time, "time", side_effect=lambda: now[0]):
            self.store.set_initialized(self.search.name)              # ett namn som använts förut
            now[0] += 30 * 86400
            self.client.pages = {1: [item(id=1), item(id=4)]}
            with self.assertLogs("vinted-bot", "INFO") as logs:
                self.assertEqual(self.bot.run_search(self.search), 0)
            self.assertIn("inte körts på länge", "\n".join(logs.output))
            self.client.pages = {1: [item(id=2), item(id=1), item(id=4)]}
            self.assertEqual(self.bot.run_search(self.search), 1)
        self.assertEqual(len(self.notifier.sent), 1)

    def test_price_drop_renotifies_once(self):
        self.client.pages = {1: [item(id=1, price=210, total=228)]}
        self.bot.run_search(self.search)                # första körningen, tyst
        # Prissänkning så att den blir lönsam → notis med "Prissänkt".
        self.client.pages = {1: [item(id=1, price=150, total=165)]}
        self.assertEqual(self.bot.run_search(self.search), 1)
        self.assertTrue(any("Prissänkt" in line for line in self.notifier.sent[-1].lines))
        # Ytterligare sänkning av redan notifierad annons ger ingen ny notis.
        self.client.pages = {1: [item(id=1, price=140, total=154.5)]}
        self.assertEqual(self.bot.run_search(self.search), 0)

    def test_exchange_rate_is_not_a_price_drop(self):
        self.client.pages = {1: [item(id=1, price=200, total=218)]}
        self.bot.run_search(self.search)                # första körningen, tyst
        self.search.min_profit = -1000                  # skulle ha blivit ett fynd om den granskades om
        for price in (199, 197.5, 194, 190.5, 187):     # någon krona per natt, tillsammans mer än 3 %
            self.client.pages = {1: [item(id=1, price=price, total=price * 1.09)]}
            self.assertEqual(self.bot.run_search(self.search), 0)
        self.assertEqual(self.bot.store.seen_price(1, self.search.name), 187)
        self.client.pages = {1: [item(id=1, price=250, total=270)]}     # höjt av säljaren: jämför ändå med det lägsta
        self.assertEqual(self.bot.run_search(self.search), 0)
        self.assertEqual(self.bot.store.seen_price(1, self.search.name), 187)
        self.client.pages = {1: [item(id=1, price=170, total=185)]}     # en riktig sänkning
        self.assertEqual(self.bot.run_search(self.search), 1)

    def test_pages_further_when_whole_page_is_new(self):
        self.client.pages = {1: [item(id=1)]}
        self.bot.run_search(self.search)
        self.client.pages = {1: [item(id=10), item(id=11)], 2: [item(id=12), item(id=1)]}
        self.assertEqual(self.bot.run_search(self.search), 3)
        self.assertEqual(self.client.calls[-2:], [1, 2])

    def test_dry_run_reports_everything_without_store(self):
        bot = vb.Bot(self.cfg, [self.search], self.client, None, [self.notifier], dry_run=True)
        self.client.pages = {1: [item(id=1), item(id=2, brand="H&M")]}
        self.assertEqual(bot.run_search(self.search), 1)
        self.assertEqual(self.notifier.sent, [])
        self.assertEqual(bot.run_search(make_search(self.cfg, name="Annan")), 0)  # samma annons visas en gång

    def test_each_search_judges_an_item_itself(self):
        broad = make_search(self.cfg, name="Bred", brands={"replay": 400})
        self.bot.searches = [broad, self.search]
        for s in (broad, self.search):
            self.store.set_initialized(s.name)
        self.client.pages = {1: [item(id=7)]}
        self.assertEqual(self.bot.run_search(broad), 0)        # inget Nudie-pris i den breda sökningen
        self.assertEqual(self.bot.run_search(self.search), 1)  # men märkets egen sökning hittar fyndet
        twin = make_search(self.cfg, name="Tvilling")
        self.store.set_initialized(twin.name)
        self.assertEqual(self.bot.run_search(twin), 0)         # och samma annons skickas inte två gånger
        self.assertEqual(len(self.notifier.sent), 1)

    def test_listing_still_up_after_90_days_is_not_sent_again(self):
        now = [1_000_000_000.0]
        with mock.patch.object(vb.time, "time", side_effect=lambda: now[0]):
            self.client.pages = {1: [item(id=5)]}
            self.bot.run_search(self.search)                     # första körningen, tyst
            self.client.pages = {1: [item(id=6), item(id=5)]}
            self.assertEqual(self.bot.run_search(self.search), 1)
            for _ in range(100):                                 # ligger kvar i 100 dagar
                now[0] += 86400
                self.store.prune()
                self.assertEqual(self.bot.run_search(self.search), 0)
        self.assertEqual(len(self.notifier.sent), 1)

    def test_old_database_keeps_what_it_had_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gammal.db"
            db = sqlite3.connect(path)
            now = int(vb.time.time())  # en databas som användes nyss (sökningen körs alltså fortfarande)
            db.executescript(f"""
                CREATE TABLE seen (item_id INTEGER PRIMARY KEY, price REAL, first_seen INTEGER, last_seen INTEGER,
                                   notified INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE searches (name TEXT PRIMARY KEY, initialized INTEGER);
                INSERT INTO seen VALUES (1, 150, {now - 7 * 86400}, {now - 600}, 0);
                INSERT INTO searches VALUES ('Test', {now - 30 * 86400});
            """)
            db.commit()
            db.close()
            store = vb.Store(path)
            self.addCleanup(store.db.close)
            bot = vb.Bot(self.cfg, [self.search], self.client, store, [self.notifier])
            self.client.pages = {1: [item(id=1), item(id=2)]}
            self.assertEqual(bot.run_search(self.search), 1)   # bara den nya annonsen
            self.assertEqual(store.seen_price(1, "Test"), 150)



class HashtagTests(unittest.TestCase):
    def test_hashtag(self):
        cases = {"Nudie": "#Nudie", "C.P. Company": "#CPCompany", "Levi's": "#Levis", "Fjällräven": "#Fjällräven",
                 "north face": "#NorthFace", "Arc'teryx": "#Arcteryx", "H&M": "#HM", "": "", "  ": ""}
        for text, expected in cases.items():
            self.assertEqual(vb.hashtag(text), expected, text)

    def test_deal_hashtags(self):
        cfg = make_cfg()
        search = make_search(cfg, brands={"Nudie": 400}, resale=200, tags=["Jeans", "jeans"])
        deal, _ = vb.evaluate(item(), search, cfg)
        self.assertEqual(deal.hashtags, ["#Nudie", "#Jeans"])          # dubbletter bort
        self.assertEqual(vb.deal_message(deal, cfg).lines[-1], "🏷 #Nudie #Jeans")
        other, _ = vb.evaluate(item(brand="Weekday Studio", price=10, total=18), search, cfg)
        self.assertEqual(other.hashtags, ["#WeekdayStudio", "#Jeans"])  # övriga märken: Vinteds märkesnamn


class NamedClient(FakeClient):
    """Returnerar en ny annons per anrop och kan nekas för en viss sökning."""

    def __init__(self, blocked=None, block_times=None):
        super().__init__()
        self.searched, self.blocked, self.next_id = [], blocked, 1000
        self.block_times = block_times  # None = alltid

    def fetch(self, search, page=1, price_cap=True):
        if page > 1:
            return []   # bara en sida per sökning
        self.searched.append(search.name)
        if search.name == self.blocked and self.block_times != 0:
            if self.block_times:
                self.block_times -= 1
            raise vb.Blocked("HTTP 403")
        self.next_id += 1
        return [item(id=self.next_id)]


class TimeBudgetTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.searches = [make_search(self.cfg, name=n) for n in ("A", "B", "C", "D")]
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.clock = [0.0]
        patcher = mock.patch.object(vb.time, "monotonic", side_effect=self.tick)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tick(self):
        self.clock[0] += 10   # varje sökning "tar" 10 s
        return self.clock[0]

    def test_stops_at_budget_and_continues_next_run(self):
        client = NamedClient()
        bot = vb.Bot(self.cfg, self.searches, client, self.store, [], time_budget=25)
        with self.assertLogs("vinted-bot", "INFO") as logs:
            bot.run_cycle()
        self.assertEqual(client.searched, ["A", "B", "C"])
        self.assertIn("Tidsgränsen", "\n".join(logs.output))
        self.assertEqual(self.store.get_setting("next_search"), "3")
        client.searched.clear()
        with self.assertLogs("vinted-bot", "INFO"):
            bot.run_cycle()
        self.assertEqual(client.searched, ["D", "A", "B"])           # fortsätter där förra slutade
        self.assertEqual(self.store.get_setting("next_search"), "2")

    def test_blocked_search_is_first_next_time(self):
        client = NamedClient(blocked="B")
        bot = vb.Bot(self.cfg, self.searches, client, self.store, [], time_budget=100)
        with self.assertRaises(vb.Blocked):
            bot.run_cycle()
        self.assertEqual(self.store.get_setting("next_search"), "1")

    def test_waits_once_when_blocked_and_budget_allows(self):
        client = NamedClient(blocked="B", block_times=1)
        bot = vb.Bot(self.cfg, self.searches, client, self.store, [], time_budget=400)
        bot.block_cooldown = 75
        with mock.patch.object(vb.time, "sleep") as sleep, self.assertLogs("vinted-bot", "INFO") as logs:
            bot.run_cycle()
        self.assertEqual(client.searched, ["A", "B", "B", "C", "D"])   # B igen efter pausen
        self.assertIn(mock.call(75), sleep.call_args_list)
        self.assertIn("väntar 75 s", "\n".join(logs.output))

    def test_gives_up_when_blocked_without_time_to_wait(self):
        client = NamedClient(blocked="B")
        bot = vb.Bot(self.cfg, self.searches, client, self.store, [], time_budget=100)
        bot.block_cooldown = 75
        with mock.patch.object(vb.time, "sleep"), self.assertRaises(vb.Blocked):
            bot.run_cycle()
        self.assertEqual(client.searched, ["A", "B"])
        self.assertEqual(self.store.get_setting("next_search"), "1")

    def test_waits_at_most_twice_per_run(self):
        client = NamedClient(blocked="B")
        bot = vb.Bot(self.cfg, self.searches, client, self.store, [], time_budget=1000)
        bot.block_cooldown = 75
        with mock.patch.object(vb.time, "sleep") as sleep, self.assertRaises(vb.Blocked), \
                self.assertLogs("vinted-bot", "INFO"):
            bot.run_cycle()
        self.assertEqual(client.searched, ["A", "B", "B", "B"])
        self.assertEqual(sleep.call_args_list.count(mock.call(75)), 2)

    def test_without_budget_runs_everything_in_order(self):
        client = NamedClient()
        vb.Bot(self.cfg, self.searches, client, self.store, []).run_cycle()
        self.assertEqual(client.searched, ["A", "B", "C", "D"])
        self.assertIsNone(self.store.get_setting("next_search"))

    def test_say_sends_text_to_saved_chat(self):
        notifier = FakeNotifier()
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(vb, "build_notifiers", return_value=[notifier]) as build, \
                mock.patch.dict(os.environ, {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "a/b"}):
            self.assertEqual(vb.main(["--meddela", "Boten har stannat", "--db", str(Path(d) / "x.db")]), 0)
            self.assertIsInstance(build.call_args.args[1], vb.Store)   # samma chatt som fynden
            build.call_args.args[1].db.close()
        self.assertEqual(notifier.sent[0].title, "Boten har stannat")
        self.assertEqual(notifier.sent[0].url, "https://github.com/a/b/actions")

    def test_time_budget_option_is_validated(self):
        for bad in ("0", "-5", "inf", "nan"):
            with self.assertLogs("vinted-bot", "ERROR"):
                self.assertEqual(vb.main(["--max-tid", bad, "--dry-run"]), 2, bad)


NO_RIGHTS = json.dumps({"ok": False, "error_code": 400,
                        "description": "Bad Request: not enough rights to send text messages to the chat"})


class FallbackTests(unittest.TestCase):
    """Får boten inte skriva i gruppen ska fynden gå till ägarens privata chatt, och inget får försvinna."""

    def setUp(self):
        self.cfg = make_cfg()
        self.calls = []
        patcher = mock.patch.object(vb, "http_post_json", side_effect=self.post)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.blocked = {"-100"}

    def post(self, url, payload, timeout=20):
        self.calls.append((payload["chat_id"], payload.get("text") or payload.get("caption")))
        if payload["chat_id"] in self.blocked:
            raise vb.NotifyError(400, NO_RIGHTS)

    def msg(self, n):
        return vb.Message(f"Fynd {n}", ["rad"], f"https://www.vinted.se/items/{n}")

    def test_falls_back_to_private_chat_and_warns_once(self):
        n = vb.TelegramNotifier(TOKEN, "-100", fallback_chat="77")
        with self.assertLogs("vinted-bot", "WARNING"):
            n.send(self.msg(1))
            n.send(self.msg(2))
        to_private = [text for chat, text in self.calls if chat == "77"]
        self.assertEqual(len(to_private), 3)                                    # en förklaring + två fynd
        self.assertIn("Jag kan inte skriva i gruppen", to_private[0])
        self.assertIn("not enough rights", to_private[0])
        self.assertIn("Fynd 1", to_private[1])
        self.assertIn("Fynd 2", to_private[2])

    def test_no_fallback_raises(self):
        with self.assertRaises(vb.NotifyError):
            vb.TelegramNotifier(TOKEN, "-100").send(self.msg(1))
        self.blocked = set()
        bad_token = vb.TelegramNotifier(TOKEN, "-100", fallback_chat="77")
        with mock.patch.object(vb, "http_post_json", side_effect=vb.NotifyError(401, "Unauthorized")):
            with self.assertRaises(vb.NotifyError):
                bad_token.send(self.msg(1))                                     # fel token: ingen reserv-chatt

    def test_hint_at_most_once_per_day_across_runs(self):
        store = vb.Store(":memory:")
        self.addCleanup(store.db.close)
        with self.assertLogs("vinted-bot", "WARNING"):
            for run in range(3):                                                # tre körningar i rad
                gate = vb.daily_gate(store, "hint")
                vb.TelegramNotifier(TOKEN, "-100", fallback_chat="77", hint_gate=gate).send(self.msg(run))
        hints = [text for chat, text in self.calls if chat == "77" and "kan inte skriva" in text]
        self.assertEqual(len(hints), 1)
        self.assertEqual(len([1 for chat, text in self.calls if chat == "77" and text.startswith("<b>Fynd ")]), 3)

    def test_content_errors_do_not_use_fallback(self):
        bad_html = json.dumps({"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"})
        with mock.patch.object(vb, "http_post_json", side_effect=vb.NotifyError(400, bad_html)):
            with self.assertRaises(vb.NotifyError):
                vb.TelegramNotifier(TOKEN, "-100", fallback_chat="77").send(self.msg(1))
        self.assertTrue(vb.NotifyError(403, "Forbidden: bot was kicked").is_rights_problem)
        self.assertFalse(vb.NotifyError(400, bad_html).is_rights_problem)

    def test_too_many_requests_is_not_retried_as_text(self):
        busy = vb.NotifyError(429, json.dumps({"ok": False, "error_code": 429, "description": "Too Many Requests"}))
        calls = []

        def post(url, payload, timeout=20):
            calls.append(url.rsplit("/", 1)[-1])
            raise busy
        with mock.patch.object(vb, "http_post_json", side_effect=post), self.assertRaises(vb.NotifyError):
            vb.TelegramNotifier(TOKEN, "-100", fallback_chat="77").send(
                vb.Message("t", ["r"], "https://www.vinted.se/", photo="https://img/1.webp"))
        self.assertEqual(calls, ["sendPhoto"])                                  # inget direkt nytt försök som text

    def test_network_error_on_hint_still_delivers_deal(self):
        def post(url, payload, timeout=20):
            self.calls.append((payload["chat_id"], payload.get("text")))
            if payload["chat_id"] == "-100":
                raise vb.NotifyError(400, NO_RIGHTS)
            if "kan inte skriva" in (payload.get("text") or ""):
                raise OSError("connection reset")
        with mock.patch.object(vb, "http_post_json", side_effect=post), self.assertLogs("vinted-bot", "WARNING"):
            vb.TelegramNotifier(TOKEN, "-100", fallback_chat="77").send(self.msg(1))
        self.assertIn("Fynd 1", self.calls[-1][1])

    def test_description(self):
        self.assertEqual(vb.NotifyError(400, NO_RIGHTS).description,
                         "Bad Request: not enough rights to send text messages to the chat")
        self.assertEqual(vb.NotifyError(500, "Server error").description, "Server error")

    def test_failed_welcome_tells_owner_privately(self):
        store = vb.Store(":memory:")
        self.addCleanup(store.db.close)
        updates = [tg_msg(1, 77, "/start", 77, 100), tg_member(5, -100, "member", 77, 200, chat_type="supergroup")]
        with self.assertLogs("vinted-bot", "INFO"):
            target = vb.discover_telegram_chat(TOKEN, store, self.cfg, api=FakeTelegram(updates=[updates]))
        self.assertEqual(target, "-100")
        self.assertEqual([chat for chat, _ in self.calls], ["-100", "77"])
        self.assertIn("Jag kan inte skriva i gruppen", self.calls[-1][1])


class QuietModeTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, vb, "QUIET", vb.QUIET)

    def test_quiet_hides_chat_details_and_deals(self):
        vb.QUIET = True
        self.assertEqual(vb.who("VintedSnipes", "-1004392185496"), "en grupp/kanal")
        self.assertEqual(vb.who("Emil", "6980573621"), "en privat chatt")
        cfg = make_cfg()
        bot = vb.Bot(cfg, [make_search(cfg)], FakeClient(), None, [], dry_run=True)
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            deal, _ = vb.evaluate(item(), make_search(cfg), cfg)
            bot.notify(deal)
        self.assertEqual(out.getvalue(), "")                                    # inga fynd i loggen
        vb.QUIET = False
        self.assertIn("6980573621", vb.who("Emil", "6980573621"))

    def test_quiet_flag_sets_mode(self):
        with mock.patch.object(vb, "VintedClient", side_effect=RuntimeError("stopp")), self.assertRaises(RuntimeError):
            vb.main(["--tyst", "--dry-run"])
        self.assertTrue(vb.QUIET)


class FailingNotifier:
    name = "trasig"

    def __init__(self):
        self.ok = False
        self.sent = []

    def send(self, msg):
        if not self.ok:
            raise vb.NotifyError(400, NO_RIGHTS)
        self.sent.append(msg.title)


class PendingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.search = make_search(self.cfg)
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.store.set_setting("dummy", "")
        self.client = FakeClient()
        self.notifier = FailingNotifier()
        self.bot = vb.Bot(self.cfg, [self.search], self.client, self.store, [self.notifier])
        self.store.set_initialized(self.search.name)

    def test_undelivered_deal_is_sent_next_run(self):
        self.client.pages = {1: [item(id=1)]}
        with self.assertLogs("vinted-bot", "WARNING"):
            self.assertEqual(self.bot.run_cycle(), 1)
        self.assertEqual(len(self.store.pending()), 1)
        self.notifier.ok = True
        self.client.pages = {}
        with self.assertLogs("vinted-bot", "INFO"):
            self.bot.run_cycle()
        self.assertEqual(self.notifier.sent, ["🔥 Nudie Jeans – 150 kr (≈ +186 kr)"])
        self.assertEqual(self.store.pending(), [])

    def test_one_bad_pending_does_not_block_the_rest(self):
        self.store.add_pending(vb.Message("trasig", [], "https://www.vinted.se/"))
        self.store.add_pending(vb.Message("bra", [], "https://www.vinted.se/"))

        class Picky:
            name, sent = "picky", []

            def send(self, msg):
                if msg.title == "trasig":
                    raise vb.NotifyError(400, "can't parse entities")
                self.sent.append(msg.title)
        picky = Picky()
        bot = vb.Bot(self.cfg, [self.search], self.client, self.store, [picky])
        with self.assertLogs("vinted-bot", "INFO"):
            bot.flush_pending()
        self.assertEqual(picky.sent, ["bra"])
        self.assertEqual([m.title for _, m in self.store.pending()], ["trasig"])

    def test_old_pending_is_dropped(self):
        self.store.add_pending(vb.Message("gammal", [], "https://www.vinted.se/"))
        self.store.db.execute("UPDATE pending SET ts = ts - 2 * 86400")
        self.assertEqual(self.store.pending(), [])

    def test_queued_when_channel_configured_but_unavailable(self):
        bot = vb.Bot(self.cfg, [self.search], self.client, self.store, [], queue_undelivered=True)
        self.client.pages = {1: [item(id=3)]}
        bot.run_cycle()
        self.assertEqual(len(self.store.pending()), 1)                         # sparas tills en chatt finns

    def test_flush_errors_do_not_stop_the_run(self):
        self.client.pages = {1: [item(id=4)]}
        with mock.patch.object(self.store, "pending", side_effect=sqlite3.OperationalError("låst")), \
                self.assertLogs("vinted-bot", "ERROR"):
            self.bot.run_cycle()
        self.assertIn(1, self.client.calls)                                     # sökningen kördes ändå

    def test_expired_pending_is_logged(self):
        self.store.add_pending(vb.Message("gammal", [], "https://www.vinted.se/"))
        self.store.db.execute("UPDATE pending SET ts = ts - 2 * 86400")
        with self.assertLogs("vinted-bot", "WARNING") as logs:
            self.store.pending()
        self.assertIn("slängts", "\n".join(logs.output))

    def test_no_pending_without_notifiers(self):
        bot = vb.Bot(self.cfg, [self.search], self.client, self.store, [])
        self.client.pages = {1: [item(id=2)]}
        bot.run_cycle()
        self.assertEqual(self.store.pending(), [])

class ConfigFileTests(unittest.TestCase):
    def test_shipped_config_is_valid(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        self.assertGreater(len(searches), 5)
        for s in searches:
            self.assertTrue(s.catalog_ids, s.name)
            self.assertGreater(s.price_cap(), 0, s.name)
            best_bonus = max([amount for _, _, amount in s.premium if amount > 0], default=0)
            for rule in s.all_rules():
                # Taket ska ligga under bästa möjliga säljvärde: ny med prislapp och det största plusordet
                best = rule.resale * max(cfg["condition_multipliers"].values()) + best_bonus
                self.assertGreater(best, rule.max_price, f"{s.name}/{rule.label}")

    def test_shipped_popular_garment_searches(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        by_name = {s.name: s for s in searches}

        def check(name, **kw):
            return vb.evaluate(item(**{"size": "L", "condition": "Mycket bra", **kw}), by_name[name], cfg)

        deal, why = check("Barbour", title="Barbour Bedale wax jacket", brand="Barbour", price=600, total=638)
        self.assertIsNotNone(deal, why)                                       # vaxjacka: 650 + 150 + 300
        self.assertEqual(check("Barbour", title="Barbour gilet", brand="Barbour", price=200, total=218)[1], "innehåller 'gilet'")
        self.assertIsNone(check("Fårskinnsjackor", title="Shearling jacka", brand="Zara", price=200, total=218)[0])
        self.assertEqual(check("Fårskinnsjackor", title="Faux shearling aviator", brand="Vintage", price=200, total=218)[1],
                         "innehåller 'faux'")
        self.assertIsNotNone(check("Fårskinnsjackor", title="Vintage shearling aviator", brand="Vintage", price=200, total=218)[0])
        self.assertEqual(check("Bootcut herr", title="Levi's 501 vintage", brand="Levi's", price=100, total=113)[1],
                         "modellnamnet saknas i titeln")                    # "bootcut" bara i beskrivningen
        for removed in ("Carhartt", "Norrøna", "The North Face", "Napapijri", "Dr. Martens", "Paraboot", "Red Wing",
                        "Our Legacy", "Salomon", "Rick Owens", "New Balance", "Asics"):
            self.assertFalse(vb.covered_by_group(removed, searches), removed)    # borttagna ur gruppen

    def test_shipped_shoe_and_archive_searches(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        by_name = {s.name: s for s in searches}
        shoes, archive = by_name["Maison Margiela skor"], by_name["Maison Margiela tröjor"]
        self.assertEqual(vb.topic_for(shoes.tags, cfg), "Skor")
        self.assertEqual(vb.topic_for(archive.tags, cfg), "Tröjor & skjortor")        # ingen Archive-flik längre
        self.assertNotIn("Archive", cfg["topics"])

        def check(search, **kw):
            return vb.evaluate(item(**{"size": "43", "price": 400, "total": 428, **kw}), search, cfg)

        # Margielas sneakermodell heter Replica – den räknas, men en "replica" av något annat gör det inte
        deal, why = check(shoes, title="Maison Margiela Replica GAT", brand="Maison Margiela")
        self.assertIsNotNone(deal, why)
        self.assertTrue(deal.suspicious)                      # så billigt: kolla äktheten
        self.assertEqual(check(by_name["Nike Shox"], title="Nike Shox TL replica", brand="Nike", price=200, total=218)[1],
                         "innehåller 'replica'")
        self.assertEqual(check(shoes, title="Tabi", brand="MM6 Maison Margiela")[1], "märket 'MM6 Maison Margiela' är undantaget (MM6)")
        self.assertEqual(check(archive, title="Margiela style hoodie", brand="Maison Margiela")[1], "innehåller 'style'")
        self.assertIsNotNone(check(archive, title="Maison Margiela hoodie", brand="Maison Margiela")[0])
        # Modellsökningarna tar bara modellen: en Nike Dunk är inget Shox-fynd
        self.assertEqual(check(by_name["Nike Shox"], title="Nike Dunk Low", brand="Nike", price=150, total=165)[1],
                         "modellnamnet saknas i titeln")
        self.assertIsNotNone(check(by_name["Nike Shox"], title="Nike Shox TL black", brand="Nike", price=200, total=218)[0])

    def test_dotenv_overrides_old_environment_but_not_with_empty(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"VB_A": "gammal", "VB_B": "behåll"}):
            env = Path(d) / ".env"
            env.write_text("VB_A=ny\nVB_B=\n", encoding="utf-8")
            vb.load_dotenv(env)
            self.assertEqual((os.environ["VB_A"], os.environ["VB_B"]), ("ny", "behåll"))

    def test_pause_option_is_validated(self):
        with self.assertLogs("vinted-bot", "ERROR"):
            self.assertEqual(vb.main(["--paus", "2", "1", "--dry-run"]), 2)

    def test_pause_option_overrides_config(self):
        seen = {}

        class StopHere(Exception):
            pass

        def fake_client(*args, **kwargs):
            raise StopHere

        real_load = vb.load_config

        def load(path):
            cfg, searches = real_load(path)
            seen["cfg"] = cfg
            return cfg, searches

        with mock.patch.object(vb, "load_config", side_effect=load), \
                mock.patch.object(vb, "VintedClient", side_effect=fake_client), self.assertRaises(StopHere):
            vb.main(["--paus", "0.5", "1.5", "--dry-run"])
        self.assertEqual(seen["cfg"]["delay_between_searches"], [0.5, 1.5])

    def test_dotenv(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("# kommentar\nVB_TEST_A=hej\nVB_TEST_B=\"citat\"\n", encoding="utf-8")
            vb.load_dotenv(env)
        self.assertEqual(os.environ.pop("VB_TEST_A"), "hej")
        self.assertEqual(os.environ.pop("VB_TEST_B"), "citat")



TOKEN = "123456789:AAHk3vZx9QeR7tYuIoPaSdFgHjKlZxCvBn0"


class FakeTelegram:
    """Låtsas-Telegram för telegram_setup: getMe svarar 401 för fel token, getUpdates spelar upp svar i tur och ordning."""

    def __init__(self, good_token=TOKEN, updates=None):
        self.good_token = good_token
        self.updates = list(updates or [])
        self.calls = []

    def __call__(self, token, method, params=None, timeout=35):
        self.calls.append((token, method, params))
        if token != self.good_token:
            raise vb.TelegramError(401, "Unauthorized")
        if method == "getMe":
            return {"id": 123456789, "is_bot": True, "username": "fyndbot"}
        if method == "getUpdates":
            return self.updates.pop(0) if self.updates else []
        raise AssertionError(method)


def isolate_notify_env(test):
    """Testet får en egen kopia av miljön utan notisinställningar; allt återställs efteråt."""
    patcher = mock.patch.dict(os.environ)
    patcher.start()
    test.addCleanup(patcher.stop)
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "DISCORD_WEBHOOK_URL", "NTFY_TOPIC", "NTFY_SERVER"):
        os.environ.pop(key, None)


def tg_msg(update_id, chat_id, text, from_id, date, chat_type="private"):
    chat = {"id": chat_id, "type": chat_type, ("first_name" if chat_type == "private" else "title"): f"chatt {chat_id}"}
    return {"update_id": update_id, "message": {"date": date, "text": text, "chat": chat, "from": {"id": from_id}}}


def tg_member(update_id, chat_id, new_status, from_id, date, old="left", chat_type="group", title="Fynd"):
    return {"update_id": update_id, "my_chat_member": {
        "date": date, "chat": {"id": chat_id, "type": chat_type, "title": title}, "from": {"id": from_id},
        "old_chat_member": {"status": old}, "new_chat_member": {"status": new_status}}}


def private_message(chat_id, first_name):
    return {"update_id": chat_id, "message": {"message_id": 1, "text": "hej",
            "chat": {"id": chat_id, "first_name": first_name, "type": "private"}}}


class TelegramSetupTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg(notify={})
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env_path = Path(self.tmp.name) / ".env"
        isolate_notify_env(self)
        self.sent = []
        patcher = mock.patch.object(vb, "http_post_json", side_effect=lambda url, payload, timeout=20: self.sent.append((url, payload)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.out = io.StringIO()
        stdout = mock.patch("sys.stdout", self.out)
        stdout.start()
        self.addCleanup(stdout.stop)

    def answers(self, *replies):
        """Låtsas-input: svarar i tur och ordning, sedan EOF (Ctrl+D). Frågorna sparas i self.prompts."""
        replies, self.prompts = list(replies), []

        def ask(prompt=""):
            self.prompts.append(prompt)
            if not replies:
                raise EOFError
            return replies.pop(0)
        return ask

    def test_clean_token(self):
        for raw in (TOKEN, f"<{TOKEN}>", f" {TOKEN}\n", f'"{TOKEN}"', f"bot{TOKEN}",
                    f"https://api.telegram.org/bot<{TOKEN}>/getUpdates", f"TELEGRAM_BOT_TOKEN={TOKEN}",
                    f"https://api.telegram.org/bot%20{TOKEN}/getUpdates", f"https://api.telegram.org/bot%3C{TOKEN}%3E/getMe"):
            self.assertEqual(vb.clean_token(raw), TOKEN, raw)
        for raw in ("", None, "hej", "123456789:kort", "AAHk3vZx9QeR7tYuIoPaSdFgHjKlZxCvBn0"):
            self.assertIsNone(vb.clean_token(raw), raw)
        self.assertNotIn(TOKEN[10:30], vb.mask_token(TOKEN))

    def test_chats_from_updates(self):
        updates = [
            private_message(11, "Emil"),
            {"update_id": 2, "my_chat_member": {"chat": {"id": -100, "title": "Fynd", "type": "group"}}},
            private_message(11, "Emil"),
            {"update_id": 4, "callback_query": {"id": "x"}},
            {"update_id": 5, "my_chat_member": {"chat": {"id": 99, "first_name": "Blockerad", "type": "private"},
                                                "new_chat_member": {"status": "kicked"}}},
        ]
        chats = vb.chats_from_updates(updates)
        self.assertEqual([c["id"] for c in chats], [-100, 11])      # senaste sist, inga dubbletter
        self.assertEqual(chats[0]["name"], "Fynd")
        self.assertEqual(chats[1], {"id": 11, "name": "Emil", "type": "private"})

    def test_update_env_file_keeps_other_lines(self):
        self.env_path.write_text("# kommentar\nTELEGRAM_BOT_TOKEN=\nNTFY_TOPIC=abc\nTELEGRAM_CHAT_ID=1\n", encoding="utf-8")
        vb.update_env_file(self.env_path, {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"})
        self.assertEqual(self.env_path.read_text(encoding="utf-8"),
                         f"# kommentar\nTELEGRAM_BOT_TOKEN={TOKEN}\nNTFY_TOPIC=abc\nTELEGRAM_CHAT_ID=42\n")
        new = Path(self.tmp.name) / "ny.env"
        vb.update_env_file(new, {"A": "1"})
        self.assertEqual(new.read_text(encoding="utf-8"), "A=1\n")

    def test_wrong_saved_token_then_pasted_with_brackets(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "987654321:" + "x" * 35        # fel token i .env
        api = FakeTelegram(updates=[[], [private_message(555, "Emil")]])
        rc = vb.telegram_setup(self.cfg, self.env_path, ask=self.answers(f"<{TOKEN}>"), api=api, wait_seconds=5)
        self.assertEqual(rc, 0, self.out.getvalue())
        env = self.env_path.read_text(encoding="utf-8")
        self.assertIn(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", env)
        self.assertIn("TELEGRAM_CHAT_ID=555\n", env)
        self.assertIn("känner inte igen", self.out.getvalue())
        self.assertNotIn(TOKEN, self.out.getvalue())                     # token skrivs aldrig ut i klartext
        url, payload = self.sent[-1]
        self.assertIn(TOKEN, url)
        self.assertEqual(payload["chat_id"], "555")

    def test_gives_up_on_garbage_and_eof(self):
        rc = vb.telegram_setup(self.cfg, self.env_path, ask=self.answers("hej", "<DIN_TOKEN>"), api=FakeTelegram())
        self.assertEqual(rc, 1)
        self.assertIn("ser inte ut som en token", self.out.getvalue())
        self.assertFalse(self.env_path.exists())

    def test_no_message_within_wait(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
        rc = vb.telegram_setup(self.cfg, self.env_path, ask=self.answers(), api=FakeTelegram(), wait_seconds=0)
        self.assertEqual(rc, 1)
        self.assertIn("@fyndbot", self.out.getvalue())
        self.assertFalse(self.env_path.exists())

    def test_waiting_acknowledges_updates_without_chat(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
        noise = [{"update_id": 40, "callback_query": {"id": "x"}}]
        api = FakeTelegram(updates=[noise, [private_message(7, "Emil")]])
        self.assertEqual(vb.telegram_setup(self.cfg, self.env_path, ask=self.answers(), api=api, wait_seconds=5), 0)
        polls = [params for _, method, params in api.calls if method == "getUpdates"]
        self.assertEqual(polls[1]["offset"], 41)

    def test_saved_token_can_be_replaced(self):
        old_token = "987654321:" + "y" * 35
        os.environ["TELEGRAM_BOT_TOKEN"] = old_token
        new_bot = FakeTelegram(updates=[[private_message(3, "Emil")]])

        def api(token, method, params=None, timeout=35):
            if token == old_token and method == "getMe":
                return {"username": "gamlabot"}
            return new_bot(token, method, params, timeout)

        rc = vb.telegram_setup(self.cfg, self.env_path, ask=self.answers(TOKEN), api=api)
        self.assertEqual(rc, 0, self.out.getvalue())
        self.assertIn("@gamlabot", self.prompts[0])
        self.assertIn("@fyndbot", self.out.getvalue())
        self.assertIn(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", self.env_path.read_text(encoding="utf-8"))

    def test_network_error_is_explained(self):
        def offline(token, method, params=None, timeout=35):
            raise vb.TelegramError(None, "kunde inte nå api.telegram.org ([Errno -3] Temporary failure)")
        rc = vb.telegram_setup(self.cfg, self.env_path, ask=self.answers(TOKEN), api=offline)
        self.assertEqual(rc, 1)
        self.assertIn("Kontrollera internetanslutningen", self.out.getvalue())

    def test_choose_between_several_chats(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
        api = FakeTelegram(updates=[[private_message(1, "Ett"), private_message(2, "Två")]])
        rc = vb.telegram_setup(self.cfg, self.env_path, ask=self.answers("", "1"), api=api)
        self.assertEqual(rc, 0)
        self.assertIn("TELEGRAM_CHAT_ID=1\n", self.env_path.read_text(encoding="utf-8"))

    def test_build_notifiers_cleans_token(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = f"<{TOKEN}>"
        os.environ["TELEGRAM_CHAT_ID"] = " 555 "
        notifiers = vb.build_notifiers(self.cfg)
        self.assertEqual(len(notifiers), 1)
        self.assertTrue(notifiers[0].api.endswith(f"/bot{TOKEN}"))
        self.assertEqual(notifiers[0].chat_id, "555")
        os.environ["TELEGRAM_BOT_TOKEN"] = "DIN_TOKEN"
        with self.assertLogs("vinted-bot", "WARNING"):
            self.assertEqual(vb.build_notifiers(self.cfg), [])



class DiscoverChatTests(unittest.TestCase):
    """Chat-id hittas automatiskt när bara token är satt (t.ex. i GitHub Actions)."""

    def setUp(self):
        self.cfg = make_cfg()
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.sent = []
        patcher = mock.patch.object(vb, "http_post_json", side_effect=lambda url, payload, timeout=20: self.sent.append(payload))
        patcher.start()
        self.addCleanup(patcher.stop)
        isolate_notify_env(self)

    def test_discovers_saves_and_welcomes_once(self):
        group = {"update_id": 1, "my_chat_member": {"chat": {"id": -100, "title": "Fynd", "type": "group"}}}
        api = FakeTelegram(updates=[[private_message(77, "Emil"), group]])
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(vb.discover_telegram_chat(TOKEN, self.store, self.cfg, api=api), "77")  # privat chatt före grupp
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["chat_id"], "77")
        again = FakeTelegram(updates=[[private_message(77, "Emil"), group]])
        self.assertEqual(vb.discover_telegram_chat(TOKEN, self.store, self.cfg, api=again), "77")
        self.assertEqual(len(self.sent), 1)                                   # ingen ny välkomsthälsning
        offline = FakeTelegram(good_token="1:x")
        with self.assertLogs("vinted-bot", "WARNING"):
            self.assertEqual(vb.discover_telegram_chat(TOKEN, self.store, self.cfg, api=offline), "77")

    def test_no_message_yet(self):
        with self.assertLogs("vinted-bot", "WARNING") as logs:
            self.assertIsNone(vb.discover_telegram_chat(TOKEN, self.store, self.cfg, api=FakeTelegram()))
        self.assertIn("Skriv ett meddelande", "\n".join(logs.output))
        self.assertIsNone(self.store.get_setting(f"telegram_chat:{TOKEN.split(':')[0]}"))
        self.assertEqual(self.sent, [])

    def test_wrong_token_is_a_warning_not_a_crash(self):
        with self.assertLogs("vinted-bot", "WARNING"):
            self.assertIsNone(vb.discover_telegram_chat(TOKEN, self.store, self.cfg, api=FakeTelegram(good_token="1:x")))

    def test_build_notifiers_uses_saved_chat(self):
        self.store.set_setting(f"telegram_chat:{TOKEN.split(':')[0]}", "88")
        os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
        with mock.patch.object(vb, "telegram_api", FakeTelegram(updates=[[]])):
            notifiers = vb.build_notifiers(self.cfg, self.store)
        self.assertEqual([n.chat_id for n in notifiers], ["88"])

    def discover(self, *updates):
        return vb.discover_telegram_chat(TOKEN, self.store, self.cfg, api=FakeTelegram(updates=[list(updates)]))

    def welcomed(self):
        return [m["chat_id"] for m in self.sent]

    def test_switches_to_group_when_owner_adds_bot(self):
        start, added = tg_msg(1, 77, "/start", 77, 100), tg_member(5, -400, "member", 77, 200, title="Vinted-fynd")
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(self.discover(start), "77")
        with self.assertLogs("vinted-bot", "INFO") as logs:
            self.assertEqual(self.discover(start, added), "-400")
        self.assertIn("Vinted-fynd", "\n".join(logs.output))
        self.assertEqual(self.welcomed(), ["77", "-400"])                       # välkomsthälsning i gruppen
        self.assertEqual(self.discover(start, added), "-400")                  # samma händelser igen: inget nytt
        self.assertEqual(len(self.sent), 2)
        back = tg_msg(9, 77, "/start@fyndbot", 77, 300)
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(self.discover(start, added, back), "77")         # /start i privat chatt byter tillbaka

    def test_others_cannot_take_over(self):
        with self.assertLogs("vinted-bot", "INFO"):
            self.discover(tg_msg(1, 77, "/start", 77, 100), tg_member(5, -400, "member", 77, 200))
        friend_start = tg_msg(6, 88, "/start", 88, 300)                        # en vän trycker Starta på boten
        stranger_group = tg_member(7, -555, "member", 99, 310)                 # någon lägger till boten i sin grupp
        group_chatter = tg_msg(8, -400, "/start", 88, 320, chat_type="group")  # en vän skriver /start i gruppen
        self.assertEqual(self.discover(friend_start, stranger_group, group_chatter), "-400")
        self.assertEqual(self.welcomed(), ["-400"])

    def test_adding_the_bot_to_a_second_group_keeps_the_deals_where_they_are(self):
        with self.assertLogs("vinted-bot", "INFO"):
            self.discover(tg_msg(1, 77, "/start", 77, 100), tg_member(5, -400, "member", 77, 200))
            admin_group = tg_member(6, -900, "member", 77, 300, title="Ansökningar")   # ägaren skapar en grupp till
            self.assertEqual(self.discover(admin_group), "-400")
            self.assertEqual(self.discover(tg_msg(7, -900, "/start", 77, 400, chat_type="group")), "-900")  # /start flyttar

    def test_add_remove_readd(self):
        start = tg_msg(1, 77, "/start", 77, 100)
        add1, left = tg_member(2, -400, "member", 77, 200), tg_member(3, -400, "left", 77, 210, old="member")
        add2 = tg_member(4, -400, "member", 77, 220)
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(self.discover(start, add1, left, add2), "-400")
        for _ in range(2):
            self.assertEqual(self.discover(start, add1, left, add2), "-400")
        self.assertEqual(self.welcomed(), ["-400"])                             # en enda välkomsthälsning

    def test_add_then_remove_in_same_batch_stays_private(self):
        self.store.set_setting(vb.telegram_chat_key(TOKEN), "77")              # sparad av äldre version
        added, left = tg_member(2, -400, "member", 77, 200), tg_member(3, -400, "left", 77, 210, old="member")
        self.assertEqual(self.discover(added, left), "77")
        self.assertEqual(self.sent, [])

    def test_falls_back_to_stored_private_chat_when_removed(self):
        with self.assertLogs("vinted-bot", "INFO"):
            self.discover(tg_msg(1, 77, "/start", 77, 100), tg_member(5, -400, "member", 77, 200))
        removed = tg_member(9, -400, "kicked", 55, 90_000, old="member")       # dagar senare, inget privat meddelande kvar
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(self.discover(removed), "77")

    def test_new_events_after_a_quiet_week_are_not_ignored(self):
        with self.assertLogs("vinted-bot", "INFO"):
            self.discover(tg_msg(512340000, 77, "/start", 77, 1_000_000))
        later = tg_member(90001, -400, "member", 77, 1_000_000 + 10 * 86400)  # Telegram har börjat om på ett lägre id
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(self.discover(later), "-400")

    def test_promotion_is_not_an_add(self):
        self.store.set_setting(vb.telegram_chat_key(TOKEN), "77")
        promoted = tg_member(4, -400, "administrator", 77, 200, old="member")
        self.assertEqual(self.discover(promoted), "77")

    def test_follows_migration_message(self):
        with self.assertLogs("vinted-bot", "INFO"):
            self.discover(tg_msg(1, 77, "/start", 77, 100), tg_member(5, -400, "member", 77, 200))
        migrate = {"update_id": 6, "message": {"date": 300, "chat": {"id": -400, "type": "group"},
                                               "migrate_to_chat_id": -1009}}
        with self.assertLogs("vinted-bot", "INFO") as logs:
            self.assertEqual(self.discover(migrate, tg_member(7, -400, "left", 77, 301, old="member")), "-1009")
        self.assertIn("supergrupp", "\n".join(logs.output))
        self.assertEqual(self.welcomed(), ["-400"])                            # ingen ny välkomsthälsning

    def test_first_writer_becomes_owner(self):
        early, late = tg_msg(1, 77, "hej", 77, 100), tg_msg(2, 88, "/start", 88, 700)
        with self.assertLogs("vinted-bot", "INFO") as logs:
            self.assertEqual(self.discover(early, late), "77")
        self.assertIn("flera personer", "\n".join(logs.output))
        self.assertEqual(self.store.get_setting(vb.telegram_chat_key(TOKEN) + ":owner"), "77")

    def test_blocked_private_chat_is_not_a_fallback(self):
        with self.assertLogs("vinted-bot", "INFO"):
            self.discover(tg_msg(1, 77, "/start", 77, 100), tg_member(5, -400, "member", 77, 200))
        blocked = tg_member(8, 77, "kicked", 77, 300, old="member", chat_type="private")
        self.assertEqual(self.discover(blocked), "-400")                       # gruppen gäller fortfarande
        with self.assertLogs("vinted-bot", "WARNING"):
            self.assertIsNone(self.discover(tg_member(9, -400, "left", 55, 400, old="member")))

    def test_old_saved_group_without_owner_is_not_taken_over(self):
        self.store.set_setting(vb.telegram_chat_key(TOKEN), "-400")
        self.assertEqual(self.discover(tg_msg(6, 88, "/start", 88, 300)), "-400")
        self.assertEqual(self.sent, [])

    def test_without_store_uses_group_activity(self):
        api = FakeTelegram(updates=[[tg_member(5, -400, "member", 77, 200)]])
        self.assertEqual(vb.discover_telegram_chat(TOKEN, None, self.cfg, api=api), "-400")
        api = FakeTelegram(updates=[[tg_msg(3, -400, "hej", 77, 100, chat_type="group")]])
        self.assertEqual(vb.discover_telegram_chat(TOKEN, None, self.cfg, api=api), "-400")
        self.assertEqual(self.sent, [])                                         # utan databas: ingen välkomsthälsning

    def test_first_time_via_group_only(self):
        added, left = tg_member(5, -400, "member", 77, 200), tg_member(6, -400, "left", 77, 300, old="member")
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(self.discover(added), "-400")
        with self.assertLogs("vinted-bot", "WARNING"):
            self.assertIsNone(self.discover(added, left))                       # ingen privat chatt att falla tillbaka på
        self.assertEqual(self.store.get_setting(vb.telegram_chat_key(TOKEN)), "")

    def test_plain_message_in_group_does_not_switch(self):
        self.store.set_setting(vb.telegram_chat_key(TOKEN), "77")
        chatter = tg_msg(3, -400, "hej allihop", 77, 100, chat_type="group")
        self.assertEqual(self.discover(chatter), "77")
        self.assertEqual(self.sent, [])

    def test_follows_group_upgraded_to_supergroup(self):
        upgraded = vb.NotifyError(400, json.dumps({
            "ok": False, "error_code": 400, "description": "Bad Request: group chat was upgraded to a supergroup chat",
            "parameters": {"migrate_to_chat_id": -1001234}}))
        calls, remembered = [], []

        def post(url, payload, timeout=20):
            calls.append(payload["chat_id"])
            if payload["chat_id"] == "-400":
                raise upgraded

        with mock.patch.object(vb, "http_post_json", side_effect=post), self.assertLogs("vinted-bot", "INFO"):
            n = vb.TelegramNotifier(TOKEN, "-400", on_migrate=remembered.append)
            n.send(vb.Message("t", ["rad"], "https://www.vinted.se/items/1"))
        self.assertEqual(calls, ["-400", "-1001234"])
        self.assertEqual((n.chat_id, remembered), ("-1001234", ["-1001234"]))
        self.assertIsNone(vb.NotifyError(400, "inte json").migrate_to_chat_id)



# --------------------------------------------------------------------------
# Legitcheck
# --------------------------------------------------------------------------

def plugin(name, data):
    return '["$","$L8a",null,' + json.dumps({"data": data, "exposures": [], "name": name, "section": "sidebar",
                                              "type": name}, ensure_ascii=False) + "]"


def listing_page(item_id=42, brand="Moncler", price="1200.00", reviews=0, rating=0, photos=2, title="Moncler jacka",
                 description="Fin jacka", condition="Mycket bra", catalog=(5, 1206, 2052, 2536), verification=None):
    """En annonssida i samma format som Vinteds (RSC), med bara de delar legitcheck läser."""
    avatar = {"photo": {"url": "https://images1.vinted.net/t/hund/f800/h.jpeg?s=1"}, "photos": [
        {"is_main": True, "url": "https://images1.vinted.net/t/hund/f800/h.jpeg?s=1"}]}  # säljarens profilbild
    parts = [
        plugin("seller_badge", avatar),
        plugin("summary", {"item_id": str(item_id), "lines": [{"elements": [{"style": "title", "type": "text",
                                                                             "value": title}]}]}),
        '["$","$L9b",null,' + json.dumps({"data": {  # bilderna ligger för sig; "gallery" hänvisar bara dit
            "accessibility_label": title, "is_closed": False, "item_id": str(item_id), "photos": [
                {"id": str(i), "is_main": i == 0, "thumbnails": [{"url": f"https://images1.vinted.net/t/{i}/70x100/a.webp?s=1"}],
                 "url": f"https://images1.vinted.net/t/{i}/f800/a.webp?s=1&x=2"} for i in range(photos)]}}) + "]",
        '["$","$L8a",null,{"data":{"data":"$c2:props:children:props:data","exposures":[],"name":"gallery","type":"gallery"}}]',
        plugin("attributes", {"item_id": str(item_id), "attributes": [
            {"code": "brand", "data": {"value": brand}}, {"code": "size", "data": {"value": "L"}},
            {"code": "status", "data": {"value": condition}}]}),
        plugin("description", {"item_id": str(item_id), "description": description}),
        plugin("user_info_header", {"item_id": str(item_id), "name": "säljare", "feedback_count": reviews,
                                    "feedback_reputation": rating, "business": False, "photo": avatar["photo"]}),
        plugin("breadcrumbs", {"item_id": str(item_id), "breadcrumbs": [{"url": f"/catalog/{c}-x"} for c in catalog]}),
        plugin("ask_seller", {"item_id": str(item_id), "is_reserved": False}),
        json.dumps({"pricingServices": {"services": {"itemVerification": verification},
                                        "originalAskingAmount": {"amount": price, "currencyCode": "SEK"},
                                        "totalAmount": {"amount": "1300.00", "currencyCode": "SEK"}}}),
    ]
    return "\n".join(f"{i:x}:{p}" for i, p in enumerate(parts))


LEGIT_TIPS = {
    "general": ["Bekräfta inte att allt är OK förrän du har kollat plagget."],
    "brands": {
        "Moncler": {"official": {"name": "Moncler", "url": "https://code.moncler.com", "how": "skanna QR-koden"},
                    "tips": ["Be om bild på QR/NFC-etiketten."]},
        "Fear of God Essentials": {"aliases": ["Essentials"], "tips": ["Kolla gummiloggan."]},
    },
}


def legit_searches(cfg):
    return [make_search(cfg, name="Moncler", catalog=[2536], max_price=2400,
                        brands={"Moncler": {"resale": 3200, "suspicious_below": 1500}})]


class LegitCheckTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.searches = legit_searches(self.cfg)

    def check(self, **kw):
        listing = vb.parse_listing(listing_page(**kw), BASE, kw.get("item_id", 42))
        return listing, vb.legit_check(listing, self.searches, LEGIT_TIPS)

    def test_parse_listing(self):
        listing, _ = self.check(photos=5, reviews=31, rating=0.97, verification={"price": 99})
        self.assertEqual((listing.brand, listing.size, listing.condition, listing.title), ("Moncler", "L", "Mycket bra", "Moncler jacka"))
        self.assertEqual((listing.price, listing.photos, listing.seller_reviews), (1200.0, 5, 31))
        self.assertEqual(listing.catalog_ids, [5, 1206, 2052, 2536])
        self.assertTrue(listing.verification_offered)
        self.assertEqual(listing.url, f"{BASE}/items/42")

    def test_parse_listing_from_html(self):
        rsc = listing_page()
        html = '<script>self.__next_f.push([1,' + json.dumps(rsc) + '])</script>'
        self.assertEqual(vb.parse_listing(html, BASE, 42).brand, "Moncler")
        self.assertIsNone(vb.parse_listing("<html>inget här</html>", BASE, 42))

    def test_high_risk(self):
        _, msg = self.check(price="900", reviews=0, description="Moncler 1:1")
        text = "\n".join(msg.lines)
        self.assertIn("🔴 Hög", text)
        self.assertIn("under gränsen där kopior är vanliga", text)
        self.assertIn("inga omdömen", text)
        self.assertIn("'1:1'", text)
        self.assertIn("code.moncler.com", text)
        self.assertTrue(msg.title.startswith("🔍 Legitcheck: Moncler – 900 kr"))

    def test_low_risk(self):
        _, msg = self.check(price="3100", reviews=40, rating=0.98, photos=10, description="Kvitto finns. Inte fake.")
        text = "\n".join(msg.lines)
        self.assertIn("🟢 Låg", text)
        self.assertIn("40 omdömen", text)
        self.assertIn("Säljaren nämner kvitto", text)
        self.assertNotIn("'fake'", text)                  # "inte fake" räknas inte

    def test_unknown_brand_gets_general_tips(self):
        _, msg = self.check(brand="Okänt AB", reviews=12, rating=1, photos=5)
        text = "\n".join(msg.lines)
        self.assertNotIn("Priset", text)                  # inget att jämföra med
        self.assertIn("(allmänt)", text)
        self.assertIn("Bekräfta inte att allt är OK", text)

    def text_of(self, **kw):
        return "\n".join(self.check(**kw)[1].lines)

    def test_denials_are_not_fake_words(self):
        for desc in ("100% äkta, inte en kopia", "Not a fake, bought in store", "This is not a replica",
                     "Inte någon fake!", "Fake fur i huvan", "Kopia på kvittot finns"):
            text = self.text_of(price="3100", reviews=40, rating=0.98, photos=10, description=desc)
            self.assertNotIn("Annonsen innehåller", text, desc)
            self.assertIn("🟢 Låg", text, desc)
        self.assertIn("'kopia'", self.text_of(description="Inte äkta utan kopia"))

    def test_fake_word_wins_over_proof(self):
        text = self.text_of(price="3100", reviews=40, rating=0.98, photos=10,
                            description="1:1 replica, QR-kod och NFC funkar, kvitto medföljer")
        self.assertIn("🔴 Hög", text)
        self.assertNotIn("Säljaren nämner", text)

    def test_missing_receipt_is_not_proof(self):
        for desc in ("Inget kvitto finns tyvärr", "Kvitto saknas", "Säljs utan kvitto", "No receipt", "Kvitto finns inte"):
            self.assertNotIn("Säljaren nämner", self.text_of(description=desc), desc)
        self.assertIn("Säljaren nämner kvitto", self.text_of(description="Kvitto finns. Inte fake."))

    def test_ambiguous_words_only_raise_a_flag(self):
        text = self.text_of(price="3100", reviews=40, rating=0.98, photos=10, description="Inspired by the 90s")
        self.assertIn("'inspired' – kolla vad som menas", text)
        self.assertIn("🟡 Medel", text)

    def test_most_specific_search_sets_the_price(self):
        broad = make_search(self.cfg, name="Jackor", catalog=[1206], max_price=900, brands={"Moncler": 1000})
        listing = vb.parse_listing(listing_page(price="1200"), BASE, 42)
        text = "\n".join(vb.legit_check(listing, [broad] + self.searches, LEGIT_TIPS).lines)
        self.assertIn("under gränsen där kopior är vanliga för Moncler (1 500 kr)", text)

    def test_shipped_tips_file(self):
        tips = vb.load_legit_tips(vb.HERE / "legit_tips.yaml")
        self.assertGreaterEqual(len(tips["general"]), 3)
        for brand, entry in tips["brands"].items():
            self.assertTrue(entry["tips"], brand)
            self.assertTrue(all(isinstance(x, str) and len(x) <= 160 for x in entry["tips"]), brand)
        self.assertEqual(vb.brand_tips("Polo Ralph Lauren", tips), tips["brands"]["Ralph Lauren"])
        self.assertEqual(vb.brand_tips("Essentials", tips), tips["brands"]["Fear of God Essentials"])
        self.assertIn("code.moncler.com", vb.brand_tips("Moncler", tips)["official"]["url"])

    def test_brand_alias(self):
        self.assertEqual(vb.brand_tips("Essentials", LEGIT_TIPS)["tips"], ["Kolla gummiloggan."])
        self.assertEqual(vb.brand_tips("Fear of God Essentials", LEGIT_TIPS)["tips"], ["Kolla gummiloggan."])
        self.assertEqual(vb.brand_tips("Nike", LEGIT_TIPS), {})

    def test_item_id_in(self):
        self.assertEqual(vb.item_id_in("https://www.vinted.fr/items/1234567-jacka?x=1"), 1234567)
        self.assertEqual(vb.item_id_in(" 9876543 "), 9876543)
        self.assertEqual(vb.item_id_in("legit:555555"), 555555)
        self.assertIsNone(vb.item_id_in("hej"))
        deal = {"caption": "🔥 Moncler – 900 kr", "reply_markup": {"inline_keyboard": [[
            {"text": "Öppna på Vinted", "url": "https://www.vinted.se/items/7777777-x"}]]}}
        self.assertEqual(vb.item_id_in(deal), 7777777)


class FakeListingClient:
    base = BASE

    def __init__(self, body=None, error=None):
        self.body, self.error, self.calls = body, error, []
        self.retries, self.timeout = 2, 30.0

    def fetch_listing_page(self, item_id):
        self.calls.append(item_id)
        if self.error:
            raise self.error
        return self.body


class LegitTelegram(FakeTelegram):
    def __call__(self, token, method, params=None, timeout=35):
        if method == "answerCallbackQuery":
            self.calls.append((token, method, params))
            return True
        return super().__call__(token, method, params, timeout)


class FakeStripe:
    """Låtsas-Stripe: priser, betalsidor och prenumerationer i minnet."""

    def __init__(self):
        self.calls, self.sessions, self.subs, self.prices = [], {}, {}, []

    def __call__(self, key, method, path, params=None, timeout=20):
        self.calls.append((method, path, params))
        if path == "/v1/prices" and method == "GET":
            return {"data": self.prices}
        if path == "/v1/prices":
            self.prices.append({"id": "price_1", **params})
            return self.prices[-1]
        if path == "/v1/checkout/sessions":
            sid = f"cs_{len(self.sessions) + 1}"
            self.sessions[sid] = {"id": sid, "url": f"https://checkout.stripe.test/{sid}", "status": "open"}
            return self.sessions[sid]
        if path.startswith("/v1/checkout/sessions/"):
            return self.sessions[path.rsplit("/", 1)[1]]
        if path.startswith("/v1/subscriptions/"):
            return {"status": self.subs.get(path.rsplit("/", 1)[1], "active")}
        if path.startswith("/v1/coupons/"):
            raise vb.NotifyError(404, '{"description": "No such coupon"}')
        if path == "/v1/billing_portal/sessions":
            return {"url": "https://billing.stripe.test/p"}
        return {}

    def pay(self, sid):
        self.sessions[sid].update(status="complete", payment_status="paid", subscription="sub_9", customer="cus_9")


class StripeTests(unittest.TestCase):
    GROUP = "-1001"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        self.fake = FakeStripe()
        self.sent = []

        def telegram(url, payload, timeout=20):
            method = url.rsplit("/", 1)[1]
            self.sent.append((method, payload))
            if method == "createChatInviteLink":
                return {"ok": True, "result": {"invite_link": "https://t.me/+stripe1"}}
            return {"ok": True, "result": {"message_id": 1}}
        patcher = mock.patch.object(vb, "http_post_json", side_effect=telegram)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.listener = vb.LegitListener(TOKEN, self.db, make_cfg(), [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                         api=LegitTelegram(), client=FakeListingClient(listing_page(42424242)))
        self.listener.stripe_client = vb.Stripe("sk_test", make_cfg(), api=self.fake)
        self.store.set_setting(vb.telegram_chat_key(TOKEN) + ":owner", "1")

    def test_card_payment_lets_the_applicant_in_automatically(self):
        self.store.add_join_request(7, self.GROUP, "Kalle")
        line = self.listener.card_line(self.store, 7)
        self.assertIn("https://checkout.stripe.test/cs_1", line[0])
        self.assertIn("150 kr/månad", line[0])
        price = next(p for m, path, p in self.fake.calls if m == "POST" and path == "/v1/prices")
        self.assertEqual((price["unit_amount"], price["currency"], price["recurring"]), (15000, "sek", {"interval": "month"}))
        self.assertEqual(self.listener.card_line(self.store, 7), line)       # samma länk igen, ingen ny betalsida
        self.assertEqual(self.listener.stripe_check(self.store), 0)          # inte betalt än
        self.fake.pay("cs_1")
        self.assertEqual(self.listener.stripe_check(self.store), 1)
        self.assertIn(("approveChatJoinRequest", {"chat_id": self.GROUP, "user_id": 7}), self.sent)
        self.assertEqual(self.store.membership(7)[1], "stripe")
        self.assertEqual(self.store.join_request(7)[2], "insläppt")
        self.assertEqual(json.loads(self.store.get_setting("stripe:sub:7")), {"sub": "sub_9", "customer": "cus_9"})
        self.assertEqual(self.listener.stripe_check(self.store), 0)          # bara en gång

    def test_discount_code_gives_half_price_on_card(self):
        self.listener.card_line(self.store, 7, discount=True)
        session = next(p for m, path, p in self.fake.calls if path == "/v1/checkout/sessions")
        self.assertEqual(session["discounts"], [{"coupon": vb.STRIPE_COUPON}])
        coupon = next(p for m, path, p in self.fake.calls if m == "POST" and path == "/v1/coupons")
        self.assertEqual((coupon["percent_off"], coupon["duration"]), (50, "once"))

    def test_discord_buyer_gets_an_invite_that_lets_them_in(self):
        self.store.set_setting("dpay:user:42", json.dumps({"thread": "t1", "name": "kalle", "status": "betalar"}))
        stripe = self.listener.stripe()
        stripe.checkout_link(self.store, "dc:42")
        self.fake.pay("cs_1")
        self.listener.stripe_check(self.store)
        invite = dict(self.sent)["createChatInviteLink"]
        self.assertTrue(invite["creates_join_request"])
        state = json.loads(self.store.get_setting("dpay:user:42"))
        self.assertEqual((state["status"], state["link"], state["notify"]), ("godkänd", "https://t.me/+stripe1", True))
        self.sent.clear()
        self.listener.join_request({"chat": {"id": int(self.GROUP)}, "from": {"id": 8, "first_name": "Kalle"},
                                    "invite_link": {"name": invite["name"], "invite_link": "https://t.me/+stripe1"},
                                    "user_chat_id": 8}, self.store)
        self.assertIn(("approveChatJoinRequest", {"chat_id": self.GROUP, "user_id": 8}), self.sent)
        self.assertEqual(self.store.membership(8)[1], "stripe")
        self.assertNotIn("Tack för din ansökan", " ".join(str(p) for _, p in self.sent))  # ingen vanlig ansökan

    def test_payment_is_not_forgotten_when_telegram_fails(self):
        self.listener.stripe().checkout_link(self.store, "dc:42")
        self.listener.stripe().checkout_link(self.store, "dc:43")
        self.fake.pay("cs_1")
        ok = vb.http_post_json.side_effect

        def broken(url, payload, timeout=20):
            if url.endswith("/createChatInviteLink"):
                raise vb.NotifyError(500, "{}")
            return ok(url, payload, timeout)
        vb.http_post_json.side_effect = broken
        with self.assertLogs("vinted-bot", "WARNING"):
            for _ in range(5):
                self.assertEqual(self.listener.stripe_check(self.store), 0)
        self.assertEqual(sum("kan inte släppa in" in str(p.get("text")) for _, p in self.sent), 1)   # ägaren en gång
        vb.http_post_json.side_effect = ok
        self.assertEqual(self.listener.stripe_check(self.store), 1)
        self.assertEqual(json.loads(self.store.get_setting("dpay:user:42"))["link"], "https://t.me/+stripe1")
        self.assertEqual(self.listener.stripe_check(self.store), 0)

    def test_ended_subscriptions_are_removed_from_the_group(self):
        self.store.set_membership(7, self.GROUP, "stripe")
        self.store.set_setting("stripe:sub:7", json.dumps({"sub": "sub_7", "customer": "cus_7"}))
        self.store.set_membership(8, self.GROUP, "stripe")
        self.store.set_setting("stripe:sub:8", json.dumps({"sub": "sub_8", "customer": "cus_8"}))
        self.fake.subs["sub_7"] = "canceled"
        tg = vb.TelegramNotifier(TOKEN, self.GROUP, store=self.store)
        bot = vb.Bot(make_cfg(), [], FakeClient(), self.store, [tg])
        with mock.patch.dict(os.environ, {"STRIPE_SECRET_KEY": "sk_test"}), mock.patch.object(vb, "stripe_api", self.fake), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.check_subscriptions(now=1_000_000), ["7"])
            self.assertEqual(bot.check_subscriptions(now=1_000_100), [])          # högst var 6:e timme
        self.assertIn(("banChatMember", {"chat_id": self.GROUP, "user_id": 7}), self.sent)
        self.assertEqual(self.store.membership(7)[1], "slut")
        self.assertEqual(self.store.membership(8)[1], "stripe")

    def test_subscription_command_links_to_the_portal(self):
        self.store.set_setting("stripe:sub:7", json.dumps({"sub": "sub_7", "customer": "cus_7"}))
        self.listener.subscription_command("7", 7, self.store)
        self.assertIn("https://billing.stripe.test/p", self.sent[-1][1]["text"])
        self.listener.subscription_command("8", 8, self.store)
        self.assertIn("ingen kortprenumeration", self.sent[-1][1]["text"])


class RequireKeywordsTests(unittest.TestCase):
    def test_model_name_must_be_in_the_title(self):
        cfg = make_cfg()
        search = vb.build_search({"name": "Asics 1130", "query": "asics 1130", "catalog": [1231], "max_price": 600,
                                  "min_profit": 100, "brands": {"Asics": 900}, "require_keywords": ["1130", "Gel-NYC"]}, cfg)
        ok, _ = vb.evaluate(item(id=1, brand="Asics", title="Asics GEL-1130 silver", price=300), search, cfg)
        also, _ = vb.evaluate(item(id=2, brand="Asics", title="asics gel nyc 43", price=300), search, cfg)
        other, why = vb.evaluate(item(id=3, brand="Asics", title="Asics Gel-Contend 4", price=300), search, cfg)
        self.assertIsNotNone(ok)
        self.assertIsNotNone(also)
        self.assertIsNone(other)
        self.assertEqual(why, "modellnamnet saknas i titeln")


class LegitListenerTests(unittest.TestCase):
    GROUP = "-1001"

    def setUp(self):
        self.cfg = make_cfg()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        self.api = LegitTelegram()
        self.sent = []
        patcher = mock.patch.object(vb, "http_post_json", side_effect=lambda url, payload, timeout=20: self.sent.append((url, payload)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = FakeListingClient(listing_page(price="900"))
        self.listener = vb.LegitListener(TOKEN, self.db, self.cfg, legit_searches(self.cfg), LEGIT_TIPS,
                                         fixed_chat=self.GROUP, api=self.api, client=self.client)

    def poll(self, *updates):
        self.api.updates = [list(updates)]
        self.listener.poll(self.store)

    def answered(self):
        return [m for m in self.api.calls if m[1] == "answerCallbackQuery"]

    def test_legit_command_with_link(self):
        msg = tg_msg(10, int(self.GROUP), "/legit https://www.vinted.se/items/42-jacka", 7, 100, chat_type="supergroup")
        msg["message"]["message_id"] = 55
        self.poll(msg)
        self.assertEqual(self.client.calls, [42])
        (url, payload), = self.sent
        self.assertTrue(url.endswith("/sendMessage"))
        self.assertEqual(payload["chat_id"], self.GROUP)
        self.assertIn("Legitcheck: Moncler – 900 kr", payload["text"])
        self.assertEqual(payload["reply_parameters"]["message_id"], 55)
        self.assertEqual(self.listener.offset, 11)

    def test_only_own_chats_get_answers(self):
        self.poll(tg_msg(10, -999, "/legit https://www.vinted.se/items/42", 7, 100, chat_type="group"))
        self.assertEqual((self.client.calls, self.sent), ([], []))

    def test_button_and_no_double_answer(self):
        query = {"update_id": 20, "callback_query": {"id": "q1", "from": {"id": 7}, "data": "legit:42",
                 "message": {"message_id": 9, "chat": {"id": int(self.GROUP), "type": "supergroup"}}}}
        self.poll(query)
        self.assertEqual(len(self.answered()), 1)
        self.assertEqual(len(self.sent), 1)
        self.poll(query)                                  # samma uppdatering igen (t.ex. nästa körning)
        self.assertEqual(len(self.sent), 1)

    def test_reply_to_deal_with_legit(self):
        msg = tg_msg(11, int(self.GROUP), "/legit@fyndbot", 7, 100, chat_type="supergroup")
        msg["message"]["reply_to_message"] = {"caption": "🔥", "reply_markup": {"inline_keyboard": [[
            {"text": "Öppna på Vinted", "url": "https://www.vinted.se/items/4242424-x"}]]}}
        self.poll(msg)
        self.assertEqual(self.client.calls, [4242424])

    def test_link_on_next_line(self):
        self.poll(tg_msg(18, int(self.GROUP), "/legit\nhttps://www.vinted.se/items/42-jacka", 7, 100, chat_type="supergroup"))
        self.assertEqual(self.client.calls, [42])

    def test_commands_for_other_bots_are_ignored(self):
        self.listener.username = "fyndbot"
        self.poll(tg_msg(19, int(self.GROUP), "/legit@annanbot https://www.vinted.se/items/42", 7, 100, chat_type="supergroup"),
                  tg_msg(20, int(self.GROUP), "/help", 8, 100, chat_type="supergroup"))
        self.assertEqual((self.client.calls, self.sent), ([], []))
        self.poll(tg_msg(21, int(self.GROUP), "/help@fyndbot", 8, 100, chat_type="supergroup"))
        self.assertEqual(len(self.sent), 1)

    def test_help_and_missing_link(self):
        self.poll(tg_msg(12, int(self.GROUP), "/hjalp", 7, 100, chat_type="supergroup"),
                  tg_msg(13, int(self.GROUP), "/legit", 8, 100, chat_type="supergroup"))
        self.assertEqual(len(self.sent), 2)
        self.assertIn("/pris Moncler Maya", self.sent[0][1]["text"])               # i gruppen: bara det som skrivs där
        self.assertNotIn("/avfölj", self.sent[0][1]["text"])
        self.assertIn("Skriv /legit följt av en länk", self.sent[1][1]["text"])
        self.assertEqual(self.client.calls, [])

    def test_vinted_problems_are_explained(self):
        self.client.error = vb.Blocked("HTTP 429")
        self.poll(tg_msg(14, int(self.GROUP), "/legit 42424242", 7, 100, chat_type="supergroup"))
        self.client.error, self.client.body = None, None
        self.poll(tg_msg(15, int(self.GROUP), "/legit 42424243", 8, 100, chat_type="supergroup"))
        texts = [p["text"] for _, p in self.sent]
        self.assertIn("Vinted svarar inte just nu", texts[0])
        self.assertIn("Hittade inte annonsen", texts[1])

    def test_same_person_cannot_spam(self):
        self.poll(tg_msg(16, int(self.GROUP), "/legit 42424242", 7, 100, chat_type="supergroup"),
                  tg_msg(17, int(self.GROUP), "/legit 42424242", 7, 101, chat_type="supergroup"))
        self.assertEqual(len(self.client.calls), 1)

    def test_confirm_acknowledges_handled_updates(self):
        self.poll(tg_msg(30, int(self.GROUP), "hej", 7, 100, chat_type="supergroup"))
        self.listener.confirm()
        self.assertEqual(self.api.calls[-1][1:], ("getUpdates", {"offset": 31, "timeout": 0}))

    def test_owner_private_chat_allowed_via_discovery(self):
        key = vb.telegram_chat_key(TOKEN)
        for suffix, value in (("", self.GROUP), (":owner", "7"), (":private", "7")):
            self.store.set_setting(key + suffix, value)
        listener = vb.LegitListener(TOKEN, self.db, self.cfg, legit_searches(self.cfg), LEGIT_TIPS,
                                    api=self.api, client=self.client)
        self.api.updates = [[tg_msg(40, 7, "/legit 42424242", 7, 100)]]
        listener.poll(self.store)
        self.assertEqual(self.sent[-1][1]["chat_id"], "7")

    def test_deal_button_only_when_listening(self):
        msg = vb.Message("🔥 Moncler", ["x"], f"{BASE}/items/123-jacka")
        vb.TelegramNotifier(TOKEN, self.GROUP, legit_button=True).send(msg)
        vb.TelegramNotifier(TOKEN, self.GROUP).send(msg)
        with_button, without = (p["reply_markup"]["inline_keyboard"][0] for _, p in self.sent)
        self.assertEqual(with_button[1], {"text": "🔍 Legitcheck", "callback_data": "legit:123"})
        self.assertEqual(len(without), 1)

    def test_run_stops_in_time_without_busy_looping(self):
        clock = [0.0]

        def api(token, method, params=None, timeout=35):
            self.api.calls.append((token, method, params))
            clock[0] += (params or {}).get("timeout", 0) or 0.01   # long polling tar sin tid
            return [] if method == "getUpdates" else True

        listener = vb.LegitListener(TOKEN, self.db, self.cfg, [], {}, fixed_chat=self.GROUP, api=api, client=self.client)
        with mock.patch.object(vb.time, "monotonic", side_effect=lambda: clock[0]):
            listener.run(until=60)
        polls = [c[2]["timeout"] for c in self.api.calls if c[1] == "getUpdates"]
        self.assertEqual(polls, [25, 25, 4])                # aldrig timeout 0 i en loop
        self.assertLessEqual(clock[0], 60)

    def test_discovery_uses_given_updates(self):
        api = mock.Mock(side_effect=AssertionError("ska inte hämta själv"))
        self.assertIsNone(vb.discover_telegram_chat(TOKEN, None, self.cfg, api, updates=[]))

    def test_listen_option_is_validated(self):
        for bad in ("0", "-1", "nan"):
            with self.assertLogs("vinted-bot", "ERROR"):
                self.assertEqual(vb.main(["--lyssna", bad, "--dry-run"]), 2, bad)


class FakeBotApi:
    """Låtsas-Telegram för notiserna: svarar som Bot API och sparar alla anrop."""

    def __init__(self, forum=True, topic_error=None, lost_thread=False):
        self.calls, self.forum, self.topic_error, self.lost_thread = [], forum, topic_error, lost_thread
        self.message_ids, self.thread_ids = iter(range(100, 200)), iter(range(500, 600))

    def __call__(self, url, payload, timeout=20):
        method = url.rsplit("/", 1)[1]
        self.calls.append((method, payload))
        if method == "getChat":
            return {"ok": True, "result": {"id": int(payload["chat_id"]), "is_forum": self.forum}}
        if method == "createForumTopic":
            if self.topic_error:
                raise vb.NotifyError(400, json.dumps({"description": self.topic_error}))
            return {"ok": True, "result": {"message_thread_id": next(self.thread_ids), "name": payload["name"]}}
        if method in ("sendMessage", "sendPhoto"):
            if self.lost_thread and payload.get("message_thread_id"):
                self.lost_thread = False
                raise vb.NotifyError(400, json.dumps({"description": "Bad Request: message thread not found"}))
            return {"ok": True, "result": {"message_id": next(self.message_ids), "chat": {"id": int(payload["chat_id"])}}}
        if method == "getForumTopicIconStickers":
            return {"ok": True, "result": [{"emoji": e, "custom_emoji_id": f"id{n}"} for n, e in enumerate("🎉📚🤖🗣📈💰🎓🏆🛍🔥")]}
        return {"ok": True, "result": True}

    def made(self, method):
        return [payload for m, payload in self.calls if m == method]


def telegram_with_members(sent: list, members: set):
    """Låtsas-Telegram för http_post_json: svarar på getChatMember (med i gruppen eller inte) och sparar
    allt som skickas i sent."""
    def post(url, payload, timeout=20):
        if url.endswith("/getChatMember"):
            return {"ok": True, "result": {"status": "member" if payload["user_id"] in members else "left"}}
        sent.append(payload)
        return {"ok": True, "result": {"message_id": 1}}
    return post


def sold_page(item_id=42):
    return listing_page(item_id) + "\n99:" + plugin("buyer_item_status", {"item_id": str(item_id), "title": "Såld"})


class GroupFeatureTests(unittest.TestCase):
    """Ämnen, "🙋 Jag tar den", "❌ SÅLD" och dagens bästa fynd."""
    GROUP = "-1001"

    def setUp(self):
        self.cfg = make_cfg()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)

    def notifier(self, api, **kw):
        patcher = mock.patch.object(vb, "http_post_json", side_effect=api)
        patcher.start()
        self.addCleanup(patcher.stop)
        return vb.TelegramNotifier(TOKEN, self.GROUP, legit_button=True, store=self.store, **kw)

    def test_trials_are_reminded_and_removed_when_they_run_out(self):
        self.cfg = make_cfg(trial_days=False)                                   # även när provveckan är avstängd
        api = FakeBotApi()
        tg = self.notifier(api)
        self.store.set_membership(7, self.GROUP, "provvecka", 7)
        self.store.set_membership(8, self.GROUP, "medlem")
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [tg])
        now = vb.time.time()
        self.assertEqual(bot.check_trials(now + 5 * 86400), [])                 # mer än ett dygn kvar
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.check_trials(now + 6.5 * 86400), ["påminnelse"])
        self.assertIn("slutar i morgon", api.made("sendMessage")[-1]["text"])
        self.assertEqual(bot.check_trials(now + 6.6 * 86400), [])               # bara en påminnelse
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.check_trials(now + 7.1 * 86400), ["provvecka slut"])
        self.assertEqual(api.made("banChatMember"), [{"chat_id": self.GROUP, "user_id": 7}])
        self.assertEqual(api.made("unbanChatMember")[0]["only_if_banned"], True)  # kan ansöka igen
        self.assertIn("Provveckan är slut", api.made("sendMessage")[-1]["text"])
        self.assertEqual(self.store.membership(7)[1], "slut")
        self.assertEqual(self.store.membership(8)[1], "medlem")                 # fullt medlemskap rörs inte
        self.store.set_membership(9, self.GROUP, "vinst", 30)                    # vunnet i giveawayen
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.check_trials(now + 31 * 86400), ["vinst slut"])
        self.assertIn("Ditt vunna medlemskap är slut", api.made("sendMessage")[-1]["text"])

    def test_restore_reposts_unsold_deals_silently_and_rewrites_info_pages(self):
        api = FakeBotApi()
        tg = self.notifier(api, fallback_chat="1")
        search = make_search(self.cfg, name="Moncler", tags=["Dunjacka"])
        now = int(vb.time.time())
        for item_id, status, hours_ago in ((41, None, 5), (42, "SÅLD", 4), (43, None, 100)):
            self.store.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)",
                                  (item_id, now, "Moncler", "Moncler", "Maya", 900, 950, 2000, 1000, "u"))
            self.store.record_sent(self.GROUP, item_id, item_id, "photo",
                                   "<b>🔥 Moncler – 900 kr (≈ +1 000 kr)</b>\nMoncler Maya &amp; mössa\n💰 900 kr",
                                   f"{BASE}/items/{item_id}")
            self.store.db.execute("UPDATE sent SET ts = ?, status = ? WHERE item_id = ?",
                                  (now - hours_ago * 3600, status, item_id))
        self.store.set_setting(f"info:{self.GROUP}:👋 Välkommen", "77:abc")
        self.store.set_setting(f"topic:{self.GROUP}:Dunjackor", "510")
        bot = vb.Bot(self.cfg, [search], FakeClient(), self.store, [tg])
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.restore_messages(tg, pause=0), 1)              # bara den osålda, inom 48 timmar
        (post, owner) = api.made("sendMessage")
        self.assertEqual(post["text"], "<b>🔥 Moncler – 900 kr (≈ +1 000 kr)</b>\nMoncler Maya &amp; mössa\n💰 900 kr")
        self.assertTrue(post["disable_notification"])                            # tyst
        self.assertEqual(post["message_thread_id"], 510)                         # i rätt flik
        self.assertIn("♻️ Återställt", owner["text"])
        self.assertEqual(self.store.get_setting(f"info:{self.GROUP}:👋 Välkommen"), "")  # skrivs igen
        statuses = dict(self.store.db.execute("SELECT message_id, status FROM sent WHERE item_id = 41"))
        self.assertEqual(statuses[41], "RADERAD")                                # det gamla inlägget
        self.assertIsNone(statuses[100])                                         # det nya följs som vanligt
        self.assertFalse(tg.silent)

    def deal_msg(self, item_id=42, topic="Dunjackor"):
        return vb.Message("🔥 Moncler", ["Pris: 900 kr"], f"{BASE}/items/{item_id}-jacka", f"{BASE}/p.jpg",
                          item_id=item_id, topic=topic)

    # --- ämnen ---

    def test_topic_for_uses_search_tags(self):
        cfg = make_cfg(topics={"Dunjackor": ["Dunjacka"], "Jeans": ["Jeans", "Bootcut"]})
        self.assertEqual(vb.topic_for(["Herr", "dunjacka"], cfg), "Dunjackor")
        self.assertEqual(vb.topic_for(["Bootcut"], cfg), "Jeans")
        self.assertIsNone(vb.topic_for(["Skor"], cfg))

    def test_shipped_config_puts_every_search_in_a_topic(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        self.assertEqual([s.name for s in searches if not vb.topic_for(s.tags, cfg)], [])

    def test_deals_go_to_their_topic_which_is_created_once(self):
        api = FakeBotApi()
        tg = self.notifier(api)
        tg.send(self.deal_msg(1))
        tg.send(self.deal_msg(2))
        tg.send(self.deal_msg(3, topic="Jeans"))
        self.assertEqual([p["name"] for p in api.made("createForumTopic")], ["Dunjackor", "Jeans"])
        self.assertEqual([p["message_thread_id"] for p in api.made("sendPhoto")], [500, 500, 501])
        self.assertEqual(len(api.made("getChat")), 1)
        # Nästa körning (ny notifierare) minns ämnena.
        api2 = FakeBotApi()
        self.notifier(api2).send(self.deal_msg(4))
        self.assertEqual((api2.made("createForumTopic"), api2.made("sendPhoto")[0]["message_thread_id"]), ([], 500))

    def test_topics_are_created_at_start_of_run(self):
        api = FakeBotApi()
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [self.notifier(api)])
        bot.run_cycle()
        bot.run_cycle()
        self.assertEqual([p["name"] for p in api.made("createForumTopic")],
                         ["👋 Välkommen", "📖 Start här", "🤖 Kommandon", "💬 Snack", "📊 Statistik", "💰 Prischeck", "📈 Resell Guide", "🏆 Vinster", "Dunjackor", "Jackor", "Jeans",
                          "Tröjor & skjortor", "Byxor & shorts", "⭐ Dagens bästa"])
        self.assertEqual(len(api.made("getChat")), 2)            # en gång per varv
        self.assertEqual(api.made("sendPhoto"), [])
        self.assertEqual([p["message_thread_id"] for p in api.made("sendMessage")], [500, 501, 502, 503, 504, 505, 506, 507])  # en gång
        self.assertEqual([p["message_thread_id"] for p in api.made("closeForumTopic")], [500, 501, 502, 504, 506])  # Snack, Prischeck och Vinster är öppna

    def test_topics_get_real_icons_once(self):
        api = FakeBotApi()
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [self.notifier(api)])
        for _ in range(3):
            bot.run_cycle()
        edits = {p["name"]: p["icon_custom_emoji_id"] for p in api.made("editForumTopic")}
        self.assertEqual(len(api.made("editForumTopic")), len(edits))              # en gång per flik
        self.assertEqual((edits["Prischeck"], edits["Start här"], edits["Jeans"]), ("id5", "id1", "id9"))  # utan emojin i namnet
        self.assertEqual(edits["Statistik"], "id4")                                # 📊 finns inte – då 📈
        self.assertNotIn("Dagens bästa", edits)                                    # ingen passande ikon: fliken lämnas
        self.assertEqual(self.store.get_setting(f"topic:{self.GROUP}:💰 Prischeck"), "505")  # boten hittar fliken ändå

    def test_info_topics_have_buttons_that_open_the_bot(self):
        api = FakeBotApi()
        self.store.set_setting("bot:username", "fyndbot")
        vb.Bot(self.cfg, [], FakeClient(), self.store, [self.notifier(api)]).run_cycle()
        post = next(p for p in api.made("sendMessage") if "Styr boten med knappar" in p["text"])
        links = [b["url"] for row in post["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(links[0], "https://t.me/fyndbot?start=bevaka")
        self.assertEqual(len(links), 8)
        self.assertLessEqual(len(post["text"]), 4096)

    def test_info_topics_are_written_once_pinned_locked_and_updated(self):
        api = FakeBotApi()
        tg = self.notifier(api)
        tg.prepare_topics(["👋 Välkommen"])
        tg.post_info({"👋 Välkommen": "<b>Hej</b>"})
        (post,) = api.made("sendMessage")
        self.assertEqual((post["text"], post["message_thread_id"]), ("<b>Hej</b>", 500))
        self.assertEqual(len(api.made("pinChatMessage")), 1)
        self.assertEqual(api.made("closeForumTopic"), [{"chat_id": self.GROUP, "message_thread_id": 500}])
        tg.post_info({"👋 Välkommen": "<b>Hej</b>"})
        self.assertEqual(len(api.made("sendMessage")), 1)          # oförändrad – skickas inte igen
        tg.post_info({"👋 Välkommen": "<b>Hej igen</b>"})
        (edit,) = api.made("editMessageText")
        self.assertEqual((edit["message_id"], edit["text"]), (100, "<b>Hej igen</b>"))

    def test_guide_lists_the_shipped_brands(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        text = vb.guide_text(searches, cfg)
        self.assertLess(len(text), 4096)
        self.assertIn("Moncler ⚡", text)
        self.assertIn("Stone Island ⚡", text)
        self.assertIn("Abercrombie &amp; Fitch", text)
        self.assertIn("<b>Skor:</b> Jordan 4, Lanvin, Maison Margiela, Nike Shox, Timberland, UGG, Valentino", text)  # modellsökningar visas med modellen
        self.assertIn("Nike Shox", text)
        self.assertNotIn("Maison Martin Margiela", text)         # alias visas inte för sig
        self.assertNotIn("Burberrys", text)
        self.assertNotIn("Byxor", text)

    def test_topics_no_longer_in_the_config_are_removed(self):
        self.store.set_setting(f"topic:{self.GROUP}:Byxor & shorts", "77")
        self.store.set_setting(f"topic:{self.GROUP}:Jeans", "78")
        api = FakeBotApi()
        tg = self.notifier(api)
        tg.prepare_topics(["Jeans"])
        self.assertEqual(api.made("deleteForumTopic"), [{"chat_id": self.GROUP, "message_thread_id": 77}])
        self.assertEqual(self.store.get_setting(f"topic:{self.GROUP}:Byxor & shorts"), "")
        tg.new_run()
        tg.prepare_topics(["Jeans"])
        self.assertEqual(len(api.made("deleteForumTopic")), 1)    # bara en gång

    def test_old_topic_is_closed_when_the_bot_may_not_delete_it(self):
        self.store.set_setting(f"topic:{self.GROUP}:Byxor & shorts", "77")
        api = FakeBotApi()
        real_call = api.__call__

        def no_delete_right(url, payload, timeout=20):
            if url.endswith("/deleteForumTopic"):
                api.calls.append(("deleteForumTopic", payload))
                raise vb.NotifyError(400, json.dumps({"description": "Bad Request: not enough rights to delete the topic"}))
            return real_call(url, payload, timeout)

        with self.assertLogs("vinted-bot", "WARNING") as logs:
            self.notifier(no_delete_right).prepare_topics([])
        self.assertEqual(len(api.made("closeForumTopic")), 1)
        self.assertIn("Ta bort det i Telegram", logs.output[0])
        self.assertEqual(self.store.get_setting(f"topic:{self.GROUP}:Byxor & shorts"), "")

    def test_group_without_topics_gets_plain_messages(self):
        api = FakeBotApi(forum=False)
        self.notifier(api).send(self.deal_msg())
        self.assertNotIn("message_thread_id", api.made("sendPhoto")[0])
        self.assertEqual(api.made("createForumTopic"), [])

    def test_missing_topic_right_warns_once_and_still_sends(self):
        api = FakeBotApi(topic_error="Bad Request: not enough rights to create a topic")
        tg = self.notifier(api)
        with self.assertLogs("vinted-bot", "WARNING") as logs:
            tg.send(self.deal_msg(1))
            tg.send(self.deal_msg(2, topic="Jeans"))
        self.assertEqual(len(api.made("sendPhoto")), 2)
        self.assertEqual(len(api.made("createForumTopic")), 2)  # ett försök per ämne och varv
        self.assertEqual(sum("Hantera ämnen" in line for line in logs.output), 1)

    def test_deleted_topic_and_rejected_photo_create_only_one_new_topic(self):
        self.store.set_setting(f"topic:{self.GROUP}:Dunjackor", "77")
        api = FakeBotApi(lost_thread=True)
        real_call = api.__call__

        def photo_rejected(url, payload, timeout=20):
            if url.endswith("/sendPhoto") and payload.get("message_thread_id") == 500:
                api.calls.append(("sendPhoto", payload))
                raise vb.NotifyError(400, json.dumps({"description": "Bad Request: wrong file identifier"}))
            return real_call(url, payload, timeout)

        self.notifier(photo_rejected).send(self.deal_msg())
        self.assertEqual(len(api.made("createForumTopic")), 1)
        self.assertEqual(api.made("sendMessage")[0]["message_thread_id"], 500)

    def test_temporary_telegram_trouble_does_not_turn_topics_off(self):
        api = FakeBotApi()
        real_call = api.__call__
        failures = {"getChat": 1, "createForumTopic": 1}

        def flaky(url, payload, timeout=20):
            method = url.rsplit("/", 1)[1]
            if failures.get(method):
                failures[method] -= 1
                api.calls.append((method, payload))
                raise OSError("timed out")
            return real_call(url, payload, timeout)

        tg = self.notifier(flaky)
        clock = [1000.0]
        with mock.patch.object(vb.time, "monotonic", side_effect=lambda: clock[0]):
            for item_id in (1, 2, 3, 4):
                tg.send(self.deal_msg(item_id))
                clock[0] += 61 if item_id == 2 else 1       # efter en minut frågar boten igen
        self.assertEqual([p.get("message_thread_id") for p in api.made("sendPhoto")], [None, None, None, 500])
        self.assertEqual(len(api.made("getChat")), 2)

    def test_telegram_down_costs_one_question_per_minute(self):
        calls = []

        def down(url, payload, timeout=20):
            calls.append(url.rsplit("/", 1)[1])
            raise http.client.IncompleteRead(b"")

        tg = self.notifier(down)
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [tg])
        bot.run_cycle()                                         # ämnena: ett försök, sedan vidare
        self.assertEqual(calls, ["getChat"])
        with self.assertRaises(http.client.IncompleteRead):
            tg.send(self.deal_msg())                            # skickas utan ämne – frågar inte igen
        self.assertEqual(calls, ["getChat", "sendPhoto"])

    def test_unexpected_error_while_preparing_topics_does_not_stop_the_run(self):
        notifier = self.notifier(FakeBotApi())
        bot = vb.Bot(self.cfg, [make_search(self.cfg)], FakeClient(), self.store, [notifier])
        with mock.patch.object(notifier, "prepare_topics", side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs("vinted-bot", "WARNING"):
            self.assertEqual(bot.run_cycle(), 0)
        self.assertEqual(bot.client.calls, [1])                 # sökningen kördes ändå

    def test_missing_right_for_one_topic_keeps_the_others(self):
        self.store.set_setting(f"topic:{self.GROUP}:Dunjackor", "77")
        api = FakeBotApi(topic_error="Bad Request: not enough rights to create a topic")
        tg = self.notifier(api)
        with self.assertLogs("vinted-bot", "WARNING"):
            tg.send(self.deal_msg(1, topic="Jeans"))
        tg.send(self.deal_msg(2))
        tg.send(self.deal_msg(3, topic="Jeans"))
        self.assertEqual([p.get("message_thread_id") for p in api.made("sendPhoto")], [None, 77, None])
        self.assertEqual(len(api.made("createForumTopic")), 1)  # försöker inte igen samma varv
        tg.new_run()                                                # men nästa varv
        tg.send(self.deal_msg(4, topic="Jeans"))
        self.assertEqual(len(api.made("createForumTopic")), 2)

    def test_deleted_topic_is_created_again(self):
        self.store.set_setting(f"topic:{self.GROUP}:Dunjackor", "77")
        api = FakeBotApi(lost_thread=True)
        self.notifier(api).send(self.deal_msg())
        self.assertEqual([p.get("message_thread_id") for p in api.made("sendPhoto")], [77, 500])
        self.assertEqual(self.store.get_setting(f"topic:{self.GROUP}:Dunjackor"), "500")

    # --- knapparna ---

    def test_group_deal_has_claim_button_private_chat_not(self):
        api = FakeBotApi()
        self.notifier(api).send(self.deal_msg())
        keyboard = api.made("sendPhoto")[0]["reply_markup"]["inline_keyboard"]
        self.assertEqual([b.get("callback_data") for row in keyboard for b in row], [None, "legit:42", "claim:42", "sell:42"])
        api2 = FakeBotApi()
        patcher = mock.patch.object(vb, "http_post_json", side_effect=api2)
        patcher.start()
        self.addCleanup(patcher.stop)
        vb.TelegramNotifier(TOKEN, "555", legit_button=True, store=self.store).send(self.deal_msg())
        keyboard = api2.made("sendPhoto")[0]["reply_markup"]["inline_keyboard"]
        self.assertNotIn("claim:42", [b.get("callback_data") for row in keyboard for b in row])

    def claim_query(self, update_id, user_id, name, keyboard):
        return {"update_id": update_id, "callback_query": {
            "id": f"q{update_id}", "from": {"id": user_id, "first_name": name}, "data": "claim:42",
            "message": {"message_id": 9, "chat": {"id": int(self.GROUP), "type": "supergroup"},
                        "reply_markup": {"inline_keyboard": keyboard}}}}

    def test_claim_button_first_click_wins_and_can_be_released(self):
        telegram = LegitTelegram()
        sent = []
        patcher = mock.patch.object(vb, "http_post_json",
                                    side_effect=lambda url, payload, timeout=20: sent.append((url, payload)))
        patcher.start()
        self.addCleanup(patcher.stop)
        listener = vb.LegitListener(TOKEN, self.db, self.cfg, [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                    api=telegram, client=FakeListingClient(listing_page(42424242)))
        keyboard = [[{"text": "Öppna på Vinted", "url": f"{BASE}/items/42"},
                     {"text": "🔍 Legitcheck", "callback_data": "legit:42"}],
                    [{"text": "🙋 Jag tar den", "callback_data": "claim:42"}]]

        def click(update_id, user_id, name):
            telegram.updates = [[self.claim_query(update_id, user_id, name, keyboard)]]
            listener.poll(self.store)
            return telegram.calls[-1][2]["text"]

        self.assertIn("Den är din", click(1, 7, "Emil"))
        url, payload = sent[-1]
        self.assertTrue(url.endswith("/editMessageReplyMarkup"))
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][1][0],
                         {"text": "🙋 Emil tar den", "callback_data": "claim:42"})
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][0], keyboard[0])
        self.assertEqual(click(2, 8, "Kalle"), "Emil har redan tagit den.")
        self.assertEqual(len(sent), 1)                         # knappen ändras inte
        self.assertEqual(click(3, 7, "Emil"), "Du släppte den.")
        self.assertEqual(sent[-1][1]["reply_markup"]["inline_keyboard"][1][0]["text"], "🙋 Jag tar den")
        self.assertIn("Den är din", click(4, 8, "Kalle"))

    def brand_bot(self, api, **cfg):
        cfg = make_cfg(brand_topics=True, quiet_hours=False, topics={"Jeans": ["Jeans"]}, **cfg)
        search = make_search(cfg, tags=["Jeans"], brands={"Nudie": 400}, resale=300)
        return vb.Bot(cfg, [search], FakeClient(), self.store, [self.notifier(api)]), search

    def test_deal_is_copied_silently_to_its_brand_topic(self):
        api = FakeBotApi()
        bot, search = self.brand_bot(api)
        self.assertEqual(bot.topic_names()[-1], "Nudie Jeans")              # "Nudie" visas som Nudie Jeans
        with mock.patch.object(vb, "QUIET", True):
            bot.notify(vb.Deal(item(id=42), search.name, resale=400, cost=200, profit=200, roi=1.0), "Jeans")
            bot.notify(vb.Deal(item(id=43, brand="Lee"), search.name, resale=300, cost=150, profit=150, roi=1.0), "Jeans")
        sent = api.made("sendMessage")
        self.assertEqual([(p["message_thread_id"], p.get("disable_notification")) for p in sent],
                         [(500, None), (501, True), (500, None)])          # Lee ("övriga märken") får ingen flik
        self.assertEqual([p["name"] for p in api.made("createForumTopic")], ["Jeans", "Nudie Jeans"])
        rows = self.store.db.execute("SELECT message_id FROM sent WHERE item_id = 42 ORDER BY message_id").fetchall()
        self.assertEqual(rows, [(100,), (101,)])                         # båda markeras som sålda senare

    def test_at_most_ten_new_topics_per_run(self):
        api = FakeBotApi()
        tg = self.notifier(api)
        names = [f"Märke {n}" for n in range(25)]
        tg.prepare_topics(names)
        self.assertEqual(len(api.made("createForumTopic")), 10)
        tg.new_run()
        tg.prepare_topics(names)
        tg.new_run()
        tg.prepare_topics(names)
        self.assertEqual([p["name"] for p in api.made("createForumTopic")], names)   # alla, i ordning, på tre varv

    def test_cheap_items_with_little_profit_never_reach_the_group(self):
        api = FakeBotApi()
        cfg = make_cfg(quiet_hours=False, topics={"Jeans": ["Jeans"]}, min_roi_percent=25, brand_topics=True)
        self.store.set_setting(f"topic:{self.GROUP}:🛍️ Eget bruk", "77")
        search = make_search(cfg, tags=["Jeans"], brands={"Nudie": 400}, min_profit=250, max_price=300)
        bot = vb.Bot(cfg, [search], FakeClient(), self.store, [self.notifier(api)])
        cheap = item(id=50, price=200, total=218)                  # 50 % under 400 kr, men bara ~133 kr vinst
        self.assertIsNone(vb.evaluate(cheap, search, cfg)[0])
        self.assertFalse(bot.maybe_bargain(cheap, search))
        self.assertEqual(api.made("sendMessage") + api.made("sendPhoto"), [])
        bot.run_cycle()                                            # fliken tas bort, en gång, och kommer inte tillbaka
        bot.run_cycle()
        self.assertEqual([p["message_thread_id"] for p in api.made("deleteForumTopic")], [77])
        self.assertNotIn("🛍️ Eget bruk", [p["name"] for p in api.made("createForumTopic")])
        self.assertNotIn("Eget bruk", json.dumps(bot.info_pages(), ensure_ascii=False))

    def test_no_brand_copy_without_topics(self):
        api = FakeBotApi(forum=False)
        bot, search = self.brand_bot(api)
        with mock.patch.object(vb, "QUIET", True):
            bot.notify(vb.Deal(item(id=42), search.name, resale=400, cost=200, profit=200, roi=1.0), "Jeans")
        self.assertEqual(len(api.made("sendMessage")), 1)                # inte en gång till i General

    def test_brand_topics_from_the_shipped_config(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        names = vb.brand_topics(searches, cfg)
        for name in ("Moncler", "Nudie Jeans", "Burberry", "Maison Margiela", "Nike"):
            self.assertEqual(names.count(name), 1, name)
        for alias in ("Burberrys", "Maison Martin Margiela", "övriga märken", "MM6", "Rick Owens", "Asics"):
            self.assertNotIn(alias, names)
        self.assertEqual(vb.brand_topics(searches, {**cfg, "brand_topics": False}), [])
        self.assertEqual(names.count("Selvedge-denim"), 1)                 # sällsynta märken delar flik
        self.assertNotIn("Momotaro", names)
        selvedge = next(s for s in searches if s.name == "Selvedge jeans")
        self.assertEqual(vb.deal_brand(selvedge, "Momotaro", cfg), "Selvedge-denim")
        self.assertEqual(vb.deal_brand(selvedge, "Levi's", cfg), "Levi's")
        self.assertEqual(vb.discord_brand_channel("C.P. Company"), "cp-company")
        self.assertEqual(vb.discord_brand_channel("Arc'teryx"), "arcteryx")
        self.assertEqual(vb.discord_brand_channel("Abercrombie & Fitch"), "abercrombie-fitch")

    def test_claim_updates_the_copy_in_the_brand_topic_too(self):
        self.store.record_sent(self.GROUP, 9, 42, "photo", "x", "u")
        self.store.record_sent(self.GROUP, 10, 42, "photo", "x", "u")       # samma fynd i märkesfliken
        self.store.record_sent(self.GROUP, 11, 43, "photo", "x", "u")       # ett annat fynd
        telegram = LegitTelegram()
        sent = []
        patcher = mock.patch.object(vb, "http_post_json",
                                    side_effect=lambda url, payload, timeout=20: sent.append((url, payload)))
        patcher.start()
        self.addCleanup(patcher.stop)
        listener = vb.LegitListener(TOKEN, self.db, self.cfg, [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                    api=telegram, client=FakeListingClient(listing_page(42424242)))
        keyboard = [[{"text": "🙋 Jag tar den", "callback_data": "claim:42"}]]
        telegram.updates = [[self.claim_query(1, 7, "Emil", keyboard)]]
        listener.poll(self.store)
        edits = [p for url, p in sent if url.endswith("/editMessageReplyMarkup")]
        self.assertEqual([p["message_id"] for p in edits], [9, 10])
        self.assertEqual({p["reply_markup"]["inline_keyboard"][0][0]["text"] for p in edits}, {"🙋 Emil tar den"})
        query = self.claim_query(2, 8, "Kalle", keyboard)
        query["callback_query"]["message"]["message_id"] = 10              # kopian i märkesfliken
        telegram.updates = [[query]]
        listener.poll(self.store)
        self.assertEqual(telegram.calls[-1][2]["text"], "Emil har redan tagit den.")
        # Tagna innan märkesflikarna fanns (sparade per inlägg) gäller fortfarande
        self.store.set_setting(f"claim:{self.GROUP}:11", json.dumps({"id": 7, "name": "Emil"}))
        old = self.claim_query(3, 8, "Kalle", [[{"text": "🙋 Jag tar den", "callback_data": "claim:43"}]])
        old["callback_query"]["data"] = "claim:43"
        old["callback_query"]["message"]["message_id"] = 11
        telegram.updates = [[old]]
        listener.poll(self.store)
        self.assertEqual(telegram.calls[-1][2]["text"], "Emil har redan tagit den.")

    def test_claim_in_other_chat_is_ignored(self):
        telegram = LegitTelegram()
        with mock.patch.object(vb, "http_post_json") as post:
            listener = vb.LegitListener(TOKEN, self.db, self.cfg, [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                        api=telegram, client=FakeListingClient(listing_page(42424242)))
            query = self.claim_query(1, 7, "Emil", [])
            query["callback_query"]["message"]["chat"]["id"] = -999
            telegram.updates = [[query]]
            listener.poll(self.store)
        post.assert_not_called()

    def test_legit_reply_lands_in_same_topic(self):
        telegram = LegitTelegram()
        sent = []
        with mock.patch.object(vb, "http_post_json", side_effect=lambda url, payload, timeout=20: sent.append(payload)):
            listener = vb.LegitListener(TOKEN, self.db, self.cfg, legit_searches(self.cfg), LEGIT_TIPS,
                                        fixed_chat=self.GROUP, api=telegram, client=FakeListingClient(listing_page()))
            msg = tg_msg(5, int(self.GROUP), "/legit 42424242", 7, 100, chat_type="supergroup")
            msg["message"].update(message_thread_id=500, is_topic_message=True)
            telegram.updates = [[msg]]
            listener.poll(self.store)
        self.assertEqual(sent[-1]["message_thread_id"], 500)

    # --- sålda fynd ---

    def sold_bot(self, client):
        return vb.Bot(self.cfg, [], client, self.store, [self.notifier(self.api)])

    def sent_ago(self, seconds, item_id=42, message_id=9):
        self.store.record_sent(self.GROUP, message_id, item_id, "photo", "<b>🔥 Moncler</b>\nPris: 900 kr",
                               f"{BASE}/items/{item_id}")
        self.store.db.execute("UPDATE sent SET ts = ts - ? WHERE message_id = ?", (seconds, message_id))

    def test_sold_listing_parsed(self):
        self.assertTrue(vb.parse_listing(sold_page(), BASE, 42).sold)
        self.assertFalse(vb.parse_listing(listing_page(), BASE, 42).sold)
        lines = vb.legit_check(vb.parse_listing(sold_page(), BASE, 42), [], LEGIT_TIPS).lines
        self.assertIn("❌ Annonsen är redan såld.", lines)

    def test_sold_deal_is_marked_in_the_group(self):
        self.api = FakeBotApi()
        self.sent_ago(110 * 60)
        client = FakeListingClient(sold_page())
        self.assertEqual(self.sold_bot(client).check_sold(), 1)
        (edit,) = self.api.made("editMessageCaption")
        self.assertEqual((edit["chat_id"], edit["message_id"]), (self.GROUP, 9))
        self.assertTrue(edit["caption"].startswith("❌ <b>SÅLD inom 2 tim</b>\n<b>🔥 Moncler</b>"), edit["caption"])
        self.assertEqual(self.store.db.execute("SELECT sold_after FROM sent").fetchone()[0] // 60, 110)
        self.assertEqual(edit["reply_markup"]["inline_keyboard"], [[{"text": "Öppna på Vinted", "url": f"{BASE}/items/42"}]])
        self.assertEqual(self.store.due_sold_checks(10), [])   # kollas inte igen
        self.assertEqual(self.store.top_deals(0), [])

    def test_sold_deal_is_teased_in_discord(self):
        self.api = FakeBotApi()
        self.store.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)",
                              (42, int(time.time()), "Moncler", "Moncler", "Moncler Maya dunjacka", 900, 1000, 2200, 1100,
                               f"{BASE}/items/42"))
        self.store.set_setting(f"join:link:{self.GROUP}", "https://t.me/+ansok")
        self.sent_ago(12 * 60)
        posts = []
        with mock.patch.dict(os.environ, {"DISCORD_TEASER_WEBHOOK": "https://discord.test/hook"}), \
                mock.patch.object(vb.DiscordNotifier, "send", lambda notifier, msg: posts.append((notifier.webhook, msg))):
            self.assertEqual(self.sold_bot(FakeListingClient(sold_page())).check_sold(), 1)
        ((hook, msg),) = posts
        self.assertEqual((hook, msg.title, msg.url), ("https://discord.test/hook", "❌ SÅLD inom 15 min – Moncler",
                                                       "https://t.me/+ansok"))
        self.assertIn("Möjlig vinst: ≈ +1 100 kr", msg.lines)
        self.assertIn("👉 Få fynden direkt: https://t.me/+ansok", msg.lines)
        bot = self.sold_bot(FakeListingClient(sold_page()))
        self.assertFalse(bot.teaser(42, time.time() - 2 * 86400, self.GROUP))      # sålt efter mer än ett dygn
        self.assertFalse(bot.teaser(42, time.time(), self.GROUP))                  # ingen webhook satt

    def test_unsold_deal_is_checked_after_10_and_30_min_then_1_3_6_and_24_hours(self):
        self.api = FakeBotApi()
        self.sent_ago(5 * 60)
        client = FakeListingClient(listing_page())
        bot = self.sold_bot(client)
        self.assertEqual(bot.check_sold(), 0)
        self.assertEqual(client.calls, [])                    # för tidigt
        for minutes, expected_calls in ((10, 1), (20, 1), (30, 2), (60, 3), (180, 4), (360, 5), (1440, 6), (2880, 6)):
            self.store.db.execute("UPDATE sent SET ts = ?", (int(vb.time.time()) - minutes * 60 - 1,))
            bot.check_sold()
            self.assertEqual(len(client.calls), expected_calls, minutes)
        self.assertEqual(self.api.made("editMessageCaption"), [])

    def test_removed_listing_is_marked_removed(self):
        self.api = FakeBotApi()
        self.sent_ago(7 * 3600)
        self.sold_bot(FakeListingClient(None)).check_sold()
        self.assertTrue(self.api.made("editMessageCaption")[0]["caption"].startswith("❌ <b>BORTTAGEN</b>"))

    def test_vinted_trouble_does_not_count_as_a_check(self):
        self.api = FakeBotApi()
        self.sent_ago(2 * 3600)
        bot = self.sold_bot(FakeListingClient(error=vb.FetchError("HTTP 500")))
        self.assertEqual(bot.check_sold(), 0)
        self.assertEqual(len(self.store.due_sold_checks(10)), 1)
        with self.assertRaises(vb.Blocked):
            self.sold_bot(FakeListingClient(error=vb.Blocked("HTTP 429"))).check_sold()

    def test_failed_edit_is_tried_again_next_run(self):
        self.api = FakeBotApi()
        real_call = self.api.__call__
        failures = [vb.NotifyError(429, json.dumps({"description": "Too Many Requests: retry after 30"}))]

        def busy(url, payload, timeout=20):
            if url.endswith("/editMessageCaption") and failures:
                self.api.calls.append(("editMessageCaption", payload))
                raise failures.pop()
            return real_call(url, payload, timeout)

        self.sent_ago(2 * 3600)
        bot = vb.Bot(self.cfg, [], FakeListingClient(sold_page()), self.store, [self.notifier(busy)])
        with self.assertLogs("vinted-bot", "WARNING"):
            self.assertEqual(bot.check_sold(), 0)
        self.assertEqual(len(self.store.due_sold_checks(10)), 1)   # inte klar – nytt försök
        self.assertEqual(bot.check_sold(), 1)
        self.assertEqual(len(self.api.made("editMessageCaption")), 2)
        self.assertEqual(self.store.due_sold_checks(10), [])

    def test_strange_listing_page_does_not_block_the_other_checks(self):
        self.api = FakeBotApi()
        self.sent_ago(3 * 3600, item_id=111, message_id=1)
        self.sent_ago(2 * 3600, item_id=222, message_id=2)
        client = FakeListingClient(sold_page(222))
        bot = self.sold_bot(client)
        real_parse = vb.parse_listing

        def parse(body, base, item_id):
            if item_id == 111:
                raise KeyError(0)
            return real_parse(body, base, item_id)

        with mock.patch.object(vb, "parse_listing", side_effect=parse), self.assertLogs("vinted-bot", "WARNING"):
            self.assertEqual(bot.check_sold(), 1)
        self.assertEqual(client.calls, [222, 111])             # nyaste först
        self.assertEqual(self.api.made("editMessageCaption")[0]["message_id"], 2)

    def test_deals_are_recorded_for_sold_check(self):
        api = FakeBotApi()
        self.notifier(api).send(self.deal_msg())
        (row,) = self.store.db.execute("SELECT chat_id, message_id, item_id, kind FROM sent").fetchall()
        self.assertEqual(row, (self.GROUP, 100, 42, "photo"))

    def test_prune_forgets_old_claims(self):
        self.sent_ago(50 * 86400, message_id=1)
        self.sent_ago(3600, message_id=2)
        for message_id in (1, 2, 3):
            self.store.set_setting(f"claim:{self.GROUP}:{message_id}", "{}")
        self.store.set_setting(f"topic:{self.GROUP}:Jeans", "500")
        self.store.prune()
        keys = sorted(k for (k,) in self.store.db.execute("SELECT key FROM settings"))
        self.assertEqual(keys, [f"claim:{self.GROUP}:2", f"topic:{self.GROUP}:Jeans"])

    # --- dagens bästa fynd ---

    def log_deal(self, item_id, profit, brand="Moncler"):
        it = item(id=item_id, brand=brand, title=f"{brand} jacka", price=900, total=950, url=f"{BASE}/items/{item_id}")
        self.store.log_deal(vb.Deal(it, "Dunjackor", resale=900 + profit, cost=950, profit=profit, roi=50))

    def test_daily_summary_after_eight_once_a_day(self):
        notifier = FakeNotifier()
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [notifier])
        for item_id, profit in ((1, 300), (2, 900), (3, 500), (4, 100), (5, 700), (6, 200), (2, 950)):
            self.log_deal(item_id, profit)
        self.store.record_sent(self.GROUP, 1, 5, "photo", "x", "u")
        self.store.sold_checked(5, "SÅLD")                    # sålda räknas inte
        evening = datetime(2026, 10, 22, 20, 5, tzinfo=vb.STOCKHOLM)
        self.store.db.execute("UPDATE deals SET ts = ?", (int(evening.timestamp()) - 3600,))
        self.assertFalse(bot.daily_summary(evening.replace(hour=19)))
        self.assertTrue(bot.daily_summary(evening))
        self.assertFalse(bot.daily_summary(evening.replace(hour=23)))
        (msg,) = notifier.sent
        self.assertEqual(msg.title, "⭐ Dagens 5 bästa fynd")
        self.assertEqual(msg.topic, "⭐ Dagens bästa")
        self.assertEqual([row[0]["url"] for row in msg.buttons], [f"{BASE}/items/{i}" for i in (2, 3, 1, 6, 4)])
        self.assertIn("+950 kr", msg.lines[0])
        self.assertTrue(bot.daily_summary(evening + vb.timedelta(days=1)) is False)  # inga nya fynd

    def test_daily_summary_is_sent_even_when_vinted_blocks(self):
        isolate_notify_env(self)
        summaries = []
        with mock.patch.object(vb.Bot, "run_cycle", side_effect=vb.Blocked("HTTP 429")), \
                mock.patch.object(vb.Bot, "try_daily_summary", lambda bot: summaries.append(1)), \
                self.assertLogs("vinted-bot", "WARNING"):
            vb.main(["--once", "--db", str(self.db)])
        self.assertEqual(summaries, [1])

    def test_daily_summary_can_be_turned_off(self):
        notifier = FakeNotifier()
        self.log_deal(1, 500)
        bot = vb.Bot(make_cfg(daily_summary_hour=None), [], FakeClient(), self.store, [notifier])
        self.assertFalse(bot.daily_summary(datetime(2026, 10, 22, 21, tzinfo=vb.STOCKHOLM)))
        self.assertEqual(notifier.sent, [])

    def test_shipped_config_skips_womens_and_kids_items(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        by_name = {s.name: s for s in searches}

        def verdict(search, title, brand, price):
            deal, why = vb.evaluate(item(title=title, brand=brand, price=price, total=price + 20), by_name[search], cfg)
            return "fynd" if deal else why

        for title in ("Moncler dunjacka dam", "Moncler Kids 14 år", "Moncler women jacket", "Moncler damjacka",
                      "Moncler dunjacka dam, inte herr", "Moncler jacka för barn", "Moncler dunjacka barn 140",
                      "Moncler kid jacket 10y", "Moncler dam inte för herr", "Women's Moncler, not suitable for men",
                      "Kurtka damska Moncler, nie męska", "Moncler Damen Daunenjacke, nicht Herren",
                      "Doudoune Moncler femme, pas homme", "Moncler dam men liten i storleken"):
            self.assertNotEqual(verdict("Moncler", title, "Moncler", 1000), "fynd", title)
        for title in ("Moncler Maya herr", "Moncler jacka Amsterdam", "Moncler damaged zip", "Moncler herr/dam",
                      "Moncler unisex dam", "Moncler veste homme femme", "Moncler men's women's",
                      "Moncler men/women", "Moncler jacket men & women", "Moncler men women size 3",
                      "Doudoune Moncler mixte femme", "Kurtka Moncler uniseks damska"):
            self.assertEqual(verdict("Moncler", title, "Moncler", 1000), "fynd", title)
        # "barn coat" och "kid mohair" är herrplagg, inte barnkläder – men "barn 140" är det.
        self.assertEqual(verdict("Ralph Lauren jackor", "Polo Ralph Lauren barn jacket", "Ralph Lauren", 150), "fynd")
        self.assertNotEqual(verdict("Ralph Lauren jackor", "Ralph Lauren barn jacket barn 140", "Ralph Lauren", 150), "fynd")
        self.assertEqual(verdict("Acne Studios tröjor", "Acne Studios kid mohair cardigan", "Acne Studios", 200), "fynd")


class InspectingClient(FakeClient):
    """Katalog + annonssida, som VintedClient."""
    base = BASE

    def __init__(self, page=None, error=None):
        super().__init__()
        self.page, self.error, self.listing_calls = page, error, []

    def fetch_listing_page(self, item_id):
        self.listing_calls.append(item_id)
        if self.error:
            raise self.error
        return self.page


class MembersTelegram(LegitTelegram):
    """Låtsas-Telegram som också svarar på getChatMember."""

    def __init__(self, members=(), **kw):
        super().__init__(**kw)
        self.members = set(members)

    def __call__(self, token, method, params=None, timeout=35):
        if method == "getChatMember":
            self.calls.append((token, method, params))
            return {"status": "member" if params["user_id"] in self.members else "left"}
        if method == "setMyCommands":
            return True
        return super().__call__(token, method, params, timeout)


class TopicIconTests(unittest.TestCase):
    def test_one_bad_topic_and_rate_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = vb.Store(Path(tmp) / "bot.db")
            tg = vb.TelegramNotifier(TOKEN, "-1001", store=store)
            tg._forum = True
            for i, name in enumerate("abcd"):
                store.set_setting(f"topic:-1001:{name}", str(i + 1))
            status, tried = {"2": 400, "3": 429}, []

            def post(url, payload, timeout=20):
                if url.endswith("Stickers"):
                    return {"ok": True, "result": [{"emoji": "🔥", "custom_emoji_id": "x"}]}
                thread = str(payload["message_thread_id"])
                tried.append(thread)
                if thread in status:
                    raise vb.NotifyError(status[thread], json.dumps({"description": "Bad Request: TOPIC_NOT_MODIFIED"}))
                return {"ok": True, "result": True}
            with mock.patch.object(vb, "http_post_json", side_effect=post):
                self.assertEqual(tg.set_icons(dict.fromkeys("abcd", "🔥")), 1)  # b hoppas över, vid c vill Telegram ha paus
                status.clear()
                self.assertEqual(tg.set_icons(dict.fromkeys("abcd", "🔥")), 2)  # resten i nästa körning
            store.db.close()
        self.assertEqual(tried, ["1", "2", "3", "3", "4"])


class PanelExportTests(unittest.TestCase):
    """Underlaget till ägarens kontrollpanel."""

    def test_panel(self):
        import export_stats
        with tempfile.TemporaryDirectory() as tmp:
            store, now = vb.Store(Path(tmp) / "bot.db"), int(time.time())
            for i, (ago, status) in enumerate([(100, None), (4000, "SÅLD"), (2 * 86400, "SÅLD"), (3 * 86400, None)]):
                store.db.execute("INSERT INTO deals VALUES (?, ?, 'Nudie Jeans', 'Nudie', 'Jeans', 100, 120, 400, 250, 'u')", (i, now - ago))
                store.db.execute("INSERT INTO sent (chat_id, message_id, item_id, ts, status, sold_after) VALUES ('-1', ?, ?, ?, ?, 60)",
                                 (i, i, now, status))
            store.db.execute("INSERT INTO join_requests VALUES (7, '-1', 'Kim', ?, 'väntar')", (now,))
            for key, value in {"discord:vipcount:name": "💎 VIP-medlemmar: 21", "health:job:Discord": "2", "health:job:annat": "0",
                               "dpay:user:9": json.dumps({"status": "väntar", "name": "Robin"})}.items():
                store.set_setting(key, value)
            store.db.commit()
            data = export_stats.panel(store.db, now)
            store.db.close()
        self.assertEqual((sum(data["timmar_48"]), data["timmar_48"][47], data["timmar_48"][46]), (2, 1, 1))
        self.assertEqual((data["vecka"]["fynd"], data["vecka"]["sålda_andel"]), (2, 0.5))
        self.assertEqual((data["vip"], data["ansökningar_väntar"], data["köp_väntar"], data["jobbfel"]), (21, 1, 1, {"Discord": 2}))
        self.assertEqual(data["betalningar"], [])  # ingen är insläppt än
        self.assertNotIn("Kim", str(data))      # inga namn på medlemmar i underlaget
        self.assertNotIn("Robin", str(data))


class PaymentExportTests(unittest.TestCase):
    def test_amounts(self):
        import export_stats
        with tempfile.TemporaryDirectory() as tmp:
            store = vb.Store(Path(tmp) / "bot.db")
            for user, status in ((1, "insläppt"), (2, "insläppt"), (3, "insläppt"), (4, "väntar"), (5, "insläppt")):
                store.db.execute("INSERT INTO join_requests VALUES (?, '-1', 'Kim', ?, ?)", (user, 1000 + user, status))
            for user, plan in ((1, "medlem"), (2, "medlem"), (3, "vinst")):
                store.db.execute("INSERT INTO memberships VALUES (?, '-1', ?, ?, NULL, 0)", (user, plan, 2000 + user))
            store.set_setting("join:discount:2", "VIP50-ABC")
            store.set_setting("dpay:user:9", json.dumps({"status": "godkänd", "name": "Robin", "since": 3000}))
            store.set_setting("dpay:user:8", json.dumps({"status": "gammal", "since": 3001}))
            store.db.commit()
            got = export_stats.payments(store.db)
            store.db.close()
        self.assertEqual([(p["tid"], p["via"], p["belopp"], p["typ"]) for p in got],
                         [(3000, "Discord", 150, ""), (2003, "Telegram", 0, "giveaway"), (2002, "Telegram", 75, ""),
                          (2001, "Telegram", 150, ""), (1005, "Telegram", None, "")])
        self.assertEqual(len({p["id"] for p in got}), 5)
        self.assertNotIn("Robin", str(got))


class ButtonMenuTests(unittest.TestCase):
    """Knapparna i den privata chatten: allt ska gå utan att skriva kommandon."""
    GROUP = "-1001"

    def setUp(self):
        self.cfg, self.searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        self.store.set_setting(vb.telegram_chat_key(TOKEN) + ":owner", "1")
        self.sent, self.n = [], 0

        def post(url, payload, timeout=20):
            self.sent.append((url.rsplit("/", 1)[1], payload))
            return {"ok": True, "result": {"message_id": 50}}
        patcher = mock.patch.object(vb, "http_post_json", side_effect=post)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.listener = vb.LegitListener(TOKEN, self.db, self.cfg, self.searches, {}, fixed_chat=self.GROUP,
                                         api=MembersTelegram((1, 7)), client=FakeListingClient(listing_page(42424242)))
        self.listener.username = "fyndbot"

    def say(self, text, user=7):
        self.n += 1
        self.sent.clear()
        self.listener.last_command.clear()                                         # spamskyddet testas för sig
        self.listener.handle(tg_msg(self.n, user, text, user, 100), self.store)
        return self.sent[-1][1] if self.sent else None

    def press(self, data, user=7, chat=None):
        self.sent.clear()
        self.listener.handle({"callback_query": {"id": "q", "from": {"id": user, "first_name": "Kim"}, "data": data,
                                                 "message": {"message_id": 50, "chat": {"id": chat or user, "type": "private"}}}}, self.store)
        return self.sent[-1][1] if self.sent else None

    @staticmethod
    def buttons(payload):
        return {b["text"]: b["callback_data"] for row in payload["reply_markup"]["inline_keyboard"] for b in row if "callback_data" in b}

    def test_new_watch_with_only_buttons(self):
        page = self.say("🔔 Ny bevakning")
        self.assertIn("Moncler", self.buttons(page))
        self.assertTrue(all(len(d.encode()) <= 64 for d in self.buttons(page).values()))  # Telegrams gräns
        self.assertNotIn("Superdry", self.buttons(page))
        page = self.press("b:p:2")
        self.assertEqual(self.sent[-1][0], "editMessageText")                      # samma meddelande byts
        page = self.press(self.buttons(page)["Superdry"])
        self.assertEqual([b for b in self.buttons(page) if b.startswith("W")], [])  # tröjor: inga midjemått
        self.press("b:s:m")
        page = self.press("b:s:l")
        self.assertIn("✅ L", self.buttons(page))
        self.press("b:s:m")                                                        # ångrar M
        page = self.press("b:s:klar")
        self.assertIn("Steg 3", page["text"])
        page = self.press("b:r:150")
        self.assertIn("📦 Allt", self.buttons(page))
        page = self.press("b:l:allt")
        self.assertIn("alla nya annonser som kostar högst 150 kr", page["text"])
        ((i, _, query, sizes),) = self.store.watches(7)
        self.assertEqual((query, sizes, self.store.watch_max_prices(7)[i], self.store.watch_modes()[i]), ("Superdry", ["l"], 150, "allt"))
        page = self.press("b:l:fynd")                                              # gammal knapp: börjar om, sparar inget nytt
        self.assertIn("Steg 1", page["text"])
        self.assertEqual(self.store.watch_modes()[i], "allt")

    def test_close_menu_and_open_it_again(self):
        self.assertEqual([b["text"] for b in self.say("/meny")["reply_markup"]["keyboard"][-1]], ["✖️ Stäng menyn"])
        page = self.say("✖️ Stäng menyn")
        self.assertEqual(page["reply_markup"], {"remove_keyboard": True})
        self.assertIn("/meny", page["text"])
        self.assertNotIn("reply_markup", self.say("/topplista"))                    # svaren tar inte tillbaka knapparna
        self.listener._menu_closed.clear()                                         # boten startar om var tionde minut
        self.assertNotIn("reply_markup", self.say("/topplista"))
        self.assertIn("keyboard", self.say("/topplista", user=1)["reply_markup"])   # gäller bara den som stängde
        self.assertIn("Moncler", self.buttons(self.say("🔔 Ny bevakning")))          # knappar i meddelanden finns kvar
        self.assertIn("keyboard", self.say("/meny")["reply_markup"])
        self.assertIn("keyboard", self.say("/topplista")["reply_markup"])
        owner = self.say("/meny", user=1)["reply_markup"]["keyboard"]
        self.assertIn("📥 Ansökningar", [b["text"] for b in owner[-2]])

    def test_other_brand_and_own_price_are_typed_without_commands(self):
        self.say("🔔 Ny bevakning")
        self.press("b:x")
        page = self.say("Carhartt")
        self.assertIn("W32", self.buttons(page))                                    # okänt märke: alla sorters storlekar
        self.press("b:s:klar")
        self.press("b:r:eget")
        self.assertIn("Skriv bara en siffra", self.say("billigt")["text"])
        page = self.say("650 kr")
        self.assertIn("max 650 kr", page["text"])
        self.press("b:l:fynd")
        self.assertEqual(list(self.store.watch_max_prices(7).values()), [650])
        self.press("b:x")
        self.assertIn("Steg 4", self.say("Nike Dunk 43 max 400")["text"])           # allt på en gång går också

    def test_every_brand_button_matches_the_group(self):
        for brand in self.listener.watch_brands():
            self.assertLessEqual(len(f"b:m:{brand}".encode()), 60)
            if brand not in ("Nike", "Jordan"):                                    # gruppen har bara Nike Shox och Jordan 4
                self.assertTrue(vb.covered_by_group(brand, self.searches), brand)

    def test_lists_have_delete_buttons(self):
        i = self.store.add_watch(7, "Moncler", ["l"], 900)
        page = self.say("📋 Mina bevakningar")
        self.assertEqual(self.buttons(page)["1. Byt till 📦"], f"watch:allt:{i}")
        self.press(f"watch:bort:{i}", user=1)                                       # någon annans
        self.assertEqual(len(self.store.watches(7)), 1)
        self.assertIn("Du har inga bevakningar", self.press(f"watch:bort:{i}")["text"])
        self.store.add_follow(7, 42, "Moncler Maya", 900)
        page = self.say("📌 Jag följer")
        self.assertIn("inga annonser", self.press(self.buttons(page)["🗑 Ta bort 1"])["text"])

    def test_price_link_and_sale_without_commands(self):
        self.assertIn("Vilket plagg?", self.say("💰 Prischeck")["text"])
        with mock.patch.object(self.listener, "price_check") as price:
            self.say("Moncler Maya")
            self.assertEqual(price.call_args[0][0], "Moncler Maya")
            page = self.say("Barbour Bedale")                                       # utan att trycka först
            self.press(self.buttons(page)["💰 Kolla priset"])
            self.assertEqual(price.call_args[0][0], "Barbour Bedale")
        page = self.say("https://www.vinted.se/items/42424242-jacka")
        self.assertEqual(self.buttons(page)["🔍 Legitcheck"], "legit:42424242")
        self.press(self.buttons(page)["👀 Följ"])
        self.assertEqual([f[0] for f in self.store.follows(7)], [42424242])
        self.say("💸 Sålt ett plagg")
        self.assertIn("+750 kr", self.say("1200 450")["text"])
        self.say("🔍 Legitcheck")
        self.assertIn("ingen Vinted-länk", self.say("hej")["text"])

    def test_deep_links_owner_and_strangers(self):
        self.assertIn("Steg 1", self.say("/start bevaka")["text"])
        self.assertIn("Vilket plagg?", self.say("/start pris")["text"])
        self.assertNotIn("Ansökningar", json.dumps(self.say("/meny")["reply_markup"], ensure_ascii=False))
        self.assertIn("Ansökningar", json.dumps(self.say("/meny", user=1)["reply_markup"], ensure_ascii=False))
        self.assertNotIn("Betalinfo", json.dumps(self.say("⚙️ Mer")["reply_markup"], ensure_ascii=False))
        self.assertIsNone(self.say("Moncler Maya", user=99))                        # främlingar: tyst som förut
        self.assertIn("Bara för medlemmar", self.say("🔔 Ny bevakning", user=99)["text"])
        self.assertIsNone(self.press("b:m:Moncler", user=99))
        self.assertIsNone(self.press("m:bevaka", user=7, chat=8))                   # någon annans chatt

    def test_menus_only_show_what_works_there(self):
        menus = {json.loads(m.get("scope", '{"type": "default"}'))["type"]: [c["command"] for c in json.loads(m["commands"])]
                 for m in vb.command_menus("1")}
        self.assertNotIn("bevaka", menus["all_group_chats"])
        self.assertIn("tiktok", menus["chat"])
        self.assertNotIn("tiktok", menus["all_private_chats"])
        for names in menus.values():
            self.assertTrue(all(re.fullmatch(r"[a-z0-9_]{1,32}", n) for n in names))


class BookkeepingTests(unittest.TestCase):
    """📒 Bokföring: köp, sålt, utgifter, vinst och marginal – privat per medlem."""
    GROUP, setUp, say, press = "-1001", ButtonMenuTests.setUp, ButtonMenuTests.say, ButtonMenuTests.press
    buttons = staticmethod(ButtonMenuTests.buttons)

    def books(self, user=7):
        return vb.Books(self.store.db, user)

    def deal(self, item_id=42, total=451, title="Maya jacka"):
        self.store.db.execute("INSERT INTO deals (item_id, ts, brand, title, price, total, resale) VALUES (?, 5, 'Moncler', ?, 420, ?, 1200)",
                              (item_id, title, total))
        self.store.db.commit()

    def test_amounts_and_dates(self):
        for text, want in {"Moncler väst 450": ("Moncler väst", 450), "Levi's 501 300 kr": ("Levi's 501", 300), "väst 1 200": ("väst", 1200),
                           "väst: 449,50 kr": ("väst", 449.5), "Dunk 42": ("Dunk", 42), "ingen siffra": ("ingen siffra", None),
                           "650": ("", 650), "Jeans 34/32": ("Jeans 34/32", None)}.items():
            self.assertEqual(bok.take_amount(text), want, text)
        now = datetime(2026, 12, 21, 15, tzinfo=vb.STOCKHOLM)
        day = lambda t: datetime.fromtimestamp(bok.take_date(t, now)[1], vb.STOCKHOLM).strftime("%Y-%m-%d")
        self.assertEqual([day(x) for x in ("a 1 3/12", "a 1 24/12", "a 1 2026-11-30", "a 1", "a 1 34/32")],
                         ["2026-12-03", "2025-12-24", "2026-11-30", "2026-12-21", "2026-12-21"])

    def test_buy_sell_and_the_numbers(self):
        self.assertIn("vinst och marginal", self.say("📒 Bokföring")["text"])
        self.press("k:kop")
        self.assertIn("saknar pris", self.say("Moncler väst")["text"])                 # frågan står kvar
        self.say("Moncler väst 400")
        page = self.say("💸 Sålt ett plagg")
        self.press(self.buttons(page)["Moncler väst · 400 kr"])
        self.assertIn("Skriv bara priset", self.say("massor")["text"])
        page = self.say("1000 kr")
        for part in ("Vinst: +600 kr", "Marginal: 60 %", "Avkastning: 150 %", ": +600 kr"):
            self.assertIn(part, page["text"])
        self.press("k:utgift")
        self.say("Påsar 100")
        self.press("k:kop")
        self.say("Nudie 200\nBarbour 300")
        page = self.press("k:hem")["text"]
        for part in ("Vinst: +500 kr", "Marginal: 50 %", "Avkastning: 125 %", "Utgifter 100 kr", "I lager nu: 2 plagg, 500 kr"):
            self.assertIn(part, page)
        self.assertEqual(self.store.leaderboard(0), [])                                # syns inte för andra
        self.assertEqual(self.books(1).rows(), [])

    def test_leaderboard_is_a_choice_and_follows_changes(self):
        self.say("💸 Sålt ett plagg")
        page = self.say("Moncler väst 1200 450")
        i = self.books().rows()[0]["id"]
        self.press(self.buttons(page)["🏆 Visa på topplistan"])
        self.assertEqual(self.store.leaderboard(0)[0][2:], (750, 1))
        self.press(f"k:ps:{i}")
        self.say("1000")
        self.assertEqual(self.store.leaderboard(0)[0][2:], (550, 1))
        self.press(f"k:av:{i}")
        self.assertEqual(self.store.leaderboard(0), [])
        self.press(f"k:top:{i}")
        self.press(f"k:o:{i}")                                                         # inte såld längre
        self.assertEqual((self.store.leaderboard(0), self.books().get(i)["sold_ts"]), ([], None))
        self.press(f"k:xx:{i}")
        self.assertEqual(self.books().rows(), [])

    def test_claimed_deal_is_booked_with_one_tap_and_sald_sells_it(self):
        self.deal()
        self.store.set_setting(f"claim:{self.GROUP}:item:42", json.dumps({"id": 7, "name": "Kim"}))
        self.store.set_setting(f"claim:{self.GROUP}:item:43", json.dumps({"id": 8, "name": "Bo"}))
        page = self.press("k:kop")
        self.press(self.buttons(page)["🙋 Moncler Maya jacka · 500 kr"])
        self.press("k:d:42")                                                           # dubbeltryck ger ingen dubblett
        (row,) = self.books().rows()
        self.assertEqual((row["title"], row["bought"], row["item_id"]), ("Moncler Maya jacka", 500, 42))
        self.press(f"k:pk:{row['id']}")
        self.say("480")
        self.say("/sald 1000 https://www.vinted.se/items/42-x")
        (row,) = self.books().rows()
        self.assertEqual((row["bought"], row["sold"], row["board"]), (480, 1000, 42))  # det man verkligen betalade
        self.assertEqual(self.store.leaderboard(0)[0][2:], (520, 1))
        self.say("/sald 1100 480 https://www.vinted.se/items/42-x")                    # rättar, dubblar inte
        self.assertEqual([r["sold"] for r in self.books().rows()], [1100])

    def test_link_can_be_booked(self):
        page = self.say("https://www.vinted.se/items/77-jacka")
        self.assertIn("vad du betalade", self.press(self.buttons(page)["🛒 Köpt"])["text"])
        self.say("Barbour 300")
        self.assertEqual([(r["title"], r["item_id"]) for r in self.books().rows()], [("Barbour", 77)])

    def test_others_rows_strangers_and_old_buttons(self):
        i = self.books(1).add("Hemlig", 100, 5)
        for data in ("k:e:", "k:v:", "k:pk:", "k:x:", "k:xx:", "k:top:", "k:o:"):
            page = self.press(f"{data}{i}")
            self.assertNotIn("Hemlig", json.dumps(page, ensure_ascii=False))
        self.assertEqual(len(self.books(1).rows()), 1)
        self.assertIsNone(self.press("k:hem", user=99))
        self.assertIsNone(self.press("k:hem", user=7, chat=8))
        for data in ("k:", "k:p:2026-99", "k:h:t", "k:e:x", "k:l:99", "k:zz", "k:d:0"):
            self.press(data)
        self.assertIn("Bara för medlemmar", self.say("/bokföring", user=99)["text"])

    def test_months_and_history(self):
        now = datetime.now(vb.STOCKHOLM)
        this = f"{now:%Y-%m}"
        before = bok.step_month(this, -1)
        start = bok.period_range(before, vb.STOCKHOLM)[0]
        for n in range(12):
            i = self.books().add(f"Nudie {n}", 100, start)
            self.books().set(i, sold=300, sold_ts=start + 3 * 86400)
        self.assertIn("Inget sålt", self.press("k:hem")["text"])
        page = self.press(f"k:p:{before}")
        self.assertIn("+2 400 kr", page["text"])
        self.assertIn("sålt på 3 dagar", page["text"])
        page = self.press(f"k:h:{before}:0")
        self.assertIn("Fler ▶️", self.buttons(page))
        self.assertEqual(len([b for b in self.buttons(self.press(f"k:h:{before}:1")) if "Nudie" in b]), 4)
        self.assertEqual((bok.step_month("2026-01", -1), bok.step_month("2026-12", 1)), ("2025-12", "2027-01"))
        self.assertTrue(all(len(d.encode()) <= 64 for d in self.buttons(page).values()))

    def test_file(self):
        self.books().add("=HYPERLINK(1)", 99.5, 1_790_000_000)
        i = self.books().add("Moncler; väst", 400, 1_790_000_000, 42)
        self.books().set(i, sold=1000, sold_ts=1_790_500_000)
        with mock.patch.object(vb, "http_post_file") as post:
            self.press("k:fil")
        data = post.call_args[0][4].decode("utf-8-sig")
        self.assertIn('Sålt;"Moncler; väst";2026-09-21;2026-09-27;400;1000;600;60;https://www.vinted.se/items/42', data)
        self.assertIn("I lager;'=HYPERLINK(1);2026-09-21;;99,5;;;;", data)
        self.assertIn(";400;1000;600;60;", data.splitlines()[-1])
        with mock.patch.object(vb, "http_post_file", side_effect=vb.NotifyError(400, "x")):
            self.assertIn("gick inte att skicka", self.press("k:fil")["text"])

    def test_old_sales_are_imported_once(self):
        self.store.db.execute("DROP TABLE books")
        self.deal()
        self.store.record_sale(7, "Kim", 42, 900, 500)
        self.store.record_sale(7, "Kim", -5, 300, 100)
        for _ in range(2):
            vb.Books.setup(self.store.db)
        self.assertEqual({(r["title"], r["sold"], r["item_id"]) for r in self.books().rows()}, {("Maya jacka", 900, 42), ("Plagg", 300, 0)})


class ReconnectTests(unittest.TestCase):
    def call(self, *answers):
        with mock.patch.object(vb.urllib.request, "urlopen", side_effect=list(answers)) as opened, mock.patch.object(vb.time, "sleep"):
            try:
                return vb.http_post_json("https://api.telegram.org/x", {}), opened.call_count
            except Exception as e:
                return type(e).__name__, opened.call_count

    def test_broken_connection_is_tried_again(self):
        reset = vb.urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer"))
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b'{"ok": true}'
        self.assertEqual(self.call(reset, ok), ({"ok": True}, 2))
        self.assertEqual(self.call(reset, reset, reset), ("URLError", 3))

    def test_no_second_try_when_the_message_may_have_arrived(self):
        self.assertEqual(self.call(TimeoutError()), ("TimeoutError", 1))
        self.assertEqual(self.call(ConnectionResetError()), ("ConnectionResetError", 1))
        refused = vb.urllib.error.HTTPError("https://api.telegram.org/x", 400, "Bad Request", {}, io.BytesIO(b"nej"))
        self.assertEqual(self.call(refused), ("NotifyError", 1))


class BrandFollowTests(unittest.TestCase):
    def test_only_new_listings_that_really_disappear_count(self):
        import marken_koll
        f, mk = marken_koll.Follow(), lambda *ids: [vb.parse_item(item(id=i), BASE) if hasattr(vb, "parse_item") else
                                                    mock.Mock(id=i, title="x", price=100) for i in ids]
        for now, ids in ((0, (1, 2)), (600, (4, 3, 1)), (1200, ()), (1800, (4, 1)), (2400, (5, 4, 3, 1)), (3000, (5, 1))):
            f.look(mk(*ids), mk(*ids), now)
        res = f.result(60)
        self.assertEqual((res["nya"], res["sålda"], res["min_till_såld"]), (3, 2, [40, 40]))  # 2 var gammal, 3 kom tillbaka en gång
        many = marken_koll.Follow()
        many.look(mk(100), mk(100), 0)
        many.look(mk(101), mk(101), 1)
        many.look(mk(*range(200, 270)), mk(*range(200, 270)), 2)                       # 101 har hamnat längre bak: okänt, inte såld
        self.assertEqual(many.result(1)["sålda"], 0)


class OfferTests(unittest.TestCase):
    """Tillfälligt pris på VIP: rätt pris överallt, ett utskick var, och det vanliga priset efteråt."""
    GROUP = "-1001"
    OFFER = {"id": "jul", "name": "julerbjudande", "price": 119, "until": "2026-12-31"}

    def setUp(self):
        ButtonMenuTests.setUp(self)
        self.cfg["offer"] = dict(self.OFFER)
        self.day = vb.datetime(2026, 12, 22, 20, 45, tzinfo=vb.STOCKHOLM)
        self.store.set_setting("join:payinfo", "Swisha 150 kr till 070-000 01 50")

    def at(self, day):
        clock = mock.patch.object(vb, "datetime", wraps=vb.datetime)
        clock.start().now.return_value = day
        self.addCleanup(clock.stop)

    def test_price_everywhere_until_the_last_day(self):
        self.at(vb.datetime(2026, 12, 31, 23, 59, tzinfo=vb.STOCKHOLM))
        self.assertEqual((vb.vip_price(self.cfg), vb.reduced_price(self.cfg)), (119, 75))
        self.assertEqual(vb.pay_text(self.cfg, "Swisha 150 kr till 070-000 01 50"),
                         "Swisha 119 kr till 070-000 01 50 (julerbjudande t.o.m. 31 december, ordinarie 150 kr)")
        self.assertIn("Swisha 119 kr", self.listener.pay_steps(self.store)[0])
        self.assertIn("119 kr", vb.expected_payment(self.cfg, None)[0])
        self.assertIn("75 kr", vb.expected_payment(self.cfg, "VIP50-ABCDEF")[0])
        self.assertIn("119 kr", json.dumps(discord_setup.vip_card("", self.cfg), ensure_ascii=False))

    def test_ordinary_price_comes_back(self):
        self.at(vb.datetime(2027, 1, 1, 0, 1, tzinfo=vb.STOCKHOLM))
        self.assertEqual(vb.vip_price(self.cfg), 150)
        self.assertIn("Swisha 150 kr till 070-000 01 50", self.listener.pay_steps(self.store)[0])
        self.assertNotIn("119", json.dumps(discord_setup.guide(cfg=self.cfg) + [discord_setup.vip_card("", self.cfg)]))

    def test_sent_once_to_waiting_applicants_and_discord(self):
        self.at(self.day)
        for user, name in ((7, "Med"), (20, "Väntar"), (21, "Blockerat"), (22, "Tappad")):
            self.store.add_join_request(user, self.GROUP, name)
        self.store.add_join_request(23, self.GROUP, "Nekad")
        self.store.set_join_status(23, self.GROUP, "nekad")
        self.store.db.execute("UPDATE join_requests SET ts = ?", (int(self.day.timestamp()) - 5000,))
        self.store.set_setting("discord:channel:vip-telegram", "5")
        self.store.set_setting("discord:channel:köp-vip", "6")
        tg = vb.TelegramNotifier(TOKEN, self.GROUP, store=self.store)
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [tg])
        bot.OFFER_PAUSE = 0
        sent, down = [], {22}

        def private(user, msg):
            if user == "21":
                raise vb.NotifyError(403, "blocked")
            if int(user) in down:
                raise vb.urllib.error.URLError("reset")
            sent.append((user, msg.title, "\n".join(msg.lines)))
        posts = []
        with mock.patch.object(tg, "is_member", side_effect=lambda u: u == 7), mock.patch.object(tg, "send_private", side_effect=private), \
                mock.patch.object(vb, "discord_api", side_effect=lambda *a: posts.append(a[1:])), \
                mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "x"}):
            self.assertEqual(bot.run_offer(self.day.replace(hour=23)), 0)            # inte på natten
            self.assertEqual(bot.run_offer(self.day), 1)
            down.clear()
            self.store.add_join_request(24, self.GROUP, "Ny")                        # ser priset direkt i svaret
            self.store.db.execute("UPDATE join_requests SET ts = ? WHERE user_id = 24", (int(self.day.timestamp()) + 60,))
            self.assertEqual(bot.run_offer(self.day), 1)                             # bara den som inte nåddes
            self.assertEqual(bot.run_offer(self.day), 0)
            self.assertEqual(bot.run_offer(self.day.replace(year=2027)), 0)
        self.assertEqual([u for u, *_ in sent], ["20", "22"])
        self.assertIn("VIP för 119 kr", sent[0][1])
        self.assertIn("Swisha 119 kr till 070-000 01 50", sent[0][2])
        ((method, path, payload),) = [p for p in posts if p[0] == "POST"]
        self.assertEqual((method, path, payload["allowed_mentions"]), ("POST", "/channels/5/messages", {"parse": ["everyone"]}))
        self.assertIn("<#6>", payload["embeds"][0]["description"])
        self.assertEqual(json.loads(self.store.get_setting("offer:log"))["price"], 119)


    def test_removed_offer_disappears_from_discord(self):
        self.cfg["offer"] = None
        start = int(self.day.timestamp())
        self.store.set_setting("offer:log", json.dumps({"price": 119, "from": start, "until": "2026-12-31"}))
        self.store.set_setting("discord:channel:vip-telegram", "5")
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [])
        ad = {"id": "1", "author": {"bot": True}, "embeds": [{"title": "🎄 VIP för 119 kr i stället för 150 kr"}]}
        others = [{"id": "2", "author": {"bot": True}, "embeds": [{"title": "💎 VIP"}]}, {"id": "3", "author": {}, "embeds": []},
                  {**ad, "id": "4", "author": {}}]
        calls, down = [], [True]

        def api(_, method, path, *rest):
            calls.append((method, path))
            if method == "DELETE" and down:
                down.clear()
                raise vb.NotifyError(500, "x")
            return [ad, *others] if method == "GET" else None
        with mock.patch.object(vb, "discord_api", side_effect=api), mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "x"}):
            for hours in (60, 61, 62):                                                # första gången svarar inte Discord
                bot.run_offer(self.day + vb.timedelta(hours=hours))
        self.assertEqual([p for m, p in calls if m == "DELETE"], ["/channels/5/messages/1"] * 2)
        self.assertEqual(len(calls), 4)                                               # sedan är det klart
        self.assertEqual(json.loads(self.store.get_setting("offer:log"))["to"], start + 60 * 3600)
        import export_stats
        for user, hours in ((31, 1), (32, 70)):
            self.store.set_setting(f"dpay:user:{user}", json.dumps({"status": "godkänd", "since": start + hours * 3600}))
        self.assertEqual([p["belopp"] for p in export_stats.payments(self.store.db)], [150, 119])


class GroupNewsTests(unittest.TestCase):
    GROUP = "-1001"
    setUp = ButtonMenuTests.setUp

    def test_news_is_posted_once_and_not_too_late(self):
        self.store.set_setting("bot:username", "fyndbot")
        self.store.set_setting("topic:-1001:💬 Snack", "9")
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [vb.TelegramNotifier(TOKEN, "-1001", store=self.store)])
        bot.notifiers[0]._forum = True
        self.assertEqual(bot.group_news("2026-12-25"), 0)
        with mock.patch.object(vb, "http_post_json", side_effect=vb.NotifyError(500, "x")):
            self.assertEqual(bot.group_news("2026-12-22"), 0)
        self.sent.clear()
        self.assertEqual((bot.group_news("2026-12-22"), bot.group_news("2026-12-22")), (1, 0))
        ((method, payload),) = self.sent
        self.assertEqual((method, payload["message_thread_id"]), ("sendMessage", 9))
        self.assertIn("din egen bokföring", payload["text"])
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][0][0]["url"], "https://t.me/fyndbot?start=bokforing")


    def test_news_in_discord_is_posted_once_without_pinging(self):
        self.cfg["news"] = [n for n in vb.load_config(Path(vb.HERE / "config.yaml"))[0]["news"] if n.get("discord")]
        self.store.set_setting("discord:channel:vip-telegram", "5")
        self.store.set_setting("discord:channel:köp-vip", "6")
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [vb.TelegramNotifier(TOKEN, "-1001", store=self.store)])
        self.sent.clear()
        with mock.patch.object(vb, "discord_api") as api, mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "x"}):
            self.assertEqual([bot.group_news("2026-12-25") for _ in range(2)], [1, 0])
        ((_, method, path, payload), _), = api.call_args_list
        self.assertEqual((method, path, payload["allowed_mentions"]), ("POST", "/channels/5/messages", {"parse": []}))
        self.assertIn("Gå till <#6>", payload["embeds"][0]["description"])
        self.assertEqual(self.sent, [])                                              # inget i Telegram


class MoreGroupFeatureTests(unittest.TestCase):
    """Kopierisk i fynden, toppmärken, tyst natt, veckorapport och egna bevakningar."""
    GROUP = "-1001"

    def setUp(self):
        self.cfg = make_cfg()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)

    def first_run_then(self, bot, client, search, new_items):
        client.pages = {1: [item(id=1)]}
        bot.run_search(search)                       # första körningen är tyst
        client.pages = {1: new_items + [item(id=1)]}
        return bot.run_search(search)

    # --- kopierisk ---

    def test_listing_photos_are_the_items_own(self):
        page = listing_page(photos=3)
        want = [f"https://images1.vinted.net/t/{i}/f800/a.webp?s=1&x=2" for i in range(3)]
        for body in (page, f"<script>self.__next_f.push([1,{json.dumps(page)}])</script>"):
            self.assertEqual(vb.listing_photos(body, 42), want)
        self.assertEqual(vb.parse_listing(page, BASE, 42).photos, 3)
        self.assertEqual(vb.listing_photos(listing_page(photos=0), 42), [])  # aldrig säljarens profilbild
        self.assertEqual(vb.listing_photos(page, 4), [])

    def test_risk_line(self):
        good = vb.parse_listing(listing_page(reviews=80, rating=0.98, photos=12), BASE, 42)
        self.assertEqual(vb.risk_line(good), "🟢 Säljare & annons: låg risk – 80 omdömen (4,9/5), 12 bilder")
        bad = vb.parse_listing(listing_page(reviews=0, photos=1, description="1:1 replica"), BASE, 42)
        line = vb.risk_line(bad)
        self.assertTrue(line.startswith("🔴 Säljare & annons: hög risk – inga omdömen, 1 bild, annonsen innehåller"), line)

    def test_deal_shows_risk_and_sold_listings_are_skipped(self):
        notifier, search = FakeNotifier(), make_search(self.cfg)
        client = InspectingClient(listing_page(item_id=2, reviews=30, rating=0.95, photos=9))
        bot = vb.Bot(self.cfg, [search], client, self.store, [notifier])
        self.assertEqual(self.first_run_then(bot, client, search, [item(id=2)]), 1)
        self.assertIn("🟢 Säljare & annons: låg risk – 30 omdömen (4,8/5), 9 bilder", notifier.sent[0].lines)
        client.page = sold_page(3)
        client.pages = {1: [item(id=3), item(id=2), item(id=1)]}
        self.assertEqual(bot.run_search(search), 0)            # redan såld – skickas inte
        client.page = None
        client.pages = {1: [item(id=4), item(id=3), item(id=2), item(id=1)]}
        self.assertEqual(bot.run_search(search), 0)            # borttagen
        self.assertEqual(client.listing_calls, [2, 3, 4])

    def test_womens_listing_is_not_sent(self):
        notifier, search = FakeNotifier(), make_search(self.cfg)
        client = InspectingClient(listing_page(item_id=2, catalog=(1904, 4, 10)))   # Dam › …
        bot = vb.Bot(self.cfg, [search], client, self.store, [notifier])
        self.assertEqual(self.first_run_then(bot, client, search, [item(id=2)]), 0)
        client.page = listing_page(item_id=3)                                         # Herr (5) › …
        client.pages = {1: [item(id=3), item(id=2), item(id=1)]}
        self.assertEqual(bot.run_search(search), 1)

    def test_vinted_trouble_still_sends_the_deal(self):
        notifier, search = FakeNotifier(), make_search(self.cfg)
        client = InspectingClient(error=vb.Blocked("HTTP 429"))
        bot = vb.Bot(self.cfg, [search], client, self.store, [notifier])
        self.assertEqual(self.first_run_then(bot, client, search, [item(id=2), item(id=3)]), 2)
        self.assertFalse(any("Säljare & annons" in line for line in notifier.sent[0].lines))
        self.assertEqual(client.listing_calls, [2])             # spärrad: inga fler annonssidor det varvet

    def test_risk_can_be_turned_off(self):
        search = make_search(self.cfg)
        client = InspectingClient(listing_page())
        bot = vb.Bot(make_cfg(deal_risk=False), [search], client, self.store, [FakeNotifier()])
        self.first_run_then(bot, client, search, [item(id=2)])
        self.assertEqual(client.listing_calls, [])

    # --- toppmärken ---

    def test_hot_searches_run_twice_without_breaking_the_rotation(self):
        searches = [make_search(self.cfg, name=n, hot=(n in ("A", "D"))) for n in ("A", "B", "C", "D")]
        client = NamedClient()
        bot = vb.Bot(self.cfg, searches, client, self.store, [], time_budget=1000)
        bot.run_cycle()
        # Den extra sökningen kommer ett halvt varv från den vanliga – före om den vanliga ligger sent.
        self.assertEqual(client.searched, ["A", "D", "B", "A", "C", "D"])
        self.assertEqual(self.store.get_setting("next_search"), "0")
        shipped = [s.name for s in vb.load_config(Path(vb.HERE / "config.yaml"))[1] if s.hot]
        self.assertEqual(shipped, ["Moncler", "Canada Goose", "Parajumpers", "Stone Island jackor", "C.P. Company jackor",
                                   "Arc'teryx jackor", "Stone Island tröjor", "Ralph Lauren tröjor"])

    # --- tyst natt ---

    def test_quiet_hours(self):
        at = lambda h: datetime(2026, 11, 5, h, 30, tzinfo=vb.STOCKHOLM)
        self.assertEqual([vb.in_quiet_hours(self.cfg, at(h)) for h in (22, 23, 2, 6, 7, 12)],
                         [False, True, True, True, False, False])
        self.assertFalse(vb.in_quiet_hours(make_cfg(quiet_hours=False), at(2)))
        self.assertFalse(vb.in_quiet_hours(make_cfg(quiet_hours=True), at(2)))      # konstigt värde: aldrig tyst
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "c.yaml"
            bad.write_text(Path(vb.HERE / "config.yaml").read_text(encoding="utf-8").replace(
                "quiet_hours: [23, 7]", "quiet_hours: true"), encoding="utf-8")
            with self.assertRaises(vb.ConfigError):
                vb.load_config(bad)
        sent = []
        with mock.patch.object(vb, "http_post_json", side_effect=lambda url, payload, timeout=20: sent.append(payload) or {}):
            vb.TelegramNotifier(TOKEN, "555", quiet=lambda: True).send(vb.Message("x", ["y"], f"{BASE}/items/1"))
            vb.TelegramNotifier(TOKEN, "555", quiet=lambda: False).send(vb.Message("x", ["y"], f"{BASE}/items/1"))
        self.assertEqual([p.get("disable_notification") for p in sent], [True, None])

    # --- såld-tid och veckorapport ---

    def test_within(self):
        self.assertEqual([vb.within(x) for x in (30, 14 * 60, 56 * 60, 89 * 60, 121 * 60, 23.5 * 3600, 35 * 3600)],
                         ["inom 5 min", "inom 15 min", "inom 1 tim", "inom 2 tim", "inom 3 tim", "inom 1 dygn",
                          "inom 2 dygn"])

    def test_upgrade_keeps_the_sold_checks_already_made(self):
        old = Path(self.tmp.name) / "older.db"
        db = sqlite3.connect(old)
        db.execute("CREATE TABLE sent (chat_id TEXT, message_id INTEGER, item_id INTEGER, kind TEXT, html TEXT, "
                   "url TEXT, ts INTEGER, checks INTEGER NOT NULL DEFAULT 0, status TEXT, PRIMARY KEY (chat_id, message_id))")
        now = int(vb.time.time())
        for message_id, checks, age in ((1, 3, 5 * 86400), (2, 1, 2 * 3600), (3, 0, 20 * 60)):
            db.execute("INSERT INTO sent VALUES (?, ?, ?, 'photo', 'x', 'u', ?, ?, NULL)",
                       (self.GROUP, message_id, 100 + message_id, now - age, checks))
        db.commit()
        db.close()
        store = vb.Store(old)
        self.addCleanup(store.db.close)
        self.assertEqual([r[1] for r in store.due_sold_checks(10)], [3])   # inte de gamla, färdigkollade
        self.assertEqual([r[0] for r in store.db.execute("SELECT checks FROM sent ORDER BY message_id")], [6, 3, 0])

    def test_old_database_gets_sold_after_column(self):
        old = Path(self.tmp.name) / "old.db"
        db = sqlite3.connect(old)
        db.execute("CREATE TABLE sent (chat_id TEXT, message_id INTEGER, item_id INTEGER, kind TEXT, html TEXT, "
                   "url TEXT, ts INTEGER, checks INTEGER NOT NULL DEFAULT 0, status TEXT, PRIMARY KEY (chat_id, message_id))")
        db.commit()
        db.close()
        store = vb.Store(old)
        self.addCleanup(store.db.close)
        store.record_sent(self.GROUP, 1, 42, "photo", "x", "u")
        store.sold_checked(42, "SÅLD")
        self.assertIsNotNone(store.db.execute("SELECT sold_after FROM sent").fetchone()[0])

    def log_deal(self, item_id, profit, brand="Moncler", ago=3600):
        it = item(id=item_id, brand=brand, title=f"{brand} jacka", price=900, total=950, url=f"{BASE}/items/{item_id}")
        self.store.log_deal(vb.Deal(it, "Dunjackor", resale=900 + profit, cost=950, profit=profit, roi=50))
        self.store.db.execute("UPDATE deals SET ts = ? WHERE item_id = ?", (self.sunday_ts - ago, item_id))

    def test_weekly_report_on_sunday_evening_once(self):
        sunday = datetime(2026, 11, 8, 20, 10, tzinfo=vb.STOCKHOLM)
        self.sunday_ts = int(sunday.timestamp())
        for item_id, profit, brand in ((1, 500, "Moncler"), (2, 900, "Moncler"), (3, 300, "Stone Island"),
                                       (4, 100, "Moncler")):
            self.log_deal(item_id, profit, brand)
        self.log_deal(9, 5000, ago=8 * 86400)                   # förra veckan – räknas inte
        for message_id, item_id, after in ((1, 1, 600), (2, 2, 7200), (3, 3, None)):
            self.store.record_sent(self.GROUP, message_id, item_id, "photo", "x", "u")
            if after:
                self.store.db.execute("UPDATE sent SET status = 'SÅLD', sold_after = ? WHERE message_id = ?",
                                      (after, message_id))
        self.store.set_setting(f"claim:{self.GROUP}:1", json.dumps({"id": 7, "name": "Emil"}))
        self.store.set_setting(f"claim:{self.GROUP}:2", json.dumps({"id": 7, "name": "Emil"}))
        self.store.set_setting(f"claim:{self.GROUP}:3", json.dumps({"id": 8, "name": "Kalle"}))
        notifier = FakeNotifier()
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [notifier])
        self.assertFalse(bot.weekly_report(sunday.replace(hour=19)))
        self.assertFalse(bot.weekly_report(sunday - vb.timedelta(days=1)))   # lördag
        self.assertTrue(bot.weekly_report(sunday))
        self.assertFalse(bot.weekly_report(sunday.replace(hour=22)))
        (msg,) = notifier.sent
        self.assertEqual(msg.title, "📊 Veckans fynd")
        self.assertEqual(msg.topic, "⭐ Dagens bästa")
        self.assertEqual(msg.lines, [
            "🔥 4 fynd den här veckan",
            "❌ 2 av 3 såldes – hälften av dem inom 10 min",
            "🏆 Flest fynd: Moncler (3 st, ≈ +1 500 kr sammanlagt)",
            "💎 Största fyndet: Moncler – 900 kr (≈ +900 kr) · Moncler jacka",
            "🙋 Flest tagna fynd: Emil (2 st)",
        ])
        self.assertEqual(msg.buttons, [[{"text": "💎 Moncler – 900 kr", "url": f"{BASE}/items/2"}]])

    # --- egna bevakningar ---

    def test_parse_watch(self):
        self.assertEqual(vb.parse_watch("Moncler"), ("Moncler", []))
        self.assertEqual(vb.parse_watch("Stone Island L"), ("Stone Island", ["l"]))
        self.assertEqual(vb.parse_watch("Moncler M/L"), ("Moncler", ["m", "l"]))
        self.assertEqual(vb.parse_watch("Acne jeans storlek W32"), ("Acne jeans", ["w32"]))
        self.assertEqual(vb.parse_watch("Levis W32L32"), ("Levis", ["w32"]))
        self.assertEqual(vb.parse_watch("Levis W32/L32"), ("Levis", ["w32"]))
        self.assertEqual(vb.parse_watch("Moncler 3XL"), ("Moncler", ["xxxl"]))
        self.assertIsNone(vb.parse_watch("Levis L32"))
        self.assertEqual(vb.parse_watch("Ralph Lauren"), ("Ralph Lauren", []))
        self.assertIsNone(vb.parse_watch("L"))
        self.assertIsNone(vb.parse_watch(""))

    def test_watch_matches(self):
        it = item(brand="Moncler", title="Moncler Maya dunjacka", size="L / 52")
        self.assertTrue(vb.watch_matches("moncler", [], it))
        self.assertTrue(vb.watch_matches("Moncler dunjacka", ["l"], it))
        self.assertFalse(vb.watch_matches("Moncler", ["m"], it))
        self.assertFalse(vb.watch_matches("Stone Island", [], it))
        self.assertTrue(vb.watch_matches("Nudie", ["32"], item(size="W32 | L32")))
        self.assertFalse(vb.watch_matches("Nudie", ["34"], item(size="W32 | L34")))

    def listener(self, members=(7,), dm_blocked=()):
        self.api = MembersTelegram(members=members)
        self.sent = []

        def post(url, payload, timeout=20):
            self.sent.append((url.rsplit("/", 1)[1], payload))
            if str(payload.get("chat_id")) in {str(u) for u in dm_blocked}:
                raise vb.NotifyError(403, json.dumps({"description": "Forbidden: bot can't initiate conversation with a user"}))
            return {"ok": True, "result": {"message_id": 1}}

        patcher = mock.patch.object(vb, "http_post_json", side_effect=post)
        patcher.start()
        self.addCleanup(patcher.stop)
        listener = vb.LegitListener(TOKEN, self.db, self.cfg, [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                    api=self.api, client=FakeListingClient(listing_page(42424242)))
        listener.username = "fyndbot"
        return listener

    def say(self, listener, update_id, chat, text, user=7, chat_type="supergroup"):
        msg = tg_msg(update_id, chat, text, user, 100, chat_type=chat_type)
        msg["message"]["from"]["first_name"] = "Emil"
        self.api.updates = [[msg]]
        listener.last_command.clear()  # spamspärren testas för sig
        listener.poll(self.store)

    def test_bevaka_in_group_points_to_the_private_chat(self):
        listener = self.listener()
        self.say(listener, 1, int(self.GROUP), "/bevaka Moncler L")
        self.assertEqual(self.store.watches(7), [])                       # sparas inte från gruppen
        (_, group_reply), = self.sent
        self.assertEqual(group_reply["chat_id"], self.GROUP)
        self.assertIn("Skriv /bevaka privat till @fyndbot", group_reply["text"])
        self.assertEqual(group_reply["reply_markup"]["inline_keyboard"][0][0]["url"], "https://t.me/fyndbot?start=bevaka")

    def test_members_can_use_their_private_chat_but_strangers_cannot(self):
        listener = self.listener(members=(7,))
        self.say(listener, 1, 7, "/bevaka Stone Island M/L", user=7, chat_type="private")
        self.assertEqual(self.store.watches(7), [(1, 7, "Stone Island", ["m", "l"])])
        self.say(listener, 2, 99, "/bevaka Moncler", user=99, chat_type="private")
        self.say(listener, 3, 99, "/legit 42424242", user=99, chat_type="private")
        self.assertEqual(self.store.watches(99), [])
        self.assertEqual([p["chat_id"] for _, p in self.sent], ["7", "99"])    # främlingen får bara en hänvisning
        self.assertIn("Bara för medlemmar", self.sent[-1][1]["text"])
        self.say(listener, 4, 7, "/start", user=7, chat_type="private")
        self.assertIn("Tryck på en knapp längst ner", self.sent[-1][1]["text"])
        self.assertIn("🔔 Ny bevakning", json.dumps(self.sent[-1][1]["reply_markup"]["keyboard"], ensure_ascii=False))

    def test_list_and_remove_watches(self):
        listener = self.listener()
        for n, text in enumerate(("/bevaka Moncler", "/bevaka Stone Island L", "/bevaka dunjacka"), 1):
            self.say(listener, n, 7, text, chat_type="private")
        self.say(listener, 10, 7, "/bevakningar", chat_type="private")
        self.assertIn("1. Moncler (privat sökning)\n2. Stone Island (L) (privat sökning)\n3. dunjacka (privat sökning)",
                      self.sent[-1][1]["text"])
        self.say(listener, 11, 7, "/sluta 2", chat_type="private")
        self.assertEqual([w[2] for w in self.store.watches(7)], ["Moncler", "dunjacka"])
        self.say(listener, 12, 7, "/sluta alla", chat_type="private")
        self.assertEqual(self.store.watches(7), [])

    def test_watch_commands_have_a_spam_guard_and_paused_watches_restart(self):
        listener = self.listener()
        self.store.add_watch(7, "Moncler", [])
        self.store.pause_watches(7)
        msg = tg_msg(1, int(self.GROUP), "/bevakningar", 7, 100, chat_type="supergroup")
        self.api.updates = [[msg, dict(tg_msg(2, int(self.GROUP), "/bevakningar", 7, 100, chat_type="supergroup"))]]
        listener.poll(self.store)
        self.assertEqual(len(self.sent), 1)                     # andra kommandot inom 3 s ignoreras
        self.assertIn("Skriv /bevakningar privat", self.sent[0][1]["text"])
        self.assertEqual(self.store.watches_paused(7), True)     # gruppen startar inte om bevakningarna
        self.say(listener, 3, 7, "/bevakningar", chat_type="private")
        self.assertEqual([w[1] for w in self.store.watches()], [7])     # igång igen
        self.assertNotIn("⏸ Pausade", self.sent[-1][1]["text"])

    def test_former_members_can_still_remove_their_watches_privately(self):
        listener = self.listener(members=())
        self.store.add_watch(7, "Moncler", [])
        self.say(listener, 1, 7, "/bevaka Stone Island", chat_type="private")
        self.say(listener, 2, 7, "/sluta alla", chat_type="private")
        self.assertEqual(self.store.watches(7), [])
        self.assertIn("Bara för medlemmar", self.sent[0][1]["text"])   # /bevaka: inte längre med
        self.assertEqual(len(self.sent), 2)                     # sedan bara svaret på /sluta

    def test_start_button_does_not_move_the_deals(self):
        self.assertEqual(vb.telegram_events([tg_msg(1, 7, "/start bevaka", 7, 100)]), [])
        self.assertEqual(len(vb.telegram_events([tg_msg(1, 7, "/start", 7, 100)])), 1)

    def test_matching_deal_is_sent_privately_and_blocked_users_are_paused(self):
        self.store.add_watch(7, "Nudie", [])
        self.store.add_watch(8, "Nudie", ["w30"])
        self.store.add_watch(9, "Moncler", [])
        self.store.add_watch(10, "Nudie", [])                   # har lämnat gruppen
        sent = []

        def post(url, payload, timeout=20):
            if url.endswith("/getChatMember"):
                return {"ok": True, "result": {"status": "left" if payload["user_id"] == 10 else "member"}}
            sent.append(payload)
            if payload.get("chat_id") == "8":
                raise vb.NotifyError(403, json.dumps({"description": "Forbidden: bot was blocked by the user"}))
            return {"ok": True, "result": {"message_id": len(sent), "chat": {"id": int(payload["chat_id"])}}}

        with mock.patch.object(vb, "http_post_json", side_effect=post):
            tg = vb.TelegramNotifier(TOKEN, self.GROUP, legit_button=True, store=self.store)
            bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [tg])
            deal = vb.Deal(item(id=5, size="46 | W30"), "Test", resale=400, cost=200, profit=200, roi=1.0)
            with self.assertLogs("vinted-bot", "WARNING"):
                bot.notify(deal)
        chats = [p["chat_id"] for p in sent if "photo" in p or "text" in p]
        self.assertEqual(chats, [self.GROUP, "7", "8"])
        self.assertIn("🔔 Din bevakning: Nudie", sent[1].get("caption") or sent[1].get("text"))
        dm_buttons = [b.get("callback_data") for row in sent[1]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertNotIn("claim:5", dm_buttons)                 # "Jag tar den" bara i gruppen
        self.assertEqual([w[1] for w in self.store.watches()], [7, 9])   # 8 har stoppat boten, 10 har lämnat
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM sent WHERE item_id = 5").fetchone()[0], 2)


class CatalogClient(FakeListingClient):
    def __init__(self, items=(), body=None):
        super().__init__(body)
        self.items, self.fetched = list(items), []

    def fetch(self, search, page=1, price_cap=True, retries=None):
        self.fetched.append((search.query, page))
        return self.items if page == 1 else []


class ResaleToolsTests(unittest.TestCase):
    """/pris, /sald, /topplista, knappen Säljtext och "säljs snabbt"."""
    GROUP = "-1001"

    def setUp(self):
        self.cfg = make_cfg()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        self.sent = []

        def post(url, payload, timeout=20):
            self.sent.append(payload)
            if str(payload.get("chat_id")) == "99":
                raise vb.NotifyError(403, json.dumps({"description": "Forbidden: bot can't initiate conversation"}))
            return {"ok": True, "result": {"message_id": 1}}

        patcher = mock.patch.object(vb, "http_post_json", side_effect=post)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api = MembersTelegram(members=(7,))

    def listener(self, client):
        listener = vb.LegitListener(TOKEN, self.db, self.cfg, legit_searches(self.cfg), LEGIT_TIPS,
                                    fixed_chat=self.GROUP, api=self.api, client=client)
        listener.username = "fyndbot"
        return listener

    def say(self, listener, update_id, text, user=7, reply_to=None):
        msg = tg_msg(update_id, int(self.GROUP), text, user, 100, chat_type="supergroup")
        msg["message"]["from"]["first_name"] = "Emil"
        if reply_to:
            msg["message"]["reply_to_message"] = reply_to
        self.api.updates = [[msg]]
        listener.last_command.clear()
        listener.poll(self.store)
        return self.sent[-1]["text"]

    def log_deal(self, item_id=42, brand="Moncler", total=950, resale=2500):
        it = item(id=item_id, brand=brand, title=f"{brand} Maya", price=total - 50, total=total, url=f"{BASE}/items/{item_id}")
        self.store.log_deal(vb.Deal(it, "Moncler", resale=resale, cost=total + 49, profit=resale - total - 49, roi=1))

    def test_price_check(self):
        items = [item(id=i, brand="Moncler", title="Moncler Maya dunjacka", price=p)
                 for i, p in enumerate((1000, 2000, 3000, 4000, 5000, 6000), 1)] + [item(id=99, brand="Nike", title="x", price=1)]
        client = CatalogClient(items)
        text = self.say(self.listener(client), 1, "/pris Moncler Maya")
        self.assertIn('&quot;Moncler Maya&quot; just nu på Vinted: 6 annonser', text)
        self.assertIn("Median 3 500 kr", text)
        self.assertEqual(client.fetched, [("Moncler Maya", 1)])
        self.assertIn("För få annonser".lower(), self.say(self.listener(CatalogClient(items[:2])), 2, "/pris Moncler Maya").lower())

    def test_report_sale_and_leaderboard(self):
        self.log_deal()
        listener = self.listener(CatalogClient())
        deal_post = {"caption": "🔥", "reply_markup": {"inline_keyboard": [[{"text": "Öppna på Vinted", "url": f"{BASE}/items/42-x"}]]}}
        text = self.say(listener, 1, "/sald 2000", reply_to=deal_post)
        self.assertIn("Snyggt, Emil! +1 001 kr på Moncler.", text)          # 2000 − (950 + 49)
        self.assertIn("plats 1 i /topplista", text)
        self.say(listener, 2, "/sålt 900 300", user=8)                        # utan fynd: såld för, köpt för
        board = self.say(listener, 3, "/topplista")
        self.assertIn("🥇 Emil – +1 001 kr (1 sålda)", board)
        self.assertIn("🥈 Emil – +600 kr (1 sålda)", board)
        self.assertIn("Svara på fyndet med /sald", self.say(listener, 4, "/sald"))

    def test_sell_text_button_sends_privately(self):
        self.log_deal()
        listener = self.listener(CatalogClient(body=listing_page(42, title="Moncler Maya dunjacka")))
        for user, expect in ((7, "Skickade säljtexten privat"), (99, "Tryck Starta hos @fyndbot först")):
            query = {"update_id": user, "callback_query": {"id": "q", "from": {"id": user}, "data": "sell:42",
                     "message": {"message_id": 9, "chat": {"id": int(self.GROUP), "type": "supergroup"}}}}
            self.api.updates = [[query]]
            listener.last_by_user.clear()
            listener.poll(self.store)
            self.assertIn(expect, self.api.calls[-1][2]["text"])
        dm = next(p for p in self.sent if p.get("chat_id") == "7")
        self.assertIn("Moncler Maya dunjacka – stl L", dm["text"])
        self.assertIn("Prisförslag: 2 500 kr", dm["text"])

    def test_monthly_leaderboard_on_the_first(self):
        notifier = FakeNotifier()
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [notifier])
        october = datetime(2026, 10, 15, 12, tzinfo=vb.STOCKHOLM)
        self.store.record_sale(7, "Emil", 1, 1500, 500)
        self.store.db.execute("UPDATE sales SET ts = ?", (int(october.timestamp()),))
        first = datetime(2026, 11, 1, 20, 30, tzinfo=vb.STOCKHOLM)
        self.assertFalse(bot.monthly_leaderboard(first.replace(hour=12)))
        self.assertTrue(bot.monthly_leaderboard(first))
        self.assertFalse(bot.monthly_leaderboard(first.replace(hour=22)))
        (msg,) = notifier.sent
        self.assertEqual(msg.title, "🏆 Förra månadens topplista")
        self.assertIn("🥇 Emil – +1 000 kr (1 sålda)", msg.lines)


class TuneAndFollowTests(unittest.TestCase):
    GROUP = "-1001"

    def setUp(self):
        self.cfg = make_cfg()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)

    def deal(self, search, item_id, sold_after=None, days_ago=3):
        it = item(id=item_id, brand="Nudie Jeans", url=f"{BASE}/items/{item_id}")
        self.store.log_deal(vb.Deal(it, search, resale=400, cost=200, profit=200, roi=1))
        self.store.record_sent(self.GROUP, item_id, item_id, "photo", "x", "u")
        ts = int(vb.time.time()) - days_ago * 86400
        self.store.db.execute("UPDATE deals SET ts = ? WHERE item_id = ?", (ts, item_id))
        if sold_after is not None:
            self.store.db.execute("UPDATE sent SET status = 'SÅLD', sold_after = ? WHERE item_id = ?", (sold_after, item_id))

    def test_auto_tune_raises_slow_and_lowers_fast_searches(self):
        slow, fast, quiet = (make_search(self.cfg, name=n, min_profit=100) for n in ("Slö", "Snabb", "Lugn"))
        for i in range(6):
            self.deal("Slö", 100 + i)                                     # ingen såld
        for i in range(4):
            self.deal("Snabb", 200 + i, sold_after=600)                   # alla sålda på 10 min
        self.deal("Lugn", 300, sold_after=600)                            # för få för att säga något
        bot = vb.Bot(self.cfg, [slow, fast, quiet], FakeClient(), self.store, [])
        today = datetime.now(vb.STOCKHOLM).replace(hour=12, minute=0, second=0, microsecond=0)  # oberoende av datum
        with self.assertLogs("vinted-bot", "INFO"):
            changed = bot.auto_tune(today)
        self.assertEqual(sorted(changed), ["Slö", "Snabb"])
        self.assertEqual((slow.min_profit, fast.min_profit, quiet.min_profit), (110, 95, 100))
        self.assertEqual(bot.auto_tune(today.replace(hour=18)), [])      # en gång per dygn
        for day in range(1, 10):                                          # taket: högst 125 %
            bot.auto_tune(today + vb.timedelta(days=day))
        self.assertEqual(slow.min_profit, 125)
        self.assertEqual(vb.Bot(make_cfg(auto_tune=False), [slow], FakeClient(), self.store, []).auto_tune(), [])

    def test_raised_limit_goes_back_when_deals_sell_or_are_too_few(self):
        good, few, slow, middle, many = (make_search(self.cfg, name=n, min_profit=100)
                                         for n in ("Bra", "Få", "Slö", "Mitten", "Många"))
        for i in range(6):
            self.deal("Bra", 100 + i, sold_after=7200 if i < 3 else None)      # 50 % sålda, men inte på minuter
            self.deal("Slö", 200 + i)
        for i in range(8):
            self.deal("Mitten", 300 + i, sold_after=7200 if i < 2 else None)   # 25 %: lagom
        for i in range(40):                                                    # många fynd: ett steg i taget
            self.deal("Bra", 400 + i, sold_after=7200 if i < 20 else None)
            self.deal("Många", 500 + i, sold_after=7200 if i < 10 else None)   # många som säljs lagom: kvar
        for s in (good, few, slow, middle, many):
            self.store.set_setting(f"tune:{s.name}", "1.500")
        bot = vb.Bot(self.cfg, [good, few, slow, middle, many], FakeClient(), self.store, [])
        today = datetime.now(vb.STOCKHOLM).replace(hour=12, minute=0, second=0, microsecond=0)
        with self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(sorted(bot.auto_tune(today)), ["Bra", "Få", "Mitten", "Många", "Slö"])
        self.assertEqual([s.min_profit for s in (good, few, slow, middle, many)], [112, 100, 125, 100, 125])
        with self.assertLogs("vinted-bot", "INFO"):
            for day in range(1, 8):
                self.store.set_setting("tune:last", "")
                self.store.db.execute("UPDATE deals SET ts = ?", (int(today.timestamp()) - 3 * 86400,))
                bot.auto_tune(today)
        self.assertEqual(good.min_profit, 100)                                     # aldrig under config.yaml den vägen

    def test_removed_listings_do_not_count_as_unsold(self):
        for i in range(4):
            self.deal("X", 400 + i, sold_after=600 if i < 2 else None)
        self.store.db.execute("UPDATE sent SET status = 'BORTTAGEN' WHERE item_id = 403")
        now = int(vb.time.time())
        self.assertEqual(self.store.search_outcomes("X", now - 14 * 86400, now - 86400)[:2], (3, 2))

    def test_extra_searches_follow_what_sells_fast(self):
        searches = [make_search(self.cfg, name=n, hot=n in ("A", "B")) for n in ("A", "B", "C", "D")]
        for i in range(4):
            self.deal("C", 500 + i, sold_after=900)                                # säljs snabbt, inte hot i config
            self.deal("D", 600 + i, sold_after=40000)                              # säljs, men inte snabbt
        bot = vb.Bot(self.cfg, searches, FakeClient(), self.store, [])
        with self.assertLogs("vinted-bot", "INFO"):
            bot.auto_tune()
        self.assertEqual([s.name for s in searches if s.hot], ["A", "C"])          # lika många som i config.yaml
        self.assertEqual([s.name for s in searches if s.base_hot], ["A", "B"])
        off = vb.Bot(make_cfg(auto_tune=False), searches, FakeClient(), self.store, [])
        off.apply_tuning()
        self.assertEqual([s.name for s in searches if s.hot], ["A", "B"])

    def test_deal_says_how_similar_deals_sold_and_slow_ones_are_silent(self):
        notifier = FakeNotifier()
        bot = vb.Bot(self.cfg, [], FakeClient(), self.store, [notifier])
        for i in range(10):
            self.deal("Snabb", 700 + i, sold_after=1500 if i < 6 else None)
            self.deal("Slö", 800 + i, sold_after=1500 if i < 1 else None)
            self.deal("Mitten", 900 + i, sold_after=1500 if i < 3 else None)
        self.deal("Ny", 950, sold_after=60)
        for n, name in enumerate(("Snabb", "Slö", "Mitten", "Ny")):
            bot.notify(vb.Deal(item(id=n + 1), name, resale=400, cost=200, profit=200, roi=1))
        lines = [next((x for x in m.lines if x[0] in "⚡🐢📊"), None) for m in notifier.sent]
        self.assertEqual(lines, ["⚡ Går fort: 60 % av liknande fynd såldes inom ett dygn, ofta inom 25 min",
                                 "🐢 Säljs långsamt: 1 av 10 liknande fynd såldes inom ett dygn – pruta gärna",
                                 "📊 30 % av liknande fynd såldes inom ett dygn", None])
        self.assertEqual([m.silent for m in notifier.sent], [False, True, False, False])

    def test_resale_is_never_above_what_the_brand_is_listed_for(self):
        search = make_search(self.cfg)
        rule = search.all_rules()[0]
        base, brand = rule.resale, rule.label
        client = FakeClient()
        client.pages = {1: [item(id=i, brand=brand, price=base * 0.8) for i in range(30)]
                        + [item(id=99, brand=brand, price=1, title="Barnjacka barn")]}
        bot = vb.Bot(self.cfg, [search], client, self.store, [])
        with mock.patch.object(bot, "_pause"):
            self.assertEqual(bot.measure_market(now=1e9), [search.name])
            self.assertEqual(rule.resale, round(base * 0.8))
            self.assertEqual(bot.measure_market(now=1e9 + 3600), [])               # nyss mätt
            client.pages = {1: [item(id=i, brand=brand, price=base * 3) for i in range(30)]}
            bot.measure_market(now=1e9 + 4 * 86400)
            self.assertEqual(rule.resale, base)                                    # höjs aldrig över config.yaml
            client.pages = {1: [item(id=i, brand=brand, price=1) for i in range(30)]}
            for day in range(8, 60, 4):
                bot.measure_market(now=1e9 + day * 86400)
            self.assertAlmostEqual(rule.resale, base * 0.7)                        # och sänks aldrig hur långt som helst
            self.store.set_setting(f"market:{search.name}", "{}")
            client.pages = {1: [item(id=i, brand=brand, price=1) for i in range(5)]}
            bot.measure_market(now=1e9 + 90 * 86400)
            self.assertEqual(rule.resale, base)                                    # för få annonser för att säga något
        self.assertIsNone(self.store.seen_price(1, search.name))                   # mätningen räknas inte som sedd

    def test_owner_is_told_once_when_a_job_keeps_failing(self):
        tg = vb.TelegramNotifier(TOKEN, "-1001", store=self.store, fallback_chat="1")
        bot, sent = vb.Bot(self.cfg, [], FakeClient(), self.store, [tg]), []
        with mock.patch.object(tg, "send_private", side_effect=lambda chat, msg: sent.append((chat, msg))):
            for _ in range(5):
                bot.job_result("veckans giveaway", vb.NotifyError(404, "hemligt 12345"))
            self.assertEqual([(c, m.title) for c, m in sent], [("1", "🚨 Något i boten har slutat fungera")])
            self.assertIn("3 gånger i rad (HTTP 404)", sent[0][1].lines[0])
            bot.job_result("veckans giveaway", None)
            bot.job_result("veckans giveaway", None)
            bot.job_result("annat", ValueError())                                  # enstaka fel: tyst
            bot.job_result("annat", None)
        self.assertEqual([m.title for _, m in sent][1:], ["✅ Fungerar igen"])

    def test_owner_is_told_about_members_without_an_application(self):
        self.api, self.sent = MembersTelegram(members=(7,)), []
        lis = vb.LegitListener(TOKEN, self.db, self.cfg, [], {}, fixed_chat=self.GROUP)
        self.store.set_setting(vb.telegram_chat_key(TOKEN) + ":owner", "1")
        told = []
        with mock.patch.object(lis, "send_html", side_effect=lambda chat, text, *a: told.append((chat, text))):
            new = {"id": 50, "first_name": "B<S"}
            self.assertTrue(lis.joined_without_request(new, new, self.store))
            self.assertFalse(lis.joined_without_request(new, {"id": 1}, self.store))          # ägaren lade till
            self.assertFalse(lis.joined_without_request({"id": 51, "is_bot": True}, {"id": 51}, self.store))
            self.store.set_membership(52, self.GROUP, "vinst", 30)
            self.assertFalse(lis.joined_without_request({"id": 52}, {"id": 52}, self.store))  # känd medlem
        self.assertEqual([c for c, _ in told], ["1"])
        self.assertIn("B&lt;S gick med via en direktlänk", told[0][1])

    def listener(self, body):
        self.api = MembersTelegram(members=(7,))
        self.sent = []
        patcher = mock.patch.object(vb, "http_post_json",
                                    side_effect=lambda url, payload, timeout=20: self.sent.append(payload) or
                                    {"ok": True, "result": {"message_id": 1, "chat": {"id": int(payload["chat_id"])}}})
        patcher.start()
        self.addCleanup(patcher.stop)
        listener = vb.LegitListener(TOKEN, self.db, self.cfg, [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                    api=self.api, client=FakeListingClient(body))
        listener.username = "fyndbot"
        return listener

    def say(self, listener, update_id, text, chat=7, chat_type="private"):
        msg = tg_msg(update_id, chat, text, 7, 100, chat_type=chat_type)
        msg["message"]["from"]["first_name"] = "Emil"
        self.api.updates = [[msg]]
        listener.last_command.clear()
        listener.poll(self.store)
        return self.sent[-1]["text"]

    def test_follow_commands(self):
        listener = self.listener(listing_page(42, price="1200.00", title="Maya dunjacka"))
        text = self.say(listener, 1, "/följ https://www.vinted.se/items/42-maya")
        self.assertIn("Pris nu: 1 200 kr", text)
        self.assertEqual(self.store.follows(7), [(42, "Moncler Maya dunjacka", 1200.0)])
        self.assertIn("1. Moncler Maya dunjacka – 1 200 kr", self.say(listener, 2, "/följer"))
        self.say(listener, 3, "/avfölj alla")
        self.assertEqual(self.store.follows(7), [])
        self.say(listener, 4, "/följ https://www.vinted.se/items/42", chat=int(self.GROUP), chat_type="supergroup")
        self.assertEqual(self.sent[-1]["chat_id"], self.GROUP)               # hänvisning till den privata chatten
        self.assertIn("privat till @fyndbot", self.sent[-1]["text"])
        self.assertEqual(self.store.follows(7), [])

    def test_price_drop_and_sold_are_reported_privately(self):
        self.store.add_follow(7, 42, "Moncler Maya", 1200)
        self.store.add_follow(8, 42, "Moncler Maya", 1200)
        self.store.add_follow(9, 42, "Moncler Maya", 1200)                # har lämnat gruppen
        self.store.db.execute("UPDATE follows SET checked = 0")
        sent = []
        with mock.patch.object(vb, "http_post_json", side_effect=telegram_with_members(sent, {7, 8})):
            tg = vb.TelegramNotifier(TOKEN, self.GROUP, store=self.store)
            client = FakeListingClient(listing_page(42, price="900.00"))
            bot = vb.Bot(self.cfg, [], client, self.store, [tg])
            self.assertEqual(bot.check_follows(), 2)
            self.assertIn("📉 Prissänkt: 1 200 → 900 kr", sent[0]["text"])
            self.assertEqual(bot.check_follows(), 0)                   # kollas igen först om en halvtimme
            self.store.db.execute("UPDATE follows SET checked = 0")
            client.body = listing_page(42, price="895.00")
            self.assertEqual(bot.check_follows(), 0)                   # bara växelkursen
            self.store.db.execute("UPDATE follows SET checked = 0")
            client.body = sold_page(42)
            self.assertEqual(bot.check_follows(), 2)
        self.assertIn("❌ Annonsen du följer är såld", sent[-1]["text"])
        self.assertNotIn("9", [p["chat_id"] for p in sent])                # bara medlemmar får besked
        self.assertEqual(self.store.follows(7), [])


class StatsTopicTests(unittest.TestCase):
    def test_stats_text(self):
        cfg = make_cfg()
        searches = [make_search(cfg, name="Moncler", brands={"Moncler": 3000}, tags=["Dunjacka"]),
                    make_search(cfg, name="Burberry", brands={"Burberry": 1000, "Burberrys": 1000}),
                    make_search(cfg, name="Nudie", brands={"Nudie": 400})]
        rows = [("Moncler", "Moncler", 1500, "SÅLD", 300), ("Moncler", "Moncler", 1200, "SÅLD", 900),
                ("Moncler", "Moncler", 900, None, None),
                ("Burberry", "Burberrys", 400, "SÅLD", 7200), ("Burberry", "Burberry", 300, "SÅLD", 3 * 3600),
                ("Nudie", "Nudie Jeans", 200, None, None), ("Nudie", "Nudie Jeans", 200, None, None),
                ("Nudie", "Nudie Jeans", 200, "SÅLD", 600), ("Nudie", "Nudie Jeans", 200, None, None)]
        text = vb.stats_text(rows, searches, cfg, "9/11")
        self.assertIn("<b>9 fynd, varav 5 sålda (55 %).</b>", text)
        self.assertIn("Hälften av de sålda såldes inom 15 min, med ≈ +720 kr i snittvinst.", text)
        self.assertIn("<b>👕 Per typ av plagg</b>\n• Dunjackor – 67 % sålda (2 av 3)", text)
        self.assertIn("🥇 Moncler – 67 % sålda (2 av 3) · hälften inom 5 min · ≈ +1 350 kr", text)   # minst 3 fynd
        self.assertIn("🥈 Nudie Jeans – 25 % sålda (1 av 4) · hälften inom 10 min · ≈ +200 kr", text)
        self.assertIn("🥇 Moncler – hälften inom 5 min (67 % sålda)", text)
        self.assertIn("🥈 Burberry – hälften inom 2 tim (100 % sålda)", text)
        self.assertIn("🥇 Moncler – ≈ +1 350 kr (67 % sålda)", text)
        self.assertIn("• Nudie Jeans – 25 % sålda (1 av 4)", text)
        self.assertNotIn("Burberrys", text)
        self.assertIn("Inga fynd än", vb.stats_text([], searches, cfg, "9/11"))

    def test_stats_page_is_computed_once_a_day(self):
        store = vb.Store(":memory:")
        self.addCleanup(store.db.close)
        cfg = make_cfg()
        bot = vb.Bot(cfg, [make_search(cfg)], FakeClient(), store, [])
        day = datetime(2026, 11, 9, 12, tzinfo=vb.STOCKHOLM)
        first = bot.stats_page(day)
        it = item(id=5)
        store.log_deal(vb.Deal(it, "Test", resale=400, cost=200, profit=200, roi=1))
        store.record_sent("-1001", 5, 5, "photo", "x", "u")
        self.assertEqual(bot.stats_page(day.replace(hour=20)), first)          # samma dag: oförändrad
        self.assertIn("1 fynd", bot.stats_page(day + vb.timedelta(days=1)))


class RemoveUnwatchedTests(unittest.TestCase):
    def test_posts_of_removed_brands_are_deleted(self):
        store = vb.Store(":memory:")
        self.addCleanup(store.db.close)
        cfg = make_cfg()
        for item_id, brand in ((1, "Nudie Jeans"), (2, "Mackage"), (3, "Carhartt WIP")):
            store.log_deal(vb.Deal(item(id=item_id, brand=brand), "x", resale=400, cost=200, profit=200, roi=1))
            store.record_sent("-1001", item_id, item_id, "photo", "x", "u")
        store.record_sent("7", 9, 2, "photo", "x", "u")                     # privat kopia till en bevakare
        store.record_sent("-1001", 50, 2, "photo", "x", "u")
        store.db.execute("UPDATE sent SET ts = ts - 3 * 86400 WHERE message_id = 50")   # för gammal för Telegram
        calls = []

        def post(url, payload, timeout=20):
            calls.append(payload)
            if payload["message_id"] == 3:
                raise vb.NotifyError(400, json.dumps({"description": "Bad Request: message can't be deleted"}))
            return {"ok": True, "result": True}

        bot = vb.Bot(cfg, [make_search(cfg)], FakeClient(), store, [])      # bevakar bara Nudie
        with mock.patch.object(vb, "http_post_json", side_effect=post), self.assertLogs("vinted-bot", "INFO") as logs:
            tg = vb.TelegramNotifier(TOKEN, "-1001", store=store)
            self.assertEqual(bot.remove_unwatched_deals(tg), 2)
            self.assertEqual(bot.remove_unwatched_deals(tg), 0)             # bara en gång
        self.assertEqual(sorted((c["chat_id"], c["message_id"]) for c in calls), [("-1001", 2), ("-1001", 3), ("7", 9)])
        self.assertIn("1 nekades av Telegram (Bad Request: message can't be deleted)", logs.output[0])


class PrivateWatchTests(unittest.TestCase):
    def test_split_max_price(self):
        self.assertEqual(vb.split_max_price("Colmar L max 800"), ("Colmar L", 800.0))
        self.assertEqual(vb.split_max_price("Colmar under 800 kr"), ("Colmar", 800.0))
        self.assertEqual(vb.split_max_price("Levis 501"), ("Levis 501", None))

    def test_covered_by_group(self):
        cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
        self.assertTrue(vb.covered_by_group("Moncler", searches))
        self.assertTrue(vb.covered_by_group("Stone Island", searches))
        self.assertFalse(vb.covered_by_group("Carhartt", searches))
        self.assertFalse(vb.covered_by_group("Rick Owens", searches))        # borttaget märke: privat sökning
        # Skorna söks per modell: gruppen täcker Nike Shox, men inte Nike i allmänhet eller Nike Dunk
        self.assertTrue(vb.covered_by_group("Nike Shox TL", searches))
        self.assertTrue(vb.covered_by_group("Valentino", searches))
        self.assertFalse(vb.covered_by_group("Adidas Samba", searches))       # borttagen
        self.assertFalse(vb.covered_by_group("Nike", searches))
        self.assertFalse(vb.covered_by_group("Nike Dunk", searches))
        self.assertFalse(vb.covered_by_group("Adidas Gazelle", searches))

    def test_unknown_brand_is_searched_and_sent_privately_only(self):
        store = vb.Store(":memory:")
        self.addCleanup(store.db.close)
        cfg = make_cfg()
        store.add_watch(7, "Rick Owens", [])
        store.add_watch(8, "Rick Owens", ["l"], max_price=1000)
        store.add_watch(9, "Nudie", [])                                    # finns i gruppen – ingen egen sökning
        store.add_watch(10, "Rick Owens", [])                              # har lämnat gruppen
        client = FakeClient()
        normal = [item(id=i, brand="Rick Owens", title="Rick Owens hoodie", price=2000, size="M") for i in range(1, 9)]
        client.pages = {1: normal}
        sent = []
        with mock.patch.object(vb, "http_post_json", side_effect=telegram_with_members(sent, {7, 8, 9})):
            tg = vb.TelegramNotifier(TOKEN, "-1001", store=store)
            bot = vb.Bot(cfg, [make_search(cfg)], client, store, [tg])
            self.assertEqual(bot.check_private_watches(), 0)                  # första gången: bara spara
            for key in ("rick owens",):
                store.set_setting(f"pw:last:{key}", "0")
            client.pages = {1: [item(id=20, brand="Rick Owens", title="Rick Owens dunjacka", price=900, size="L"),
                                item(id=21, brand="Rick Owens", title="Rick Owens tee", price=1900, size="L")] + normal}
            self.assertEqual(bot.check_private_watches(), 2)
        texts = [p.get("caption") or p.get("text") for p in sent]
        self.assertEqual([p["chat_id"] for p in sent], ["7", "8"])           # inget till gruppen, inget till 10
        self.assertTrue(store.watches_paused(10))                           # pausad tills hen är med igen
        self.assertIn("🔔 Rick Owens – 900 kr", texts[0])
        self.assertIn("kostar runt 2 000 kr på Vinted just nu (55 % under)", texts[0])
        self.assertIn("Din privata bevakning: Rick Owens (L), max 1 000 kr", texts[1])


class WatchEverythingTests(unittest.TestCase):
    """/bevaka … allt max 200: alla annonser upp till priset, eller bara det boten bedömer som bra fynd."""
    GROUP = "-1001"

    def setUp(self):
        self.cfg = make_cfg()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        self.search = make_search(self.cfg)                                   # gruppen bevakar Nudie
        self.sent = []
        patcher = mock.patch.object(vb, "http_post_json", side_effect=telegram_with_members(self.sent, {7, 8}))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = FakeClient()
        self.bot = vb.Bot(self.cfg, [self.search], self.client, self.store,
                          [vb.TelegramNotifier(TOKEN, self.GROUP, store=self.store)])
        self.bot._pause = lambda: None

    def look(self, *items):
        self.client.pages = {1: list(items)}
        self.store.db.execute("UPDATE settings SET value = '0' WHERE key LIKE 'pw:last:%'")
        self.sent.clear()
        self.bot.check_private_watches()
        return [(p["chat_id"], (p.get("caption") or p.get("text")).split("\n")[1]) for p in self.sent]

    def nudie(self, i, price, **kw):
        return item(id=i, brand="Nudie Jeans", title=f"Nudie {i}", price=price, total=price + 15, **kw)

    def test_parsing(self):
        self.assertEqual(vb.split_watch_all("Abercrombie & Fitch allt max 200"), ("Abercrombie & Fitch  max 200", True))
        self.assertEqual(vb.split_watch_all("Nudie max 200 allt"), ("Nudie max 200", True))
        self.assertEqual(vb.split_watch_all("Allsaints max 200"), ("Allsaints max 200", False))
        self.assertTrue(vb.watch_wants_all("allt", 200, True))
        self.assertFalse(vb.watch_wants_all(None, 200, True))                 # märke i gruppen: som förut tills man väljer
        self.assertTrue(vb.watch_wants_all(None, 200, False))
        self.assertFalse(vb.watch_wants_all("allt", None, True))

    def test_everything_up_to_the_price(self):
        self.store.add_watch(7, "Nudie", [], 200, "allt")
        self.store.add_watch(8, "Nudie", [], 200)                             # bara gruppens fynd
        old = [self.nudie(1, 150), self.nudie(2, 260)]
        self.assertEqual(self.look(*old), [])                                  # börjar tyst
        self.assertEqual(self.look(self.nudie(3, 199), self.nudie(4, 201), *old), [("7", "Nudie 3")])
        self.assertEqual(self.look(self.nudie(3, 199), self.nudie(4, 201), *old), [])
        self.assertEqual(self.look(self.nudie(3, 180), self.nudie(4, 190), *old), [("7", "Nudie 4")])   # sänkt till under 200
        self.assertIn("📉 Prissänkt från 201 kr", self.sent[0].get("caption") or self.sent[0].get("text"))

    def test_bargains_also_reach_watches_with_a_max_price(self):
        """Ett billigt plagg med liten vinst ska komma i bevakningen, men inte i gruppen."""
        self.store.add_watch(7, "Nudie", [], 200)                             # inget val gjort: 🎯 bara bra fynd
        self.store.add_watch(8, "Nudie", [])                                  # utan maxpris: bara gruppens fynd
        self.search.min_profit = 5000                                          # ingen vinst räcker
        cheap = [self.nudie(i, p) for i, p in ((1, 100), (2, 201), (3, 90))]
        self.bot.maybe_bargain(cheap[0], self.search)
        private = lambda: [(p["chat_id"], (p.get("caption") or p.get("text")).split("\n")[2]) for p in self.sent  # noqa: E731
                           if not str(p["chat_id"]).startswith("-")]
        self.assertEqual(private(), [("7", "Nudie 1")])
        self.bot.maybe_bargain(cheap[0], self.search)                          # samma annons i en sökning till
        self.assertEqual(len(private()), 1)
        self.bot.maybe_bargain(cheap[1], self.search)                          # för dyr för bevakningen
        self.bot.maybe_bargain(cheap[2], self.search)
        self.assertEqual(private(), [("7", "Nudie 1"), ("7", "Nudie 3")])

    def test_lost_private_message_is_sent_next_run(self):
        self.store.add_watch(7, "Nudie", [], 200, "allt")
        self.look(self.nudie(1, 150))
        real, broken = vb.TelegramNotifier.send_private, vb.urllib.error.URLError(ConnectionResetError(104, "reset"))
        with mock.patch.object(vb.TelegramNotifier, "send_private", side_effect=broken):
            self.assertEqual(self.look(self.nudie(2, 120), self.nudie(1, 150)), [])
        self.assertEqual([m.chat for _, m in self.store.pending()], ["7"])
        with mock.patch.object(vb.TelegramNotifier, "send_private", side_effect=broken):
            self.bot.flush_pending()                                           # fortfarande nere: ligger kvar
        self.assertEqual(len(self.store.pending()), 1)
        self.sent.clear()
        with mock.patch.object(vb.TelegramNotifier, "send_private", real):
            self.bot.flush_pending()
        self.assertEqual([p["chat_id"] for p in self.sent], ["7"])               # till medlemmen, aldrig till gruppen
        self.assertEqual(self.store.pending(), [])

    def test_blocked_or_uncertain_private_message_is_not_kept(self):
        for error in (vb.NotifyError(403, "Forbidden: bot was blocked"), TimeoutError()):
            self.assertFalse(self.bot.keep_for_later(vb.Message("x", [], ""), error, "7"))
        self.store.add_pending(vb.Message("x", [], "https://www.vinted.se/", chat="7"))
        with mock.patch.object(vb.TelegramNotifier, "send_private", side_effect=vb.NotifyError(403, "blocked")):
            self.bot.flush_pending()
        self.assertEqual(self.store.pending(), [])

    def test_garment_without_a_brand_uses_the_category(self):
        """"Stickade tröjor" gav aldrig något: ingen säljare skriver just de orden."""
        self.store.add_watch(7, "Stickade tröjor", ["m", "l"], 150, "allt")
        self.store.add_watch(8, "stickad tröja", [], 150, "allt")                    # samma sak: en gemensam sökning
        knit = lambda i, title, **kw: item(id=i, brand="Zara", title=title, price=90, **kw)       # noqa: E731
        with mock.patch.object(self.client, "fetch", wraps=self.client.fetch) as fetch:
            self.assertEqual(self.look(knit(1, "Beige strik")), [])                   # börjar tyst
        (search, _), kw = fetch.call_args
        self.assertEqual((search.query, search.price_cap(), kw["price_cap"]), ("", 150, True))
        self.assertIn(1815, search.catalog_ids)
        self.assertNotIn(267, search.catalog_ids)
        self.assertEqual(self.look(knit(2, "Sweter męski", size="M"), knit(3, "Lindbergh", size="S"),
                                   knit(4, "Czarna bluza z kapturem", size="M"), knit(1, "Beige strik")),
                         [("7", "Sweter męski"), ("8", "Sweter męski"), ("8", "Lindbergh")])

    def test_garment_with_a_brand(self):
        self.store.add_watch(7, "Superdry hoodies", [], 200, "allt")
        dry = lambda i, brand: item(id=i, brand=brand, title="Grå luvtröja", price=90)            # noqa: E731
        self.look(dry(1, "Superdry"))
        self.assertEqual(self.look(dry(2, "Superdry"), dry(3, "Zara"), dry(1, "Superdry")), [("7", "Grå luvtröja")])

    def test_split_garment(self):
        for query, want in {"Stickade tröjor": ("stickade tröjor", ""), "kabelstickad tröja": ("stickade tröjor", ""),
                            "Superdry hoodie": ("hoodies", "superdry"), "T-shirts": ("t-shirts", ""),
                            "Moncler": (None, "moncler"), "Tommy Jeans": (None, "tommy jeans"), "Polo Ralph Lauren": (None, "polo ralph lauren"),
                            "svarta jeans": ("jeans", "svarta"), "Stone Island jacka": ("jackor", "stone island")}.items():
            garment, rest = vb.split_garment(query)
            self.assertEqual((garment and garment.name, rest), want, query)
        self.assertTrue(vb.watch_matches("svarta jeans", [], item(brand="Levi's", title="Svart jeans")))
        self.assertFalse(vb.watch_matches("Diesel jeans", [], item(brand="Levi's", title="Svart jeans")))

    def test_watch_without_hits_is_told_once(self):
        self.store.add_watch(7, "Moncler rymddräkt", [], 200, "allt")
        other = item(id=50, brand="Diesel", title="Byxor")
        self.look(other)
        self.assertIn("Inga träffar på", self.sent[0]["text"])
        self.look(other)
        self.assertEqual(self.sent, [])
        import export_stats
        got = export_stats.private_wait(self.store.db, int(time.time()))
        self.assertEqual((got["sökningar"], got["utan_träffar"]), (1, 1))

    def test_burst_is_capped_with_a_link_to_the_rest(self):
        self.store.add_watch(7, "Nudie", [], 200, "allt")
        self.look(self.nudie(1, 150))
        got = self.look(*[self.nudie(i, 100) for i in range(10, 40)], self.nudie(1, 150))
        self.assertEqual(len(got), self.bot.PRIVATE_BURST + 1)
        self.assertIn("price_to=200", json.dumps(self.sent[-1]))

    def test_resumed_watch_starts_silently(self):
        self.store.add_watch(7, "Nudie", [], 200, "allt")
        self.look(self.nudie(1, 150))
        key = self.store.db.execute("SELECT key FROM settings WHERE key LIKE 'pw:last:%'").fetchone()[0]
        self.store.set_setting(key, str(int(time.time()) - 5 * 86400))              # borttagen och tillagd igen senare
        self.client.pages = {1: [self.nudie(i, 100) for i in range(2, 9)]}
        self.sent.clear()
        self.bot.check_private_watches()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.look(self.nudie(20, 100), self.nudie(2, 100)), [("7", "Nudie 20")])

    def test_two_matching_watches_send_one_message(self):
        self.store.add_watch(7, "Nudie", ["L"], 200, "allt")
        self.store.add_watch(7, "Nudie", ["L", "M"], 200, "allt")
        self.look(self.nudie(1, 150, size="L"))
        self.assertEqual(self.look(self.nudie(2, 150, size="L")), [("7", "Nudie 2")])

    def test_listings_that_do_not_match_are_remembered(self):
        self.store.add_watch(7, "Nudie", [], 200, "allt")
        other = [item(id=50, brand="Diesel", title="Byxor")]
        self.look(*other)
        self.client.calls.clear()
        self.look(*other)
        self.assertEqual(self.client.calls, [1])                                    # bläddrar inte vidare i onödan

    def test_group_deals_respect_the_max_price_and_are_not_sent_twice(self):
        self.store.add_watch(7, "Nudie", [], 200, "allt")
        self.store.add_watch(8, "Nudie", [], 200)
        deal = lambda i, price: vb.Deal(self.nudie(i, price), "Test", resale=500, cost=price, profit=200, roi=1)  # noqa: E731
        notify = lambda d: (self.sent.clear(), self.bot.notify_watchers(d, vb.deal_message(d, self.cfg)))[1]      # noqa: E731
        self.look(self.nudie(1, 150))
        self.assertEqual(notify(deal(5, 250)), 0)                              # över maxpriset: ignorerades förut
        self.assertEqual(notify(deal(6, 190)), 2)
        self.assertEqual(self.look(self.nudie(6, 190), self.nudie(1, 150)), [])  # 7 har redan fått den
        self.assertEqual(self.look(self.nudie(9, 120), self.nudie(1, 150)), [("7", "Nudie 9")])
        self.assertEqual(notify(deal(9, 120)), 1)                              # 7 fick den nyss, 8 inte
        self.assertEqual(self.sent[0]["chat_id"], "8")

    def test_command_and_buttons(self):
        api = MembersTelegram(members=(7, 8))
        lis = vb.LegitListener(TOKEN, self.db, self.cfg, [self.search], {}, fixed_chat=self.GROUP, api=api)

        def say(n, text):
            self.sent.clear()
            lis.last_command.clear()
            api.updates = [[tg_msg(n, 7, text, 7, 100, chat_type="private")]]
            lis.poll(self.store)
            return self.sent[-1]

        def press(n, data, user=7):
            self.sent.clear()
            lis.handle({"update_id": n, "callback_query": {"id": "q", "data": data, "from": {"id": user},
                                                           "message": {"message_id": 1, "chat": {"id": user, "type": "private"}}}},
                       self.store)

        self.assertIn("Skriv också ett maxpris", say(1, "/bevaka Nudie allt")["text"])
        reply = say(2, "/bevaka Nudie max 200")
        self.assertIn("gruppens fynd här, privat, direkt när de kommer – de som kostar högst 200 kr", reply["text"])
        (watch_id, *_), = self.store.watches(7)
        self.assertEqual([r[0]["callback_data"] for r in reply["reply_markup"]["inline_keyboard"]],
                         [f"watch:allt:{watch_id}", f"watch:fynd:{watch_id}"])
        press(3, f"watch:allt:{watch_id}", user=8)                             # någon annans bevakning
        self.assertEqual(self.store.watch_modes(), {})
        press(4, f"watch:allt:{watch_id}")
        self.assertEqual(self.store.watch_modes(), {watch_id: "allt"})
        self.assertIn("varje ny annons som kostar högst 200 kr", self.sent[-1]["text"])
        self.assertIn("1. Nudie, max 200 kr – 📦 allt", say(5, "/bevakningar")["text"])
        press(6, f"watch:fynd:{watch_id}")
        self.assertIn("🎯 bara bra fynd", say(7, "/bevakningar")["text"])
        self.assertIn("alla nya annonser som kostar högst 150 kr", say(8, "/bevaka Nudie allt max 150")["text"])
        self.assertEqual(len(self.store.watches(7)), 1)                        # byter ut den gamla
        self.assertEqual(list(self.store.watch_max_prices(7).values()), [150])


class BugHuntTests(unittest.TestCase):
    """Fel som hittades i genomgången 21/12 – ett test per fel."""

    def setUp(self):
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)

    def deals(self, n, age_days, status=None, first=1):
        ts = int(time.time() - age_days * 86400)
        for i in range(first, first + n):
            self.store.log_deal(vb.Deal(item(id=i), "Test", resale=400, cost=200, profit=200, roi=1))
            self.store.record_sent("-1001", i, i, "photo", "x", "u")
            self.store.db.execute("UPDATE deals SET ts = ? WHERE item_id = ?", (ts, i))
            self.store.db.execute("UPDATE sent SET ts = ?, status = ?, sold_after = ? WHERE item_id = ?",
                                  (ts, status, 600 if status else None, i))

    def test_sold_deals_still_count_after_the_cleanup(self):
        now = int(time.time())
        self.deals(10, 20, "SÅLD")
        self.deals(10, 3, "SÅLD", first=11)
        self.store.prune()
        self.assertEqual(self.store.search_outcomes("Test", now - 30 * 86400, now), (20, 20, 600))
        self.assertEqual([r[3] for r in self.store.deal_outcomes(now - 30 * 86400)], ["SÅLD"] * 20)

    def test_deals_without_a_saved_post_are_not_counted_as_unsold(self):
        now = int(time.time())
        self.deals(4, 3, "SÅLD")
        self.deals(4, 20, None, first=5)
        self.store.db.execute("DELETE FROM sent WHERE item_id >= 5")                # städades bort av den gamla versionen
        self.assertEqual(self.store.search_outcomes("Test", now - 30 * 86400, now)[:2], (4, 4))
        self.assertEqual(len(self.store.deal_outcomes(now - 30 * 86400)), 4)

    def test_sold_wins_over_a_deleted_copy(self):
        self.deals(1, 1, "RADERAD")
        self.store.record_sent("-1001", 99, 1, "photo", "x", "u")
        self.store.db.execute("UPDATE sent SET status = 'SÅLD', sold_after = 60 WHERE message_id = 99")
        self.assertEqual(self.store.deal_outcomes(0)[0][3:], ("SÅLD", 60))

    def test_old_posts_are_not_checked_again(self):
        self.deals(1, 20)
        self.deals(1, 1.1, first=2)
        self.assertEqual([r[2] for r in self.store.due_sold_checks(10)], [2])

    def test_a_failing_alarm_does_not_stop_the_other_jobs(self):
        bot = vb.Bot(make_cfg(), [], FakeClient(), self.store, [])
        ran = []
        with mock.patch.object(bot, "job_result", side_effect=sqlite3.OperationalError("database is locked")), \
                mock.patch.object(bot, "check_subscriptions", side_effect=lambda: ran.append(1)), \
                self.assertLogs("vinted-bot", "WARNING"):
            bot.try_daily_summary()
        self.assertEqual(ran, [1])

    def test_update_json_keeps_what_others_saved(self):
        self.store.set_setting("k", json.dumps({"a": 1, "b": 2}))
        self.assertEqual(self.store.update_json("k", b=3), {"a": 1, "b": 3})
        self.assertEqual(json.loads(self.store.get_setting("k")), {"a": 1, "b": 3})


class DiscordBugHuntTests(unittest.TestCase):
    PNG = [{"url": "https://cdn.example/k.png", "content_type": "image/png"}]

    def setUp(self):
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.posts, self.inbox, self.fail = [], {}, {}
        self.on_read = None
        self.lis = vb.DiscordListener("tok", Path(":memory:"), make_cfg(), [], api=self.api)
        self.to_owner = []
        outer = self

        class Telegram:
            def owner(self, store):
                return "1"

            def to_applications(self, store, method, payload):
                outer.to_owner.append((method, payload))
                return True
        self.lis.telegram = Telegram()

    def api(self, token, method, path, payload=None, timeout=20):
        if path == "/users/@me/guilds":
            return [{"id": "9"}]
        thread = path.split("/")[2]
        if method == "GET" and "/messages?" in path:
            if self.on_read:
                self.on_read()
            after = int(path.split("after=")[1].split("&")[0])
            return [m for m in self.inbox.get(thread, []) if int(m["id"]) > after]
        if method == "POST":
            if thread in self.fail:
                raise vb.NotifyError(self.fail[thread], "{}")
            self.posts.append((thread, payload["content"]))
        return {}

    def buyer(self, user, **kw):
        self.store.set_setting(f"dpay:user:{user}", json.dumps({
            "thread": f"5{user}", "name": f"Köpare {user}", "status": "betalar", "last": "1", "since": int(time.time()),
            "owner_added": True, **kw}))

    def state(self, user):
        return json.loads(self.store.get_setting(f"dpay:user:{user}"))

    def test_approval_while_the_thread_is_read_is_not_lost(self):
        self.buyer(7, status="väntar")
        self.on_read = lambda: self.store.update_json("dpay:user:7", status="godkänd", link="https://t.me/+x", notify=True)
        self.inbox["57"] = [{"id": "20", "content": "hej?", "author": {"id": "7"}}]
        self.lis.check_purchases(self.store)
        self.assertEqual((self.state(7)["status"], self.state(7)["notify"]), ("godkänd", True))
        self.on_read = None
        self.lis.check_purchases(self.store)
        self.assertIn("https://t.me/+x", self.posts[-1][1])
        self.assertFalse(self.state(7)["notify"])

    def test_error_after_a_screenshot_does_not_send_it_twice(self):
        self.buyer(7)
        self.inbox["57"] = [{"id": "20", "content": "", "author": {"id": "7"}, "attachments": self.PNG}]
        self.fail["57"] = 500
        for _ in range(3):
            try:
                self.lis.check_purchases(self.store)
            except vb.NotifyError:
                pass
        self.assertEqual(len(self.to_owner), 1)
        self.assertEqual(self.state(7)["status"], "väntar")

    def test_one_broken_thread_does_not_block_the_other_buyers(self):
        self.buyer(7, status="godkänd", link="https://t.me/+a", notify=True)
        self.buyer(8, status="godkänd", link="https://t.me/+b", notify=True)
        self.fail["57"] = 500
        with self.assertRaises(vb.NotifyError):
            self.lis.check_purchases(self.store)
        self.assertEqual([t for t, _ in self.posts], ["58"])
        self.assertTrue(self.state(7)["notify"])                                    # nytt försök nästa gång

    def test_owner_gets_the_link_when_the_thread_is_deleted(self):
        self.buyer(7, status="godkänd", link="https://t.me/+a", notify=True)
        self.fail["57"] = 404
        self.lis.check_purchases(self.store)
        self.lis.check_purchases(self.store)
        (_, message), = self.to_owner                                               # bara en gång
        self.assertIn("https://t.me/+a", message["text"])

    def test_waiting_payment_can_be_approved_after_a_week(self):
        self.buyer(7, status="väntar", since=int(time.time()) - 9 * 86400)
        self.buyer(8, since=int(time.time()) - 9 * 86400)
        self.lis.check_purchases(self.store)
        self.assertEqual((self.state(7)["status"], self.state(8)["status"]), ("väntar", "gammal"))

    def test_someone_who_left_does_not_block_the_others_roles(self):
        self.store.set_setting("discord:channel:välj-roller", "60")
        given = []
        many = [{"id": str(i)} for i in range(1000, 1130)]

        def api(token, method, path, payload=None, timeout=20):
            if path == "/users/@me/guilds":
                return [{"id": "9"}]
            if path.endswith("/pins"):
                return [{"id": "5", "author": {"bot": True}}]
            if path.endswith("/roles"):
                return [{"id": "600", "name": vb.REACTION_ROLES["👖"]}]
            if "/reactions/" in path:
                after = int(path.split("after=")[1]) if "after=" in path else 0
                return [u for u in many if int(u["id"]) > after][:100]
            if method == "PUT":
                if "/members/1003/" in path:
                    raise vb.NotifyError(404, "{}")
                given.append(path.split("/")[4])
            return []
        self.lis.api = api
        self.lis.sync_reaction_roles(self.store)
        self.assertEqual(len(given), 129)                                          # alla utom den som lämnat
        self.assertEqual(self.lis.sync_reaction_roles(self.store), 0)
        # Den som kommer tillbaka får sina roller igen
        self.store.set_setting("discord:gate:done", json.dumps(["1005", "1006"]))
        given.clear()
        self.lis.welcome({"id": "1", "author": {"id": "1005"}}, "33", self.store)
        self.assertEqual(json.loads(self.store.get_setting("discord:gate:done")), ["1006"])
        self.lis.sync_reaction_roles(self.store)
        self.assertEqual(given, ["1005"])


class SpareTimeTests(unittest.TestCase):
    def test_hot_searches_run_again_until_the_spare_time_is_used(self):
        store = vb.Store(":memory:")
        self.addCleanup(store.db.close)
        cfg = make_cfg(market_check=False)
        searches = [make_search(cfg, name=n, hot=(n == "A")) for n in ("A", "B")]
        client = NamedClient()
        bot = vb.Bot(cfg, searches, client, store, [])
        clock = [0.0]

        def tick():
            clock[0] += 10
            return clock[0]

        with mock.patch.object(vb.time, "monotonic", side_effect=tick), mock.patch.object(bot, "_pause"):
            bot.spare_end = 200
            with self.assertLogs("vinted-bot", "INFO"):
                bot.use_spare_time()
        self.assertGreaterEqual(client.searched.count("A"), 3)
        self.assertNotIn("B", client.searched)
        bot.spare_end = None
        self.assertEqual(bot.use_spare_time(), 0)                        # lokalt, utan --lyssna: ingen extra tid


class TagEveryoneTests(unittest.TestCase):
    GROUP = "-1001"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        self.sent = []
        patcher = mock.patch.object(vb, "http_post_json", side_effect=lambda url, payload, timeout=20: self.sent.append(payload) or {})
        patcher.start()
        self.addCleanup(patcher.stop)

        class AdminTelegram(MembersTelegram):
            def __call__(api, token, method, params=None, timeout=35):
                if method == "getChatMember":
                    return {"status": "creator" if params["user_id"] == 1 else "member"}
                return super().__call__(token, method, params, timeout)

        self.api = AdminTelegram()
        self.listener = vb.LegitListener(TOKEN, self.db, make_cfg(), [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                         api=self.api, client=FakeListingClient(listing_page(42424242)))

    def say(self, update_id, text, user, name):
        msg = tg_msg(update_id, int(self.GROUP), text, user, 100, chat_type="supergroup")
        msg["message"]["from"]["first_name"] = name
        self.api.updates = [[msg]]
        self.listener.poll(self.store)

    def test_admin_tags_everyone_the_bot_has_seen(self):
        self.say(1, "hej", 2, "Kalle")
        self.say(2, "tjena", 3, "Lisa <3")
        self.say(3, "/alla Nya fynd ikväll!", 4, "Olle")            # inte admin: inget händer
        self.assertEqual(self.sent, [])
        self.say(4, "/alla Nya fynd ikväll!", 1, "Emil")
        (post,) = self.sent
        self.assertTrue(post["text"].startswith("📣 Nya fynd ikväll!\n\n"))
        self.assertIn('<a href="tg://user?id=2">Kalle</a>', post["text"])
        self.assertIn('<a href="tg://user?id=3">Lisa &lt;3</a>', post["text"])
        self.assertIn('tg://user?id=4', post["text"])                 # Olle har också skrivit
        self.assertNotIn('tg://user?id=1"', post["text"])             # inte avsändaren själv

    def test_members_who_leave_are_forgotten(self):
        self.say(1, "hej", 2, "Kalle")
        left = tg_msg(2, int(self.GROUP), "", 9, 100, chat_type="supergroup")
        left["message"]["left_chat_member"] = {"id": 2, "first_name": "Kalle"}
        self.api.updates = [[left]]
        self.listener.poll(self.store)
        self.assertEqual([m[0] for m in self.store.members(self.GROUP)], [9])


class OwnerAlarmTests(unittest.TestCase):
    def setUp(self):
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.sent = []
        patcher = mock.patch.object(vb, "http_post_json", side_effect=lambda url, payload, timeout=20: self.sent.append(payload) or
                                    {"ok": True, "result": {"message_id": 1}})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tg = vb.TelegramNotifier(TOKEN, "-1001", fallback_chat="7", store=self.store)
        self.bot = vb.Bot(make_cfg(), [], FakeClient(), self.store, [self.tg])
        self.now = 1_800_000_000.0

    def test_gap_between_runs(self):
        self.assertEqual(self.bot.owner_alarms(self.now), [])
        self.assertEqual(self.bot.owner_alarms(self.now + 600), [])
        self.assertEqual(self.bot.owner_alarms(self.now + 600 + 3 * 3600), ["🚨 Boten stod still"])
        self.assertEqual(self.sent[-1]["chat_id"], "7")                       # privat till ägaren, inte gruppen
        self.assertIn("(3 tim)", self.sent[-1]["text"])

    def test_blocked_three_cycles_in_a_row_and_recovery(self):
        self.bot.cycle_blocked = True
        results = [self.bot.owner_alarms(self.now + 600 * i) for i in range(4)]
        self.assertEqual(results, [[], [], ["🚨 Vinted spärrar boten"], []])   # en gång, inte varje varv
        self.bot.cycle_blocked = False
        self.assertEqual(self.bot.owner_alarms(self.now + 3000), ["✅ Vinted släpper igenom boten igen"])
        self.assertEqual(self.bot.owner_alarms(self.now + 3600), [])

    def test_no_deals_for_a_long_time_once_a_day(self):
        self.store.log_deal(vb.Deal(item(id=5), "Test", resale=400, cost=200, profit=200, roi=1))
        self.store.db.execute("UPDATE deals SET ts = ?", (int(self.now) - 13 * 3600,))
        self.assertEqual(self.bot.owner_alarms(self.now), ["🚨 Inga fynd på länge"])
        self.assertEqual(self.bot.owner_alarms(self.now + 600), [])
        self.assertIn("13 tim", self.sent[-1]["text"])

    def test_can_be_turned_off(self):
        bot = vb.Bot(make_cfg(owner_alarms=False), [], FakeClient(), self.store, [self.tg])
        bot.owner_alarms(self.now)
        self.assertEqual(bot.owner_alarms(self.now + 5 * 3600), [])


class CleanDealTopicTests(unittest.TestCase):
    GROUP = "-1001"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        self.store.set_setting(f"topic:{self.GROUP}:Jeans", "500")
        self.store.set_setting(f"topic:{self.GROUP}:💬 Snack", "600")
        self.sent = []

        def post(url, payload, timeout=20):
            self.sent.append((url.rsplit("/", 1)[1], payload))
            return {"ok": True, "result": True}

        patcher = mock.patch.object(vb, "http_post_json", side_effect=post)
        patcher.start()
        self.addCleanup(patcher.stop)

        class Telegram(MembersTelegram):
            def __call__(api, token, method, params=None, timeout=35):
                if method == "getChatMember":
                    return {"status": "creator" if params["user_id"] == 1 else "member"}
                return super().__call__(token, method, params, timeout)

        self.api = Telegram()
        self.items = [item(id=i, brand="Moncler", title="Moncler Maya", price=1000 * i) for i in range(1, 7)]
        self.listener = vb.LegitListener(TOKEN, self.db, make_cfg(), [], LEGIT_TIPS, fixed_chat=self.GROUP,
                                         api=self.api, client=CatalogClient(self.items))

    def say(self, update_id, text, user=2, thread=500, **extra):
        msg = tg_msg(update_id, int(self.GROUP), text, user, 100, chat_type="supergroup")
        msg["message"].update(message_id=update_id, message_thread_id=thread, is_topic_message=True, **extra)
        msg["message"]["from"]["first_name"] = "Kalle"
        self.api.updates = [[msg]]
        self.listener.last_command.clear()
        self.listener.poll(self.store)

    def test_chatter_in_a_deal_topic_is_removed_with_one_hint(self):
        self.say(1, "någon som vet om den är äkta?")
        self.say(2, "hallå?")
        self.assertEqual([m for m, _ in self.sent], ["deleteMessage", "sendMessage", "deleteMessage"])   # en tillsägelse
        hint = self.sent[1][1]
        self.assertEqual(hint["message_thread_id"], 600)                    # i Snack
        self.assertIn('<a href="tg://user?id=2">Kalle</a>: fynd-flikarna är bara för fynd', hint["text"])

    def test_commands_are_answered_in_general_instead(self):
        self.say(1, "/pris Moncler Maya")
        (m1, deleted), (m2, answer) = self.sent
        self.assertEqual((m1, deleted["message_id"], m2), ("deleteMessage", 1, "sendMessage"))
        self.assertNotIn("message_thread_id", answer)                       # svaret hamnar i General
        self.assertIn("Median", answer["text"])

    def test_price_topic_answers_plain_text(self):
        self.store.set_setting(f"topic:{self.GROUP}:💰 Prischeck", "700")
        self.say(1, "Moncler Maya", thread=700)
        ((method, answer),) = self.sent
        self.assertEqual((method, answer["message_thread_id"]), ("sendMessage", 700))
        self.assertIn("Median", answer["text"])
        self.sent.clear()
        self.say(2, "snygg!", thread=700, reply_to_message={"message_id": 5, "from": {"id": 3, "is_bot": False}})
        self.say(3, "Moncler Maya", thread=600)                              # Snack: ingen prischeck
        self.assertEqual(self.sent, [])

    def test_sales_are_celebrated_in_the_wins_topic(self):
        self.store.set_setting(f"topic:{self.GROUP}:🏆 Vinster", "800")
        self.say(1, "/sald 1200 400", thread=600)                           # i Snack
        (_, answer), (_, cheer) = self.sent
        self.assertEqual((answer["message_thread_id"], cheer["message_thread_id"]), (600, 800))
        self.assertIn("Kalle sålde ett plagg för 1 200 kr – +800 kr i vinst!", cheer["text"])
        self.sent.clear()
        self.say(2, "/sald 1500 400", thread=800)                           # i Vinster: bara ett svar
        self.assertEqual(len(self.sent), 1)

    def test_admins_snack_and_replies_to_deals_are_left_alone(self):
        self.say(1, "Ny regel i gruppen", user=1)                            # admin
        self.say(2, "tjena", thread=600)                                     # Snack
        self.say(3, "/sald")                                                 # svar på fynd hör hemma i fliken
        self.assertEqual([m for m, _ in self.sent], ["sendMessage"])        # bara svaret på /sald
        self.assertEqual(self.sent[0][1]["message_thread_id"], 500)


class JoinRequestTests(unittest.TestCase):
    """Ansökningslänken: ansökan -> skärmdump på betalningen -> ägaren släpper in eller nekar."""
    GROUP = "-1001"
    OWNER = 1

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "bot.db"
        self.store = vb.Store(self.db)
        self.addCleanup(self.store.db.close)
        key = vb.telegram_chat_key(TOKEN)
        self.store.set_setting(key, self.GROUP)
        self.store.set_setting(key + ":owner", str(self.OWNER))
        self.store.set_setting(key + ":private", str(self.OWNER))
        self.sent = []
        self.fail = {}

        def post(url, payload, timeout=20):
            method = url.rsplit("/", 1)[1]
            self.sent.append((method, payload))
            if method in self.fail:
                raise vb.NotifyError(400, json.dumps({"ok": False, "description": self.fail[method]}))
            if method == "createChatInviteLink":
                return {"ok": True, "result": {"invite_link": "https://t.me/+ansok"}}
            return {"ok": True, "result": {"message_id": 9}}

        patcher = mock.patch.object(vb, "http_post_json", side_effect=post)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api = MembersTelegram(members=(self.OWNER,))
        self.listener = vb.LegitListener(TOKEN, self.db, make_cfg(), [], LEGIT_TIPS, api=self.api, client=FakeClient())

    def poll(self, update):
        self.api.updates = [[update]]
        self.listener.last_command.clear()
        self.listener.poll(self.store)

    def request(self, update_id=1, user=7):
        self.poll({"update_id": update_id, "chat_join_request": {
            "chat": {"id": int(self.GROUP), "type": "supergroup", "title": "VintedSnipes"},
            "from": {"id": user, "first_name": "Kalle", "username": "kalle"}, "user_chat_id": user, "date": 100}})

    def private(self, update_id, user, text=None, **extra):
        msg = tg_msg(update_id, user, text, user, 100)
        if text is None:
            del msg["message"]["text"]
        msg["message"].update(message_id=50 + update_id, **extra)
        msg["message"]["from"].update(first_name="Kalle", username="kalle")
        self.poll(msg)

    def press(self, update_id, data, user=OWNER):
        self.poll({"update_id": update_id, "callback_query": {
            "id": "q", "data": data, "from": {"id": user},
            "message": {"message_id": 9, "chat": {"id": self.OWNER, "type": "private"}}}})

    def test_owner_sets_the_tiktok_account(self):
        self.private(1, 4242, "/tiktok nagon")
        self.assertFalse(self.store.get_setting("tiktok:account"))
        for n, (text, want) in enumerate((("/tiktok @Vinted.Snipes", "vinted.snipes"), ("/tiktok https://www.tiktok.com/@snipes_1?lang=sv", "snipes_1"),
                           ("/tiktok åäö !", "snipes_1"), ("/tiktok", "snipes_1"), ("/tiktok av", "")), 2):
            self.private(n, self.OWNER, text)
            self.assertEqual(self.store.get_setting("tiktok:account"), want)

    def test_whole_flow_from_link_to_approved(self):
        self.private(1, self.OWNER, "/betalinfo Swisha 99 kr till 070-123 45 67")
        self.assertIn("Betalinfo sparad", self.sent[-1][1]["text"])
        self.private(2, self.OWNER, "/länk")
        method, link = self.sent[-2]
        self.assertEqual((method, link["creates_join_request"]), ("createChatInviteLink", True))
        self.assertIn("https://t.me/+ansok", self.sent[-1][1]["text"])
        self.sent.clear()
        self.request(3)
        (_, to_applicant), (_, to_owner) = self.sent
        self.assertEqual(to_applicant["chat_id"], 7)
        self.assertIn("Swisha 99 kr till 070-123 45 67", to_applicant["text"])
        self.assertEqual(to_owner["chat_id"], str(self.OWNER))
        self.assertIn("Ny ansökan", to_owner["text"])
        self.sent.clear()
        self.private(4, 7, "hej, hur gör jag?")                          # text i stället för bild: instruktionerna igen
        self.assertIn("skärmdump på betalningen", self.sent[-1][1]["text"])
        self.private(5, 7, photo=[{"file_id": "x"}])                        # skärmdumpen
        method, copy = self.sent[-2]
        self.assertEqual((method, copy["chat_id"], copy["from_chat_id"], copy["message_id"]),
                         ("copyMessage", str(self.OWNER), "7", 55))
        self.assertEqual(copy["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "join:ok:7")
        self.assertIn("Skärmdumpen är skickad", self.sent[-1][1]["text"])
        self.sent.clear()
        self.press(6, "join:ok:7")
        self.assertEqual(self.sent[0], ("approveChatJoinRequest", {"chat_id": self.GROUP, "user_id": 7}))
        self.assertIn("Välkommen", self.sent[1][1]["text"])
        self.assertEqual(self.sent[2][0], "editMessageReplyMarkup")
        self.assertEqual(self.store.join_request(7)[2], "insläppt")
        self.sent.clear()
        self.press(7, "join:ok:7")                                          # dubbeltryck: inget nytt anrop
        self.assertNotIn("approveChatJoinRequest", [m for m, _ in self.sent])

    def test_referral_code_gives_half_price_in_the_application(self):
        code = self.store.add_referral_code("discord-7")
        self.request()
        self.sent.clear()
        self.private(2, 7, f"min kod: {code.lower()}")
        self.assertIn("Rabattkoden gäller", self.sent[-1][1]["text"])
        self.private(3, 7, photo=[{"file_id": "x"}])
        method, copy = self.sent[-2]
        self.assertEqual(method, "copyMessage")
        self.assertIn(f"Ska ha betalat: <b>75 kr</b> (rabattkod {code})", copy["caption"])
        self.private(4, 8, "hej")                                           # ingen ansökan: inget svar
        self.request(5, user=9)
        self.private(6, 9, code)                                            # redan använd av någon annan
        self.assertIn("Ingen giltig rabattkod", self.sent[-1][1]["text"])
        self.assertIn("150 kr", self.sent[-1][1]["text"])

    def test_invalid_discount_code_gets_an_error_and_the_owner_is_warned(self):
        self.request()
        for i, text in enumerate(["VIP50", "rabattkod VIP50-ABC", "jag har en kod"], start=2):
            self.sent.clear()
            self.private(i, 7, text)
            self.assertIn("Ingen giltig rabattkod", self.sent[-1][1]["text"])
            self.assertIn("VIP50-K7Q2MX", self.sent[-1][1]["text"])
        self.assertIsNone(self.store.get_setting("join:discount:7"))
        self.sent.clear()
        self.private(9, 7, photo=[{"file_id": "x"}], caption="swishade 75 kr")  # betalat halva utan kod
        method, copy = self.sent[-2]
        self.assertIn("Ska ha betalat: <b>150 kr</b> – ingen giltig rabattkod", copy["caption"])
        self.assertIn("inte gäller", copy["caption"])
        self.assertIn("Ingen giltig rabattkod", self.sent[-1][1]["text"])     # köparen får också veta

    def test_screenshot_without_code_shows_full_price_to_the_owner(self):
        self.request()
        self.sent.clear()
        self.private(2, 7, photo=[{"file_id": "x"}])
        method, copy = self.sent[-2]
        self.assertIn("Ska ha betalat: <b>150 kr</b>", copy["caption"])
        self.assertNotIn("inte gäller", copy["caption"])
        self.assertNotIn("rabattkod", self.sent[-1][1]["text"].lower())

    def test_code_written_on_the_screenshot_counts(self):
        code = self.store.add_referral_code("discord-7")
        self.request()
        self.sent.clear()
        self.private(2, 7, photo=[{"file_id": "x"}], caption=f"kod {code}")
        method, copy = self.sent[-2]
        self.assertIn(f"Ska ha betalat: <b>75 kr</b> (rabattkod {code})", copy["caption"])

    def test_applications_go_to_their_own_chat(self):
        admin = {"update_id": 1, "message": {"message_id": 1, "date": 100, "text": "/ansokningar",
                                             "chat": {"id": -900, "type": "group", "title": "Ansökningar"},
                                             "from": {"id": self.OWNER}}}
        self.poll(admin)
        self.assertEqual(self.store.get_setting("join:admin_chat"), "-900")
        self.assertIn("Ansökningschatt", self.sent[0][1]["text"])
        self.assertIn("Inga ansökningar väntar", self.sent[-1][1]["text"])
        self.sent.clear()
        self.request(2)
        (_, to_applicant), (_, notice) = self.sent
        self.assertEqual((to_applicant["chat_id"], notice["chat_id"]), (7, "-900"))  # inte i ägarens privata chatt
        self.private(3, 7, photo=[{"file_id": "x"}])
        self.assertEqual([p["chat_id"] for m, p in self.sent if m == "copyMessage"], ["-900"])
        self.sent.clear()
        self.private(4, self.OWNER, "/ansokningar")                           # lista privat också
        listing = self.sent[-1][1]
        self.assertIn("1 ansökan väntar", listing["text"])
        self.assertEqual(listing["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "join:ok:7")
        self.sent.clear()
        self.fail["copyMessage"] = "Forbidden: bot was kicked from the group chat"   # boten borttagen därifrån
        with self.assertLogs("vinted-bot", "WARNING"):
            self.private(5, 7, photo=[{"file_id": "y"}])
        self.assertEqual([p["chat_id"] for m, p in self.sent if m == "copyMessage"], ["-900", str(self.OWNER)])

    def test_no_trial_week_when_turned_off(self):
        self.listener.cfg = make_cfg(trial_days=False)
        self.request(1)
        self.assertNotIn("Provvecka", self.sent[0][1]["text"])
        datas = [b["callback_data"] for row in self.sent[1][1]["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(datas, ["join:ok:7", "join:no:7"])

    def test_trial_week_from_application_to_upgrade(self):
        self.listener.cfg = make_cfg(trial_days=7)
        self.request(1)
        self.assertIn("Provvecka: 49 kr för 7 dagar", self.sent[0][1]["text"])     # i instruktionerna
        self.private(2, 7, photo=[{"file_id": "x"}], caption="provvecka")
        copy = [p for m, p in self.sent if m == "copyMessage"][-1]
        self.assertIn("Vill ha <b>provvecka</b>", copy["caption"])
        datas = [b["callback_data"] for row in copy["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(datas, ["join:ok:7", "join:trial:7", "join:no:7"])
        self.sent.clear()
        self.press(3, "join:trial:7")
        self.assertEqual(self.sent[0][0], "approveChatJoinRequest")
        self.assertIn("Välkommen till din provvecka", self.sent[1][1]["text"])
        group, plan, expires = self.store.membership(7)
        self.assertEqual((group, plan), (self.GROUP, "provvecka"))
        self.assertAlmostEqual(expires - vb.time.time(), 7 * 86400, delta=60)
        self.sent.clear()
        self.private(4, 7, photo=[{"file_id": "y"}])                           # betalar för medlemskap
        copy = [p for m, p in self.sent if m == "copyMessage"][-1]
        self.assertIn("Vill bli medlem efter provveckan", copy["caption"])
        self.press(5, "join:upgrade:7")
        self.assertEqual(self.store.membership(7)[1], "medlem")
        self.assertIn("Nu är du medlem", self.sent[-2][1]["text"])
        self.request(6, user=7)                                                 # ansöker igen senare
        self.assertTrue(any("Har haft provvecka förut" in p.get("text", "") for _, p in self.sent))

    def test_giveaway_code_lets_the_winner_in_without_paying(self):
        code = self.store.add_giveaway_code("7", "2026-v49")
        self.request(1)
        self.sent.clear()
        self.private(2, 7, f"jag vann! {code.lower()}")
        self.assertEqual(self.sent[0], ("approveChatJoinRequest", {"chat_id": self.GROUP, "user_id": 7}))
        self.assertIn("Grattis – du är insläppt", self.sent[1][1]["text"])
        self.assertIn("Giveaway-vinst inlöst", self.sent[2][1]["text"])
        group, plan, expires = self.store.membership(7)
        self.assertEqual(plan, "vinst")
        self.assertAlmostEqual(expires - vb.time.time(), 30 * 86400, delta=60)
        self.assertEqual(self.store.join_request(7)[2], "insläppt")
        self.request(3, user=8)
        self.private(4, 8, code)                                                 # redan använd
        self.assertIn("redan använd", self.sent[-1][1]["text"])
        self.sent.clear()
        self.private(5, 9, code)                                                 # har inte ansökt
        self.assertIn("ansök först", self.sent[-1][1]["text"])
        self.api.members.add(9)
        self.listener.members.clear()
        self.private(6, 9, code)                                                 # redan medlem
        self.assertIn("ge koden till en vän", self.sent[-1][1]["text"])

    def test_old_applications_can_be_listed(self):
        self.private(1, self.OWNER, "/ansokningar alla")
        self.assertIn("Inga ansökningar än", self.sent[-1][1]["text"])
        code = self.store.add_referral_code("discord-7")
        self.request(2, user=7)
        self.private(3, 7, code)                                            # 7 använder rabattkod
        self.press(4, "join:ok:7")
        self.request(5, user=8)
        self.press(6, "join:no:8")
        self.request(7, user=9)                                             # väntar fortfarande
        self.sent.clear()
        self.private(8, self.OWNER, "/ansokningar alla")
        text = self.sent[-1][1]["text"]
        self.assertIn("de senaste 3 av 3", text)
        self.assertIn("✅ insläppt 1", text)
        self.assertIn("(insläppt) 🎟️ halva priset", text)
        self.assertIn("(nekad)", text)
        self.assertIn("⏳", text)
        self.assertNotIn("reply_markup", self.sent[-1][1])                  # bara en lista, inga knappar

    def test_discord_command_gives_vip_members_a_link_code(self):
        self.api.members.add(7)
        self.private(1, 7, "/discord")
        self.assertRegex(self.sent[-1][1]["text"], r"<code>DC-[A-Z2-9]{6}</code>")
        self.private(2, 8, "/discord")                                      # inte med i gruppen
        self.assertIn("Bara för medlemmar", self.sent[-1][1]["text"])

    def test_applicants_and_outsiders_cannot_use_the_bot(self):
        self.private(1, self.OWNER, "/lank")                                   # ansökningslänken finns
        self.request(2)                                                          # 7 har ansökt
        for n, text in enumerate(["/pris Moncler Maya", "/legit https://www.vinted.se/items/42424242",
                                  "/bevaka Moncler", "/discord", "/topplista"], 10):
            self.sent.clear()
            self.private(n, 7, text)
            self.assertIn("Skärmdump på betalningen", self.sent[-1][1]["text"])  # bara ansökan, inga funktioner
        for n, text in enumerate(["/pris Moncler Maya", "/bevakningar", "/foljer", "/discord"], 20):
            self.sent.clear()
            self.private(n, 8, text)                                             # inte med, har inte ansökt
            if n == 20:
                self.assertIn("Bara för medlemmar", self.sent[-1][1]["text"])
                self.assertIn("https://t.me/+ansok", self.sent[-1][1]["text"])
            else:
                self.assertEqual(self.sent, [])                                  # högst en hänvisning i minuten
        self.store.add_watch(9, "moncler", [])                                   # har lämnat men har kvar en bevakning
        self.sent.clear()
        self.private(30, 9, "/bevakningar")
        self.assertIn("Dina bevakningar", self.sent[-1][1]["text"])            # får städa bort den

    def test_only_the_owner_decides_and_decline_works(self):
        self.request()
        self.sent.clear()
        self.press(2, "join:ok:7", user=8)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.join_request(7)[2], "väntar")
        self.press(3, "join:no:7")
        self.assertEqual(self.sent[0][0], "declineChatJoinRequest")
        self.assertIn("godkändes inte", self.sent[1][1]["text"])
        self.assertEqual(self.store.join_request(7)[2], "nekad")

    def test_withdrawn_request_and_missing_rights(self):
        self.request()
        self.fail["approveChatJoinRequest"] = "Bad Request: not enough rights"
        self.press(2, "join:ok:7")
        self.assertEqual(self.store.join_request(7)[2], "väntar")          # inget ändrat – kan tryckas igen
        self.fail["approveChatJoinRequest"] = "Bad Request: HIDE_REQUESTER_MISSING"
        self.press(3, "join:ok:7")
        self.assertEqual(self.store.join_request(7)[2], "borta")

    def test_owner_is_told_when_applicant_cannot_be_reached(self):
        self.fail["sendMessage"] = "Forbidden: bot can't initiate conversation with a user"
        self.request()
        self.assertEqual(self.sent[-1][0], "sendMessage")                   # försökte ändå säga till ägaren
        self.assertIn("kunde inte skriva till hen", self.sent[-1][1]["text"])

    def test_requests_to_other_chats_and_other_peoples_commands_are_ignored(self):
        self.poll({"update_id": 1, "chat_join_request": {"chat": {"id": -999, "type": "supergroup"},
                                                          "from": {"id": 7, "first_name": "K"}, "user_chat_id": 7}})
        self.private(2, 8, "/lank")                                         # inte ägaren
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.store.join_request(7))

    def test_members_are_not_treated_as_applicants(self):
        self.request()
        self.api.members.add(7)                                             # släppt in direkt i Telegram
        self.sent.clear()
        self.private(2, 7, "/bevakningar")
        self.assertEqual(self.store.join_request(7)[2], "insläppt")
        self.assertNotIn("copyMessage", [m for m, _ in self.sent])

class DiscordSetupTests(unittest.TestCase):
    """Bygg Discord-servern: kanaler, låsta infokanaler och texter, och smakprov via boten."""

    def test_rate_limit_waits_and_retries(self):
        import email.message
        headers = email.message.Message()
        replies = [vb.urllib.error.HTTPError("u", 429, "Too Many", headers, io.BytesIO(b'{"retry_after": 0.2}')),
                   io.BytesIO(b'[{"id": "9"}]')]

        def urlopen(req, timeout=20):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        with mock.patch.object(vb.urllib.request, "urlopen", urlopen), mock.patch.object(vb.time, "sleep") as sleep, \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(vb.discord_api("tok", "GET", "/users/@me/guilds"), [{"id": "9"}])
        sleep.assert_called_once_with(0.7)

    def fake_discord(self, existing=(), members=()):
        calls, ids = [], iter(range(1000, 2000))
        channels = list(existing)
        made_lists: dict = {"/guilds/9/roles": [{"id": "9", "name": "@everyone", "permissions": str(1 << 10 | 1 << 11)}]}
        messages: dict = {}
        pins: dict = {}

        def api(token, method, path, payload=None, timeout=20):
            calls.append((method, path, payload))
            parts = path.split("?")[0].split("/")
            if path == "/users/@me/guilds":
                return [{"id": "9"}]
            if method == "GET" and path.startswith("/guilds/9/members?"):
                return list(members)
            if method == "GET" and path.endswith("/channels"):
                return channels
            if method == "GET" and path in made_lists:
                return made_lists[path]
            if method == "GET" and len(parts) == 4 and parts[3] == "pins":
                return pins.get(parts[2], [])
            if method == "GET" and len(parts) == 3 and parts[1] == "channels":
                return next((c for c in channels if c["id"] == parts[2]), None)
            if method == "PUT" and len(parts) == 5 and parts[3] == "pins":
                pins.setdefault(parts[2], []).append(messages[parts[4]])
            if method == "PUT" and len(parts) == 5 and parts[3] == "permissions":
                channel = next(c for c in channels if c["id"] == parts[2])
                channel["permission_overwrites"] = [o for o in channel.get("permission_overwrites") or []
                                                    if o["id"] != parts[4]] + [{"id": parts[4], **payload}]
            if method == "PUT" and "/reactions/" in path and path.endswith("/@me") and parts[4] in messages:
                messages[parts[4]].setdefault("reactions", []).append(
                    {"me": True, "emoji": {"name": vb.urllib.parse.unquote(parts[6])}})
            if method == "PATCH" and len(parts) == 5 and parts[3] == "messages":
                messages[parts[4]].update(payload)
            if method == "GET" and len(parts) == 5 and parts[3] == "messages":
                return messages.get(parts[4])
            if method == "PATCH" and path == "/guilds/9/roles/9":
                made_lists["/guilds/9/roles"][0]["permissions"] = payload["permissions"]
            if method == "POST":
                made = {"id": str(next(ids)), **(payload or {})}
                if path.endswith("/channels"):
                    channels.append(made)
                elif path.endswith(("/roles", "/rules")):
                    made_lists.setdefault(path, []).append(made)
                elif path.endswith("/messages"):
                    made["author"] = {"bot": True}
                    messages[made["id"]] = made
                return made
            return None
        return api, calls

    def test_builds_channels_once_with_locked_info_and_texts(self):
        import discord_setup
        api, calls = self.fake_discord()
        created = discord_setup.build("tok", None, "https://t.me/+ansok", api=api, pause=0)
        self.assertEqual(created, ["guide", "välkommen", "regler", "vip-telegram", "support", "partnerskap", "välj-roller", "sålda-fynd", "snack", "prischeck", "bjud-in", "legit-check",
                                   "mina-vinster", "köp-sälj-byt", "tips", "köp-vip", "verifiera", "vip-fynd", "vip-säljhjälp", "vip-snack",
                                   "💎 VIP-medlemmar (räknare)"])
        counter = next(p for m, path, p in calls if m == "POST" and p and p.get("type") == 2)
        self.assertEqual(counter["permission_overwrites"][0]["deny"], str(discord_setup.CONNECT))  # ingen kan gå in
        made = {p["name"]: p for m, path, p in calls if m == "POST" and path.endswith("/channels")}
        self.assertEqual(made["regler"]["permission_overwrites"],
                         [{"id": "9", "type": 0, "deny": str(discord_setup.READ_ONLY)}])
        self.assertNotIn("permission_overwrites", made["snack"])
        made_roles = [p["name"] for m, path, p in calls if path == "/guilds/9/roles" and m == "POST"]
        self.assertIn("💎 VIP", made_roles)
        self.assertIn("🎟️ Inbjudare", made_roles)
        hidden = made["vip-snack"]["permission_overwrites"]
        self.assertEqual(hidden[0], {"id": "9", "type": 0, "deny": str(discord_setup.VIEW)})
        live = made["vip-fynd"]["permission_overwrites"][1]                 # VIP ser men skriver inte
        self.assertEqual((live["allow"], live["deny"]), (str(discord_setup.VIEW | discord_setup.HISTORY),
                                                         str(discord_setup.READ_ONLY)))
        rules = [p["name"] for m, path, p in calls if path.endswith("/auto-moderation/rules") and m == "POST"]
        self.assertEqual(rules, ["Spam", "Massnämningar", "Bedrägerilänkar", "Grova ord"])
        sent = [p for m, path, p in calls if m == "POST" and path.endswith("/messages")]
        self.assertTrue(all(p["embeds"] and not p["content"] for p in sent))       # allt i rutor
        posts = [vb.discord_text(p) + json.dumps(p["components"]) for p in sent]
        vip = next(t for t in posts if "Ansök i Telegram" in t)
        guide = posts[:3]                                                  # #guide skapas först
        self.assertTrue(guide[0].startswith("📖 VintedSnipes"))
        self.assertTrue(all(len(t) <= 5500 for t in posts))                # Discords gräns: 6000 tecken per inlägg
        self.assertFalse(any(p["components"] for p in sent[:3]))           # kanalerna syns inte förrän man tryckt på knappen
        self.assertEqual(sent[3]["components"][0]["components"][0]["custom_id"], vb.GATE_BUTTON)
        self.assertNotIn("<#", "".join(posts[:4]))                         # låsta kanaler visas annars som "Ingen behörighet"
        self.assertIn("#köp-vip", guide[2])
        self.assertIn("Tryck på den gröna knappen längst ner", guide[0])
        self.assertIn("https://t.me/+ansok", vip)
        self.assertNotIn("<#sålda-fynd>", vip)                              # blev en riktig kanallänk
        self.assertEqual(len([c for c in calls if c[0] == "PUT" and "/pins/" in c[1]]), len(posts))  # alla fästs
        self.assertEqual(len([c for c in calls if c[0] == "PUT" and "/reactions/" in c[1]]), len(vb.REACTION_ROLES))  # bara rollerna – resten är knappar
        calls.clear()
        self.assertEqual(discord_setup.build("tok", None, "https://t.me/+ansok", api=api, pause=0), [])  # andra gången: inget nytt
        self.assertEqual([c for c in calls if c[0] != "GET"], [])

    def test_old_plain_texts_become_cards_and_other_pins_are_left_alone(self):
        import discord_setup
        api, calls = self.fake_discord([{"id": "58", "type": 0, "name": "guide"}, {"id": "59", "type": 0, "name": "regler"}])
        old = [api("tok", "POST", "/channels/58/messages", {"content": t, "flags": 4})
               for t in ("# Guiden\n💎 **Just nu 23 VIP-medlemmar** i gruppen.", "två", "tre", f"## ✅ {vb.GATE_MARK}")]
        rules = api("tok", "POST", "/channels/59/messages", {"content": "gamla regler", "flags": 4})
        theirs = api("tok", "POST", "/channels/59/messages", {"content": "ägarens eget"})
        theirs["author"] = {"id": "1"}
        for channel, m in [("58", m) for m in old] + [("59", theirs), ("59", rules)]:
            api("tok", "PUT", f"/channels/{channel}/pins/{m['id']}")
        calls.clear()
        with mock.patch("builtins.print") as said:
            discord_setup.build("tok", None, "", api=api, pause=0, pinned=discord_setup.guide({"Skor": {"Lanvin": True}}, 51))
        self.assertIn("guide, regler", str(said.call_args_list))
        self.assertFalse([c for c in calls if c[0] == "POST" and c[1] in ("/channels/58/messages", "/channels/59/messages")])
        self.assertIn("Just nu 23 VIP-medlemmar", old[0]["embeds"][0]["description"])   # siffran är kvar
        self.assertIn("Lanvin ⚡", vb.discord_text(old[1]))
        self.assertIn(vb.GATE_MARK, vb.discord_text(old[3]))                             # samma inlägg, så ✅ fungerar vidare
        self.assertEqual((rules["content"], rules["flags"]), ("", 0))
        self.assertEqual(theirs["content"], "ägarens eget")

    def test_the_buy_button_opens_a_thread_and_presses_between_runs_are_not_lost(self):
        import threading
        from websockets.exceptions import ConnectionClosed
        from websockets.sync.server import serve
        import discord_knappar
        store, listener, inbox, calls = self.discord_listener([{"id": "61", "type": 0, "name": "köp-vip"}])
        hello, plain, late = [], listener.api, []

        def api(token, method, path, payload=None, timeout=20):
            if late and path.endswith("/callback"):
                raise vb.NotifyError(404, "Unknown interaction")
            return plain(token, method, path, payload, timeout)
        listener.api = api

        def press(number, user):
            snowflake = str(((int(time.time() * 1000) - 1420070400000) << 22) + number)
            return {"op": 0, "s": number, "t": "INTERACTION_CREATE", "d": {
                "id": snowflake, "token": f"t{number}", "type": 3, "application_id": "77", "channel_id": "61",
                "data": {"custom_id": vb.BUY_BUTTON}, "member": {"user": {"id": user, "username": "Kim"}}}}

        def gateway(ws):
            ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": 100}}))
            while True:
                try:
                    got = json.loads(ws.recv())
                except ConnectionClosed as e:
                    hello.append(e.rcvd.code)
                    return
                if got["op"] == 1:
                    ws.send(json.dumps({"op": 11}))
                    continue
                hello.append(got)
                if got["op"] == 2:
                    ws.send(json.dumps({"op": 0, "s": 1, "t": "READY", "d": {"session_id": "S", "resume_gateway_url": address}}))
                    ws.send(json.dumps(press(2, "7")))
                else:                                                # det som hände mellan körningarna
                    ws.send(json.dumps(press(3, "8")))
                    ws.send(json.dumps({"op": 0, "s": 4, "t": "RESUMED", "d": {}}))
        with serve(gateway, "127.0.0.1", 0) as server:
            address = "ws://127.0.0.1:%d" % server.socket.getsockname()[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with mock.patch.object(discord_knappar, "GATEWAY", address):
                discord_knappar.ButtonListener("tok", listener.db_path, listener).run(time.monotonic() + 0.6)
                first = list(calls)
                late.append(1)
                discord_knappar.ButtonListener("tok", listener.db_path, listener).run(time.monotonic() + 0.6)
            server.shutdown()
        self.assertEqual([h if isinstance(h, int) else h["op"] for h in hello], [2, 4000, 6, 4000])  # sessionen lever vidare
        self.assertEqual((hello[2]["d"]["session_id"], hello[2]["d"]["seq"]), ("S", 2))
        paths = [c[1] for c in first]
        self.assertLess(next(i for i, p in enumerate(paths) if p.endswith("/callback")), paths.index("/channels/61/threads"))
        answer = next(c[2] for c in first if c[1] == "/webhooks/77/t2/messages/@original")
        self.assertIn("/channels/9/", answer["components"][0]["components"][0]["url"])
        self.assertTrue(json.loads(store.get_setting("dpay:user:7"))["thread"])
        self.assertTrue(json.loads(store.get_setting("dpay:user:8"))["thread"])       # öppnas fast svaret kom för sent
        self.assertFalse([c for c in calls if "t3/messages" in c[1]])

    def test_the_buy_post_gets_a_button_instead_of_the_emoji(self):
        api, calls = self.fake_discord([{"id": "61", "type": 0, "name": "köp-vip"}])
        old = api("tok", "POST", "/channels/61/messages", {"content": "gammalt"})
        api("tok", "PUT", f"/channels/61/pins/{old['id']}")
        api("tok", "PUT", f"/channels/61/messages/{old['id']}/reactions/{vb.urllib.parse.quote(vb.BUY_EMOJI)}/@me")
        with mock.patch("builtins.print"):
            discord_setup.build("tok", None, "", api=api, pause=0)
        button = old["components"][0]["components"][0]
        self.assertEqual((button["label"], button["emoji"]["name"], button["custom_id"]), ("Köp VIP", "💳", vb.BUY_BUTTON))
        self.assertEqual([c[1].split("/")[-2] for c in calls if c[0] == "DELETE"], ["reactions"])

    def test_the_ticket_and_guide_buttons(self):
        import discord_knappar
        store, listener, inbox, calls = self.discord_listener([{"id": "62", "type": 0, "name": "support"},
                                                               {"id": "58", "type": 0, "name": "guide"},
                                                               {"id": "63", "type": 0, "name": "prischeck"}])
        store.set_setting("discord:member_role", "77")
        told = []
        listener.notify_ticket = lambda *a, **k: told.append(k["new"])
        buttons = discord_knappar.ButtonListener("tok", listener.db_path, listener)

        def press(button):
            calls.clear()
            snowflake = str((int(time.time() * 1000) - 1420070400000) << 22)
            buttons.pressed({"id": snowflake, "token": "t", "type": 3, "application_id": "77", "channel_id": "1",
                             "data": {"custom_id": button}, "member": {"user": {"id": "7", "username": "Kim"}}}, store)
            return next((c[2] for c in calls if c[1].endswith("/@original")), None)
        self.assertIn("ticket", press(vb.TICKET_BUTTON)["content"])
        self.assertIn("/channels/62/threads", [c[1] for c in calls])
        press(vb.TICKET_BUTTON)                                                       # samma ticket, ägaren störs inte igen
        self.assertNotIn("/channels/62/threads", [c[1] for c in calls])
        self.assertEqual(told, [True])
        self.assertIn("<#63>", press(vb.GATE_BUTTON)["content"])
        self.assertIn(("PUT", "/guilds/9/members/7/roles/77", None), calls)
        self.assertEqual(json.loads(store.get_setting("discord:gate:done")), ["7"])
        self.assertIsNone(press("något annat"))

    def test_a_busy_database_does_not_stop_the_discord_listener(self):
        store, listener, inbox, calls = self.discord_listener([])
        polls = []

        def poll(store):
            polls.append(1)
            if len(polls) == 1:
                raise sqlite3.OperationalError("database is locked")
            return False
        listener.poll = poll
        with mock.patch.object(vb.time, "sleep"), self.assertLogs(vb.log, "WARNING"):
            listener.run()
        self.assertEqual(len(polls), 2)

    def test_tapping_the_emoji_opens_a_purchase_or_ticket_once(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "61", "type": 0, "name": "köp-vip"},
                                                               {"id": "62", "type": 0, "name": "support"}])
        base, taps, started = listener.api, {"💳": [{"id": "7", "username": "Kim"}, {"id": "99", "bot": True}], "🎫": []}, []

        def api(token, method, path, payload=None, timeout=20):
            if path in ("/channels/61/pins", "/channels/62/pins"):
                emoji = vb.BUY_EMOJI if "61" in path else vb.TICKET_EMOJI
                return [{"id": "501", "author": {"bot": True}, "embeds": [{"description": f"Tryck på {emoji}"}]}]
            if "/reactions/" in path:
                emoji, _, user = vb.urllib.parse.unquote(path.split("/reactions/")[1].split("?")[0]).partition("/")
                if method == "GET":
                    return list(taps[emoji])
                started.append(("borttagen", user))
                taps[emoji] = [u for u in taps[emoji] if u["id"] != user]
                return None
            return base(token, method, path, payload, timeout)
        listener.api = api
        listener.buy_vip = lambda message, channel, store: started.append(("köp", message["author"]["id"], channel))
        listener.open_ticket = lambda message, channel, store: started.append(("ticket", message["author"]["id"], channel))
        self.assertEqual(listener.check_presses(store), 1)
        self.assertEqual(started, [("borttagen", "7"), ("köp", "7", "61")])             # trycket tas bort först
        self.assertEqual(listener.check_presses(store), 0)
        taps["🎫"] = [{"id": "8"}]
        listener.check_presses(store)
        self.assertEqual(started[-1], ("ticket", "8", "62"))

    def test_vip_brand_channels_are_created_and_old_ones_removed(self):
        import discord_setup
        api, calls = self.fake_discord()
        created = discord_setup.build("tok", None, "", api=api, pause=0, brands=["Moncler", "C.P. Company"])
        self.assertEqual(created[-3:-1], ["moncler", "cp-company"])
        made = {c["name"]: c for c in api("tok", "GET", "/guilds/9/channels")}
        self.assertEqual(made["moncler"]["parent_id"], made["💎 VIP · MÄRKEN"]["id"])
        self.assertEqual(made["moncler"]["permission_overwrites"], made["vip-fynd"]["permission_overwrites"])  # bara VIP, bara läsa
        self.assertEqual(made["moncler"]["topic"], "Moncler-fynden live – samma som i Telegram")
        self.assertFalse([path for m, path, p in calls if m == "POST" and path == f"/channels/{made['moncler']['id']}/messages"])
        calls.clear()
        created = discord_setup.build("tok", None, "", api=api, pause=0, brands=["C.P. Company", "Stone Island"])
        self.assertEqual(created, ["stone-island"])
        self.assertEqual([path for m, path, p in calls if m == "DELETE"], [f"/channels/{made['moncler']['id']}"])
        self.assertEqual([p for m, path, p in calls if m == "PATCH"], [])

    def test_server_is_locked_until_the_guide_is_read(self):
        import discord_setup
        members = [{"user": {"id": "7"}, "roles": []}, {"user": {"id": "8", "bot": True}, "roles": []}]
        api, calls = self.fake_discord(members=members)
        discord_setup.build("tok", None, "", api=api, pause=0)
        member_role = next(p for m, path, p in calls if m == "POST" and path == "/guilds/9/roles"
                           and p["name"] == vb.DISCORD_MEMBER_ROLE)
        self.assertTrue(int(member_role["permissions"]) & discord_setup.VIEW)       # rollen ser servern
        role_id = next(r["id"] for r in api("tok", "GET", "/guilds/9/roles") if r["name"] == vb.DISCORD_MEMBER_ROLE)
        self.assertIn(("PUT", f"/guilds/9/members/7/roles/{role_id}", None), calls)  # den som redan var med
        self.assertNotIn(("PUT", f"/guilds/9/members/8/roles/{role_id}", None), calls)
        everyone = api("tok", "GET", "/guilds/9/roles")[0]
        self.assertFalse(int(everyone["permissions"]) & discord_setup.VIEW)          # nya ser inget …
        guide = next(c for c in api("tok", "GET", "/guilds/9/channels") if c["name"] == "guide")
        self.assertIn({"id": "9", "type": 0, "allow": str(discord_setup.VIEW | discord_setup.HISTORY),
                       "deny": str(discord_setup.READ_ONLY)}, guide["permission_overwrites"])  # … utom #guide
        texts = [vb.discord_text(p) for m, path, p in calls if m == "POST" and path == f"/channels/{guide['id']}/messages"]
        self.assertEqual(len(texts), 4)
        self.assertIn("150 kr", texts[2])
        self.assertIn(vb.GATE_MARK, texts[3])

    def test_lock_is_skipped_when_members_cannot_be_read(self):
        import discord_setup
        api, calls = self.fake_discord()

        def no_members(token, method, path, payload=None, timeout=20):
            if path.startswith("/guilds/9/members?"):
                raise vb.NotifyError(403, '{"message": "Missing Access"}')
            return api(token, method, path, payload, timeout)
        with mock.patch("builtins.print"):
            discord_setup.build("tok", None, "", api=no_members, pause=0)
        self.assertTrue(int(api("tok", "GET", "/guilds/9/roles")[0]["permissions"]) & discord_setup.VIEW)  # inget låst

    def test_reading_the_guide_unlocks_the_server(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "58", "type": 0, "name": "guide"}])
        store.set_setting("discord:gate:message", "500")
        store.set_setting("discord:member_role", "77")
        base = listener.api

        def api(token, method, path, payload=None, timeout=20):
            if "/reactions/" in path and method == "GET":
                calls.append((method, path, payload))
                return [{"id": "7"}, {"id": "99", "bot": True}] if "after=0" in path else []
            return base(token, method, path, payload, timeout)
        listener.api = api
        listener.poll(store)
        listener.next_gate = 0
        listener.poll(store)
        grants = [path for m, path, p in calls if m == "PUT" and path.endswith("/roles/77")]
        self.assertEqual(grants, ["/guilds/9/members/7/roles/77"])                    # en gång, inte för boten

    def test_telegram_gets_more_time_for_photos(self):
        waits = []
        with mock.patch.object(vb, "open_url", side_effect=lambda req, timeout: waits.append(timeout) or io.BytesIO(b"{}")):
            vb.http_post_json("https://api.telegram.org/botX/sendPhoto", {})
            vb.http_post_json("https://api.telegram.org/botX/sendMessage", {})
        self.assertEqual(waits, [vb.PHOTO_TIMEOUT, 20])

    def test_vip_count_is_shown_in_discord(self):
        store, _ = self.store()
        api, calls = self.fake_discord([{"id": "70", "type": 2, "name": "💎 VIP-medlemmar: –"},
                                        {"id": "58", "type": 0, "name": "guide"}])
        guide = api("tok", "POST", "/channels/58/messages", {"content": "# Guiden\n💎 **Just nu – VIP-medlemmar** i gruppen."})
        api("tok", "PUT", f"/channels/58/pins/{guide['id']}")
        tg_calls = []

        def telegram(url, payload, timeout=20):
            tg_calls.append(url.rsplit("/", 1)[1])
            if url.endswith("/getChatMemberCount"):
                return {"ok": True, "result": 25}
            return {"ok": True, "result": [{"user": {"id": 1}}, {"user": {"id": 2, "is_bot": True}}]}
        with mock.patch.object(vb, "http_post_json", side_effect=telegram):
            tg = vb.TelegramNotifier(TOKEN, "-1001", store=store)
        bot = vb.Bot(make_cfg(), [], FakeClient(), store, [tg])
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api), \
                mock.patch.object(vb, "http_post_json", side_effect=telegram), mock.patch.object(vb, "QUIET", True), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.discord_vip_count(now=1_000_000), 23)            # 25 minus två admins
            self.assertIsNone(bot.discord_vip_count(now=1_000_100))               # högst var 30:e minut
            self.assertEqual(bot.discord_vip_count(now=1_002_000), 23)
        renames = [p["name"] for m, path, p in calls if m == "PATCH" and path == "/channels/70"]
        self.assertEqual(renames, ["💎 VIP-medlemmar: 23"])                     # bara när siffran ändrats
        edits = [p["content"] for m, path, p in calls if m == "PATCH" and path == f"/channels/58/messages/{guide['id']}"]
        self.assertEqual(edits, ["# Guiden\n💎 **Just nu 23 VIP-medlemmar** i gruppen."])  # raden i #guide, en gång

    def test_more_than_50_brands_are_split_into_categories(self):
        import discord_setup
        brands = [f"{letter}märke {n}" for letter in "ABCDEFGHIJKLMNOP" for n in range(4)]  # 64 märken
        categories = discord_setup.brand_categories(brands)
        self.assertEqual([name for name, _ in categories], ["💎 VIP · MÄRKEN A–M", "💎 VIP · MÄRKEN M–P"])
        self.assertEqual([len(rows) for _, rows in categories], [50, 14])
        self.assertEqual(discord_setup.brand_categories(["Moncler"])[0][0], "💎 VIP · MÄRKEN")

    def store(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "bot.db"
        store = vb.Store(db)
        self.addCleanup(store.db.close)
        return store, db

    def discord_listener(self, channels, items=None):
        store, db = self.store()
        store.set_setting("join:link:-1001", "https://t.me/+ansok")
        api, calls = self.fake_discord(channels)
        inbox: dict = {}

        def discord(token, method, path, payload=None, timeout=20):
            if method == "GET" and path == "/guilds/9":
                return {"system_channel_id": "33", "owner_id": "1000"}
            if method == "GET" and "/messages" in path:
                calls.append((method, path, payload))
                channel = path.split("/")[2]
                return inbox.get(channel, []).pop(0) if inbox.get(channel) else []
            return api(token, method, path, payload, timeout)

        listener = vb.DiscordListener("tok", db, make_cfg(), legit_searches(make_cfg()), LEGIT_TIPS, api=discord,
                                      client=CatalogClient(items or []))
        return store, listener, inbox, calls

    def test_members_cannot_create_threads(self):
        import discord_setup
        calls = []
        roles = [{"id": "9", "name": "@everyone", "permissions": str((1 << 10) | (1 << 35) | (1 << 36) | (1 << 38))},
                 {"id": "10", "name": "✅ Medlem", "permissions": str((1 << 35) | (1 << 11))},
                 {"id": "11", "name": "Admin", "permissions": str((1 << 3) | (1 << 35))},
                 {"id": "12", "name": "Boten", "managed": True, "permissions": str(1 << 35)},
                 {"id": "13", "name": "💎 VIP", "permissions": "0"}]

        def api(token, method, path, payload=None, timeout=20):
            calls.append((method, path, payload))
            return roles if method == "GET" else {}
        changed = discord_setup.no_member_threads("tok", "9", api)
        self.assertEqual(changed, ["@everyone", "✅ Medlem"])
        patches = {path: int(p["permissions"]) for m, path, p in calls if m == "PATCH"}
        self.assertEqual(patches["/guilds/9/roles/9"], (1 << 10) | (1 << 38))   # kan fortfarande skriva i trådar
        self.assertEqual(patches["/guilds/9/roles/10"], 1 << 11)

    def test_roles_are_created_ordered_below_the_bot_and_owner_gets_crown(self):
        import discord_setup
        calls, made = [], []
        roles = [{"id": "9", "name": "@everyone", "position": 0},
                 {"id": "500", "name": "💎 VIP", "position": 1, "color": 0, "hoist": False},
                 {"id": "700", "name": "Vinted-Bevakaren", "position": 2}]

        def api(token, method, path, payload=None, timeout=20):
            calls.append((method, path, payload))
            if path == "/guilds/9/roles" and method == "GET":
                return roles
            if path == "/guilds/9/roles" and method == "POST":
                role = {"id": str(800 + len(made)), "position": 1, **payload}
                made.append(role)
                roles.insert(1, role)
                for n, r in enumerate(roles):
                    r["position"] = n
                return role
            if path == "/users/@me":
                return {"id": "42"}
            if path == "/guilds/9/members/42":
                return {"roles": ["700"]}
            if path == "/guilds/9":
                return {"owner_id": "1"}
            return None

        ids = discord_setup.ensure_roles("tok", "9", api)
        self.assertEqual(len(made), len(discord_setup.ROLES) - 1)              # VIP fanns redan
        self.assertEqual(set(ids), {name for name, *_ in discord_setup.ROLES})
        self.assertIn(("PATCH", "/guilds/9/roles/500", {"color": 0xF1C40F, "hoist": True}), calls)
        order = next(p for m, path, p in calls if m == "PATCH" and path == "/guilds/9/roles")
        top = next(r["position"] for r in roles if r["id"] == "700")
        self.assertEqual(order[0], {"id": ids["👑 Ägare"], "position": top - 1})
        self.assertEqual(order[2], {"id": "500", "position": top - 3})       # VIP tredje uppifrån
        self.assertIn(("PUT", f"/guilds/9/members/1/roles/{ids['👑 Ägare']}", None), calls)
        moderator = next(r for r in made if r["name"] == "🛡️ Moderator")
        self.assertEqual(moderator["permissions"], str(discord_setup.KICK | discord_setup.MANAGE_MESSAGES |
                                                       discord_setup.MODERATE))

    def test_bot_on_top_is_recognised_when_positions_repeat(self):
        import discord_setup
        roles = [{"id": "9", "name": "@everyone", "position": 0}, {"id": "700", "name": "Vinted-Bevakaren", "position": 2}]
        roles += [{"id": str(800 + n), "name": name, "position": 1, "color": color, "hoist": hoist}
                  for n, (name, color, hoist, _) in enumerate(discord_setup.ROLES)]   # alla nya på plats 1
        calls = []

        def api(token, method, path, payload=None, timeout=20):
            calls.append((method, path, payload))
            return {"GET /guilds/9/roles": roles, "GET /users/@me": {"id": "42"},
                    "GET /guilds/9/members/42": {"roles": ["700"]}}.get(f"{method} {path}")
        with mock.patch("builtins.print") as said:
            discord_setup.ensure_roles("tok", "9", api)
        self.assertNotIn("för långt ner", " ".join(str(c) for c in said.call_args_list))
        order = next(p for m, path, p in calls if m == "PATCH" and path == "/guilds/9/roles")
        self.assertEqual(order[-1], {"id": "700", "position": len(discord_setup.ROLES) + 1})   # boten överst
        self.assertEqual(len({o["position"] for o in order}), len(order))                     # unika platser

    def test_reaction_roles_and_vip_nickname(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "90", "type": 0, "name": "välj-roller"}])
        reactions = {"🌱": [{"id": "7"}, {"id": "42", "bot": True}], "👖": [{"id": "7"}, {"id": "8"}]}
        real = listener.api

        def discord(token, method, path, payload=None, timeout=20):
            if path == "/channels/90/pins":
                return [{"id": "91", "author": {"bot": True}}]
            if path == "/guilds/9/roles":
                return [{"id": str(600 + n), "name": name} for n, name in enumerate(vb.REACTION_ROLES.values())]
            if "/reactions/" in path:
                emoji = vb.urllib.parse.unquote(path.split("/reactions/")[1].split("?")[0])
                return reactions.get(emoji, [])
            if method in ("PUT", "DELETE", "PATCH"):
                calls.append((method, path, payload))
                return None
            if path.startswith("/guilds/9/members/"):
                return {"user": {"username": "gabbe", "global_name": "Gabbe"}, "nick": None}
            return real(token, method, path, payload, timeout)

        listener.api = discord
        self.assertEqual(listener.sync_reaction_roles(store), 3)
        self.assertIn(("PUT", "/guilds/9/members/7/roles/600", None), calls)    # 🌱 Nybörjare
        self.assertIn(("PUT", "/guilds/9/members/8/roles/604", None), calls)    # 👖 Jeans
        self.assertNotIn(("PUT", "/guilds/9/members/42/roles/600", None), calls)  # inte boten
        reactions["👖"] = [{"id": "7"}]                                          # 8 tog bort sin reaktion
        self.assertEqual(listener.sync_reaction_roles(store), 1)
        self.assertIn(("DELETE", "/guilds/9/members/8/roles/604", None), calls)
        self.assertTrue(vb.discord_set_vip_nick("tok", "9", "7", True, api=discord))
        self.assertIn(("PATCH", "/guilds/9/members/7", {"nick": "💎 Gabbe"}), calls)

    def test_free_price_check_in_discord_with_daily_limit(self):
        items = [item(id=i, brand="Moncler", title="Moncler Maya", price=1000 * i) for i in range(1, 7)]
        store, listener, inbox, calls = self.discord_listener([{"id": "55", "type": 0, "name": "prischeck"}], items)
        inbox["55"] = [[{"id": "100", "content": "gammalt", "author": {"id": "7"}}]]
        listener.poll(store)                                                 # första gången: inget gammalt besvaras
        self.assertEqual(store.get_setting("discord:last:prischeck"), "100")
        for n in range(5):
            listener.helper.last_by_user.clear()
            inbox["55"].append([{"id": str(101 + n), "content": "Moncler Maya", "author": {"id": "7"}}])
            listener.poll(store)
        answers = [p for m, path, p in calls if m == "POST" and path == "/channels/55/messages"]
        self.assertEqual(len(answers), 4)                                    # 3 svar + en tillsägelse, sedan tyst
        self.assertIn("Median", answers[0]["content"])
        self.assertIn("2 gratis kvar idag", answers[0]["content"])
        self.assertEqual(answers[0]["message_reference"]["message_id"], "101")
        self.assertIn("använt dina 3 gratis prischeckar", answers[3]["content"])
        self.assertIn("https://t.me/+ansok", answers[3]["content"])

    def test_free_legit_check_and_welcome_in_discord(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "66", "type": 0, "name": "legit-check"}])
        listener.helper.client = FakeListingClient(listing_page(price="900"))
        listener.poll(store)                                                 # första gången
        inbox["66"] = [[{"id": "200", "content": "är den här äkta? https://www.vinted.se/items/42424242-maya",
                         "author": {"id": "7"}},
                        {"id": "201", "content": "snygg jacka!", "author": {"id": "8"}}]]
        inbox["33"] = [[{"id": "300", "type": 7, "content": "", "author": {"id": "9"}}]]
        listener.poll(store)
        posts = {path: p for m, path, p in calls if m == "POST"}
        legit = posts["/channels/66/messages"]
        self.assertIn("🔍 Legitcheck", legit["content"])
        self.assertIn("2 gratis kvar idag", legit["content"])
        self.assertEqual(legit["message_reference"]["message_id"], "200")    # bara länken fick svar
        welcome = posts["/channels/33/messages"]
        self.assertIn("Välkommen <@9>", welcome["content"])
        self.assertIn("<#66>", welcome["content"])
        self.assertEqual(welcome["allowed_mentions"], {"users": ["9"]})

    def test_five_invites_give_a_half_price_code_once(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "88", "type": 0, "name": "bjud-in"}])
        invites = [{"code": "abc", "uses": 3, "inviter": {"id": "7"}}, {"code": "def", "uses": 1, "inviter": {"id": "8"}}]
        real = listener.api

        def discord(token, method, path, payload=None, timeout=20):
            if path == "/guilds/9/invites":
                calls.append((method, path, payload))
                return [dict(i) for i in invites]
            if path == "/users/@me/channels":
                calls.append((method, path, payload))
                return {"id": "dm" + payload["recipient_id"]}
            return real(token, method, path, payload, timeout)

        listener.api = discord
        listener.channel(store, "bjud-in")
        self.assertEqual(listener.check_invites(store), [])
        inbox["88"] = [[{"id": "1", "content": "hur många?", "author": {"id": "7"}}]]
        listener.poll(store)                                                 # första gången: bara markera
        inbox["88"] = [[{"id": "2", "content": "hur många?", "author": {"id": "7"}}]]
        listener.next_invites = 1e18
        listener.poll(store)
        status = [p for m, path, p in calls if m == "POST" and path == "/channels/88/messages"][-1]["content"]
        self.assertIn("**3 av 5**", status)
        invites[0]["uses"] = 2                                               # en inbjudan ändras – max räknas
        invites.append({"code": "ghi", "uses": 2, "inviter": {"id": "7"}})
        self.assertEqual(listener.check_invites(store), ["7"])
        code = store.referral_code("7")
        self.assertRegex(code, r"^VIP50-[A-Z2-9]{6}$")
        dm = [p for m, path, p in calls if path == "/channels/dm7/messages"][0]["content"]
        self.assertIn(code, dm)
        self.assertIn("https://t.me/+ansok", dm)
        self.assertEqual(listener.check_invites(store), [])                  # bara en gång
        self.assertTrue(store.redeem_referral_code(code.lower(), 555))
        self.assertTrue(store.redeem_referral_code(code, 555))               # samma person igen går bra
        self.assertFalse(store.redeem_referral_code(code, 556))              # någon annan: nej

    def test_the_invite_button_gives_a_personal_link_that_counts(self):
        import discord_knappar
        store, listener, inbox, calls = self.discord_listener([{"id": "88", "type": 0, "name": "bjud-in"},
                                                               {"id": "58", "type": 0, "name": "guide"}])
        real, invites, gone = listener.api, [], []

        def discord(token, method, path, payload=None, timeout=20):
            calls.append((method, path, payload))
            if path.endswith("/invites"):
                if method == "POST":
                    invites.append({"code": f"kod{len(invites)}", "uses": 0, "inviter": {"id": "99", "bot": True}})
                    return invites[-1]
                return [dict(i) for i in invites] + [{"code": "botens", "uses": 9, "inviter": {"id": "99", "bot": True}}]
            if path.startswith("/invites/"):
                if gone:
                    raise vb.NotifyError(404, "Unknown Invite")
                return {}
            return real(token, method, path, payload, timeout)
        listener.api = discord
        buttons = discord_knappar.ButtonListener("tok", listener.db_path, listener)

        def press():
            snowflake = str((int(time.time() * 1000) - 1420070400000) << 22)
            buttons.pressed({"id": snowflake, "token": "t", "type": 3, "application_id": "77", "channel_id": "88",
                             "data": {"custom_id": vb.INVITE_BUTTON}, "member": {"user": {"id": "7"}}}, store)
            return [c[2] for c in calls if c[1].endswith("/@original")][-1]
        self.assertEqual(press()["content"], "https://discord.gg/kod0")                # bara länken, så att den går att kopiera
        self.assertIn(("POST", "/channels/58/invites", {"max_age": 0, "max_uses": 0, "unique": True}), calls)
        invites[0]["uses"] = 3
        listener.check_invites(store)
        self.assertEqual(listener.invite_counts(store), {"7": 3})                      # inte botens egna inbjudningar
        again = press()
        self.assertEqual((again["content"], len(invites)), ("https://discord.gg/kod0", 1))
        self.assertIn("**3 av 5**", again["embeds"][0]["description"])
        gone.append(1)
        self.assertEqual(press()["content"], "https://discord.gg/kod1")
        listener.check_invites(store)
        self.assertEqual(listener.invite_counts(store), {"7": 3})                      # det gamla antalet finns kvar

    def test_followers_and_tiktok_names_are_read_the_way_people_write_them(self):
        for text, want in (("850", 850), ("1 200", 1200), ("1.200 st", 1200), ("1,2k", 1200), ("ca 3 tusen", 3000),
                           ("1.5M", 1500000), ("201 följare", 201), ("många", None), ("", None)):
            self.assertEqual(vb.follower_count(text), want, text)
        for text, want in (("@kim.s_1", "kim.s_1"), ("kim", "kim"), ("https://www.tiktok.com/@kim?lang=sv", "kim"),
                           ("jag heter kim", None), ("<@&1>", None), ("", None)):
            self.assertEqual(vb.tiktok_name(text), want, text)

    def test_partner_button_asks_for_followers_and_opens_a_thread_with_the_owner(self):
        import discord_knappar
        store, listener, inbox, calls = self.discord_listener([{"id": "91", "type": 0, "name": "partnerskap"}])
        told = []
        listener.telegram = mock.Mock(owner=lambda s: "1", to_applications=lambda s, m, p: told.append(p["text"]))
        buttons = discord_knappar.ButtonListener("tok", listener.db_path, listener)

        def send(kind, **form):
            calls.clear()
            snowflake = str((int(time.time() * 1000) - 1420070400000) << 22)
            data = {"custom_id": vb.PARTNER_BUTTON, "components": [
                {"type": 18, "component": {"type": 4, "custom_id": k, "value": v}} for k, v in form.items()]}
            buttons.pressed({"id": snowflake, "token": "t", "type": kind, "application_id": "77", "channel_id": "91",
                             "data": data, "member": {"user": {"id": "7", "username": "Kim"}}}, store)
            return next((c[2] for c in calls if c[1].endswith("/@original")), None)
        self.assertIsNone(send(3))                                                     # knappen visar formuläret
        form = calls[-1][2]
        self.assertEqual((form["type"], [c["component"]["custom_id"] for c in form["data"]["components"]]),
                         (9, ["tiktok", "followers", "idea"]))
        self.assertTrue(all(len(c["label"]) <= 45 for c in form["data"]["components"]) and len(form["data"]["title"]) <= 45)
        self.assertIn("över 200", send(5, tiktok="@kim", followers="200", idea="")["content"])
        self.assertIn("siffror", send(5, tiktok="@kim", followers="många", idea="")["content"])
        self.assertEqual((told, store.get_setting("partner:user:7")), ([], None))
        self.assertIn("privata tråd", send(5, tiktok="@kim", followers="1,2k", idea="Hej <b>")["content"])
        self.assertIn("/channels/91/threads", [c[1] for c in calls])
        self.assertIn("1 200 följare", told[0])
        self.assertIn("Hej &lt;b&gt;", told[0])
        send(5, tiktok="@kim", followers="1300", idea="")                              # samma tråd nästa gång
        self.assertNotIn("/channels/91/threads", [c[1] for c in calls])
        self.assertEqual(len(told), 1)

    def test_partner_channel_lets_people_write_in_their_thread_only(self):
        api, calls = self.fake_discord()
        with mock.patch("builtins.print"):
            discord_setup.build("tok", None, "", api=api, pause=0)
        deny = int(next(c for c in api("tok", "GET", "/guilds/9/channels") if c["name"] == "partnerskap")
                   ["permission_overwrites"][0]["deny"])
        self.assertTrue(deny & discord_setup.SEND)
        self.assertFalse(deny & (1 << 38))

    def test_vip_verification_gives_role_and_hides_the_code(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "77", "type": 0, "name": "verifiera"}])
        real = listener.api

        def discord(token, method, path, payload=None, timeout=20):
            if path == "/guilds/9/roles":
                return [{"id": "500", "name": "💎 VIP"}]
            if method in ("PUT", "DELETE"):
                calls.append((method, path, payload))
                return None
            return real(token, method, path, payload, timeout)

        listener.api = discord
        code = store.discord_link_code(4242)
        self.assertEqual(store.discord_link_code(4242), code)                # samma kod tills den används
        listener.poll(store)                                                 # första gången
        inbox["77"] = [[{"id": "10", "content": f"här: {code.lower()}", "author": {"id": "7"}},
                        {"id": "11", "content": "DC-FEL123", "author": {"id": "8"}}]]
        listener.next_invites = 1e18
        listener.poll(store)
        self.assertIn(("DELETE", "/channels/77/messages/10", None), calls)   # koden syns inte kvar
        self.assertIn(("PUT", "/guilds/9/members/7/roles/500", None), calls)
        self.assertNotIn(("PUT", "/guilds/9/members/8/roles/500", None), calls)
        replies = [p["content"] for m, path, p in calls if m == "POST" and path == "/channels/77/messages"]
        self.assertIn("är nu **💎 VIP**", replies[0])
        self.assertIn("koden stämmer inte", replies[1])
        self.assertEqual(store.discord_links(), [(4242, "7")])
        self.assertIsNone(store.claim_discord_link(code, "99"))              # någon annan kan inte ta koden

    def test_vip_role_is_removed_when_leaving_telegram_and_weekly_invite_board(self):
        store, _ = self.store()
        store.discord_link_code(1)
        store.claim_discord_link(store.discord_link_code(1), "71")
        store.claim_discord_link(store.discord_link_code(2), "72")
        store.set_setting("discord:vip_role", "500")
        for code, inviter, uses in (("a", "7", 4), ("b", "8", 2), ("c", "7", 1)):
            store.set_setting(f"discord:invite:{code}", f"{inviter}:{uses}")
        api, calls = self.fake_discord([{"id": "88", "type": 0, "name": "bjud-in"}])
        posted = []

        def telegram(url, payload, timeout=20):
            posted.append(payload)
            return {"ok": True, "result": {"status": "member" if payload["user_id"] == 1 else "left"}}

        tg = vb.TelegramNotifier(TOKEN, "-1001", store=store)
        bot = vb.Bot(make_cfg(), [], FakeClient(), store, [tg])
        sunday = datetime(2026, 11, 15, 9, tzinfo=vb.STOCKHOLM)
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api), \
                mock.patch.object(vb, "http_post_json", telegram), self.assertLogs("vinted-bot", "INFO"):
            done = bot.discord_daily(sunday)
        self.assertIn("VIP-kontroll", done)
        self.assertIn(("DELETE", "/guilds/9/members/72/roles/500", None), calls)
        self.assertIn(("PUT", "/guilds/9/members/71/roles/500", None), calls)   # kvar i Telegram: rollen ges igen
        self.assertEqual(store.discord_links(), [(1, "71")])
        self.assertIn("veckans inbjudare", done)
        board = [p["embeds"][0]["description"] for m, path, p in calls if path == "/channels/88/messages"][0]
        self.assertTrue(board.startswith("🥇 <@7> – 5 nya\n🥈 <@8> – 2 nya"), board)
        store.set_setting("discord:invite:a", "7:6")                          # nästa vecka: bara det nya räknas
        self.assertEqual(json.loads(store.get_setting("discord:invites_snapshot")), {"7": 5, "8": 2})

    def test_vip_gets_unlimited_checks_and_sell_help(self):
        items = [item(id=i, brand="Moncler", title="Moncler Maya", price=1000 * i) for i in range(1, 7)]
        store, listener, inbox, calls = self.discord_listener(
            [{"id": "55", "type": 0, "name": "prischeck"}, {"id": "56", "type": 0, "name": "vip-säljhjälp"}], items)
        store.set_setting("discord:vip_role", "500")
        real = listener.api

        def discord(token, method, path, payload=None, timeout=20):
            if path.startswith("/guilds/9/members/"):
                return {"roles": ["500"] if path.endswith("/7") else []}
            return real(token, method, path, payload, timeout)

        listener.api = discord
        listener.poll(store)                                                 # första gången
        listener.next_invites = 1e18
        for n in range(5):
            listener.helper.last_by_user.clear()
            inbox["55"] = [[{"id": str(100 + n), "content": "Moncler Maya", "author": {"id": "7"}}]]
            listener.poll(store)
        answers = [p["content"] for m, path, p in calls if m == "POST" and path == "/channels/55/messages"]
        self.assertEqual(len(answers), 5)                                    # ingen gräns för VIP
        self.assertTrue(all("♾️ Obegränsat för 💎 VIP" in a for a in answers))
        listener.helper.client = FakeListingClient(listing_page(price="900"))
        inbox["56"] = [[{"id": "300", "content": "https://www.vinted.se/items/42424242-maya", "author": {"id": "7"}}]]
        listener.poll(store)
        sell = [p["content"] for m, path, p in calls if m == "POST" and path == "/channels/56/messages"][-1]
        self.assertIn("📝 Säljtext", sell)
        self.assertIn("Titel:", sell)

    def test_live_deals_and_monday_market_report(self):
        store, _ = self.store()
        api, calls = self.fake_discord([{"id": "60", "type": 0, "name": "vip-fynd"},
                                        {"id": "61", "type": 0, "name": "vip-snack"}])
        cfg = make_cfg()
        bot = vb.Bot(cfg, [], FakeClient(), store, [])
        deal = vb.Deal(item(id=5, brand="Moncler", title="Moncler Maya"), "Moncler", resale=2000, cost=900, profit=1100, roi=1.2)
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api), \
                mock.patch.object(vb, "QUIET", True):
            bot.notify(deal)
        live = [p for m, path, p in calls if path == "/channels/60/messages"][0]["embeds"][0]
        self.assertIn("Moncler", live["title"])
        monday = datetime(2026, 11, 16, 9, tzinfo=vb.STOCKHOLM)
        ts = int(monday.timestamp()) - 86400
        rows = [("Moncler", 1100, 240), ("Moncler", 900, 600), ("Moncler", 800, None), ("Diesel", 200, None),
                ("Diesel", 150, None), ("Diesel", 180, None)]
        for i, (brand, profit, sold) in enumerate(rows, 10):
            store.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)", (i, ts, "S", brand, brand, 500, 550, 2000, profit, "u"))
            store.record_sent("-1001", i, i, "photo", "x", "u")
            if sold:
                store.db.execute("UPDATE sent SET status = 'SÅLD', sold_after = ? WHERE item_id = ?", (sold, i))
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertIn("marknadsrapporten", bot.discord_daily(monday))
        report = [p for m, path, p in calls if path == "/channels/61/messages"][0]["embeds"][0]
        self.assertEqual(report["title"], "📈 Veckans marknadsrapport")
        self.assertIn("• Moncler – hälften sålda inom 5 min", report["description"])
        self.assertIn("Blir ofta liggande** – var försiktig: Diesel", report["description"])

    def test_live_deal_also_goes_to_the_brand_channel(self):
        store, _ = self.store()
        api, calls = self.fake_discord([{"id": "60", "type": 0, "name": "vip-fynd"},
                                        {"id": "62", "type": 0, "name": "stone-island"}])
        cfg = make_cfg(brand_topics=True)
        search = vb.build_search({"name": "Stone Island jackor", "query": "stone island", "catalog": [2052],
                                  "max_price": 900, "min_profit": 100, "brands": {"Stone Island": 2000}}, cfg)
        bot = vb.Bot(cfg, [search], FakeClient(), store, [])
        deal = vb.Deal(item(id=5, brand="Stone Island", title="Stone Island jacka"), search.name, resale=2000,
                       cost=900, profit=1100, roi=1.2)
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api), \
                mock.patch.object(vb, "QUIET", True):
            bot.notify(deal)
            bot.notify(vb.Deal(item(id=6, brand="Stone Island", title="Stone Island"), search.name, resale=2000,
                               cost=900, profit=1100, roi=1.2))
        posted = [path for m, path, p in calls if m == "POST"]
        self.assertEqual(posted, ["/channels/60/messages", "/channels/62/messages"] * 2)

    def test_vip_can_be_bought_in_discord(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "57", "type": 0, "name": "köp-vip"}])
        store.set_setting("join:payinfo", "Swisha 99 kr till 070-000 00 00")
        listener.poll(store)                                                  # första gången: bara nya meddelanden
        inbox["57"] = [[{"id": "101", "content": "köp", "author": {"id": "7", "username": "kalle"}}]]
        listener.poll(store)
        made = [(m, path, p) for m, path, p in calls if m in ("POST", "PUT", "DELETE")]
        self.assertIn(("DELETE", "/channels/57/messages/101", None), made)  # kanalen hålls tom
        thread = next(p for m, path, p in made if path == "/channels/57/threads")
        self.assertEqual((thread["type"], thread["invitable"]), (12, False))  # privat tråd
        posts = [(path, p) for m, path, p in made if m == "POST" and path.endswith("/messages")]
        tid = posts[0][0].split("/")[2]
        self.assertIn(("PUT", f"/channels/{tid}/thread-members/7", None), made)
        self.assertIn("Swisha 99 kr", posts[0][1]["content"])
        # Skärmdumpen i tråden → ägaren i Telegram med knappar
        sent = []

        class FakeTelegram:
            def owner(self, store):
                return "1"

            def to_applications(self, store, method, payload):
                sent.append((method, payload))
                return True
        listener.telegram = FakeTelegram()
        inbox[tid] = [[{"id": "200", "content": "betalt", "author": {"id": "7"},
                        "attachments": [{"url": "https://cdn.example/kvitto.png", "content_type": "image/png"}]}]]
        listener.next_threads = 0
        listener.poll(store)
        (method, payload), = sent
        self.assertEqual((method, payload["photo"]), ("sendPhoto", "https://cdn.example/kvitto.png"))
        self.assertIn("Ska ha betalat: <b>150 kr</b>", payload["caption"])
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "dpay:ok:7")
        self.assertEqual(json.loads(store.get_setting("dpay:user:7"))["status"], "väntar")
        # Ägaren godkänner i Telegram → inbjudan som fungerar en gång → svaret i tråden
        tg_calls = []

        def tg_post(url, payload, timeout=20):
            tg_calls.append((url.rsplit("/", 1)[1], payload))
            if url.endswith("/createChatInviteLink"):
                return {"ok": True, "result": {"invite_link": "https://t.me/+engang"}}
            return {"ok": True, "result": True}
        with mock.patch.object(vb, "http_post_json", side_effect=tg_post):
            owner = vb.LegitListener(TOKEN, Path(store.db.execute("PRAGMA database_list").fetchone()[2]), make_cfg(),
                                     [], LEGIT_TIPS, fixed_chat="-1001", api=LegitTelegram(), client=FakeListingClient(listing_page(42424242)))
            store.set_setting(vb.telegram_chat_key(TOKEN) + ":owner", "1")
            owner.discord_pay_decision({"id": "q", "from": {"id": 2}, "message": {}}, "dpay:ok:7", store)
            self.assertEqual(json.loads(store.get_setting("dpay:user:7"))["status"], "väntar")   # bara ägaren
            owner.discord_pay_decision({"id": "q", "from": {"id": 1}, "message": {}}, "dpay:ok:7", store)
        invite = dict(tg_calls)["createChatInviteLink"]
        self.assertEqual((invite["chat_id"], invite["member_limit"]), ("-1001", 1))
        listener.next_threads = 0
        listener.poll(store)
        answer = [p["content"] for m, path, p in calls if m == "POST" and path == f"/channels/{tid}/messages"][-1]
        self.assertIn("https://t.me/+engang", answer)
        self.assertEqual(json.loads(store.get_setting("dpay:user:7"))["status"], "godkänd")

    def test_owner_is_added_to_purchase_threads_and_gets_a_link(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "57", "type": 0, "name": "köp-vip"}])
        listener.poll(store)
        inbox["57"] = [[{"id": "101", "content": "köp", "author": {"id": "7", "username": "kalle"}}]]
        listener.poll(store)
        tid = next(path for m, path, p in calls if m == "POST" and path.endswith("/messages")
                   and path != "/channels/57/messages").split("/")[2]
        self.assertIn(("PUT", f"/channels/{tid}/thread-members/1000", None), calls)   # ägaren ser tråden
        sent = []

        class FakeTelegram:
            def owner(self, store):
                return "1"

            def to_applications(self, store, method, payload):
                sent.append((method, payload))
                return True
        listener.telegram = FakeTelegram()
        inbox[tid] = [[{"id": "200", "content": "", "author": {"id": "7"},
                        "attachments": [{"url": "https://cdn.example/kvitto.png", "content_type": "image/png"}]}]]
        listener.next_threads = 0
        listener.poll(store)
        self.assertIn(f"https://discord.com/channels/9/{tid}", sent[0][1]["caption"])

    def test_old_purchase_threads_get_the_owner_added(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "57", "type": 0, "name": "köp-vip"}])
        store.set_setting("dpay:user:7", json.dumps({"thread": "777", "name": "Kalle", "status": "väntar",
                                                     "last": "1", "since": int(time.time())}))
        listener.poll(store)
        self.assertIn(("PUT", "/channels/777/thread-members/1000", None), calls)
        self.assertTrue(json.loads(store.get_setting("dpay:user:7"))["owner_added"])

    def test_invite_can_be_revoked_and_buyer_is_told_in_the_thread(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "57", "type": 0, "name": "köp-vip"}])
        store.set_setting("dpay:user:7", json.dumps({"thread": "777", "name": "Molscho.URX", "status": "godkänd",
                                                     "link": "https://t.me/+engang", "last": "1",
                                                     "since": int(time.time()), "owner_added": True}))
        tg_calls = []

        def tg_post(url, payload, timeout=20):
            tg_calls.append((url.rsplit("/", 1)[1], payload))
            return {"ok": True, "result": True}
        cfg = make_cfg()
        cfg["revoke_invites"] = ["molscho"]
        with mock.patch.object(vb, "http_post_json", side_effect=tg_post):
            owner = vb.LegitListener(TOKEN, Path(store.db.execute("PRAGMA database_list").fetchone()[2]), cfg,
                                     [], LEGIT_TIPS, fixed_chat="-1001", api=LegitTelegram(), client=FakeListingClient(listing_page(42424242)))
            store.set_setting(vb.telegram_chat_key(TOKEN) + ":owner", "1")
            owner.revoke_from_config(store)
            owner.revoke_from_config(store)                                   # bara en gång
        revokes = [p for m, p in tg_calls if m == "revokeChatInviteLink"]
        self.assertEqual(revokes, [{"chat_id": "-1001", "invite_link": "https://t.me/+engang"}])
        report = [p for m, p in tg_calls if m == "sendMessage"]
        self.assertIn("inbjudan är återkallad", report[0]["text"])
        state = json.loads(store.get_setting("dpay:user:7"))
        self.assertEqual((state["status"], state["link"]), ("betalar", None))
        listener.poll(store)
        msg = [p for m, path, p in calls if m == "POST" and path == "/channels/777/messages"][-1]
        self.assertIn("återkallad", msg["content"])
        self.assertIn("150 kr", msg["content"])

    def test_buyer_can_get_a_new_invite_in_the_thread(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "57", "type": 0, "name": "köp-vip"}])
        store.set_setting("dpay:user:7", json.dumps({"thread": "777", "name": "Molscho.URX", "status": "godkänd",
                                                     "link": "https://t.me/+gammal", "revoked": True, "last": "1",
                                                     "since": int(time.time()), "owner_added": True}))
        tg_calls = []

        def tg_post(url, payload, timeout=20):
            tg_calls.append((url.rsplit("/", 1)[1], payload))
            if url.endswith("/createChatInviteLink"):
                return {"ok": True, "result": {"invite_link": "https://t.me/+ny"}}
            return {"ok": True, "result": True}
        cfg = make_cfg()
        cfg["resend_invites"] = ["molscho"]
        with mock.patch.object(vb, "http_post_json", side_effect=tg_post):
            owner = vb.LegitListener(TOKEN, Path(store.db.execute("PRAGMA database_list").fetchone()[2]), cfg,
                                     [], LEGIT_TIPS, fixed_chat="-1001", api=LegitTelegram(), client=FakeListingClient(listing_page(42424242)))
            store.set_setting(vb.telegram_chat_key(TOKEN) + ":owner", "1")
            owner.resend_from_config(store)
            owner.resend_from_config(store)                                   # bara en gång
        self.assertEqual([p for m, p in tg_calls if m == "revokeChatInviteLink"],
                         [{"chat_id": "-1001", "invite_link": "https://t.me/+gammal"}])
        invite, = [p for m, p in tg_calls if m == "createChatInviteLink"]
        self.assertEqual((invite["member_limit"], invite["name"]), (1, "Discord-VIP"))
        self.assertIn("ny inbjudan skapad", [p for m, p in tg_calls if m == "sendMessage"][0]["text"])
        state = json.loads(store.get_setting("dpay:user:7"))
        self.assertEqual((state["status"], state["link"], state["revoked"]), ("godkänd", "https://t.me/+ny", False))
        listener.poll(store)
        msg = [p for m, path, p in calls if m == "POST" and path == "/channels/777/messages"][-1]
        self.assertIn("https://t.me/+ny", msg["content"])
        self.assertNotIn("återkallad", msg["content"])

    def test_support_message_opens_a_private_ticket(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "58", "type": 0, "name": "support"}])
        sent = []

        class FakeTelegram:
            def owner(self, store):
                return "1"

            def to_applications(self, store, method, payload):
                sent.append((method, payload))
                return True
        listener.telegram = FakeTelegram()
        listener.poll(store)
        inbox["58"] = [[{"id": "101", "content": "Jag har betalat men kom inte in", "author": {"id": "7", "username": "kalle"}}]]
        listener.poll(store)
        made = [(m, path, p) for m, path, p in calls if m in ("POST", "PUT", "DELETE")]
        self.assertIn(("DELETE", "/channels/58/messages/101", None), made)  # kanalen hålls tom
        thread = next(p for m, path, p in made if path == "/channels/58/threads")
        self.assertEqual((thread["type"], thread["invitable"]), (12, False))
        self.assertTrue(thread["name"].startswith("Ticket #1"))
        tid = next(path for m, path, p in made if m == "PUT" and path.endswith("/thread-members/7")).split("/")[2]
        self.assertIn(("PUT", f"/channels/{tid}/thread-members/1000", None), made)
        intro = next(p for m, path, p in made if m == "POST" and path == f"/channels/{tid}/messages")
        self.assertIn("> Jag har betalat men kom inte in", intro["content"])
        (method, payload), = sent
        self.assertIn("Ny support-ticket #1", payload["text"])
        self.assertIn(f"https://discord.com/channels/9/{tid}", payload["text"])
        # Skriver igen i #support: samma ticket, ingen ny tråd
        inbox["58"] = [[{"id": "102", "content": "hallå?", "author": {"id": "7", "username": "kalle"}}]]
        listener.poll(store)
        self.assertEqual(len([1 for m, path, p in calls if path == "/channels/58/threads"]), 1)
        last = [p for m, path, p in calls if m == "POST" and path == f"/channels/{tid}/messages"][-1]
        self.assertIn("hallå?", last["content"])
        self.assertIn("Nytt i ticketen", sent[-1][1]["text"])

    def test_invalid_discount_code_in_discord_purchase_thread(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "57", "type": 0, "name": "köp-vip"}])
        listener.poll(store)
        inbox["57"] = [[{"id": "101", "content": "köp", "author": {"id": "7", "username": "kalle"}}]]
        listener.poll(store)
        tid = next(path for m, path, p in calls if m == "POST" and path.endswith("/messages")
                   and path != "/channels/57/messages").split("/")[2]
        sent = []

        class FakeTelegram:
            def owner(self, store):
                return "1"

            def to_applications(self, store, method, payload):
                sent.append((method, payload))
                return True
        listener.telegram = FakeTelegram()
        inbox[tid] = [[{"id": "200", "content": "VIP50-FEL", "author": {"id": "7"}}]]
        listener.next_threads = 0
        listener.poll(store)
        replies = [p["content"] for m, path, p in calls if m == "POST" and path == f"/channels/{tid}/messages"]
        self.assertIn("Ingen giltig rabattkod", replies[-1])
        self.assertIn("**150 kr**", replies[-1])
        inbox[tid] = [[{"id": "201", "content": "betalade 75", "author": {"id": "7"},
                        "attachments": [{"url": "https://cdn.example/kvitto.png", "content_type": "image/png"}]}]]
        listener.next_threads = 0
        listener.poll(store)
        (method, payload), = sent
        self.assertIn("Ska ha betalat: <b>150 kr</b> – ingen giltig rabattkod", payload["caption"])
        self.assertIn("inte gäller", payload["caption"])

    def test_warns_once_when_message_content_is_missing(self):
        store, listener, inbox, calls = self.discord_listener([{"id": "55", "type": 0, "name": "prischeck"}])
        listener.poll(store)
        inbox["55"] = [[{"id": "101", "content": "", "author": {"id": "7"}}, {"id": "102", "content": "", "author": {"id": "8"}}]]
        with self.assertLogs("vinted-bot", "WARNING") as logs:
            listener.poll(store)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("Message Content Intent", logs.output[0])

    def test_weekly_best_on_sundays(self):
        store, _ = self.store()
        sunday = datetime(2026, 11, 15, 21, tzinfo=vb.STOCKHOLM)
        ts = int(sunday.timestamp()) - 86400
        for i, profit in enumerate((300, 1100, 700, 500), 1):
            store.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (i, ts, "S", f"Märke{i}", f"Plagg {i}", 500, 550, 2000, profit, "u"))
            store.record_sent("-1001", i, i, "photo", "x", "u")
        store.db.execute("UPDATE sent SET status = 'SÅLD', sold_after = 600 WHERE item_id != 2")
        api, calls = self.fake_discord([{"id": "2", "type": 0, "name": "sålda-fynd"}])
        bot = vb.Bot(make_cfg(), [], FakeClient(), store, [])
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertIn("veckans bästa", bot.discord_daily(sunday))
        week = [p["embeds"][0] for m, path, p in calls if m == "POST" and "Veckans" in p["embeds"][0]["title"]][0]
        text = week["description"]
        self.assertTrue(text.startswith("🥇 **Märke3**"), text)              # största sålda (Märke2 såldes inte)
        self.assertIn("🥉 **Märke1**", text)
        self.assertIn("sålt inom 10 min", text)

    def test_daily_tip_and_summary(self):
        store, _ = self.store()
        now = datetime(2026, 11, 11, 21, tzinfo=vb.STOCKHOLM)
        ts = int(now.timestamp()) - 3600
        for i, (brand, profit) in enumerate((("Moncler", 1100), ("Diesel", 300)), 1):
            store.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (i, ts, "S", brand, brand, 500, 550, 2000, profit, "u"))
        store.record_sent("-1001", 1, 1, "photo", "x", "u")
        store.db.execute("UPDATE sent SET ts = ?, status = 'SÅLD', sold_after = 240", (ts,))
        api, calls = self.fake_discord([{"id": "1", "type": 0, "name": "tips"}, {"id": "2", "type": 0, "name": "sålda-fynd"}])
        bot = vb.Bot(make_cfg(), [], FakeClient(), store, [])
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.discord_daily(now), ["tips", "sammanfattning"])
            self.assertEqual(bot.discord_daily(now), [])                     # en gång per dag
        posts = {path: p["embeds"][0] for m, path, p in calls if m == "POST"}
        self.assertIn(posts["/channels/1/messages"]["description"], vb.RESELL_TIPS)
        summary = posts["/channels/2/messages"]["description"]
        self.assertIn("**2 fynd** idag med möjlig vinst på totalt **1 400 kr**", summary)
        self.assertIn("Snabbast: Moncler – sålt inom 5 min.", summary)

    def test_weekly_giveaway_starts_draws_a_winner_and_starts_again(self):
        store, _ = self.store()
        store.set_setting("join:link:-1001", "https://t.me/+ansok")
        api, calls = self.fake_discord([{"id": "70", "type": 0, "name": "giveaway"}])
        reactions = []

        def discord(token, method, path, payload=None, timeout=20):
            if "/reactions/" in path and method == "GET":
                calls.append((method, path, payload))
                return reactions
            if path == "/guilds/9":
                return {"owner_id": "1"}
            if path.startswith("/guilds/9/members/"):
                if path.endswith("/8"):
                    raise vb.NotifyError(404, '{"message": "Unknown Member"}')     # har lämnat servern
                return {"user": {"id": path.rsplit("/", 1)[1]}}
            if path == "/users/@me/channels":
                return {"id": "dm" + payload["recipient_id"]}
            if method == "GET" and "/messages/" in path:
                return {"content": "🎁 VECKANS GIVEAWAY"}
            if method in ("PUT", "PATCH", "DELETE") or path.startswith("/channels/dm"):
                calls.append((method, path, payload))
                return {"id": "1"}
            return api(token, method, path, payload, timeout)

        telegram = []
        tg = vb.TelegramNotifier(TOKEN, "-1001", store=store, fallback_chat="1")
        bot = vb.Bot(make_cfg(), [], FakeClient(), store, [tg])
        wednesday = datetime(2026, 12, 2, 12, tzinfo=vb.STOCKHOLM)
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", discord), \
                mock.patch.object(vb, "http_post_json", side_effect=telegram_with_members(telegram, set())), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.discord_giveaway(wednesday), "ny giveaway startad")
            first = store.get_setting("giveaway:message")
            post = [p for m, path, p in calls if m == "POST" and path == "/channels/70/messages"][0]
            self.assertIn("VECKANS GIVEAWAY: 1 månads VIP-medlemskap", post["content"])
            self.assertIn("söndag 6/12 kl. 20:00", post["content"])
            self.assertTrue(any(m == "PUT" and "/reactions/" in path for m, path, _ in calls))   # 🎉 finns redan
            self.assertIsNone(bot.discord_giveaway(wednesday.replace(hour=13)))                   # pågår
            store.set_setting("discord:invite:abc", "7:3")                                        # 7 bjöd in 3 i veckan
            reactions += [{"id": "7", "username": "gabbe"}, {"id": "8", "username": "borta"},
                          {"id": "1", "username": "ägaren"}, {"id": "42", "username": "boten", "bot": True}]
            sunday = datetime(2026, 12, 6, 20, 5, tzinfo=vb.STOCKHOLM)
            self.assertEqual(bot.discord_giveaway(sunday), "dragen (2 med), ny giveaway startad")
        (code,) = [c for (c,) in store.db.execute("SELECT code FROM giveaway_codes WHERE discord_user = '7'")]
        dm = [p["content"] for m, path, p in calls if path == "/channels/dm7/messages"][0]
        self.assertIn(code, dm)
        self.assertIn("https://t.me/+ansok", dm)
        winner_post = [p for m, path, p in calls if m == "POST" and path == "/channels/70/messages"][1]
        self.assertIn("Grattis <@7>", winner_post["content"])
        self.assertIn("2 var med med totalt 5 lotter", winner_post["content"])        # 7: 1 + 3, 8: 1
        self.assertIn(("PATCH", f"/channels/70/messages/{first}"), [(m, path) for m, path, _ in calls])
        owner = [p for p in telegram if p.get("chat_id") == "1"][-1]
        self.assertIn(code, owner["text"])
        self.assertNotEqual(store.get_setting("giveaway:message"), first)              # nästa vecka igång
        self.assertEqual(vb.next_giveaway_draw(sunday), datetime(2026, 12, 13, 20, tzinfo=vb.STOCKHOLM))

    def test_tiktok_giveaway_pays_out_only_after_the_owner_approved_the_proof(self):
        store, _ = self.store()
        for k, v in (("join:link:-1001", "https://t.me/+ansok"), ("tiktok:account", "snipes"),
                     (vb.telegram_chat_key(TOKEN) + ":owner", "1")):
            store.set_setting(k, v)
        api, calls = self.fake_discord([{"id": "70", "type": 0, "name": "giveaway"}, {"id": "80", "type": 0, "name": "support"}])
        pressed = [{"id": "7", "username": "gabbe"}, {"id": "8", "username": "kim"}, {"id": "1", "username": "ägaren"},
                   {"id": "42", "username": "boten", "bot": True}]
        threads = iter(("901", "902"))

        def discord(token, method, path, payload=None, timeout=20):
            calls.append((method, path, payload))
            if "/reactions/" in path and method == "GET":
                return pressed
            if path == "/guilds/9":
                return {"owner_id": "1"}
            if path == "/channels/80/threads":
                return {"id": next(threads)}
            if method == "GET" and "/messages/" in path:
                return {"embeds": [{"title": "🎁", "description": "Så är du med"}]}
            if method != "GET" or path.startswith("/guilds/9/members/"):
                return {"id": "555"}
            calls.pop()
            return api(token, method, path, payload, timeout)

        telegram = []
        tg = vb.TelegramNotifier(TOKEN, "-1001", store=store, fallback_chat="1")
        bot = vb.Bot(make_cfg(tiktok_giveaway={"draw": "2027-01-03"}), [], FakeClient(), store, [tg])
        listener = vb.LegitListener(TOKEN, "", bot.cfg, [], {})
        listener.tg = lambda method, payload: telegram.append(payload)
        listener.answer = lambda query, text: None
        at = lambda day, hour=20: datetime(2027, 1, day, hour, 5, tzinfo=vb.STOCKHOLM)  # noqa: E731

        def press(button, user=1):
            listener.handle({"callback_query": {"id": "q", "data": button, "from": {"id": user},
                                                "message": {"message_id": 5, "chat": {"id": 1, "type": "private"}}}}, store)

        def said(channel):
            return [p.get("content") or p["embeds"][0]["description"] for m, path, p in calls
                    if m == "POST" and path == f"/channels/{channel}/messages"]

        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", discord), \
                mock.patch.object(vb, "http_post_json", side_effect=telegram_with_members(telegram, set())), \
                self.assertLogs("vinted-bot", "INFO") as logs:
            self.assertEqual(bot.tiktok_giveaway(at(1)), "startad")
            self.assertIsNone(bot.tiktok_giveaway(at(3, 19)))                        # pågår, inget nytt inlägg
            self.assertEqual(bot.tiktok_giveaway(at(3)), "dragen (2 med)")
            first = json.loads(store.get_setting("ttg:2027-01-03"))["winner"]
            self.assertIsNone(bot.tiktok_giveaway(at(4)))                            # väntar på ägaren
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM giveaway_codes").fetchone()[0], 0)
            press(f"ttg:ok:{first}", user=99)                                        # någon annan kan inte godkänna
            self.assertIsNone(bot.tiktok_giveaway(at(4)))
            press(f"ttg:no:{first}")
            self.assertEqual(bot.tiktok_giveaway(at(4)), "dragen (2 med)")
            second = json.loads(store.get_setting("ttg:2027-01-03"))["winner"]
            self.assertEqual({first, second}, {"7", "8"})                            # samma person dras inte igen
            press(f"ttg:ok:{first}")                                                 # gammal knapp
            self.assertIsNone(bot.tiktok_giveaway(at(4)))
            press(f"ttg:ok:{second}")
            self.assertEqual(bot.tiktok_giveaway(at(4)), "vinsten utdelad")
            self.assertIsNone(bot.tiktok_giveaway(at(5)))
        ((code, user),) = store.db.execute("SELECT code, discord_user FROM giveaway_codes").fetchall()
        self.assertEqual(user, second)
        self.assertIn("https://www.tiktok.com/@snipes", said("70")[0])
        self.assertIn("söndag 3/1 kl. 20:00", said("70")[0])
        self.assertNotIn(code, "".join(said("70") + said("901")))                    # koden bara i vinnarens tråd
        self.assertIn(code, said("902")[-1])
        self.assertIn(f"Grattis <@{second}>", said("70")[-1])
        self.assertIn(("PUT", "/channels/902/thread-members/1", None), calls)        # ägaren ser tråden
        buttons = json.dumps([p.get("reply_markup") for p in telegram if p.get("chat_id") == "1"])
        self.assertIn(f"ttg:ok:{first}", buttons)
        self.assertNotRegex("".join(logs.output), "gabbe|kim|snipes|GRATIS")         # loggen är öppen

    def test_last_giveaway_is_drawn_but_no_new_one_starts(self):
        store, _ = self.store()
        api, calls = self.fake_discord([{"id": "70", "type": 0, "name": "giveaway"}])
        reactions = [{"id": "7", "username": "gabbe"}]

        def discord(token, method, path, payload=None, timeout=20):
            if "/reactions/" in path and method == "GET":
                return reactions
            if path == "/guilds/9":
                return {"owner_id": "1"}
            if path.startswith("/guilds/9/members/"):
                return {"user": {"id": path.rsplit("/", 1)[1]}}
            if path == "/users/@me/channels":
                return {"id": "dm" + payload["recipient_id"]}
            if method == "GET" and "/messages/" in path:
                return {"content": "🎁 VECKANS GIVEAWAY"}
            if method in ("PUT", "PATCH", "DELETE") or path.startswith("/channels/dm"):
                calls.append((method, path, payload))
                return {"id": "1"}
            return api(token, method, path, payload, timeout)

        cfg = make_cfg()
        bot = vb.Bot(cfg, [], FakeClient(), store, [])
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", discord), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.discord_giveaway(datetime(2026, 12, 16, 12, tzinfo=vb.STOCKHOLM)), "ny giveaway startad")
            cfg["giveaway_new"] = False                                      # den som pågår blir den sista
            self.assertEqual(bot.discord_giveaway(datetime(2026, 12, 20, 20, 5, tzinfo=vb.STOCKHOLM)), "dragen (1 med)")
        self.assertEqual(store.get_setting("giveaway:message"), "")
        posts = [p["content"] for m, path, p in calls if m == "POST" and path == "/channels/70/messages"]
        self.assertEqual(len(posts), 2)                                      # start + vinnaren, ingen ny
        self.assertIn("sista giveawayen", posts[1])
        self.assertIsNone(bot.discord_giveaway(datetime(2026, 12, 27, 20, 5, tzinfo=vb.STOCKHOLM)))

    def test_giveaway_with_deleted_channel_is_cancelled_once(self):
        store, _ = self.store()
        for key, value in (("giveaway:message", "555"), ("giveaway:ends", "1"), ("discord:channel:giveaway", "70")):
            store.set_setting(key, value)
        api, calls = self.fake_discord([{"id": "80", "type": 0, "name": "guide"}])
        guide = [{"id": "3", "author": {"bot": True}, "content": "Gratis: tips och vinster, och veckans giveaway i <#70> "
                                                               "där du kan vinna en månads VIP.\n**VIP:** allt."},
                 {"id": "4", "author": {"bot": True}, "content": "annat"}]

        def discord(token, method, path, payload=None, timeout=20):
            if path.startswith("/channels/70/"):
                raise vb.NotifyError(404, '{"message": "Unknown Channel", "code": 10003}')
            if method == "GET" and path.startswith("/channels/80/messages"):
                return guide
            if method == "PATCH":
                calls.append((method, path, payload))
                return {}
            return api(token, method, path, payload, timeout)

        tg = vb.TelegramNotifier(TOKEN, "-1001", store=store, fallback_chat="1")
        bot, told = vb.Bot(make_cfg(giveaway_new=False), [], FakeClient(), store, [tg]), []
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", discord), \
                mock.patch.object(tg, "send_private", side_effect=lambda chat, msg: told.append(msg)), \
                self.assertLogs("vinted-bot", "INFO"):
            self.assertEqual(bot.discord_giveaway(), "avslutad utan dragning")
            for _ in range(3):
                self.assertIsNone(bot.discord_giveaway())
        self.assertEqual([m.title for m in told], ["🎁 Giveawayen kunde inte dras"])
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM giveaway_codes").fetchone()[0], 0)
        self.assertEqual([(path, p["content"]) for m, path, p in calls if m == "PATCH"],
                         [("/channels/80/messages/3", "Gratis: tips och vinster.\n**VIP:** allt.")])

    def test_reactions_are_only_read_when_the_count_changes(self):
        store, _ = self.store()
        store.set_setting("discord:channel:välj-roller", "60")
        reads, counts = [], {"🌱": 1, "👖": 1}

        def api(token, method, path, payload=None, timeout=20):
            if path == "/users/@me/guilds":
                return [{"id": "9"}]
            if path.endswith("/pins"):
                return [{"id": "5", "author": {"bot": True}}]                    # Discord skickar inte med reaktionerna här
            if path == "/channels/60/messages/5":
                return {"id": "5", "reactions": [{"emoji": {"name": e}, "count": n} for e, n in counts.items() if n]}
            if path.endswith("/roles"):
                return [{"id": str(i), "name": n} for i, n in enumerate(vb.REACTION_ROLES.values())]
            if "/reactions/" in path:
                reads.append(vb.urllib.parse.unquote(path.split("/reactions/")[1].split("?")[0]))
            return []

        lis = vb.DiscordListener("tok", Path(":memory:"), make_cfg(), [], api=api)
        lis.sync_reaction_roles(store)
        self.assertEqual(len(reads), len(vb.REACTION_ROLES))                       # allt vid start
        reads.clear()
        lis.sync_reaction_roles(store)
        self.assertEqual(reads, [])
        counts["👖"] = 2
        lis.sync_reaction_roles(store)
        self.assertEqual(reads, ["👖"])
        reads.clear()
        counts.update({"🌱": 0, "👖": 0})                                          # alla tog bort sina reaktioner
        lis.sync_reaction_roles(store)
        self.assertEqual(sorted(reads), sorted(["🌱", "👖"]))
        lis.sync_reaction_roles(store)
        self.assertEqual(len(reads), 2)

    def test_prize_text(self):
        self.assertEqual(vb.prize_text({"giveaway_days": 30}), "1 månads VIP-medlemskap")
        self.assertEqual(vb.prize_text({"giveaway_days": 7}), "1 veckas VIP-medlemskap")
        self.assertEqual(vb.prize_text({"giveaway_days": False}), "ett VIP-medlemskap")

    def test_teaser_goes_to_the_sold_channel_with_the_bot(self):
        cfg = make_cfg()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = vb.Store(Path(tmp.name) / "bot.db")
        self.addCleanup(store.db.close)
        store.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (42, int(time.time()), "S", "Moncler", "Moncler Maya", 900, 1000, 2200, 1100, "u"))
        api, calls = self.fake_discord([{"id": "77", "type": 0, "name": "sålda-fynd"}])
        bot = vb.Bot(cfg, [], FakeClient(), store, [])
        with mock.patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "tok"}), mock.patch.object(vb, "discord_api", api):
            os.environ.pop("DISCORD_TEASER_WEBHOOK", None)
            self.assertTrue(bot.teaser(42, time.time() - 240, "-1001"))
        method, path, payload = calls[-1]
        self.assertEqual((method, path), ("POST", "/channels/77/messages"))
        self.assertEqual(payload["embeds"][0]["title"], "❌ SÅLD inom 5 min – Moncler")
        self.assertEqual(store.get_setting("discord:teaser_channel"), "77")

class VintedBusyTests(unittest.TestCase):
    """Vinted svarar ibland 503 i några sekunder: sökningen ska göras om, inte hoppas över."""

    def client(self, *answers):
        client = vb.VintedClient.__new__(vb.VintedClient)
        client.retries, client.retry_wait = 2, (0.0, 0.0)
        client.params = lambda *a: []
        client._fetch_once = mock.Mock(side_effect=answers)
        return client

    def test_busy_once_is_retried(self):
        client = self.client(vb.Unavailable("HTTP 503"), ["annons"])
        with mock.patch.object(vb.time, "sleep"):
            self.assertEqual(client.fetch(mock.Mock()), ["annons"])

    def test_busy_twice_gives_up(self):
        client = self.client(vb.Unavailable("HTTP 503"), vb.Unavailable("HTTP 503"), ["annons"])
        with mock.patch.object(vb.time, "sleep"), self.assertRaises(vb.FetchError):
            client.fetch(mock.Mock())
        self.assertEqual(client._fetch_once.call_count, 2)

    def test_no_retry_when_caller_is_in_a_hurry_or_page_is_wrong(self):
        for client, retries in ((self.client(vb.Unavailable("HTTP 503"), ["annons"]), 0),
                                (self.client(vb.FetchError("HTTP 400"), ["annons"]), None)):
            with mock.patch.object(vb.time, "sleep"), self.assertRaises(vb.FetchError):
                client.fetch(mock.Mock(), retries=retries)
            self.assertEqual(client._fetch_once.call_count, 1)

    def test_server_error_becomes_unavailable(self):
        client = vb.VintedClient.__new__(vb.VintedClient)
        client.base, client.timeout, client.debug_dir = "https://www.vinted.se", 5, None
        client.session = mock.Mock()
        for status, kind in ((503, vb.Unavailable), (400, vb.FetchError)):
            client.session.get.return_value = mock.Mock(status_code=status)
            with self.assertRaises(vb.FetchError) as caught:
                client._fetch_once(mock.Mock(), 1, [])
            self.assertIs(type(caught.exception), kind)


if __name__ == "__main__":
    unittest.main()
