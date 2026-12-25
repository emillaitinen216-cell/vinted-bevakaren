"""Hur gruppens fynd har sålts per sökning och märke (senaste 60 dagarna) – för att hitta märken som inte säljs.

    python export_stats.py vinted_bot.db > stats.json

Används av workflowet Exportera statistik, som krypterar resultatet innan det skrivs i den publika loggen.
"""
import hashlib
import json
import re
import sqlite3
import statistics
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

DAY = 86400
STOCKHOLM = ZoneInfo("Europe/Stockholm")


def summarize(rows: list[tuple]) -> dict:
    """rows: (vinst, status, sekunder till såld) för fynd som hunnit kollas ett helt dygn."""
    sold = sorted(r[2] for r in rows if r[1] == "SÅLD" and r[2] is not None)
    return {
        "fynd": len(rows),
        "sålda": len(sold),
        "sålda_andel": round(len(sold) / len(rows), 2) if rows else None,
        "borttagna": sum(1 for r in rows if r[1] == "BORTTAGEN"),
        "median_min_till_såld": round(statistics.median(sold) / 60) if sold else None,
        "snittvinst": round(statistics.mean(r[0] or 0 for r in rows)) if rows else None,
    }


def traffic(db: sqlite3.Connection, now: int, days: int = 7) -> dict:
    """Per sökning, senaste veckan: nya annonser, deras priser och hur många som blev fynd – visar om ett märke
    får få fynd för att det läggs upp lite eller för att priserna sällan är låga nog."""
    since = now - days * DAY
    prices: dict[str, list[float]] = {}
    for search, price in db.execute("SELECT b.search, b.price FROM seen_by b JOIN seen s ON s.item_id = b.item_id "
                                    "WHERE s.first_seen >= ?", (since,)):
        prices.setdefault(search, []).append(price or 0)
    deals = dict(db.execute("SELECT search, COUNT(DISTINCT item_id) FROM deals WHERE ts >= ? GROUP BY search", (since,)))
    started = dict(db.execute("SELECT name, initialized FROM searches"))
    out = {}
    for name in sorted(started):
        ps = sorted(prices.get(name, []))
        q = statistics.quantiles(ps, n=20) if len(ps) > 1 else []
        out[name] = {"annonser": len(ps), "fynd": deals.get(name, 0), "startad": started[name],
                     "pris_5_25_50": [round(q[0]), round(q[4]), round(q[9])] if q else None}
    return out


def payments(db: sqlite3.Connection, price: int = 150, reduced: int = 75) -> list[dict]:
    """Alla som släppts in som VIP och vad de ska ha betalat, utan namn. belopp None = boten vet inte (insläppta innan
    betalningen gick via boten). Beloppet är priset, inte en bekräftad inbetalning – ägaren rättar det i panelen."""
    def rows(sql):
        try:
            return db.execute(sql).fetchall()
        except sqlite3.OperationalError:
            return []
    tag = lambda text: "k" + hashlib.sha256(text.encode()).hexdigest()[:12]  # noqa: E731
    offer = json.loads((rows("SELECT value FROM settings WHERE key = 'offer:log'") or [("",)])[0][0] or "{}")
    def full(ts):  # priset som gällde när personen betalade (erbjudandet slutar vid midnatt svensk tid)
        day = datetime.fromtimestamp(ts or 0, ZoneInfo("Europe/Stockholm")).strftime("%Y-%m-%d")
        return offer["price"] if offer and offer["from"] <= (ts or 0) < offer.get("to", 9e9) and day <= offer["until"] else price
    codes = dict(rows("SELECT substr(key, 15), value FROM settings WHERE key LIKE 'join:discount:%' AND value != ''"))
    plans = {user: (plan, started) for user, plan, started in rows("SELECT user_id, plan, started FROM memberships")}
    out = []
    for user, ts in rows("SELECT user_id, MAX(ts) FROM join_requests WHERE status = 'insläppt' GROUP BY user_id"):
        plan, started = plans.get(user, (None, None))
        amount = {"medlem": reduced if codes.get(str(user)) else full(started or ts), "vinst": 0}.get(plan)
        out.append({"id": tag(f"telegram:{user}"), "tid": started or ts, "via": "Telegram", "belopp": amount,
                    "typ": "giveaway" if plan == "vinst" else "kort" if plan == "stripe" else ""})
    for key, value in rows("SELECT key, value FROM settings WHERE key LIKE 'dpay:user:%'"):
        state = json.loads(value or "{}")
        if state.get("status") == "godkänd":
            out.append({"id": tag(key), "tid": state.get("since") or 0, "via": "Discord", "typ": "",
                        "belopp": reduced if state.get("discount") else full(state.get("since"))})
    return sorted(out, key=lambda p: p["tid"], reverse=True)


def old_listings(db: sqlite3.Connection, now: int, hours: int = 30) -> list[dict]:
    """Per timme: annonser som boten såg för första gången och fynd den skickade, och hur många av dem som är äldre
    än ett dygn. Vinteds annonsnummer stiger, så allt under gårdagens nummer är gammalt. Många gamla = Vinted
    visade inte de nyaste först."""
    out = []
    for back in range(hours, 0, -1):
        start, end = now - back * 3600, now - (back - 1) * 3600
        ids = sorted(i for (i,) in db.execute("SELECT item_id FROM seen WHERE first_seen BETWEEN ? AND ?",
                                              (start - DAY - 6 * 3600, start - DAY)))
        if not ids:
            continue
        limit = ids[len(ids) // 2]
        new = [i for (i,) in db.execute("SELECT item_id FROM seen WHERE first_seen >= ? AND first_seen < ?", (start, end))]
        sent = [i for (i,) in db.execute("SELECT DISTINCT item_id FROM deals WHERE ts >= ? AND ts < ?", (start, end))]
        out.append({"tid": start, "nya": len(new), "gamla": sum(i < limit for i in new),
                    "fynd": len(sent), "gamla_fynd": sum(i < limit for i in sent)})
    return out


def private_wait(db: sqlite3.Connection, now: int) -> dict:
    """Hur ofta boten hinner kolla medlemmarnas egna sökningar. Bara antal och minuter – inte vad de letar efter."""
    try:
        import vinted_bot as vb
    except ImportError:  # exporten körs utan boten: hellre inga siffror här än ingen panel
        return {}
    store = vb.Store.__new__(vb.Store)
    store.db = db
    keys = list(vb.private_searches(store, vb.load_config(vb.HERE / "config.yaml")[1]))
    last = {k[8:]: float(v or 0) for k, v in db.execute("SELECT key, value FROM settings WHERE key LIKE 'pw:last:%'")}
    waits = sorted(round((now - last[k]) / 60) for k in keys if last.get(k))
    return {"sökningar": len(keys), "aldrig_sökta": len(keys) - len(waits), "utan_träffar": sum(
                bool(db.execute("SELECT 1 FROM settings WHERE key = ?", (f"pw:tom:{k}",)).fetchone()) for k in keys),
            "minuter_sedan": waits}


def panel(db: sqlite3.Connection, now: int) -> dict:
    """Läget just nu till ägarens kontrollpanel: fynd per timme och dag, senaste fynden, vad som väntar på svar
    och botens egna felräknare. Inga namn, chatt-id:n eller länkar till medlemmar."""
    def rows(sql, args=()):
        try:
            return db.execute(sql, args).fetchall()
        except sqlite3.OperationalError:
            return []
    def one(sql, args=()):
        return (rows(sql, args) or [(None,)])[0][0]
    setting = lambda key: one("SELECT value FROM settings WHERE key = ?", (key,))  # noqa: E731
    deals = rows(
        "SELECT d.item_id, MIN(d.ts), MAX(d.search), MAX(d.brand), MAX(d.title), MAX(d.price), MAX(d.profit), MAX(d.url), "
        "(SELECT s.status FROM sent s WHERE s.item_id = d.item_id AND s.status IN ('SÅLD', 'BORTTAGEN') "
        " ORDER BY s.status = 'SÅLD' DESC LIMIT 1), "
        "(SELECT MIN(s.sold_after) FROM sent s WHERE s.item_id = d.item_id AND s.status = 'SÅLD') "
        "FROM deals d WHERE d.ts >= ? AND EXISTS (SELECT 1 FROM sent s WHERE s.item_id = d.item_id) "
        "GROUP BY d.item_id ORDER BY MIN(d.ts) DESC", (now - 15 * DAY,))
    hours = [0] * 48  # sista = den senaste timmen
    days: dict[str, dict] = {}
    for _, ts, _, _, _, _, _, _, status, _ in deals:
        back = (now - ts) // 3600
        if 0 <= back < 48:
            hours[47 - back] += 1
        day = days.setdefault(datetime.fromtimestamp(ts, STOCKHOLM).strftime("%Y-%m-%d"), {"fynd": 0, "sålda": 0})
        day["fynd"] += 1
        day["sålda"] += status == "SÅLD"
    week = [d for d in deals if DAY + 3600 <= now - d[1] < 8 * DAY]
    states = [json.loads(v or "{}") for (v,) in rows("SELECT value FROM settings WHERE key LIKE 'dpay:user:%'")]
    vip = re.search(r"(\d+)\s*$", setting("discord:vipcount:name") or "")
    return {
        "tid": now,
        "timmar_48": hours,
        "dagar": days,
        "vecka": summarize([(d[6], d[8], d[9]) for d in week]),
        "senaste": [{"tid": ts, "sökning": search, "märke": brand, "titel": title, "pris": price, "vinst": profit,
                     "url": url, "status": status, "såld_efter": after}
                    for _, ts, search, brand, title, price, profit, url, status, after in deals[:12]],
        "vip": int(vip[1]) if vip else None,
        "betalningar": payments(db),
        "ansökningar_väntar": one("SELECT COUNT(*) FROM join_requests WHERE status = 'väntar'"),
        "ansökningar_nya_7_dagar": one("SELECT COUNT(*) FROM join_requests WHERE status = 'väntar' AND ts >= ?", (now - 7 * DAY,)),
        "köp_väntar": sum(s.get("status") == "väntar" for s in states),
        "köp_betalar": sum(s.get("status") == "betalar" for s in states),
        "tickets_totalt": int(setting("ticket:count") or 0),
        "tickets_senaste_7_dagar": sum((json.loads(v or "{}").get("since") or 0) >= now - 7 * DAY for (v,) in
                                       rows("SELECT value FROM settings WHERE key LIKE 'ticket:user:%'")),
        "bevakningar": one("SELECT COUNT(*) FROM watches WHERE active = 1"),
        "privata_sökningar": private_wait(db, now),
        "bevakar_personer": one("SELECT COUNT(DISTINCT user_id) FROM watches WHERE active = 1"),
        "går_ut_7_dagar": one("SELECT COUNT(*) FROM memberships WHERE expires BETWEEN ? AND ?", (now, now + 7 * DAY)),
        "kö": one("SELECT COUNT(*) FROM pending"),
        "senaste_varv": int(float(setting("health:last_run") or 0)),
        "spärrad_varv": int(setting("health:blocked") or 0),
        "jobbfel": {key[11:]: int(value) for key, value in
                    rows("SELECT key, value FROM settings WHERE key LIKE 'health:job:%'") if str(value).isdigit() and int(value)},
        "gamla_annonser": old_listings(db, now),
        "kort_kollat": int(float(setting("stripe:checked") or 0)),
    }


def main(path: str) -> dict:
    db = sqlite3.connect(path)
    now = int(time.time())
    deals = db.execute(
        "SELECT d.item_id, d.search, d.brand, MAX(d.profit), MIN(d.ts), "
        "(SELECT s.status FROM sent s WHERE s.item_id = d.item_id AND s.status IN ('SÅLD', 'BORTTAGEN') "
        " ORDER BY s.status = 'SÅLD' DESC LIMIT 1), "
        "(SELECT MIN(s.sold_after) FROM sent s WHERE s.item_id = d.item_id AND s.status = 'SÅLD') "
        "FROM deals d WHERE d.ts >= ? AND EXISTS (SELECT 1 FROM sent s WHERE s.item_id = d.item_id) "
        "GROUP BY d.item_id", (now - 60 * DAY,)).fetchall()
    settled = [d for d in deals if now - d[4] >= DAY + 3600]  # hunnit få alla kollar (upp till ett dygn)
    by_search: dict[str, list] = {}
    by_brand: dict[str, list] = {}
    for _, search, brand, profit, _, status, sold_after in settled:
        by_search.setdefault(search, []).append((profit, status, sold_after))
        by_brand.setdefault(brand or "?", []).append((profit, status, sold_after))
    sales = db.execute("SELECT d.brand, COUNT(*), ROUND(AVG(s.profit)) FROM sales s "
                       "JOIN deals d ON d.item_id = s.item_id GROUP BY d.brand").fetchall()
    tune = dict(db.execute("SELECT key, value FROM settings WHERE key LIKE 'tune:%'").fetchall())
    oldest = min((d[4] for d in deals), default=now)
    def rows(sql, args=()):
        try:
            return db.execute(sql, args).fetchall()
        except sqlite3.OperationalError:
            return []
    applications = {
        "per_status": dict(rows("SELECT status, COUNT(*) FROM join_requests GROUP BY status")),
        "per_dag_14": dict(rows("SELECT date(ts, 'unixepoch'), COUNT(*) FROM join_requests WHERE ts >= ? "
                                "GROUP BY 1 ORDER BY 1", (now - 14 * DAY,))),
        "senaste": (rows("SELECT MAX(ts) FROM join_requests") or [(None,)])[0][0],
        "länkar": [v for _, v in rows("SELECT key, value FROM settings WHERE key LIKE 'join:link:%'")],
        "betalinfo_satt": bool((rows("SELECT value FROM settings WHERE key = 'join:payinfo'") or [("",)])[0][0]),
        "betalinfo": (rows("SELECT value FROM settings WHERE key = 'join:payinfo'") or [("",)])[0][0],
        "ansökningschatt_satt": bool(rows("SELECT 1 FROM settings WHERE key = 'join:admin_chat' AND value != ''")),
        "ägare_känd": bool(rows("SELECT 1 FROM settings WHERE key LIKE '%owner%' AND value != ''")),
        "medlemskap": dict(rows("SELECT plan, COUNT(*) FROM memberships GROUP BY plan")),
        "discord_kopplade": (rows("SELECT COUNT(*) FROM discord_links WHERE discord_user IS NOT NULL") or [(0,)])[0][0],
    }
    # Vem som betalat och om de hade rabattkod (VIP50-…) – för att stämma av betalningarna.
    discounts = dict(rows("SELECT substr(key, 15), value FROM settings WHERE key LIKE 'join:discount:%' AND value != ''"))
    payments = {
        "telegram_ansökningar": [
            {"tid": ts, "namn": name, "status": status, "rabattkod": discounts.get(str(user)) or None,
             "plan": (rows("SELECT plan FROM memberships WHERE user_id = ?", (user,)) or [(None,)])[0][0]}
            for user, name, ts, status in rows("SELECT user_id, name, ts, status FROM join_requests "
                                               "ORDER BY ts DESC LIMIT 40")],
        "discord_köp": sorted(
            ({"tid": s.get("since"), "namn": s.get("name"), "status": s.get("status"),
              "rabattkod": s.get("discount") or None, "har_inbjudan": bool(s.get("link")),
              "återkallad": bool(s.get("revoked")), "återkallad_tid": s.get("last_revoked"),
              "hade_inbjudan_innan": s.get("had_link")}
             for s in (json.loads(v or "{}") for _, v in rows("SELECT key, value FROM settings "
                                                              "WHERE key LIKE 'dpay:user:%'"))),
            key=lambda p: p["tid"] or 0, reverse=True),
        "använda_rabattkoder": [{"kod": code, "använd": used_at, "via": "discord" if (used_by or 0) < 0 else "telegram"}
                                for code, used_by, used_at in rows("SELECT code, used_by, used_at FROM referral_codes "
                                                                   "WHERE used_by IS NOT NULL ORDER BY used_at DESC")],
        "kort_stripe": dict(rows("SELECT plan, COUNT(*) FROM memberships WHERE plan = 'stripe' GROUP BY plan")),
        # Senast sedda i gruppen (gick med eller skrev senast) – för att se vem som kom in och när.
        "senast_i_gruppen": [{"namn": name, "tid": ts} for name, ts in rows(
            "SELECT name, ts FROM members WHERE chat_id LIKE '-%' ORDER BY ts DESC LIMIT 25")],
        "giveaway_använda": [{"använd": used_at} for (used_at,) in rows(
            "SELECT used_at FROM giveaway_codes WHERE used_by IS NOT NULL ORDER BY used_at DESC")],
    }
    return {
        "panel": panel(db, now),
        "ansökningar": applications,
        "betalningar": payments,
        "dagar_med_data": round((now - oldest) / DAY, 1),
        "totalt": summarize([(d[3], d[5], d[6]) for d in settled]),
        "sökningar": {k: summarize(v) for k, v in sorted(by_search.items())},
        "märken": {k: summarize(v) for k, v in sorted(by_brand.items()) if len(v) >= 2},
        "rapporterade_försäljningar": [{"märke": b, "antal": n, "snittvinst": p} for b, n, p in sales],
        "självjustering": tune,
        "trafik_7_dagar": traffic(db, now),
        "marknad": dict(rows("SELECT key, value FROM settings WHERE key LIKE 'market:%'")),
        "märken_7_dagar": dict(rows("SELECT brand, COUNT(DISTINCT item_id) FROM deals WHERE ts >= ? GROUP BY brand",
                                    (now - 7 * DAY,))),
    }


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1]), ensure_ascii=False, indent=1))
