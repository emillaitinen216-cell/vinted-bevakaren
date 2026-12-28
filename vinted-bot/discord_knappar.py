"""Riktiga knappar i Discord: 💳 Köp VIP, 🎫 Skapa ticket, ✅ Jag har läst guiden, 🔗 Hämta min länk
och 🤝 Kontakta ägaren.

Ett tryck på en knapp skickas bara till en bot som är ansluten till Discords gateway (en öppen anslutning), och ska
besvaras inom tre sekunder. Boten körs i omgångar på tio minuter. Mellan två omgångar är den borta ungefär en halv
minut, och därför sparas sessionen i databasen: nästa omgång återupptar den, och Discord skickar då trycken som kom
under tiden. Den som tryckte då ser ett felmeddelande men får ändå sin tråd strax efter."""
from __future__ import annotations

import json
import random
import sqlite3
import time
from pathlib import Path

from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import connect

import vinted_bot as vb

log = vb.log
GATEWAY = "wss://gateway.discord.gg"
STATE = "discord:gateway"
RESUMABLE = 4000                      # stängs med 1000 eller 1001 kastar Discord sessionen
GIVE_UP = {4004, 4010, 4011, 4012, 4013, 4014}  # fel token eller inställning – hjälper inte att försöka igen
EPHEMERAL = 64                        # svaret syns bara för den som tryckte
MAX_AGE = 900                         # äldre tryck än så (sekunder) öppnar ingen tråd


def field(name: str, label: str, example: str, length: int, **more) -> dict:
    return {"type": 18, "label": label, "component": {"type": 4, "custom_id": name, "style": 1, "max_length": length,
                                                      "placeholder": example, **more}}


PARTNER_FORM = {"custom_id": vb.PARTNER_BUTTON, "title": "Partnerskap med VintedSnipes", "components": [
    field("tiktok", "Ditt TikTok-namn", "@namn", 100),
    field("followers", "Hur många följare har du?", "t.ex. 850", 20),
    field("idea", "Vad vill du göra? (valfritt)", "Berätta kort om din idé", 1000, style=2, required=False)]}


class NewSession(Exception):
    """Sessionen går inte att återuppta – anslut och logga in på nytt."""


class ButtonListener:
    def __init__(self, token: str, db_path: Path, listener: "vb.DiscordListener", connect=connect):
        self.token, self.db_path, self.listener, self.connect = token, db_path, listener, connect
        self.state: dict = {}

    def run(self, until: float | None = None) -> None:
        store = vb.Store(self.db_path)
        try:
            self.state = json.loads(store.get_setting(STATE) or "{}")
            while until is None or time.monotonic() < until:
                try:
                    self.session(store, until)
                    wait = 1
                except NewSession:
                    self.state = {}
                    wait = random.uniform(1, 5)  # så vill Discord ha det
                except ConnectionClosed as e:
                    code = e.rcvd.code if e.rcvd else None
                    if code in GIVE_UP:
                        log.warning("Discord-knapparna: Discord nekade anslutningen (%s)", code)
                        return
                    if code in (4003, 4007, 4009):
                        self.state = {}
                    wait = 3
                except (WebSocketException, OSError, sqlite3.OperationalError, vb.NotifyError) as e:
                    log.info("Discord-knapparna: anslutningen bröts (%s) – försöker igen", type(e).__name__)
                    self.state.pop("url", None)  # adressen kan ha slutat gälla – sessionen går att återuppta via den vanliga
                    wait = 5
                time.sleep(wait if until is None else max(0.0, min(wait, until - time.monotonic())))
        except Exception:
            log.exception("Discord-knapparna: oväntat fel – slutar lyssna")
        finally:
            store.db.close()

    def save(self, store: "vb.Store") -> None:
        store.set_setting(STATE, json.dumps(self.state))

    def session(self, store: "vb.Store", until: float | None) -> None:
        """En anslutning: tills tiden är slut (återvänder) eller Discord bryter (kastar)."""
        url = (self.state.get("url") or GATEWAY) + "/?v=10&encoding=json"
        with self.connect(url, open_timeout=15, close_timeout=2, max_size=None, ping_interval=None) as ws:
            try:
                interval = json.loads(ws.recv(15))["d"]["heartbeat_interval"] / 1000
                if self.state.get("session"):
                    ws.send(json.dumps({"op": 6, "d": {"token": self.token, "session_id": self.state["session"],
                                                       "seq": self.state.get("seq")}}))
                else:
                    ws.send(json.dumps({"op": 2, "d": {"token": self.token, "intents": 0, "properties": {
                        "os": "linux", "browser": "vinted-bevakare", "device": "vinted-bevakare"}}}))
                beat, answered = time.monotonic() + interval * random.random(), True
                while until is None or time.monotonic() < until:
                    now = time.monotonic()
                    if now >= beat:
                        if not answered:
                            return  # anslutningen är död – en ny återupptar sessionen
                        ws.send(json.dumps({"op": 1, "d": self.state.get("seq")}))
                        beat, answered = now + interval, False
                    try:
                        event = json.loads(ws.recv(max(0.0, (beat if until is None else min(beat, until)) - now)))
                    except TimeoutError:
                        continue
                    op, data = event.get("op"), event.get("d")
                    if op == 11:
                        answered = True
                    elif op == 1:
                        beat, answered = 0.0, True
                    elif op == 7:
                        return
                    elif op == 9:
                        if data is True:
                            return
                        raise NewSession
                    elif op == 0:
                        self.state["seq"] = event.get("s")
                        if event.get("t") == "READY":
                            self.state.update(session=data["session_id"], url=data["resume_gateway_url"])
                            log.info("Discord-knapparna är igång (ny anslutning).")
                        elif event.get("t") == "RESUMED":
                            log.info("Discord-knapparna är igång (fortsätter från förra körningen).")
                        elif event.get("t") == "INTERACTION_CREATE":
                            self.pressed(data, store)
                        self.save(store)
            finally:
                ws.close(RESUMABLE)
                if self.state.get("session"):
                    self.save(store)

    def pressed(self, press: dict, store: "vb.Store") -> None:
        """Någon tryckte på en knapp: svara direkt (syns bara för personen) och gör det knappen är till för."""
        button = str((press.get("data") or {}).get("custom_id"))
        todo = {vb.BUY_BUTTON: ("köp-vip", self.listener.buy_vip), vb.TICKET_BUTTON: ("support", self.listener.open_ticket),
                vb.GATE_BUTTON: ("guide", self.listener.let_in), vb.INVITE_BUTTON: ("bjud-in", self.listener.my_link),
                vb.PARTNER_BUTTON: ("partnerskap", self.listener.open_partner)}.get(button)
        form = press.get("type") == 5  # ett ifyllt formulär
        if not (form or press.get("type") == 3) or not todo:
            return
        user = (press.get("member") or {}).get("user") or press.get("user") or {}
        age = time.time() - ((int(press["id"]) >> 22) + 1420070400000) / 1000
        if not user.get("id") or age > MAX_AGE:
            return
        api, seen, done = self.listener.api, True, None
        if button == vb.PARTNER_BUTTON and not form:
            try:
                api(self.token, "POST", f"/interactions/{press['id']}/{press['token']}/callback",
                    {"type": 9, "data": PARTNER_FORM}, 5)
            except (vb.NotifyError, OSError):
                pass  # för sent att visa formuläret – personen får trycka igen
            return
        message = {"author": user}
        if form:
            fields = [row.get("component") or {} for row in press["data"].get("components") or []]
            message["form"] = {f.get("custom_id"): f.get("value") for f in fields}
        try:
            api(self.token, "POST", f"/interactions/{press['id']}/{press['token']}/callback",
                {"type": 5, "data": {"flags": EPHEMERAL}}, 5)
        except (vb.NotifyError, OSError):
            seen = False  # för sent (trycket kom mellan två körningar) – det görs ändå
        role, start = todo
        try:
            done = start(message, self.listener.channel(store, role) or str(press.get("channel_id")), store)
        except (vb.NotifyError, OSError) as e:
            log.warning("Discord-knapparna: trycket i #%s gick inte att utföra (%s)", role,
                        getattr(e, "status", type(e).__name__))
        if not seen:
            return
        try:
            api(self.token, "PATCH", f"/webhooks/{press['application_id']}/{press['token']}/messages/@original",
                self.answer(button, done, store))
        except (vb.NotifyError, OSError):
            pass  # det är gjort, och i en tråd har personen fått en notis

    def answer(self, button: str, done, store: "vb.Store") -> dict:
        """Svaret till den som tryckte. done: trådens id, True för guiden eller hela svaret.
        Tomt = det gick inte."""
        if isinstance(done, dict):
            return done
        if button == vb.INVITE_BUTTON:
            return {"content": "Det gick inte att hämta länken just nu. Tryck en gång till om en minut."}
        if button == vb.GATE_BUTTON:
            check = done and self.listener.channel(store, "prischeck")
            return {"content": "Det gick inte att öppna servern just nu. Tryck en gång till om en minut." if not done else
                    "✅ Klart! Nu ser du hela servern." + (f" Börja gärna med en gratis prischeck i <#{check}>." if check else "")}
        if not done and button == vb.PARTNER_BUTTON:
            return {"content": "Det gick inte att öppna tråden just nu. Tryck på knappen igen om en minut."}
        if not done:
            return {"content": "Det gick inte att öppna tråden just nu. Skriv i kanalen i stället, så försöker boten igen."}
        link = self.listener.thread_link(done)
        return {"content": {
                    vb.BUY_BUTTON: "Din privata köptråd är öppen. Där står priset och hur du betalar.",
                    vb.TICKET_BUTTON: "Din ticket är öppen. Skriv vad du behöver hjälp med där, så svarar ägaren.",
                    vb.PARTNER_BUTTON: "Tack! Din privata tråd med ägaren är öppen. Du får svar där."}[button],
                "components": [{"type": 1, "components": [{"type": 2, "style": 5, "label": "Öppna din tråd", "url": link}]}]
                if link else []}
