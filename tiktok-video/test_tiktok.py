import json
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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
                text = tiktok.post_text(style, [deal], "idag", random.Random(seed))
                self.assertIn("#barbour", text)
                self.assertLess(len(text), 300)
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "a.db"
            store = vb.Store(db)
            store.set_setting(vb.telegram_chat_key("1:x") + ":owner", "55")
            store.db.close()
            video, used = Path(d) / "v.mp4", Path(d) / "used.json"
            video.write_bytes(b"film")
            (Path(d) / "text.json").write_text(json.dumps({"text": "hej <b>", "nummer": "1 av 3", "ids": [9]}))
            sent = []
            with mock.patch.object(tiktok, "HERE", Path(d)), mock.patch.object(tiktok, "upload", lambda *a: sent.append(a)), \
                    mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "1:x"}), \
                    mock.patch("sys.argv", ["t", "skicka", "--db", str(db), "--video", str(video), "--anvanda", str(used)]):
                tiktok.main()
            self.assertEqual(sent[0][2]["chat_id"], "55")
            self.assertIn("hej &lt;b&gt;", sent[0][2]["caption"])
            self.assertEqual(list(json.loads(used.read_text())), ["9"])


if __name__ == "__main__":
    unittest.main()
