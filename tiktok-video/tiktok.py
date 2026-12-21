#!/usr/bin/env python3
"""Dagens TikTok-videor: väljer riktiga fynd ur botens databas och skickar den färdiga videon till ägaren i Telegram.

  python tiktok.py valj  --stil fynd|salt|topp5     väljer fynd, hämtar bilder, skriver props.json och text.json
  python tiktok.py skicka --video ut/video.mp4      skickar videon och bildtexten till ägarens privata chatt

Bara fynd som redan är SÅLDA används: siffrorna går att visa upp, och ingen får gruppens fynd gratis. Bilder där ett
ansikte syns hoppas över. Loggen i ett publikt repo syns för alla – skriv aldrig ut fynd, chatt-id:n eller länkar.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from html import escape, unescape
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "vinted-bot"))
import vinted_bot as vb  # noqa: E402

NEED = {"fynd": 3, "salt": 3, "topp5": 5}
MAX_ROI = 8.0         # 800 % – högre än så är oftast ett fel i värdet, inte ett fynd
USED_DAYS = 14        # samma fynd visas inte igen inom så här lång tid
MONTHS = ("januari februari mars april maj juni juli augusti september oktober november december").split()
KINDS = {"dunjacka": "dunjacka", "jacka": "jacka", "faltjacka": "jacka", "jeans": "jeans", "bootcut": "jeans",
         "skor": "skor", "troja": "tröja", "skjorta": "skjorta"}


def candidates(store: vb.Store, since: int) -> list[dict]:
    """Sålda fynd från gruppen sedan since, ett per annons, med texten som skickades."""
    rows = store.db.execute(
        "SELECT d.item_id, MIN(d.ts), d.brand, d.price, d.total, d.resale, MAX(d.profit), MIN(s.sold_after), s.html, "
        "(SELECT p.url FROM photos p WHERE p.item_id = d.item_id) FROM deals d JOIN sent s ON s.item_id = d.item_id "
        "WHERE d.ts >= ? AND s.status = 'SÅLD' AND s.sold_after > 0 AND s.chat_id LIKE '-%' AND d.profit > 0 "
        "GROUP BY d.item_id", (since,)).fetchall()
    out = []
    for item_id, ts, brand, price, total, resale, profit, sold_after, html, photo in rows:
        lines = [unescape(re.sub(r"<[^>]+>", "", line)).strip() for line in str(html or "").split("\n")]
        roi = profit / max(1.0, resale - profit)
        if len(lines) < 4 or not brand or not lines[0].startswith(("🔥", "📉")) or "⚠️" in "".join(lines) or roi > MAX_ROI:
            continue
        when = datetime.fromtimestamp(ts, vb.STOCKHOLM)
        name = vb.brand_name(brand)
        tags = [vb.fold(t) for line in lines if line.startswith("🏷") for t in re.findall(r"#(\w+)", line)]
        kind = next((KINDS[t] for t in tags if t in KINDS), None)
        out.append({"id": item_id, "ts": ts, "sold_after": sold_after, "roi": roi, "gain": profit, "url": photo,
                    "deal": {"title": lines[0], "lines": [line for line in lines[1:] if line], "brand": name,
                             "label": f"{name}-{kind}" if kind else name, "price": vb.money(price),
                             "resale": vb.money(resale), "profit": vb.money(profit), "percent": round(roi * 100),
                             "sold": vb.within(sold_after), "time": when.strftime("%H:%M"),
                             "date": f"{when.day} {MONTHS[when.month - 1]}"}})
    return out


def ranked(found: list[dict], style: str) -> list[dict]:
    """Bäst först: snabbast sålda för "salt", annars störst vinst i förhållande till priset."""
    if style == "salt":
        return sorted(found, key=lambda c: (c["sold_after"] > 3600, c["sold_after"] / max(1.0, c["gain"])))
    return sorted(found, key=lambda c: -c["gain"] * (1 + min(c["roi"], 4)))


def has_face(image) -> bool:
    import cv2
    import numpy as np
    gray = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2GRAY)
    small = min(gray.shape) // 14
    for name in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
        if len(cv2.CascadeClassifier(cv2.data.haarcascades + name).detectMultiScale(gray, 1.1, 5, minSize=(small, small))):
            return True
    return False


def listing_photo(client: vb.VintedClient, item_id: int) -> str | None:
    """Första bilden på annonssidan – för fynd från tiden innan boten sparade bildlänken."""
    body = client.fetch_listing_page(item_id) or ""
    if "self.__next_f.push" in body:
        body = "".join(json.loads(m.group(1)) for m in vb._NEXT_F.finditer(body))
    start = body.find('"name":"gallery"')
    m = re.search(r'https://images\d*\.vinted\.net/[^"\\\s]+', body[max(0, start - 200):] if start >= 0 else "")
    return m.group(0).replace("\\u0026", "&") if m else None


def save_photo(url: str, path: Path) -> bool:
    """Hämtar bilden. False om den är för liten eller visar ett ansikte."""
    from PIL import Image
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        image = Image.open(io.BytesIO(resp.read())).convert("RGB")
    if min(image.size) < 300 or has_face(image):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "JPEG", quality=92)
    return True


def pick(store: vb.Store, style: str, used: dict[str, int], photo, now: float) -> tuple[list[dict], str]:
    """Fynden till videon och hur färska de är ("idag", "senaste dygnet" …). photo(kandidat, nummer) -> gick bilden?"""
    checked: dict[int, bool] = {}
    for days, when in ((1, "senaste dygnet"), (3, "de senaste dagarna"), (7, "senaste veckan")):
        chosen: list[dict] = []
        found = [c for c in candidates(store, int(now - days * 86400)) if str(c["id"]) not in used]
        for c in ranked(found, style):
            if c["deal"]["brand"] in {x["deal"]["brand"] for x in chosen}:
                continue  # olika märken ser roligare ut
            if c["id"] not in checked:
                if len(checked) >= 25:
                    break
                checked[c["id"]] = photo(c)
            if checked[c["id"]]:
                chosen.append(c)
            if len(chosen) == NEED[style]:
                today = datetime.fromtimestamp(now, vb.STOCKHOLM).date()
                if all(datetime.fromtimestamp(x["ts"], vb.STOCKHOLM).date() == today for x in chosen):
                    when = "idag"
                if style == "topp5":
                    chosen.sort(key=lambda x: -x["roi"])  # "sorterat efter marginal"
                return chosen, when
    return [], ""


def post_text(style: str, deals: list[dict], when: str, rnd: random.Random) -> str:
    """Bildtexten till TikTok."""
    a = deals[0]
    if style == "topp5":
        hook = rnd.choice([f"Topp 5 Vinted-fynd {when} 👀 Vilket hade du köpt?", f"5 fynd vår bot hittade på Vinted {when} 📈 Nummer 1 är galen"])
    elif style == "salt":
        hook = rnd.choice([f"{a['label']} för {a['price']} kr – såld {a['sold']} ⚡", f"Såld {a['sold']} 😳 Hade du hunnit?"])
    else:
        hook = rnd.choice([f"{a['label']} för {a['price']} kr på Vinted 🤯", f"Min bot hittade en {a['label']} för {a['price']} kr 👀"
                           if not a["label"].endswith(("jeans", "skor")) else f"Min bot hittade {a['label']} för {a['price']} kr 👀"])
    tags = ["#vinted", "#vintedfynd", "#reselling", "#secondhand", "#sverige"]
    brand = "#" + re.sub(r"[^a-z0-9]", "", vb.fold(a["brand"]))
    return f"{hook} Gratis Discord – länk i bio! {' '.join(tags[:4] + [brand] + tags[4:])}"


def owner_chat(store: vb.Store, token: str) -> str:
    key = vb.telegram_chat_key(token)
    return store.get_setting(key + ":owner") or store.get_setting(key + ":private") or ""


def upload(token: str, method: str, fields: dict, name: str, path: Path) -> None:
    """Skickar en fil till Telegram. Fel visas utan token och chatt-id."""
    mark = uuid.uuid4().hex
    body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    body += (f'--{mark}\r\nContent-Disposition: form-data; name="{name}"; filename="{path.name}"\r\n'
             "Content-Type: video/mp4\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{mark}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={mark}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Telegram tog inte emot videon (HTTP {e.code})") from None
    except OSError as e:
        raise SystemExit(f"Kunde inte nå Telegram ({type(e).__name__})") from None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("steg", choices=["valj", "skicka"])
    ap.add_argument("--stil", choices=list(NEED), default="fynd")
    ap.add_argument("--db", type=Path, default=HERE.parent / "vinted-bot" / "vinted_bot.db")
    ap.add_argument("--anvanda", type=Path, default=HERE / "anvanda.json")
    ap.add_argument("--video", type=Path)
    args = ap.parse_args()
    store = vb.Store(args.db)
    now = time.time()
    if args.steg == "skicka":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat = owner_chat(store, token) if token else ""
        if not chat:
            raise SystemExit("Hittar inte ägarens chatt.")
        info = json.loads((HERE / "text.json").read_text(encoding="utf-8"))
        upload(token, "sendVideo", {"chat_id": chat, "width": 1080, "height": 1920, "supports_streaming": "true", "parse_mode": "HTML",
               "caption": f"<b>🎬 Dagens TikTok-video {info['nummer']}</b>\nSpara videon, lägg upp den på TikTok och klistra in "
                          f"texten (tryck på den för att kopiera):\n\n<code>{escape(info['text'], quote=False)}</code>"}, "video", args.video)
        used = json.loads(args.anvanda.read_text()) if args.anvanda.exists() else {}
        used.update({str(i): int(now) for i in info["ids"]})
        args.anvanda.write_text(json.dumps({k: v for k, v in used.items() if v > now - USED_DAYS * 86400}))
        print("Videon är skickad.")
        return

    used = json.loads(args.anvanda.read_text()) if args.anvanda.exists() else {}
    client = None

    def photo(c: dict) -> bool:
        nonlocal client
        try:
            if not c["url"]:
                if client is None:
                    client = vb.VintedClient("vinted.se", "SEK", "chrome")
                else:
                    time.sleep(random.uniform(4, 6))
                c["url"] = listing_photo(client, c["id"])
            c["deal"]["photo"] = f"fynd/{c['id']}.jpg"
            return bool(c["url"]) and save_photo(c["url"], HERE / "public" / c["deal"]["photo"])
        except Exception as e:  # en bild som krånglar: ta nästa fynd
            print(f"En bild gick inte att hämta ({type(e).__name__})")
            return False

    chosen, when = pick(store, args.stil, used, photo, now)
    if not chosen:
        raise SystemExit("Hittade inte tillräckligt många sålda fynd med bild.")
    deals = [c["deal"] for c in chosen]
    (HERE / "props.json").write_text(json.dumps({"deals": deals, "when": when}, ensure_ascii=False), encoding="utf-8")
    number = {"fynd": "1 av 3", "salt": "2 av 3", "topp5": "3 av 3"}[args.stil]
    (HERE / "text.json").write_text(json.dumps({"text": post_text(args.stil, deals, when, random.Random()), "nummer": number,
                                                "ids": [c["id"] for c in chosen]}, ensure_ascii=False), encoding="utf-8")
    print(f"Valde {len(chosen)} fynd.")


if __name__ == "__main__":
    main()
