"""Hur går videorna? Läser kontots öppna TikTok-sida och räknar ut vad som ska göras mer av.

Ingen inloggning behövs: visningar, gilla, kommentarer och delningar syns för alla på en öppen profil. Varje video som
gjorts här känns igen på bildtexten. Loggen är publik – skriv aldrig ut kontonamn eller texter.
"""
from __future__ import annotations

import json
import math
import re
import statistics
import subprocess
import sys
from datetime import datetime
from difflib import SequenceMatcher
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "vinted-bot"))
import vinted_bot as vb  # noqa: E402

KEEP_DAYS = 120       # så länge minns vi en video
RIPE = 48 * 3600      # visningarna jämförs först när videon legat ute i två dygn
ENOUGH = 4            # så många mätta videor per stil innan stilarna börjar viktas om
STYLES = {"fynd": "Dagens fynd", "salt": "Såldes snabbt", "topp5": "Topp 5"}
FIELDS = (("visn", "view_count"), ("gilla", "like_count"), ("komm", "comment_count"), ("del", "repost_count"))


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if "used" not in data:  # äldre fil: bara {fynd-id: tid}
        data = {"used": data}
    for key, empty in (("videor", []), ("poster", {})):
        data.setdefault(key, empty)
    return data


def save(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def fetch(account: str) -> list[dict]:
    """De senaste inläggen på den öppna profilen. Tom lista om den inte gick att läsa."""
    try:
        out = subprocess.run([sys.executable, "-m", "yt_dlp", "--flat-playlist", "--playlist-end", "60", "--no-warnings", "-J",
                              f"https://www.tiktok.com/@{account}"], capture_output=True, timeout=150, check=False).stdout
        entries = (json.loads(out or b"{}") or {}).get("entries") or []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [{"id": str(e["id"]), "ts": int(e.get("timestamp") or 0), "text": str(e.get("description") or e.get("title") or ""),
             **{ours: int(e.get(theirs) or 0) for ours, theirs in FIELDS}}
            for e in entries if e and e.get("id") and e.get("view_count") is not None]


def plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", vb.fold(text))


def likeness(video: dict, text: str) -> float:
    """0 = en annan video. Öppningsraden avgör; märkets hashtag skiljer två med samma öppning åt."""
    hook, post = plain(video["text"].split(" Gratis Discord")[0]), plain(text)
    same = 1.0 if hook and hook in post else SequenceMatcher(None, hook, post[:len(hook)]).ratio()
    return same + (0.1 if video.get("tagg") and video["tagg"] in post else 0) if same >= 0.85 else 0.0


def update(state: dict, account: str, posts: list[dict], now: float) -> None:
    """Sparar nya siffror och parar ihop inläggen med videorna som gjorts här."""
    if state.get("konto") != account:
        state.update(konto=account, poster={})
        for video in state["videor"]:
            video.pop("inlagg", None)
    for post in posts:
        saved = state["poster"].setdefault(post["id"], {})
        saved.update(post)
        if "v48" not in saved and post["ts"] and now - post["ts"] >= RIPE:
            saved["v48"] = post["visn"]
    taken = {v.get("inlagg") for v in state["videor"]}
    for post in sorted(posts, key=lambda p: p["ts"]):
        if post["id"] in taken:
            continue
        free = [(likeness(v, post["text"]), v["ts"], i) for i, v in enumerate(state["videor"])
                if not v.get("inlagg") and v["ts"] <= post["ts"] <= v["ts"] + 14 * 86400]
        best = max(free, default=(0, 0, 0))
        if best[0] > 0:
            state["videor"][best[2]]["inlagg"] = post["id"]
    old = now - KEEP_DAYS * 86400
    state["videor"] = [v for v in state["videor"] if v["ts"] > old]
    state["poster"] = {i: p for i, p in state["poster"].items() if p["ts"] > old}


def measured(state: dict) -> list[tuple[dict, int]]:
    """Våra videor som legat ute i två dygn, med visningarna då."""
    out = []
    for video in state["videor"]:
        post = state["poster"].get(video.get("inlagg") or "", {})
        if "v48" in post:
            out.append((video, post["v48"]))
    return out


def lift(state: dict, key: str) -> dict[str, float]:
    """Hur mycket bättre (+) eller sämre (−) än mitten det går, i fördubblingar av visningarna. Få videor drar mot 0."""
    data = [(video, math.log2(views + 10)) for video, views in measured(state)]
    if not data:
        return {}
    middle, groups = statistics.median(score for _, score in data), {}
    for video, score in data:
        values = video.get(key) or []
        for value in {values} if isinstance(values, str) else set(values):
            groups.setdefault(value, []).append(score - middle)
    return {value: max(-2.0, min(2.0, sum(diffs) / (len(diffs) + 3))) for value, diffs in groups.items()}


def counts(state: dict) -> dict[str, int]:
    return {s: sum(video["stil"] == s for video, _ in measured(state)) for s in STYLES}


def best_styles(state: dict) -> list[str]:
    """Bäst först – eller tomt så länge det finns för lite att gå på."""
    if min(counts(state).values()) < ENOUGH:
        return []
    lifts = lift(state, "stil")
    return sorted(STYLES, key=lambda s: -lifts.get(s, 0))


def plan_style(state: dict, slot: str, day: int) -> str:
    """Den bästa stilen två gånger av tre. På platsen "salt" turas de andra två om, så att de fortsätter mätas."""
    order = best_styles(state)
    if not order:
        return slot
    return order[1 + day % 2] if slot == "salt" else order[0]


def number(n: float) -> str:
    return f"{round(n):,}".replace(",", " ")


def report(state: dict, now: float) -> str:
    """Rapporten till ägaren (Telegram-HTML)."""
    posts = sorted(state["poster"].values(), key=lambda p: -p["visn"])
    week = [p for p in posts if p["ts"] > now - 7 * 86400]
    ours = {v["inlagg"]: v for v in state["videor"] if v.get("inlagg")}
    lines = ["<b>📊 Så går det på TikTok</b>",
             f"Senaste veckan: {len(week)} videor, {number(sum(p['visn'] for p in week))} visningar, "
             f"{number(sum(p['gilla'] for p in week))} gilla-markeringar.", "", "<b>🏆 Mest sedda</b>"]
    for i, p in enumerate(posts[:5], 1):
        title = " ".join(re.sub(r"#\w+", "", p["text"].split(" Gratis Discord")[0]).split())[:70] or "Utan text"
        style = STYLES.get(ours.get(p["id"], {}).get("stil", ""))
        lines.append(f"{i}. {escape(title, quote=False)}{f' ({style})' if style else ''}\n    👁 {number(p['visn'])} · "
                     f"❤️ {number(p['gilla'])} · 💬 {number(p['komm'])} · ↗️ {number(p['del'])}")
    data = measured(state)
    if data:
        lines += ["", "<b>🎬 Per sort, vanlig nivå efter två dygn</b>"]
        for style, name in STYLES.items():
            views = [v for video, v in data if video["stil"] == style]
            if views:
                lines.append(f"• {name}: {number(statistics.median(views))} visningar ({len(views)} videor)")
        for key, head in (("marken", "Märken som går bäst"), ("plagg", "Plagg som går bäst")):
            good = [value for value, x in sorted(lift(state, key).items(), key=lambda t: -t[1]) if x > 0.1][:3]
            if good:
                lines.append(f"• {head}: {escape(', '.join(good), quote=False)}")
    order = best_styles(state)
    lines += ["", "<b>➡️ Framöver</b>"]
    if order:
        lines.append(f"Jag gör flest av sorten ”{STYLES[order[0]]}” och väljer öppningsrader, märken och plagg som gått bra oftare. "
                     "Var tredje video är av en annan sort, så att jag märker om något ändras.")
    else:
        lines.append(f"Jag behöver {ENOUGH} videor av varje sort som legat ute i två dygn innan jag väljer sort efter siffrorna. "
                     "Hittills: " + ", ".join(f"{STYLES[s]} {n}" for s, n in counts(state).items()) + ".")
    return "\n".join(lines)


def run(state: dict, account: str, posts: list[dict], now: float, always: bool) -> str | None:
    """Uppdaterar siffrorna. Ger texten som ska skickas till ägaren, om det är dags för en."""
    new = state.get("konto") != account
    if not posts:
        state["fel"] = state.get("fel", 0) + 1
        if new and state.get("okand") != account:
            state["okand"] = account
            return (f"<b>📊 Hittar inga videor på @{escape(account)}</b>\nKolla att namnet är rätt och att profilen är öppen. "
                    "Ändra med <code>/tiktok ditt-kontonamn</code>. Jag försöker igen vid nästa video.")
        if state["fel"] == 9 or always:
            return "<b>📊 TikTok-siffrorna går inte att läsa just nu</b>\nVideorna görs som vanligt och jag försöker igen vid varje video."
        return None
    state["fel"] = 0
    state.pop("okand", None)
    update(state, account, posts, now)
    today = datetime.fromtimestamp(now, vb.STOCKHOLM)
    if new or always or (today.weekday() == 6 and today.hour >= 19 and now - state.get("rapport", 0) > 86400):
        state["rapport"] = int(now)
        return report(state, now)
    return None
