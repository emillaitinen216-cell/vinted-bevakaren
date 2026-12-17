"""Tester för blocket_bot. Kör: python -m unittest -v   (all data här är påhittad)"""
import base64
import json
import tempfile
import time
import unittest
from pathlib import Path

import blocket_bot as bb

HERE = Path(__file__).resolve().parent


def search_page(docs, last=1):
    state = {"queries": [
        {"queryKey": [{"scope": "user"}], "state": {"data": {}}},
        {"queryKey": [{"scope": "search"}], "state": {"data": {"docs": docs, "metadata": {"paging": {"last": last}}}}},
    ]}
    blob = base64.b64encode(json.dumps(state).encode()).decode()
    return f'<html><script type="application/json" data-react-query-state="">{blob}</script></html>'


def doc(ad_id, heading, price, memory=None, flags=("private",)):
    d = {"type": "bap", "ad_id": ad_id, "heading": heading, "price": {"amount": price, "currency_code": "SEK"},
         "canonical_url": f"https://www.blocket.se/recommerce/forsale/item/{ad_id}",
         "image": {"url": f"https://images.example/{ad_id}.jpg"}, "location": "Stad",
         "timestamp": 1_700_000_000_000, "flags": list(flags)}
    if memory:
        d["extras"] = [{"id": "memory_size", "values": [memory]}]
    return d


def item_page(description="Fint skick.", condition="Mycket bra", disposed=False):
    return ('<html><div data-testid="description"><div><p>' + description + '</p></div></div>'
            '<script>{\\"disposed\\":' + ("true" if disposed else "false") + ','
            '{\\"id\\":\\"condition\\",\\"label\\":\\"Skick\\",\\"value\\":\\"' + condition + '\\"}</script></html>')


SWAPPIE_LIKE = """<div><span class="SellCard__Title">iPhone 15 Pro</span>
<div class="SellCard__Estimate">Prisuppskattning <span>Upp till 7 149 kr</span></div></div>
<div><span class="SellCard__Title">iPhone 13 mini</span>
<div class="SellCard__Estimate">Prisuppskattning <span>Upp till 3491 kr</span></div></div>
<div><span>Gammal modell</span><div>Prisuppskattning <span>Upp till 100 kr</span></div></div>"""

FMP_LIKE = """<div><h3>Samsung Galaxy S24+</h3><p><strong>Prisuppskattning:</strong></p>
<p>Upp till</p><p><b>4010</b>kr</p></div>
<div><h3>Macbook Air 13″ M2 (2022)</h3><p><strong>Prisuppskattning:</strong></p><p>Upp till 5336kr</p></div>
<div><h3>Macbook Pro M3 (2023)</h3><p><strong>Prisuppskattning:</strong></p><p>Upp till 9000kr</p></div>"""


# --------------------------------------------------------------------------

class TextTests(unittest.TestCase):
    def test_model_keys(self):
        cases = [
            ("iphone", "Iphone 15 Pro, 128gb fint skick", "", "iPhone 15 Pro 128 GB"),
            ("iphone", "Apple iPhone 16 pro Max", "512 GB", "iPhone 16 Pro Max 512 GB"),
            ("iphone", "iphone se 2022 64gb", "", "iPhone SE 2022 64 GB"),
            ("iphone", "iPhone 15 Pro", "", None),                          # lagring saknas
            ("iphone", "Apple iPad Pro 13\" 256 GB", "", None),
            ("galaxy", "Samsung Galaxy S24 Ultra 256GB", "", "Galaxy S24 Ultra 256 GB"),
            ("galaxy", "Samsung S23+ 256 gb", "", "Galaxy S23 Plus 256 GB"),
            ("galaxy", "Galaxy Z Fold 5 512GB", "", "Galaxy Z Fold 5 512 GB"),
            ("ps5", "PlayStation 5 Slim Digital Edition", "", "PS5 Slim Digital"),
            ("ps5", "Ps5 PRO 2TB", "", "PS5 Pro"),
            ("switch", "Nintendo Switch OLED vit", "", "Switch OLED"),
            ("switch", "Nintendo Switch 2 + Mario Kart", "", "Switch 2"),
            ("gpu", "Asus TUF RTX 4070 Ti OC 12GB", "", "RTX 4070 Ti"),
            ("gpu", "PNY RTX 4070 Ti Super 16GB", "", "RTX 4070 Ti Super"),
            ("gpu", "Sapphire Radeon RX 7900 XTX", "", "RX 7900 XTX"),
            ("gpu", "RTX 3080 och RTX 3070", "", None),                     # flera kort
            ("airpods", "Airpods pro (2:a generationen)", "", "AirPods Pro 2"),
            ("airpods", "AirPods Max silver", "", "AirPods Max"),
            ("airpods", "AirPods", "", None),
            ("macbook", "MacBook Air 13\" M2 8GB 256GB", "", "MacBook Air M2 13\""),
            ("macbook", "Macbook Pro 14 M3 Pro 18GB", "", "MacBook Pro M3 Pro 14\""),
            ("macbook", "MacBook Pro 2019 i7", "", None),
        ]
        for family, title, memory, want in cases:
            with self.subTest(title=title):
                self.assertEqual(bb.model_key(family, title, memory), want)

    def test_bad_words_see_negation(self):
        words = ["trasig", "sprickor", "låst", "spärrad", "fungerar inte", "ej face id", "pc", "byte mot"]
        self.assertEqual(bb.bad_words_in("Inga sprickor, inte låst, ej spärrad", words), [])
        self.assertEqual(bb.bad_words_in("Skärmen är trasig", words), ["trasig"])
        self.assertEqual(bb.bad_words_in("Face ID fungerar inte", words), ["fungerar inte"])
        self.assertEqual(bb.bad_words_in("Ej Face ID men annars fin", words), ["ej face id"])
        self.assertEqual(bb.bad_words_in("Kort med PCIe 4.0", words), [])
        self.assertEqual(bb.bad_words_in("Gaming PC med RTX", words), ["pc"])
        self.assertEqual(bb.bad_words_in("Skärmbyte gjort hos Apple", words), [])

    def test_search_url_filters(self):
        url = bb.search_url({"q": "iphone", "category": "2.93.3217.39"}, page=2)
        for part in ("q=iphone", "product_category=2.93.3217.39", "trade_type=1", "dealer_segment=1",
                     "condition=4", "page=2", "sort=PUBLISHED_DESC"):
            self.assertIn(part, url)
        self.assertNotIn("condition=5", url)


class ParseTests(unittest.TestCase):
    def test_parse_search(self):
        page = search_page([doc(1, "iPhone 15 Pro", 7000, "128 GB", ("private", "shipping_exists")),
                            {"type": "ad", "ad_id": 2, "heading": "Reklam", "price": {"amount": 1}},
                            doc(3, "Gratis", 0)], last=7)
        listings, last = bb.parse_search(page)
        self.assertEqual(last, 7)
        self.assertEqual([l.id for l in listings], [1])
        l = listings[0]
        self.assertEqual((l.price, l.memory, l.shipping, l.ts), (7000, "128 GB", True, 1_700_000_000))
        self.assertIsNone(bb.parse_search("<html>ingen data</html>"))

    def test_parse_search_fallbacks(self):
        card = ('<article class="sf-search-ad"><a href="https://www.blocket.se/recommerce/forsale/item/{id}"></a>'
                '<img src="https://img.example/{id}.jpg"><span>7&nbsp;000&nbsp;kr</span><h2>iPhone 15 Pro</h2>'
                '<span class="mr-8"> 128 GB</span><span class="whitespace-nowrap truncate mr-8">Stad</span>{extra}</article>')
        page = card.format(id=1, extra="") + card.format(id=2, extra="<w-badge>Betald placering</w-badge>")
        listings, last = bb.parse_search(page)
        self.assertEqual(last, 1)
        self.assertEqual([(l.id, l.price, l.memory, l.location) for l in listings], [(1, 7000, "128 GB", "Stad")])
        ld = {"mainEntity": {"itemListElement": [{"item": {
            "name": "iPhone 15 Pro 128 GB", "url": "https://www.blocket.se/recommerce/forsale/item/3",
            "offers": {"price": "6500"}}}]}}
        listings, _ = bb.parse_search(f'<script type="application/ld+json">{json.dumps(ld)}</script>')
        self.assertEqual([(l.id, l.price) for l in listings], [(3, 6500)])
        self.assertIn("'Just a moment'", bb.page_hint("<html><title>Just a moment</title></html>"))

    def test_parse_item(self):
        info = bb.parse_item(item_page("Rad ett<br>rad &amp; två", "Gott skick"))
        self.assertEqual(info.description, "Rad ett\nrad & två")
        self.assertEqual(info.condition, "Gott skick")
        self.assertFalse(info.sold)
        self.assertTrue(bb.parse_item(item_page(disposed=True)).sold)

    def test_blocket_status_codes(self):
        status = {"code": 200}
        b = bb.Blocket(fetch=lambda url: (status["code"], ""), sleep=lambda s: None)
        status["code"] = 404
        self.assertTrue(b.item(5).gone)
        status["code"] = 429
        with self.assertRaises(bb.Blocked):
            b.item(5)
        status["code"] = 500
        with self.assertRaises(OSError):
            b.search({"q": "x"})


class BuybackTests(unittest.TestCase):
    def test_parse_swappie_like(self):
        self.assertEqual(bb.parse_buyback(SWAPPIE_LIKE), {"iPhone 15 Pro": 7149, "iPhone 13 mini": 3491})

    def test_parse_fmp_like(self):
        self.assertEqual(bb.parse_buyback(FMP_LIKE), {"Samsung Galaxy S24+": 4010,
                                                      "Macbook Air 13″ M2 (2022)": 5336,
                                                      "Macbook Pro M3 (2023)": 9000})

    def test_parse_embedded_data(self):
        page = ('<script>{"devices":{"phones":[{"id":1,"model":"iPhone 15 Pro","deviceCategory":"phone",'
                '"memoryOptions":["128GB","256GB"],"examplePrice":{"skuId":2,"currency":"kr","amount":7149}},'
                '{"id":3,"model":"MacBook Air M2 13","examplePrice":{"amount":5100}},'
                '{"id":4,"model":"Gammal","examplePrice":{"amount":90}}]}}</script>')
        self.assertEqual(bb.parse_buyback(page), {"iPhone 15 Pro": 7149, "MacBook Air M2 13": 5100})

    def test_matching_is_exact(self):
        table = {**bb.parse_buyback(SWAPPIE_LIKE), **bb.parse_buyback(FMP_LIKE)}
        self.assertEqual(bb.buyback_for("iPhone 15 Pro", table), 7149)
        self.assertIsNone(bb.buyback_for("iPhone 15 Pro Max", table))
        self.assertIsNone(bb.buyback_for("iPhone 15", table))
        self.assertEqual(bb.buyback_for("iPhone 13 Mini", table), 3491)
        self.assertEqual(bb.buyback_for("Galaxy S24 Plus", table), 4010)
        self.assertEqual(bb.buyback_for('MacBook Air M2 13"', table), 5336)
        self.assertIsNone(bb.buyback_for('MacBook Air M2 15"', table))
        self.assertEqual(bb.buyback_for('MacBook Pro M3 14"', table), 9000)
        self.assertIsNone(bb.buyback_for('MacBook Pro M3 Pro 14"', table))    # M3 Pro-chip är en annan modell

    def test_real_pages_if_saved(self):
        """Riktiga sidor kan sparas i testdata/ för att kolla att tolkningen fortfarande funkar."""
        for name, at_least in (("swappie.html", 15), ("fixmyphone.html", 40)):
            path = HERE / "testdata" / name
            if path.exists():
                self.assertGreaterEqual(len(bb.parse_buyback(path.read_text(encoding="utf-8"))), at_least)


class DealTests(unittest.TestCase):
    cfg = {**bb.DEFAULTS}

    def listing(self, price=5000, image=""):
        return bb.Listing(id=42, title="iPhone 15 Pro 128 GB <fin>", price=price,
                          url="https://www.blocket.se/recommerce/forsale/item/42", image=image, location="Stad")

    def test_evaluate(self):
        search = {"min_profit": 600, "min_price": 1500}
        deal, why = bb.evaluate(self.listing(5000), "iPhone 15 Pro 128 GB", search, self.cfg, 8000, 10)
        self.assertEqual(why, "")
        self.assertAlmostEqual(deal.profit, 8000 * 0.92 - 5000)
        self.assertIn("för få", bb.evaluate(self.listing(), "k", search, self.cfg, 8000, 3)[1])
        self.assertIn("under", bb.evaluate(self.listing(7000), "k", search, self.cfg, 8000, 10)[1])
        self.assertIn("misstänkt", bb.evaluate(self.listing(1600), "k", search, self.cfg, 8000, 10)[1])
        self.assertIn("minpriset", bb.evaluate(self.listing(1400), "k", search, {**self.cfg, "max_discount": 0.9},
                                               3000, 10)[1])

    def test_deal_html(self):
        deal, _ = bb.evaluate(self.listing(5000), "iPhone 15 Pro 128 GB", {}, self.cfg, 8000, 10)
        deal.buyback = [("Swappie", 7149.0, "https://swappie.example"), ("Fix My Phone", 4224.0, "https://fmp.example")]
        deal.page = bb.ItemPage(description="x" * 500, condition="Mycket bra")
        text, buttons = bb.deal_html(deal)
        self.assertIn("Swappie betalar upp till 7 149 kr", text)
        self.assertIn("Sälj direkt till Swappie: upp till <b>+2 149 kr</b>", text)
        self.assertNotIn("Sälj direkt till Fix My Phone", text)        # under priset man köper för
        self.assertIn("&lt;fin&gt;", text)
        self.assertIn("…", text)
        self.assertEqual(buttons[1][0]["callback_data"], "claim:42")
        self.assertEqual([b[0]["text"] for b in buttons[2:]], ["🏷️ Sälj till Swappie", "🏷️ Sälj till Fix My Phone"])
        deal.page.description = "<&>" * 400
        deal.buyback = deal.buyback * 30
        self.assertLessEqual(len(bb.deal_html(deal)[0]), 1000)

    def test_quiet_hours(self):
        night = time.mktime((2026, 1, 10, 2, 0, 0, 0, 0, -1))
        self.assertIsInstance(bb.in_quiet_hours(self.cfg, night), bool)
        self.assertFalse(bb.in_quiet_hours({**self.cfg, "quiet_hours": None}, night))


# --------------------------------------------------------------------------
# Hela boten med låtsas-Telegram, -Stripe och -Blocket
# --------------------------------------------------------------------------

class FakeTelegram:
    def __init__(self):
        self.calls, self.updates, self.fail = [], [], {}
        self.next_id = 100

    chat, migrate = {}, {}

    def __call__(self, token, method, params):
        self.calls.append((method, params))
        if str(params.get("chat_id")) in self.migrate:
            raise bb.TelegramError(400, "Bad Request: group chat was upgraded to a supergroup chat",
                                   {"migrate_to_chat_id": self.migrate.pop(str(params["chat_id"]))})
        if method == "getChat":
            return self.chat
        if method in self.fail:
            raise bb.TelegramError(400, self.fail[method])
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return out
        if method == "createForumTopic":
            return {"message_thread_id": 7}
        if method == "createChatInviteLink":
            return {"invite_link": "https://t.me/+abc"}
        if method in ("sendMessage", "sendPhoto", "copyMessage"):
            self.next_id += 1
            return {"message_id": self.next_id}
        return True

    def sent(self, method, **match):
        return [p for m, p in self.calls if m == method and all(p.get(k) == v for k, v in match.items())]


class FakeStripe:
    def __init__(self):
        self.sessions, self.subs, self.calls = {}, {}, []

    def __call__(self, key, method, path, params=None):
        self.calls.append((method, path, params))
        if path == "/v1/prices" and method == "GET":
            return {"data": []}
        if path == "/v1/prices":
            return {"id": "price_1"}
        if path == "/v1/checkout/sessions":
            sid = f"cs_{len(self.sessions) + 1}"
            self.sessions[sid] = {"id": sid, "url": f"https://checkout.example/{sid}", "status": "open"}
            return self.sessions[sid]
        if path.startswith("/v1/checkout/sessions/"):
            return self.sessions[path.rsplit("/", 1)[1]]
        if path.startswith("/v1/subscriptions/"):
            return {"status": self.subs.get(path.rsplit("/", 1)[1], "active")}
        if path == "/v1/billing_portal/sessions":
            return {"url": "https://portal.example"}
        raise AssertionError(path)


OWNER, GROUP, USER = 1, -100, 55


class BotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = bb.Store(Path(self.tmp.name) / "t.db")
        self.cfg = {**bb.DEFAULTS, "searches": [{"name": "iPhone", "q": "iphone", "family": "iphone",
                                                 "topic": "📱 Mobiler", "min_profit": 500}],
                    "buyback_sites": [{"name": "Swappie", "url": "https://swappie.example/", "families": ["iphone"]}],
                    "quiet_hours": None, "min_samples": 3,
                    "exclude_keywords": ["trasig", "låst", "fungerar inte"]}
        self.api = FakeTelegram()
        self.pages = {}
        self.now = 1_800_000_000.0
        self.bot = bb.Bot(self.cfg, self.store, bb.Blocket(fetch=self.fetch, sleep=lambda s: None),
                          bb.Telegram("TOKEN", api=self.api), fetch=self.fetch, clock=lambda: self.now)
        self.bot.listen = lambda seconds: None
        self.bot.blocket.between = None

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def fetch(self, url):
        for part, page in self.pages.items():
            if part in url:
                return 200, page
        return 404, ""

    def update(self, **u):
        self.api.updates.append({"update_id": len(self.api.calls) + 1, **u})
        self.bot.poll(0)

    def private(self, uid, text="", **extra):
        self.update(message={"message_id": 9, "chat": {"id": uid, "type": "private"},
                             "from": {"id": uid, "first_name": f"U{uid}"}, "text": text, **extra})

    def connect(self):
        self.private(OWNER, "/start")
        self.update(my_chat_member={"chat": {"id": GROUP, "type": "supergroup", "is_forum": True, "title": "G"},
                                    "from": {"id": OWNER}, "new_chat_member": {"status": "administrator"}})

    # ---- ägare och grupp ----
    def test_owner_and_group_setup(self):
        self.connect()
        self.assertEqual(self.bot.owner, str(OWNER))
        self.assertEqual(self.bot.group, str(GROUP))
        self.assertTrue(self.api.sent("sendMessage", chat_id=str(GROUP), message_thread_id=7))   # Start här
        self.assertTrue(self.api.sent("pinChatMessage", chat_id=str(GROUP)))
        self.private(OWNER, "/betalinfo Swish 070-000 00 00 (Test)")
        self.assertEqual(self.store.get("payinfo"), "Swish 070-000 00 00 (Test)")
        self.private(OWNER, "/lank")
        self.assertEqual(self.store.get("join_link"), "https://t.me/+abc")
        self.assertTrue(self.api.sent("createChatInviteLink", creates_join_request=True))

    def test_topics_turned_on_later(self):
        self.private(OWNER, "/start")
        self.api.fail["createForumTopic"] = "Bad Request: the chat is not a forum"
        self.update(my_chat_member={"chat": {"id": GROUP, "type": "supergroup", "title": "G"},
                                    "from": {"id": OWNER}, "new_chat_member": {"status": "administrator"}})
        self.assertEqual(len(self.api.sent("sendMessage", chat_id=str(GROUP))), 1)   # Start här i Allmänt
        del self.api.fail["createForumTopic"]
        self.api.chat = {"id": GROUP, "is_forum": True}
        self.bot.setup_group()                                   # kollar inte igen direkt
        self.assertFalse(self.api.sent("getChat"))
        self.now += 1000
        self.bot.setup_group()
        self.assertTrue(self.api.sent("getChat"))
        self.assertTrue(self.api.sent("sendMessage", chat_id=str(GROUP), message_thread_id=7))
        self.assertEqual([p["name"] for p in self.api.sent("createForumTopic")][-2:], ["📖 Start här", "📱 Mobiler"])
        self.now += 1000
        self.bot.setup_group()                                   # klart – inget mer
        self.assertEqual(len(self.api.sent("sendMessage", chat_id=str(GROUP))), 2)

    def test_not_admin_yet_tries_again(self):
        self.private(OWNER, "/start")
        self.api.fail["createForumTopic"] = "Bad Request: not enough rights to create a topic"
        self.update(my_chat_member={"chat": {"id": GROUP, "type": "supergroup", "is_forum": True, "title": "G"},
                                    "from": {"id": OWNER}, "new_chat_member": {"status": "member"}})
        del self.api.fail["createForumTopic"]
        self.now += 1000
        self.bot.setup_group()
        self.assertTrue(self.api.sent("sendMessage", chat_id=str(GROUP), message_thread_id=7))

    def test_group_becomes_supergroup(self):
        self.connect()
        self.api.migrate = {str(GROUP): -1009}
        self.bot.send(self.bot.group, "hej")
        self.assertEqual(self.bot.group, "-1009")
        self.assertTrue(self.api.sent("sendMessage", chat_id=-1009))
        self.update(message={"message_id": 1, "chat": {"id": -1009, "type": "supergroup"}, "migrate_to_chat_id": -1010})
        self.assertEqual(self.bot.group, "-1010")

    def test_stranger_cannot_take_over(self):
        self.connect()
        self.private(USER, "/betalinfo hackad")
        self.assertEqual(self.store.get("payinfo"), "")
        self.update(my_chat_member={"chat": {"id": -200, "type": "group"}, "from": {"id": USER},
                                    "new_chat_member": {"status": "administrator"}})
        self.assertEqual(self.bot.group, str(GROUP))
        self.update(callback_query={"id": "q", "from": {"id": USER}, "data": f"join:ok:{USER}"})
        self.assertIsNone(self.store.member(USER))

    # ---- Swish: ansökan → skärmdump → godkänd → går ut ----
    def test_swish_flow(self):
        self.connect()
        self.private(OWNER, "/betalinfo Swish 070-000 00 00")
        self.update(chat_join_request={"chat": {"id": GROUP}, "from": {"id": USER, "first_name": "Kim"},
                                       "user_chat_id": USER})
        self.assertEqual(self.store.member(USER)["status"], "väntar")
        self.assertIn("Swish 070-000 00 00", self.api.sent("sendMessage", chat_id=USER)[-1]["text"])
        self.private(USER, photo=[{"file_id": "x"}])
        proof = self.api.sent("copyMessage", chat_id=str(OWNER))[-1]
        self.assertEqual(proof["reply_markup"]["inline_keyboard"][0][0]["callback_data"], f"join:ok:{USER}")
        self.update(callback_query={"id": "q", "from": {"id": OWNER}, "data": f"join:ok:{USER}",
                                    "message": {"message_id": 3, "chat": {"id": OWNER}, "caption": "Betalning"}})
        self.assertTrue(self.api.sent("approveChatJoinRequest", user_id=USER))
        m = self.store.member(USER)
        self.assertEqual((m["status"], m["via"]), ("medlem", "swish"))
        self.assertAlmostEqual(m["until"], self.now + 30 * 86400)
        self.assertTrue(self.api.sent("editMessageCaption", message_id=3))
        # påminnelse, sedan ut
        self.now += 28 * 86400
        self.bot.check_members()
        self.assertIn("går ut", self.api.sent("sendMessage", chat_id=USER)[-1]["text"])
        self.now += 3 * 86400
        self.bot.check_members()
        self.assertEqual(self.store.member(USER)["status"], "slut")
        self.assertTrue(self.api.sent("banChatMember", user_id=USER))
        self.assertTrue(self.api.sent("unbanChatMember", user_id=USER))

    def test_decline(self):
        self.connect()
        self.update(chat_join_request={"chat": {"id": GROUP}, "from": {"id": USER, "first_name": "Kim"}})
        self.update(callback_query={"id": "q", "from": {"id": OWNER}, "data": f"join:no:{USER}",
                                    "message": {"message_id": 3, "chat": {"id": OWNER}, "text": "Ny"}})
        self.assertEqual(self.store.member(USER)["status"], "nekad")
        self.assertTrue(self.api.sent("declineChatJoinRequest", user_id=USER))

    def test_invite_link_when_no_request(self):
        self.connect()
        self.api.fail["approveChatJoinRequest"] = "HIDE_REQUESTER_MISSING"
        self.assertTrue(self.bot.approve(USER))
        self.assertTrue(self.api.sent("createChatInviteLink", member_limit=1))
        self.assertIn("t.me/+abc", self.api.sent("sendMessage", chat_id=USER)[-1]["text"])

    # ---- kort ----
    def test_stripe_flow(self):
        fake = FakeStripe()
        self.bot.stripe = bb.Stripe("sk_test", self.cfg, self.store, api=fake)
        self.connect()
        self.private(USER, "hej")
        text = self.api.sent("sendMessage", chat_id=USER)[-1]["text"]
        self.assertIn("https://checkout.example/cs_1", text)
        self.private(USER, "hej igen")                 # samma länk, ingen ny session
        self.assertEqual(len(fake.sessions), 1)
        fake.sessions["cs_1"].update(status="complete", payment_status="paid", subscription="sub_1", customer="cus_1")
        self.bot.stripe_check()
        m = self.store.member(USER)
        self.assertEqual((m["status"], m["via"]), ("medlem", "stripe"))
        self.assertTrue(self.api.sent("approveChatJoinRequest", user_id=USER))
        self.private(USER, "/prenumeration")
        self.assertIn("portal.example", self.api.sent("sendMessage", chat_id=USER)[-1]["text"])
        fake.subs["sub_1"] = "canceled"
        self.now += 7 * 3600
        self.bot.check_members()
        self.assertEqual(self.store.member(USER)["status"], "slut")

    # ---- fynd ----
    def market(self, n=6, price=8000):
        for i in range(n):
            self.store.see(bb.Listing(id=1000 + i, title="x", price=price + i, url=""),
                           "iPhone 15 Pro 128 GB", self.now - 3600)
        self.store.set("seeded:iPhone", 1)

    def test_finds_posts_and_marks_sold(self):
        self.connect()
        self.market()
        self.store.set_buyback("Swappie", {"iPhone 15 Pro": 7149.0}, "https://swappie.example/", self.now)
        self.pages = {"forsale/search": search_page([doc(42, "iPhone 15 Pro 128 GB", 5000),
                                                     doc(43, "iPhone 15 Pro 128 GB trasig skärm", 3000),
                                                     doc(44, "iPhone 15 Pro 128 GB", 4800)]),
                      "item/42": item_page("Inga repor, inte låst."),
                      "item/44": item_page("Face ID fungerar inte.")}
        deals = self.bot.run_searches(time.monotonic() + 60)
        self.assertEqual(sorted(d.listing.id for d in deals), [42, 44])         # 43 stoppas på rubriken
        self.assertEqual(self.bot.check_and_post(deals), 1)                       # 44 stoppas på beskrivningen
        photo = self.api.sent("sendPhoto", chat_id=str(GROUP))[-1]
        self.assertEqual(photo["message_thread_id"], 7)
        self.assertIn("Swappie betalar upp till 7 149 kr", photo["caption"])
        self.assertTrue(self.store.deal_posted(44))                               # sparad som "skip"
        # ingen dubblett nästa gång
        self.assertEqual(self.bot.run_searches(time.monotonic() + 60), [])
        # någon tar den
        q = {"id": "q", "from": {"id": USER, "first_name": "Kim"}, "data": "claim:42",
             "message": {"message_id": 101, "chat": {"id": GROUP},
                         "reply_markup": {"inline_keyboard": photo["reply_markup"]["inline_keyboard"]}}}
        self.update(callback_query=q)
        self.assertIn("Kim tar den", json.dumps(self.api.sent("editMessageReplyMarkup")[-1], ensure_ascii=False))
        self.update(callback_query={**q, "from": {"id": 77, "first_name": "Alex"}})
        self.assertIn("redan", self.api.sent("answerCallbackQuery")[-1]["text"])
        # såld
        self.now += 3600
        self.pages["item/42"] = item_page(disposed=True)
        self.assertEqual(self.bot.check_sold(time.monotonic() + 60), 1)
        edit = self.api.sent("editMessageCaption", chat_id=str(GROUP))[-1]
        self.assertTrue(edit["caption"].startswith("❌ <b>SÅLD</b>"))

    def test_price_drop_is_a_new_chance(self):
        self.connect()
        self.market()
        self.pages = {"forsale/search": search_page([doc(42, "iPhone 15 Pro 128 GB", 7900)])}
        self.assertEqual(self.bot.run_searches(time.monotonic() + 60), [])
        self.pages = {"forsale/search": search_page([doc(42, "iPhone 15 Pro 128 GB", 5000)])}
        self.assertEqual([d.listing.id for d in self.bot.run_searches(time.monotonic() + 60)], [42])

    def test_first_run_only_learns(self):
        self.connect()
        self.pages = {"forsale/search": search_page([doc(i, "iPhone 15 Pro 128 GB", 8000 if i % 4 else 4000)
                                                     for i in range(1, 30)], last=1)}
        self.assertEqual(self.bot.run_searches(time.monotonic() + 60), [])
        self.assertTrue(self.store.get("seeded:iPhone"))
        self.assertEqual(self.store.market("iPhone 15 Pro 128 GB", 0)[1], 29)

    def test_failed_first_run_learns_again(self):
        self.connect()
        self.pages = {}
        self.assertEqual(self.bot.run_searches(time.monotonic() + 60), [])
        self.assertFalse(self.store.get("seeded:iPhone"))

    def test_refresh_buyback(self):
        self.pages = {"swappie.example": SWAPPIE_LIKE}
        self.bot.refresh_buyback()
        self.assertEqual(self.bot.buyback("iPhone 15 Pro 256 GB", "iphone"),
                         [("Swappie", 7149.0, "https://swappie.example/")])
        self.assertEqual(self.bot.buyback("Galaxy S24 256 GB", "galaxy"), [])

    def test_quiet_log_hides_details(self):
        bb.QUIET = True
        try:
            self.connect()
            self.market()
            self.pages = {"forsale/search": search_page([doc(42, "iPhone 15 Pro 128 GB", 5000)]),
                          "item/42": item_page()}
            with self.assertLogs(bb.log, "INFO") as logs:
                self.bot.check_and_post(self.bot.run_searches(time.monotonic() + 60))
            self.assertNotIn("iPhone", "\n".join(logs.output))
        finally:
            bb.QUIET = False


class ConfigTests(unittest.TestCase):
    def test_shipped_config_loads(self):
        cfg = bb.load_config(HERE / "config.yaml")
        self.assertEqual({s["family"] for s in cfg["searches"]},
                         {"iphone", "galaxy", "ps5", "switch", "gpu", "airpods", "macbook"})
        self.assertNotIn("icloud", cfg["exclude_keywords"])


if __name__ == "__main__":
    unittest.main()
