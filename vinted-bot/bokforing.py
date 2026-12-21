"""Medlemmarnas egen bokföring i den privata chatten med boten: köp, lager, sålt och utgifter, och vad det blev i vinst
och marginal per månad, år och totalt. Allt är privat – inget syns i gruppen om man inte själv lägger det på topplistan.

Vinst = sålt för - köpt för (med frakt och köparskydd) - utgifter. Marginal = vinst / sålt för."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import time
from datetime import datetime

SCHEMA = """CREATE TABLE books (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, kind TEXT, title TEXT, item_id INTEGER,
    bought REAL, bought_ts INTEGER, sold REAL, sold_ts INTEGER, board INTEGER)"""
COLUMNS = ("id", "user_id", "kind", "title", "item_id", "bought", "bought_ts", "sold", "sold_ts", "board")
MONTHS = ("januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december")
MAX_ROWS = 3000      # per person
MAX_AMOUNT = 999_999
PER_PAGE = 8


# ---- Räkna och tolka ----

def money(value: float) -> str:
    return f"{round(value):,}".replace(",", " ")


def signed(value: float) -> str:
    return ("+" if value >= 0.5 else "") + money(value) + " kr"


def percent(part: float, whole: float) -> str | None:
    return f"{part / whole * 100:.0f} %" if whole > 0 else None


def take_amount(text: str) -> tuple[str, float | None]:
    """Plockar beloppet sist i texten: "Moncler väst 1 200 kr" -> ("Moncler väst", 1200)."""
    m = re.search(r"(?<![\w.,/-])(\d \d{3}|\d{1,6})(?:[.,](\d{1,2}))?\s*(?:kr|kronor|sek|:-)?\s*$", text, re.I)
    if not m:
        return text.strip(), None
    return text[:m.start()].strip(" ,;:-–"), float(f"{m.group(1).replace(' ', '')}.{m.group(2) or 0}")


def take_date(text: str, now: datetime) -> tuple[str, int]:
    """Plockar ett datum sist i texten (3/12 eller 2026-12-03). Utan datum: nu. Ett datum framåt i tiden gäller förra året."""
    stamp = int(now.timestamp())
    m = re.search(r"\s(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})/(\d{1,2}))\s*$", text)
    if not m:
        return text, stamp
    year, month, day = (int(x) for x in m.group(1, 2, 3)) if m.group(1) else (now.year, int(m.group(5)), int(m.group(4)))
    try:
        when = datetime(year, month, day, 12, tzinfo=now.tzinfo)
        if when.date() > now.date():
            if m.group(1):
                return text, stamp
            when = when.replace(year=year - 1)
    except ValueError:
        return text, stamp
    return text[:m.start()], min(stamp, int(when.timestamp()))


def period_range(period: str, tz) -> tuple[int, int]:
    """"2026-12", "2026" eller "t" (totalt) -> från och till."""
    if m := re.fullmatch(r"(\d{4})(?:-(\d{2}))?", period):
        year, month = int(m.group(1)), int(m.group(2) or 0)
        if 2000 <= year <= 2100 and month <= 12:
            end = (year + 1, 1) if month in (0, 12) else (year, month + 1)
            return int(datetime(year, month or 1, 1, tzinfo=tz).timestamp()), int(datetime(*end, 1, tzinfo=tz).timestamp())
    return 0, 2 ** 62


def period_name(period: str) -> str:
    if m := re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", period):
        return f"{MONTHS[int(m.group(2)) - 1]} {m.group(1)}"
    return period if re.fullmatch(r"\d{4}", period) else "totalt"


def step_month(period: str, step: int) -> str:
    year, month = map(int, period.split("-"))
    n = year * 12 + month - 1 + step
    return f"{n // 12}-{n % 12 + 1:02d}"


def summary(rows: list[dict], start: int, end: int) -> dict:
    """Siffrorna för en period. Ett plagg räknas den dag det såldes – osålda plagg är pengar i lager, inte en förlust."""
    sold = [r for r in rows if r["kind"] == "plagg" and r["sold_ts"] and start <= r["sold_ts"] < end]
    costs = [r for r in rows if r["kind"] == "utgift" and start <= r["bought_ts"] < end]
    stock = [r for r in rows if r["kind"] == "plagg" and not r["sold_ts"]]
    bought = [r for r in rows if r["kind"] == "plagg" and r["bought_ts"] and start <= r["bought_ts"] < end]
    income, spent, extra = (sum(x) for x in ([r["sold"] for r in sold], [r["bought"] for r in sold], [r["bought"] for r in costs]))
    days = [max(0, r["sold_ts"] - r["bought_ts"]) / 86400 for r in sold if r["bought_ts"]]
    return {"sold": sold, "costs": costs, "stock": stock, "bought": bought, "income": income, "spent": spent, "extra": extra,
            "profit": income - spent - extra, "days": sum(days) / len(days) if days else None}


def by_brand(sold: list[dict], brands: list[str]) -> list[tuple[str, float, int]]:
    """(märke, vinst, antal) för de sålda plagg vars namn innehåller ett känt märke, mest vinst först."""
    found: dict[str, list[float]] = {}
    for r in sold:
        title = f" {r['title'].lower()} "
        if name := next((b for b in sorted(brands, key=len, reverse=True) if f" {b.lower()} " in title), None):
            found.setdefault(name, []).append(r["sold"] - r["bought"])
    return sorted(((b, sum(v), len(v)) for b, v in found.items()), key=lambda x: -x[1])


def csv_file(rows: list[dict], tz) -> bytes:
    """Hela bokföringen som en fil Excel öppnar direkt (semikolon, decimalkomma, å ä ö)."""
    def day(ts):
        return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d") if ts else ""

    def number(value):
        return "" if value is None else f"{value:.2f}".rstrip("0").rstrip(".").replace(".", ",")

    def safe(text):  # ett plaggnamn får aldrig bli en formel i Excel
        return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text
    out = io.StringIO()
    table = csv.writer(out, delimiter=";", lineterminator="\r\n")
    table.writerow(["Typ", "Plagg", "Köpt", "Sålt", "Köpt för", "Sålt för", "Vinst", "Marginal %", "Annons"])
    names = {"utgift": "Utgift"}
    for r in sorted(rows, key=lambda r: r["sold_ts"] or r["bought_ts"] or 0):
        done = bool(r["sold_ts"])
        profit = -r["bought"] if r["kind"] == "utgift" else r["sold"] - r["bought"] if done else None
        margin = round(profit / r["sold"] * 100, 1) if done and r["sold"] else None
        table.writerow([names.get(r["kind"]) or ("Sålt" if done else "I lager"), safe(r["title"]), day(r["bought_ts"]), day(r["sold_ts"]),
                        number(r["bought"]), number(r["sold"]), number(profit), number(margin),
                        f"https://www.vinted.se/items/{r['item_id']}" if (r["item_id"] or 0) > 0 else ""])
    s = summary(rows, 0, 2 ** 62)
    table.writerow([])
    table.writerow(["Summa sålda plagg och utgifter", "", "", "", number(s["spent"] + s["extra"]), number(s["income"]), number(s["profit"]),
                    number(round(s["profit"] / s["income"] * 100, 1)) if s["income"] else "", ""])
    return "\ufeff".encode() + out.getvalue().encode("utf-8")


# ---- Databasen ----

class Books:
    """En persons bokföring. Alla frågor gäller bara den personens egna rader."""

    def __init__(self, db: sqlite3.Connection, user_id: int):
        self.db, self.user = db, user_id

    @staticmethod
    def setup(db: sqlite3.Connection) -> None:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'books'").fetchone():
            return
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            db.execute("CREATE INDEX books_user ON books (user_id)")
            # Försäljningar som rapporterats med /sald innan bokföringen fanns hämtas in, en enda gång.
            db.execute("INSERT INTO books (user_id, kind, title, item_id, bought, sold, sold_ts, board) "
                       "SELECT user_id, 'plagg', COALESCE((SELECT title FROM deals d WHERE d.item_id = s.item_id LIMIT 1), 'Plagg'), "
                       "MAX(item_id, 0), bought, sold, ts, item_id FROM sales s")
            db.commit()
        except sqlite3.OperationalError:  # en annan del av boten hann före
            db.rollback()
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'books'").fetchone():
                raise

    def rows(self) -> list[dict]:
        return [dict(zip(COLUMNS, r)) for r in self.db.execute(
            f"SELECT {', '.join(COLUMNS)} FROM books WHERE user_id = ? ORDER BY COALESCE(sold_ts, bought_ts, 0) DESC, id DESC", (self.user,))]

    def get(self, row_id) -> dict | None:
        r = self.db.execute(f"SELECT {', '.join(COLUMNS)} FROM books WHERE id = ? AND user_id = ?", (row_id, self.user)).fetchone()
        return dict(zip(COLUMNS, r)) if r else None

    def in_stock(self, item_id: int) -> dict | None:
        r = self.db.execute("SELECT id FROM books WHERE user_id = ? AND item_id = ? AND item_id > 0 AND sold_ts IS NULL",
                            (self.user, item_id)).fetchone()
        return self.get(r[0]) if r else None

    def has_item(self, item_id: int) -> bool:
        return self.db.execute("SELECT 1 FROM books WHERE user_id = ? AND item_id = ?", (self.user, item_id)).fetchone() is not None

    def full(self) -> bool:
        return self.db.execute("SELECT COUNT(*) FROM books WHERE user_id = ?", (self.user,)).fetchone()[0] >= MAX_ROWS

    def add(self, title: str, bought: float, ts: int | None, item_id: int = 0, kind: str = "plagg") -> int:
        cur = self.db.execute("INSERT INTO books (user_id, kind, title, item_id, bought, bought_ts) VALUES (?, ?, ?, ?, ?, ?)",
                              (self.user, kind, title[:60] or ("Utgift" if kind == "utgift" else "Plagg"), item_id, bought, ts))
        self.db.commit()
        return cur.lastrowid

    def set(self, row_id: int, **values) -> None:
        assert set(values) <= set(COLUMNS)
        self.db.execute(f"UPDATE books SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ? AND user_id = ?",
                        (*values.values(), row_id, self.user))
        row = self.get(row_id)
        if row and row["board"] is not None and row["sold_ts"]:  # topplistan ska visa samma siffror
            self.db.execute("UPDATE sales SET sold = ?, bought = ?, profit = ? WHERE user_id = ? AND item_id = ?",
                            (row["sold"], row["bought"], row["sold"] - row["bought"], self.user, row["board"]))
        self.db.commit()

    def off_board(self, row: dict) -> None:
        if row["board"] is not None:
            self.db.execute("DELETE FROM sales WHERE user_id = ? AND item_id = ?", (self.user, row["board"]))
            self.db.execute("UPDATE books SET board = NULL WHERE id = ? AND user_id = ?", (row["id"], self.user))
            self.db.commit()

    def delete(self, row: dict) -> None:
        self.off_board(row)
        self.db.execute("DELETE FROM books WHERE id = ? AND user_id = ?", (row["id"], self.user))
        self.db.commit()

    def reported(self, board: int, title: str, sold: float, bought: float) -> None:
        """En försäljning från /sald: samma plagg i lagret blir sålt, annars en ny rad. Rapporteras den igen rättas raden."""
        row = self.in_stock(board) if board > 0 else None
        if not row and (r := self.db.execute("SELECT id FROM books WHERE user_id = ? AND board = ?", (self.user, board)).fetchone()):
            row = self.get(r[0])
        if not row and self.full():
            return
        row_id = row["id"] if row else self.add(title, bought, None, max(board, 0))
        self.set(row_id, bought=bought, sold=sold, sold_ts=(row or {}).get("sold_ts") or int(time.time()), board=board)

    def claimed(self, limit: int = 5) -> list[tuple[int, str, float]]:
        """Fynd personen tryckt "🙋 Jag tar den" på och inte bokfört: (annons, namn, pris med köparskydd), nyast först."""
        ids = set()
        for key, value in self.db.execute("SELECT key, value FROM settings WHERE key LIKE 'claim:%:item:%' AND value != ''"):
            try:
                if json.loads(value).get("id") == self.user:
                    ids.add(int(key.rpartition(":")[2]))
            except (ValueError, AttributeError):
                continue
        found = []
        for item_id in ids:
            r = self.db.execute("SELECT brand, title, total, ts FROM deals WHERE item_id = ? ORDER BY ts DESC LIMIT 1", (item_id,)).fetchone()
            if r and not self.has_item(item_id):
                found.append((r[3], item_id, deal_title(r[0], r[1]), float(r[2])))
        return [f[1:] for f in sorted(found, reverse=True)[:limit]]


def deal_title(brand, title) -> str:
    brand, title = str(brand or "").strip(), str(title or "").strip()
    return (title if brand.lower() in title.lower() else f"{brand} {title}").strip()[:60] or "Plagg"


# ---- Knapparna ----

def key(text: str, data: str) -> dict:
    return {"text": text, "callback_data": f"k:{data}"}


HOME = [key("📒 Till bokföringen", "hem")]
CANCEL = [{"text": "✖️ Avbryt", "callback_data": "b:avbryt"}]
DATE_TIP = "Var det tidigare? Skriv datumet sist, t.ex. 3/12."
ASKS = {
    "kop": ("🛒 Nytt köp", ["Skriv plagget och vad du betalade totalt, med frakt och köparskydd:", "", "Moncler väst 450", "",
                            "Flera på en gång går bra, ett per rad. " + DATE_TIP]),
    "utgift": ("🧾 Ny utgift", ["Skriv vad och hur mycket, t.ex. Påsar och tejp 89.", "", DATE_TIP]),
}


class BookMenu:
    """Bokföringens sidor. Blandas in i LegitListener, som har svaren, knapparna och frågorna (reply, edit_or_reply, flow)."""

    BOOK_ASKS = ("kop", "salt", "utgift", "koppris", "saljpris", "andrakop", "andrasalj")

    def _show(self, chat: str, title: str, lines: list[str], rows: list, edit=None) -> None:
        page = self.message(title, lines, "", buttons=rows)
        if edit:
            self.edit_or_reply(chat, edit, page)
        else:
            self.reply(chat, None, page)

    def _now(self) -> datetime:
        return datetime.now(self.tz)

    def book_ask(self, what: str, user_id: int, chat: str, store, title: str = "", lines: list[str] | None = None, **state) -> None:
        self.set_flow(user_id, store, ask=what, **state)
        if what in ASKS and not lines:
            title, lines = ASKS[what]
        self._show(chat, title, lines, [CANCEL])

    # -- Sidorna --

    def book_page(self, books: Books, period: str) -> tuple[str, list[str], list]:
        rows, now = books.rows(), self._now()
        this = f"{now:%Y-%m}"
        if not rows:
            return "📒 Din bokföring", [
                "Skriv in vad du köper och säljer, så räknar jag ut vinst och marginal åt dig. Bara du ser det.", "",
                "🛒 Köp – plagget hamnar i ditt lager",
                "💸 Sålt – välj plagget och skriv priset, så räknar jag resten",
                "🧾 Utgift – påsar, tejp, tvätt och annat"], [
                [key("🛒 Nytt köp", "kop"), key("💸 Sålt", "s:0")], [key("🧾 Utgift", "utgift")]]
        s = summary(rows, *period_range(period, self.tz))
        n, lines = len(s["sold"]), []
        if n or s["costs"]:
            lines.append(f"💰 Vinst: {signed(s['profit'])}")
            if margin := percent(s["profit"], s["income"]):
                lines.append(f"📊 Marginal: {margin} av det du sålt för")
            if roi := percent(s["profit"], s["spent"]):
                lines.append(f"📈 Avkastning: {roi} på det du köpt för")
            lines += ["", f"Sålt för {money(s['income'])} kr ({n} plagg)", f"Köpt för {money(s['spent'])} kr"]
            if s["extra"]:
                lines.append(f"Utgifter {money(s['extra'])} kr")
        else:
            lines.append("Inget sålt den här perioden.")
        if n:
            average = f"Snitt {signed((s['income'] - s['spent']) / n)} per plagg"
            lines += ["", average + (f", sålt på {s['days']:.0f} dagar" if s["days"] is not None and s["days"] >= 1 else "")]
            if n > 1:
                best = max(s["sold"], key=lambda r: r["sold"] - r["bought"])
                lines.append(f"🥇 Bästa plagg: {best['title']}, {signed(best['sold'] - best['bought'])}")
            brands = by_brand(s["sold"], self.watch_brands())
            if len(brands) > 1:
                lines.append(f"🏷️ Bästa märke: {brands[0][0]}, {signed(brands[0][1])} på {brands[0][2]} plagg")
        lines.append("")
        if period != "t" and s["bought"]:
            lines.append(f"🛒 Inköpt under perioden: {len(s['bought'])} plagg för {money(sum(r['bought'] for r in s['bought']))} kr")
        lines.append(f"🧥 I lager nu: {len(s['stock'])} plagg, {money(sum(r['bought'] for r in s['stock']))} kr")
        nav = []
        if len(period) == 7:
            first = min((r["sold_ts"] or r["bought_ts"] for r in rows if r["sold_ts"] or r["bought_ts"]), default=int(now.timestamp()))
            if f"{datetime.fromtimestamp(first, self.tz):%Y-%m}" < period:
                nav.append(key(f"◀️ {period_name(step_month(period, -1)).split()[0].capitalize()}", f"p:{step_month(period, -1)}"))
            if period < this:
                nav.append(key(f"{period_name(step_month(period, 1)).split()[0].capitalize()} ▶️", f"p:{step_month(period, 1)}"))
        else:
            nav.append(key("Den här månaden", f"p:{this}"))
        year = period[:4] if period != "t" else f"{now:%Y}"
        nav += [key(year, f"p:{year}")] * (period != year) + [key("Totalt", "p:t")] * (period != "t")
        return f"📒 Bokföring – {period_name(period)}", lines, [
            [key("🛒 Nytt köp", "kop"), key("💸 Sålt", "s:0")], [key(f"🧥 Lager ({len(s['stock'])})", "l:0"), key("🧾 Utgift", "utgift")],
            nav, [key("📄 Sålt och utgifter", f"h:{period}:0"), key("⬇️ Excel-fil", "fil")]]

    def _list(self, rows: list[dict], page: int, label, target: str, nav: str) -> list:
        pages = max(1, -(-len(rows) // PER_PAGE))
        page = max(0, min(page, pages - 1))
        out = [[key(label(r)[:60], f"{target}:{r['id']}")] for r in rows[page * PER_PAGE:(page + 1) * PER_PAGE]]
        turn = [key("◀️ Fler", f"{nav}:{page - 1}")] * (page > 0) + [key("Fler ▶️", f"{nav}:{page + 1}")] * (page < pages - 1)
        return out + ([turn] if turn else [])

    def book_stock(self, books: Books, page: int, selling: bool) -> tuple[str, list[str], list]:
        stock = [r for r in books.rows() if r["kind"] == "plagg" and not r["sold_ts"]]
        rows = self._list(stock, page, lambda r: f"{r['title'][:34]} · {money(r['bought'])} kr", "v" if selling else "e", "s" if selling else "l")
        if selling:
            return "💸 Vad har du sålt?", [
                "Välj plagget ur ditt lager här under." if stock else "Skriv plagget, vad du sålde för och vad du köpte för:",
                *(["", "Finns det inte där? Skriv plagget, vad du sålde för och vad du köpte för:"] if stock else []),
                "", "Moncler väst 1200 450"], rows + [HOME]
        total = sum(r["bought"] for r in stock)
        lines = [f"{len(stock)} plagg, köpta för {money(total)} kr.", "Tryck på ett plagg för att sälja, ändra eller ta bort det."] \
            if stock else ["Tomt. Lägg till det du köper, så ser du vad du har liggande."]
        return "🧥 Ditt lager", lines, rows + [[key("🛒 Nytt köp", "kop")], HOME]

    def book_history(self, books: Books, period: str, page: int) -> tuple[str, list[str], list]:
        start, end = period_range(period, self.tz)
        s = summary(books.rows(), start, end)
        done = sorted(s["sold"] + s["costs"], key=lambda r: -(r["sold_ts"] or r["bought_ts"]))

        def label(r):
            when = datetime.fromtimestamp(r["sold_ts"] or r["bought_ts"], self.tz)
            amount = -r["bought"] if r["kind"] == "utgift" else r["sold"] - r["bought"]
            return f"{when.day}/{when.month} {r['title'][:30]} · {signed(amount)}"
        return f"📄 Sålt och utgifter – {period_name(period)}", ["Tryck på en rad för att ändra den." if done else "Inget här än."], \
            self._list(done, page, label, "e", f"h:{period}") + [[key("◀️ Tillbaka", f"p:{period}")]]

    def book_entry(self, row: dict) -> tuple[str, list[str], list]:
        def day(ts):
            when = datetime.fromtimestamp(ts, self.tz)
            return f" den {when.day} {MONTHS[when.month - 1]}"
        i = row["id"]
        if row["kind"] == "utgift":
            return f"🧾 {row['title']}", [f"Utgift: {money(row['bought'])} kr{day(row['bought_ts'])}"], [
                [key("✏️ Ändra belopp", f"pk:{i}"), key("🗑 Ta bort", f"x:{i}")], HOME]
        lines = [f"Köpt för {money(row['bought'])} kr" + (day(row["bought_ts"]) if row["bought_ts"] else "")]
        if not row["sold_ts"]:
            waited = int((time.time() - row["bought_ts"]) / 86400) if row["bought_ts"] else 0
            return f"🧥 {row['title']}", lines + ([f"Har legat i lager i {waited} dagar"] if waited > 1 else []), [
                [key("💸 Såld", f"v:{i}")], [key("✏️ Ändra köppris", f"pk:{i}"), key("🗑 Ta bort", f"x:{i}")], HOME]
        profit = row["sold"] - row["bought"]
        lines += [f"Sålt för {money(row['sold'])} kr{day(row['sold_ts'])}", "", f"💰 Vinst: {signed(profit)}"]
        if margin := percent(profit, row["sold"]):
            lines.append(f"📊 Marginal: {margin}")
        if roi := percent(profit, row["bought"]):
            lines.append(f"📈 Avkastning: {roi}")
        board = [[key("🏆 Visa på topplistan", f"top:{i}")]] if row["board"] is None and profit > 0 else \
            [[key("🏆 Ta bort från topplistan", f"av:{i}")]] if row["board"] is not None else []
        return f"✅ {row['title']}", lines, board + [
            [key("✏️ Köppris", f"pk:{i}"), key("✏️ Säljpris", f"ps:{i}")],
            [key("↩️ Inte såld", f"o:{i}"), key("🗑 Ta bort", f"x:{i}")], HOME]

    # -- Det man gör --

    def book_open(self, user_id: int, chat: str, store, edit=None, period: str = "") -> None:
        self._show(chat, *self.book_page(Books(store.db, user_id), period or f"{self._now():%Y-%m}"), edit)

    def book_sell(self, user_id: int, chat: str, store) -> None:
        self.set_flow(user_id, store, ask="salt")
        self._show(chat, *self.book_stock(Books(store.db, user_id), 0, True))

    def book_buy(self, item_id: int, user_id: int, chat: str, store) -> None:
        """Bokför ett Vinted-plagg som köpt. Fynd boten skickat har redan ett pris, annars frågar den."""
        books = Books(store.db, user_id)
        if row := books.in_stock(item_id):
            self._show(chat, *self.book_entry(row))
        elif books.full():
            self._full(chat)
        elif info := store.deal_info(item_id):
            cost = round(float(info[3]) + float(self.cfg["shipping_estimate"]))
            row = books.get(books.add(deal_title(info[0], info[1]), cost, int(time.time()), item_id))
            title, lines, rows = self.book_entry(row)
            self._show(chat, title, ["Bokfört som köpt.", *lines, "",
                                     "Priset är uppskattat: annonsens pris med köparskydd och ungefärlig frakt. Betalade du något annat trycker du på Ändra köppris."], rows)
        else:
            self.book_ask("koppris", user_id, chat, store, "🛒 Nytt köp", [
                "Skriv plagget och vad du betalade totalt, med frakt och köparskydd, t.ex. Moncler väst 450."], item=item_id)

    def _full(self, chat: str) -> None:
        self._show(chat, "📒 Bokföringen är full", [f"Du har {MAX_ROWS} rader. Ladda ner Excel-filen och ta bort gamla rader."],
                   [[key("⬇️ Excel-fil", "fil")], HOME])

    def book_text(self, what: str, state: dict, text: str, user_id: int, chat: str, store) -> None:
        """Svaret på en av bokföringens frågor."""
        books, now = Books(store.db, user_id), self._now()

        def again(hint: str) -> None:  # frågan står kvar
            self.set_flow(user_id, store, ask=what, **{k: v for k, v in state.items() if k != "ts"})
            self._show(chat, "🤔 Jag förstod inte", [hint], [CANCEL])

        if what in ("saljpris", "andrakop", "andrasalj"):
            row = books.get(state.get("row"))
            rest, ts = take_date(f" {text}", now)
            name, amount = take_amount(rest)
            if not row:
                self.set_flow(user_id, store)
                self.book_open(user_id, chat, store)
            elif amount is None or name or amount > MAX_AMOUNT:
                again("Skriv bara priset i kronor, t.ex. 650.")
            else:
                self.set_flow(user_id, store)
                if what == "saljpris":
                    self._sold(books, row, amount, ts, chat)
                    return
                books.set(row["id"], **{"bought" if what == "andrakop" else "sold": amount})
                self._show(chat, *self.book_entry(books.get(row["id"])))
            return
        parsed = []
        for line in [x.strip() for x in text.splitlines() if x.strip()][:50]:
            rest, ts = take_date(line, now)
            rest, amount = take_amount(rest)
            bought = None
            if what == "salt":
                rest, sold = take_amount(rest)
                amount, bought = sold, amount
            if amount is None or max(amount, bought or 0) > MAX_AMOUNT or (what == "salt" and bought is None):
                example = {"salt": "Moncler väst 1200 450 (såld för, köpt för)", "utgift": "Påsar och tejp 89"}.get(what, "Moncler väst 450")
                again(f"”{line[:60]}” saknar {'ett av priserna' if what == 'salt' else 'pris'}. Skriv så här: {example}. Inget är sparat.")
                return
            parsed.append((rest, amount, bought, ts))
        self.set_flow(user_id, store)
        if len(books.rows()) + len(parsed) > MAX_ROWS:
            self._full(chat)
            return
        ids = []
        for title, amount, bought, ts in parsed:
            if what == "salt":
                ids.append(books.add(title, bought, None))
                books.set(ids[-1], sold=amount, sold_ts=ts)
            else:
                ids.append(books.add(title, amount, ts, int(state.get("item") or 0) if len(parsed) == 1 else 0,
                                     "utgift" if what == "utgift" else "plagg"))
        if len(ids) == 1:
            title, lines, rows = self.book_entry(books.get(ids[0]))
            self._show(chat, title, ["Sparat.", *lines], rows)
            return
        total = sum(p[1] for p in parsed)
        lines = [f"{len(ids)} rader sparade."]
        if what == "salt":
            profit = total - sum(p[2] for p in parsed)
            lines.append(f"Sålt för {money(total)} kr, vinst {signed(profit)}.")
        else:
            lines.append(f"Sammanlagt {money(total)} kr.")
        self._show(chat, "✅ Sparat", lines, [HOME])

    def _sold(self, books: Books, row: dict, amount: float, ts: int, chat: str) -> None:
        books.set(row["id"], sold=amount, sold_ts=max(ts, row["bought_ts"] or 0))
        title, lines, rows = self.book_entry(books.get(row["id"]))
        month = f"{datetime.fromtimestamp(ts, self.tz):%Y-%m}"
        total = summary(books.rows(), *period_range(month, self.tz))["profit"]
        self._show(chat, title, lines + ["", f"Din vinst i {period_name(month).split()[0]}: {signed(total)}"], rows)

    def book_button(self, data: str, query: dict, user: dict, chat: str, message_id, store) -> None:
        """Knapparna k:… i den egna privata chatten (medlemskapet är redan kollat)."""
        user_id = user["id"]
        books = Books(store.db, user_id)
        what, _, value = data[2:].partition(":")
        number = int(value) if value.isdigit() and len(value) < 16 else 0
        self.set_flow(user_id, store)
        note, page = "", None
        if what == "hem":
            page = self.book_page(books, f"{self._now():%Y-%m}")
        elif what == "p" and re.fullmatch(r"t|20\d\d(-(0[1-9]|1[0-2]))?", value):
            page = self.book_page(books, value)
        elif what in ("l", "s"):
            page = self.book_stock(books, number, what == "s")
            if what == "s":
                self.set_flow(user_id, store, ask="salt")
        elif what == "h" and (m := re.fullmatch(r"(t|20\d\d(?:-(?:0[1-9]|1[0-2]))?):(\d{1,4})", value)):
            page = self.book_history(books, m.group(1), int(m.group(2)))
        elif what == "kop":
            claimed = books.claimed()
            self.answer(query, "")
            if claimed:
                self.set_flow(user_id, store, ask="kop")
                self._show(chat, "🛒 Nytt köp", ["Välj ett fynd du tagit i gruppen, eller skriv plagget och vad du betalade totalt:", "",
                                                 "Moncler väst 450", "", DATE_TIP],
                           [[key(f"🙋 {t[:36]} · {money(p + float(self.cfg['shipping_estimate']))} kr", f"d:{i}")] for i, t, p in claimed] + [CANCEL])
            else:
                self.book_ask("kop", user_id, chat, store)
            return
        elif what == "utgift":
            self.answer(query, "")
            self.book_ask(what, user_id, chat, store)
            return
        elif what == "d" and number:
            self.answer(query, "")
            self.book_buy(number, user_id, chat, store)
            return
        elif what == "fil":
            self.answer(query, "")
            self.book_file(books, chat)
            return
        elif what in ("e", "v", "pk", "ps", "x", "xx", "o", "top", "av"):
            row = books.get(number)
            if not row or (what in ("ps", "o", "top", "av") and not row["sold_ts"]) or (what == "v" and (row["sold_ts"] or row["kind"] != "plagg")):
                note = "Raden har ändrats eller tagits bort"  # gammal knapp
                page = self.book_entry(row) if row else self.book_page(books, f"{self._now():%Y-%m}")
            elif what == "e":
                page = self.book_entry(row)
            elif what in ("v", "pk", "ps"):
                self.answer(query, "")
                ask, title, line = {
                    "v": ("saljpris", f"💸 {row['title']}", "Vad sålde du för? Skriv det du fick, t.ex. 650. " + DATE_TIP),
                    "pk": ("andrakop", f"✏️ {row['title']}", f"Nu står det {money(row['bought'])} kr. Skriv rätt belopp."),
                    "ps": ("andrasalj", f"✏️ {row['title']}", f"Nu står det {money(row['sold'] or 0)} kr. Skriv rätt säljpris.")}[what]
                self.book_ask(ask, user_id, chat, store, title, [line], row=row["id"])
                return
            elif what == "x":
                page = (f"🗑 {row['title']}", ["Ta bort raden ur bokföringen? Det går inte att ångra."],
                        [[key("Ja, ta bort", f"xx:{row['id']}"), key("Behåll", f"e:{row['id']}")]])
            elif what == "xx":
                books.delete(row)
                note, page = "Borttagen", self.book_page(books, f"{self._now():%Y-%m}")
            elif what == "o":
                books.off_board(row)
                books.set(row["id"], sold=None, sold_ts=None)
                note, page = "Tillbaka i lagret", self.book_entry(books.get(row["id"]))
            elif what == "top":
                place = max(row["item_id"] or 0, 0) or -row["id"]
                name = str(user.get("first_name") or user.get("username") or "Någon")[:20]
                store.record_sale(user_id, name, place, row["sold"], row["bought"], row["sold_ts"])
                books.set(row["id"], board=place)
                note, page = "Den räknas nu på topplistan", self.book_entry(books.get(row["id"]))
            else:
                books.off_board(row)
                note, page = "Borta från topplistan", self.book_entry(books.get(row["id"]))
        self.answer(query, note)
        if page:
            self._show(chat, *page, edit=message_id)

    def book_file(self, books: Books, chat: str) -> None:
        rows = books.rows()
        if not rows:
            self._show(chat, "⬇️ Excel-fil", ["Det finns inget att ladda ner än."], [HOME])
            return
        if not self.send_file(chat, f"bokforing-{self._now():%Y-%m-%d}.csv", csv_file(rows, self.tz),
                              "Hela din bokföring. Filen öppnas i Excel, Numbers och Google Kalkylark."):
            self._show(chat, "⬇️ Excel-fil", ["Filen gick inte att skicka just nu. Prova igen om en stund."], [HOME])
