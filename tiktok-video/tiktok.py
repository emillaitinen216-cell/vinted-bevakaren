#!/usr/bin/env python3
"""Dagens TikTok-videor: väljer riktiga fynd ur botens databas och skickar den färdiga videon till ägaren i Telegram.

  python tiktok.py valj  --stil fynd|salt|topp5     väljer fynd, hämtar bilder, skriver props.json och text.json
  python tiktok.py skicka --video ut/video.mp4      skickar videon och bildtexten till ägarens privata chatt
  python tiktok.py statistik [--rapport]            läser hur videorna går på TikTok (se statistik.py)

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
import statistik  # noqa: E402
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
        out.append({"id": item_id, "kind": kind, "ts": ts, "sold_after": sold_after, "roi": roi, "gain": profit, "url": photo,
                    "deal": {"title": lines[0], "lines": [line for line in lines[1:] if line], "brand": name,
                             "label": f"{name}-{kind}" if kind else name, "price": vb.money(price),
                             "resale": vb.money(resale), "profit": vb.money(profit), "percent": round(roi * 100),
                             "sold": vb.within(sold_after), "time": when.strftime("%H:%M"),
                             "date": f"{when.day} {MONTHS[when.month - 1]}"}})
    return out


def ranked(found: list[dict], style: str, boost=lambda c: 1.0) -> list[dict]:
    """Bäst först: snabbast sålda för "salt", annars störst vinst i förhållande till priset.
    boost: över 1 för märken och plagg som gått bra på TikTok."""
    if style == "salt":
        return sorted(found, key=lambda c: (c["sold_after"] > 3600, c["sold_after"] / max(1.0, c["gain"]) / boost(c)))
    return sorted(found, key=lambda c: -c["gain"] * (1 + min(c["roi"], 4)) * boost(c))


def popularity(state: dict):
    brands, kinds = statistik.lift(state, "marken"), statistik.lift(state, "plagg")
    return lambda c: 2 ** (brands.get(c["deal"]["brand"], 0) + kinds.get(c["kind"], 0))


def has_face(image) -> bool:
    import cv2
    import numpy as np
    gray = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2GRAY)
    small = min(gray.shape) // 14
    for name in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
        if len(cv2.CascadeClassifier(cv2.data.haarcascades + name).detectMultiScale(gray, 1.1, 5, minSize=(small, small))):
            return True
    return False


def gallery_photo(body: str) -> str | None:
    """Plaggets första bild ur annonssidan. Bara bilder i själva galleriet räknas – annars blir det säljarens profilbild."""
    if "self.__next_f.push" in body:
        body = "".join(json.loads(m.group(1)) for m in vb._NEXT_F.finditer(body))
    decoder = json.JSONDecoder()
    for m in re.finditer(r'\{"data":', body):
        try:
            part, _ = decoder.raw_decode(body, m.start())
        except ValueError:
            continue
        if part.get("name") != "gallery" or not isinstance(part.get("data"), dict):
            continue
        for photo in part["data"].get("photos") or []:
            links = [photo.get("url"), photo.get("full_size_url")] if isinstance(photo, dict) else [photo]
            links += re.findall(r'https://[^"\\\s]+', json.dumps(photo))
            for link in links:
                if re.match(r"https://images\d*\.vinted\.net/", str(link or "")):
                    return link
    return None


def listing_photo(client: vb.VintedClient, item_id: int) -> str | None:
    """För fynd från tiden innan boten sparade bildlänken."""
    return gallery_photo(client.fetch_listing_page(item_id) or "")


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


def pick(store: vb.Store, style: str, used: dict[str, int], photo, now: float, boost=lambda c: 1.0) -> tuple[list[dict], str]:
    """Fynden till videon och hur färska de är ("idag", "senaste dygnet" …). photo(kandidat, nummer) -> gick bilden?"""
    checked: dict[int, bool] = {}
    for days, when in ((1, "senaste dygnet"), (3, "de senaste dagarna"), (7, "senaste veckan")):
        chosen: list[dict] = []
        found = [c for c in candidates(store, int(now - days * 86400)) if str(c["id"]) not in used]
        for c in ranked(found, style, boost):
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


def post_text(style: str, deals: list[dict], when: str, rnd: random.Random, lifts: dict[str, float] | None = None) -> tuple[str, str]:
    """Bildtexten till TikTok och vilken öppningsrad den fick. Rader som gett fler visningar väljs oftare."""
    a = deals[0]
    if style == "topp5":
        hooks = [f"Topp 5 Vinted-fynd {when} 👀 Vilket hade du köpt?", f"5 fynd vår bot hittade på Vinted {when} 📈 Nummer 1 är galen",
                 f"De 5 bästa Vinted-fynden {when} – håller du med om nummer 1?"]
    elif style == "salt":
        hooks = [f"{a['label']} för {a['price']} kr – såld {a['sold']} ⚡", f"Såld {a['sold']} 😳 Hade du hunnit?",
                 f"{a['price']} kr för {a['label']} 💨 Borta {a['sold']}"]
    else:
        one = a["label"] if a["label"].endswith(("jeans", "skor")) else f"en {a['label']}"
        hooks = [f"{a['label']} för {a['price']} kr på Vinted 🤯", f"Min bot hittade {one} för {a['price']} kr 👀",
                 f"Köp för {a['price']} kr, värd ca {a['resale']} kr 📈 {a['label']} på Vinted"]
    names = [f"{style}-{i}" for i in range(len(hooks))]
    n = rnd.choices(range(len(hooks)), [2 ** (lifts or {}).get(name, 0) for name in names])[0]
    tags = ["#vinted", "#vintedfynd", "#reselling", "#secondhand", "#sverige"]
    return f"{hooks[n]} Gratis Discord – länk i bio! {' '.join(tags[:4] + [brand_tag(a)] + tags[4:])}", names[n]


def brand_tag(deal: dict) -> str:
    return "#" + re.sub(r"[^a-z0-9]", "", vb.fold(deal["brand"]))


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


def send_text(token: str, chat: str, html: str) -> None:
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"chat_id": chat, "text": html, "parse_mode": "HTML",
                                                  "link_preview_options": {"is_disabled": True}}).encode())
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except OSError as e:  # HTTPError är också ett OSError
        raise SystemExit(f"Kunde inte skicka statistiken ({type(e).__name__})") from None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("steg", choices=["valj", "skicka", "statistik"])
    ap.add_argument("--stil", choices=list(NEED), default="fynd")
    ap.add_argument("--db", type=Path, default=HERE.parent / "vinted-bot" / "vinted_bot.db")
    ap.add_argument("--anvanda", type=Path, default=HERE / "anvanda.json")
    ap.add_argument("--video", type=Path)
    ap.add_argument("--dag", default="", help="ifylld när boten startar videon: då får statistiken välja stil")
    ap.add_argument("--rapport", action="store_true", help="skicka statistiken även om det inte är söndag")
    args = ap.parse_args()
    store = vb.Store(args.db)
    now = time.time()
    state = statistik.load(args.anvanda)
    account = store.get_setting("tiktok:account") or ""
    if args.steg != "valj":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat = owner_chat(store, token) if token else ""
        if not chat:
            raise SystemExit("Hittar inte ägarens chatt.")
    if args.steg == "statistik":
        if not account:
            print("Inget TikTok-konto är angivet.")
            return
        posts = statistik.fetch(account)
        print(f"Läste siffror för {len(posts)} videor.")
        text = statistik.run(state, account, posts, now, args.rapport)
        if text:
            send_text(token, chat, text)
        statistik.save(args.anvanda, state)
        return
    if args.steg == "skicka":
        info = json.loads((HERE / "text.json").read_text(encoding="utf-8"))
        upload(token, "sendVideo", {"chat_id": chat, "width": 1080, "height": 1920, "supports_streaming": "true", "parse_mode": "HTML",
               "caption": f"<b>🎬 Dagens TikTok-video {info['nummer']}</b>\nSpara videon, lägg upp den på TikTok och klistra in "
                          f"texten (tryck på den för att kopiera):\n\n<code>{escape(info['text'], quote=False)}</code>"
                          "\n\n⚠️ Videon är reklam för din grupp, och TikTok kräver att det märks. Annars kan den stoppas från För dig. "
                          "Innan du lägger upp: <b>Fler alternativ</b> › innehållsdeklaration och annonser › slå på › "
                          "<b>Ditt varumärke</b>."
                          + ("" if account else "\n\n📊 Skriv <code>/tiktok ditt-kontonamn</code> till mig, så mäter jag vilka "
                             "videor som går bäst och gör fler sådana.")}, "video", args.video)
        used = {**state["used"], **{str(i): int(now) for i in info["ids"]}}
        state["used"] = {k: v for k, v in used.items() if v > now - USED_DAYS * 86400}
        state["videor"].append({"ts": int(now), "text": info["text"], **info["video"]})
        statistik.save(args.anvanda, state)
        print("Videon är skickad.")
        return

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

    styles = [args.stil]
    if args.dag:  # boten startade: statistiken väljer stil, och räcker inte fynden till den blir det en annan
        first = statistik.plan_style(state, args.stil, datetime.fromtimestamp(now, vb.STOCKHOLM).toordinal())
        styles = [first] + [s for s in NEED if s != first]
    for style in styles:
        chosen, when = pick(store, style, state["used"], photo, now, popularity(state))
        if chosen:
            break
    else:
        raise SystemExit("Hittade inte tillräckligt många sålda fynd med bild.")
    deals = [c["deal"] for c in chosen]
    (HERE / "props.json").write_text(json.dumps({"deals": deals, "when": when}, ensure_ascii=False), encoding="utf-8")
    number = {"fynd": "1 av 3", "salt": "2 av 3", "topp5": "3 av 3"}[args.stil]
    text, hook = post_text(style, deals, when, random.Random(), statistik.lift(state, "krok"))
    (HERE / "text.json").write_text(json.dumps({
        "text": text, "nummer": number, "ids": [c["id"] for c in chosen],
        "video": {"stil": style, "krok": hook, "tagg": brand_tag(deals[0])[1:], "marken": [d["brand"] for d in deals],
                  "plagg": sorted({c["kind"] for c in chosen if c["kind"]})}}, ensure_ascii=False), encoding="utf-8")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"stil={style}\n")
    print(f"Valde {len(chosen)} fynd.")


if __name__ == "__main__":
    main()
