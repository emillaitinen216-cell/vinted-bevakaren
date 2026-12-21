import json
import random
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import statistik
import tiktok
from tiktok import vb


class TikTokTests(unittest.TestCase):
    def setUp(self):
        self.store = vb.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.now = time.time()

    def deal(self, i, brand="Barbour", price=114.0, profit=724.0, resale=900.0, sold=600, age=3600, icon="🔥", warn="", chat="-100", status="SÅLD"):
        ts = int(self.now - age)
        self.store.db.execute("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?,?,?)", (i, ts, "S", brand, "Takki", price, price + 13, resale, profit, "u"))
        html = (f"<b>{icon} {brand} – {price:.0f} kr (≈ +{profit:.0f} kr)</b>\nTakki &amp; mer\n💰 {price:.0f} kr\n📈 Säljvärde ≈ {resale:.0f} kr"
                f"\n{warn}\n🏷 #{brand} #Fältjacka")
        self.store.record_sent(chat, i, i, "photo", html, "u")
        self.store.db.execute("UPDATE sent SET ts = ?, status = ?, sold_after = ? WHERE item_id = ?", (ts, status, sold if status else None, i))
        self.store.db.execute("INSERT INTO photos VALUES (?, ?, ?)", (i, f"https://x/{i}.jpg", ts))

    def pick(self, style, used=(), bad=()):
        return tiktok.pick(self.store, style, {str(i): 1 for i in used}, lambda c: c["id"] not in bad, self.now)

    def test_face_check_runs_with_the_installed_opencv(self):
        try:
            import cv2  # noqa: F401
            from PIL import Image
        except ImportError:
            self.skipTest("opencv eller pillow saknas")
        self.assertFalse(tiktok.has_face(Image.new("RGB", (400, 500), "white")))

    def test_photo_is_the_garment_and_never_the_seller(self):
        def part(name, data):  # samma ordning som hos Vinted: namnet står EFTER innehållet
            return '["$","$L8a",null,' + json.dumps({"data": data, "exposures": [], "name": name, "type": name}) + "]"
        seller = part("user_info_header", {"photo": {"url": "https://images1.vinted.net/t/hund.jpeg?s=1"}})
        garment = "https://images1.vinted.net/t/plagg.webp?s=2&x=3"
        for photo in ({"id": 1, "url": garment}, {"id": 1, "thumbnails": [{"url": garment}]}):
            page = seller + part("gallery", {"item_id": "1", "photos": [photo, {"url": "https://images1.vinted.net/t/2.webp"}]}) + seller
            self.assertEqual(tiktok.gallery_photo(page), garment)
            self.assertEqual(tiktok.gallery_photo(f"<script>self.__next_f.push([1,{json.dumps(page)}])</script>"), garment)
        self.assertIsNone(tiktok.gallery_photo(seller + part("gallery", {"photos": []}) + seller))

    def test_only_real_sold_deals_without_warnings(self):
        self.deal(1)
        self.deal(2, status=None)                       # inte såld än
        self.deal(3, warn="⚠️ Misstänkt lågt pris")
        self.deal(4, profit=2000.0, resale=2100.0)      # orimligt värde
        self.deal(5, chat="77")                         # privat bevakning
        found, = tiktok.candidates(self.store, 0)
        self.assertEqual(found["id"], 1)
        self.assertEqual((found["deal"]["label"], found["deal"]["price"], found["deal"]["sold"]), ("Barbour-jacka", "114", "inom 10 min"))
        self.assertEqual(found["deal"]["lines"][0], "Takki & mer")

    def test_different_brands_new_deals_and_no_bad_photos(self):
        for i, brand in enumerate(["Barbour", "Barbour", "Moncler", "Diesel", "Replay", "Lee"], 1):
            self.deal(i, brand)
        chosen, _ = self.pick("fynd", used=[3], bad=[4])
        self.assertEqual(len({c["deal"]["brand"] for c in chosen}), 3)
        self.assertFalse({3, 4} & {c["id"] for c in chosen})
        self.assertEqual(self.pick("topp5", used=[3], bad=[4]), ([], ""))

    def test_top5_is_sorted_by_margin_and_salt_by_speed(self):
        for i, brand in enumerate("ABCDEF"):
            self.deal(i + 1, brand, profit=200.0 + 50 * i, sold=600 * (6 - i))
        chosen, when = self.pick("topp5")
        self.assertEqual([c["roi"] for c in chosen], sorted((c["roi"] for c in chosen), reverse=True))
        self.assertEqual(self.pick("salt")[0][0]["id"], 6)
        self.assertIn(when, ("idag", "senaste dygnet"))

    def test_older_deals_are_not_called_today(self):
        for i, brand in enumerate("ABC"):
            self.deal(i + 1, brand, age=5 * 86400)
        self.assertEqual(self.pick("fynd")[1], "senaste veckan")

    def test_text_and_sending(self):
        self.deal(1)
        deal = tiktok.candidates(self.store, 0)[0]["deal"]
        for style in tiktok.NEED:
            for seed in range(6):
                text, hook = tiktok.post_text(style, [deal], "idag", random.Random(seed))
                self.assertTrue(hook.startswith(style))
                self.assertIn("#barbour", text)
                self.assertLess(len(text), 300)
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "a.db"
            store = vb.Store(db)
            store.set_setting(vb.telegram_chat_key("1:x") + ":owner", "55")
            store.db.close()
            video, used = Path(d) / "v.mp4", Path(d) / "used.json"
            video.write_bytes(b"film")
            (Path(d) / "text.json").write_text(json.dumps({"text": "hej <b>", "nummer": "1 av 3", "ids": [9], "video": {"stil": "fynd"}}))
            sent = []
            with mock.patch.object(tiktok, "HERE", Path(d)), mock.patch.object(tiktok, "upload", lambda *a: sent.append(a)), \
                    mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "1:x"}), \
                    mock.patch("sys.argv", ["t", "skicka", "--db", str(db), "--video", str(video), "--anvanda", str(used)]):
                tiktok.main()
            self.assertEqual(sent[0][2]["chat_id"], "55")
            self.assertIn("hej &lt;b&gt;", sent[0][2]["caption"])
            self.assertIn("/tiktok ditt-kontonamn", sent[0][2]["caption"])
            self.assertIn("Ditt varumärke", sent[0][2]["caption"])
            self.assertLess(len(sent[0][2]["caption"]) + 300, 1024)  # Telegrams gräns, med plats för en lång bildtext
            state = json.loads(used.read_text())
            self.assertEqual(list(state["used"]), ["9"])
            self.assertEqual((state["videor"][0]["stil"], state["videor"][0]["text"]), ("fynd", "hej <b>"))

    # ---- statistiken ----
    def video(self, i, style="fynd", views=None, brand="Barbour", kind="jacka", age=5 * 86400, hook=None):
        """En video som gjorts här, och inlägget om den lagts upp."""
        ts = int(self.now - age)
        text = f"{hook or f'{brand}-{kind} för {i} kr på Vinted 🤯'} Gratis Discord – länk i bio! #vinted #{brand.lower()}"
        self.state["videor"].append({"ts": ts, "text": text, "stil": style, "krok": f"{style}-{i % 3}", "tagg": brand.lower(),
                                     "marken": [brand], "plagg": [kind]})
        if views is not None:
            self.posts.append({"id": f"p{i}", "ts": ts + 600, "text": text, "visn": views, "gilla": 5, "komm": 1, "del": 0})

    def fresh(self):
        self.state, self.posts = statistik.load(Path("/finns/inte")), []

    def test_old_state_file_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.json"
            p.write_text('{"123": 5}')
            self.assertEqual(statistik.load(p)["used"], {"123": 5})

    def test_posts_are_matched_to_our_videos(self):
        self.fresh()
        same = "Topp 5 Vinted-fynd idag 👀 Vilket hade du köpt?"
        self.video(1, "topp5", 100, "Barbour", hook=same)
        self.video(2, "topp5", 200, "Moncler", hook=same)   # samma öppning, samma dag: märket avgör
        self.video(3, views=None)                           # aldrig upplagd
        self.posts.append({"id": "eget", "ts": int(self.now - 86400), "text": "Min egen video", "visn": 9, "gilla": 0, "komm": 0, "del": 0})
        statistik.update(self.state, "konto", self.posts, self.now)
        self.assertEqual([v.get("inlagg") for v in self.state["videor"]], ["p1", "p2", None])
        statistik.update(self.state, "annat", [], self.now)  # nytt konto: börja om
        self.assertEqual([v.get("inlagg") for v in self.state["videor"]], [None] * 3)

    def test_young_videos_are_not_compared_and_first_ripe_count_is_kept(self):
        self.fresh()
        self.video(1, views=50, age=86400)
        statistik.update(self.state, "konto", self.posts, self.now)
        self.assertEqual(statistik.measured(self.state), [])
        for later, views in ((2, 80), (9, 900)):
            self.posts[0]["visn"] = views
            statistik.update(self.state, "konto", self.posts, self.now + later * 86400)
        self.assertEqual(statistik.measured(self.state)[0][1], 80)

    def test_good_styles_brands_and_garments_are_chosen_more(self):
        self.fresh()
        for i in range(12):
            style = list(tiktok.NEED)[i % 3]
            self.video(i, style, 4000 if style == "salt" else 200, "Diesel" if style == "salt" else "Lee", "jeans" if style == "salt" else "skor")
        early = dict(self.state, videor=self.state["videor"][:9])
        statistik.update(early, "konto", self.posts[:9], self.now)
        self.assertEqual(statistik.plan_style(early, "fynd", 1), "fynd")  # för lite att gå på
        self.assertIn("Jag behöver 4 videor", statistik.report(early, self.now))
        self.state["poster"] = {}
        statistik.update(self.state, "konto", self.posts, self.now)
        self.assertEqual([statistik.plan_style(self.state, slot, 1) for slot in ("fynd", "topp5")], ["salt", "salt"])
        self.assertEqual({statistik.plan_style(self.state, "salt", d) for d in (1, 2)}, {"fynd", "topp5"})
        boost = tiktok.popularity(self.state)
        good = {"deal": {"brand": "Diesel"}, "kind": "jeans", "gain": 100.0, "roi": 1.0, "sold_after": 600}
        bad = {"deal": {"brand": "Lee"}, "kind": "skor", "gain": 110.0, "roi": 1.0, "sold_after": 600}
        new = {"deal": {"brand": "Ny"}, "kind": None, "gain": 1.0, "roi": 1.0, "sold_after": 600}
        self.assertGreater(boost(good), boost(new))
        for style in tiktok.NEED:
            self.assertIs(tiktok.ranked([bad, good], style, boost)[0], good)
            self.assertIs(tiktok.ranked([good, bad], style)[0], bad)
        text = statistik.report(self.state, self.now)
        self.assertIn("flest av sorten ”Såldes snabbt”", text)
        self.assertIn("Märken som går bäst: Diesel", text)
        self.assertLess(len(text), 4000)

    def test_when_the_owner_gets_a_message(self):
        self.fresh()
        self.assertIn("Hittar inga videor", statistik.run(self.state, "konto", [], self.now, False))
        self.assertIsNone(statistik.run(self.state, "konto", [], self.now, False))        # tjata inte
        self.video(1, views=10)
        self.assertIn("Så går det", statistik.run(self.state, "konto", self.posts, self.now, False))
        sunday = datetime(2026, 12, 20, 19, 10, tzinfo=vb.STOCKHOLM).timestamp()
        self.state["rapport"] = 0
        self.assertIsNone(statistik.run(self.state, "konto", self.posts, sunday - 86400, False))
        self.assertIsNotNone(statistik.run(self.state, "konto", self.posts, sunday, False))
        self.assertIsNone(statistik.run(self.state, "konto", self.posts, sunday + 3600, False))
        for _ in range(8):
            self.assertIsNone(statistik.run(self.state, "konto", [], sunday, False))
        self.assertIn("går inte att läsa", statistik.run(self.state, "konto", [], sunday, False))
        self.assertEqual(len(self.state["poster"]), 1)                                     # siffrorna finns kvar


if __name__ == "__main__":
    unittest.main()
