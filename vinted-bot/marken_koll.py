"""Hur bra säljer ett märke på Vinted? Mäter kandidater innan de läggs till i config.yaml.

    python marken_koll.py kandidater.yaml --vanta 60 > resultat.json

För varje kandidat: vad det annonseras för (median), hur många nya annonser det blir per dygn, och hur många av de
billiga annonserna (under --andel av medianen) som försvinner medan mätningen väntar – alltså säljs. Märken som
boten redan bevakar är med som jämförelse, eftersom man vet hur deras fynd säljs.

    python marken_koll.py kandidater.yaml --folj 300 --andel 0.6 > resultat.json

Säkrare: följer varje märke i 300 minuter. Annonser som dyker upp under tiden (de gamla billiga är sådana som ingen
velat ha) kollas om och om igen, och resultatet visar hur många av dem som försvann och hur fort.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
import time
from pathlib import Path

import yaml

import vinted_bot as vb

_PHOTO_TIME = re.compile(r"/(\d{10})\.\w+")


def uploaded(item: vb.Item) -> int | None:
    """När bilden laddades upp (står i bildens adress) – ungefär när annonsen lades upp."""
    found = _PHOTO_TIME.search(item.photo or "")
    return int(found.group(1)) if found else None


def search_for(row: dict, cfg: dict, cap: float | None = None) -> vb.Search:
    spec = {"name": row["namn"], "query": row["sök"], "catalog": row["kategori"], "min_profit": 1, "tags": [],
            "brands": {b: {"resale": 1000, "max_price": round(cap or 100000)} for b in row["märken"]}}
    if row.get("ord"):
        spec["require_keywords"] = row["ord"]
    return vb.build_search(spec, cfg)


def matching(items: list[vb.Item], search: vb.Search) -> list[vb.Item]:
    out = []
    for item in items:
        rule = search.rule_for(item.brand)
        if rule and not rule.skip and not vb.unwanted(item, search):
            out.append(item)
    return out


def fetch(client, search, pages: int, price_cap: bool, pause) -> tuple[list[vb.Item], int]:
    """(annonser i märket, lägsta annons-id på sidorna – så långt bak i tiden når hämtningen)."""
    everything: dict[int, vb.Item] = {}
    for page in range(1, pages + 1):
        items = client.fetch(search, page, price_cap=price_cap)
        everything.update({i.id: i for i in items})
        pause()
        if len(items) < 60:
            break
    return matching(list(everything.values()), search), min(everything, default=0)


class Follow:
    """Nya billiga annonser i ett märke: när de sågs första gången, och när de försvann."""

    def __init__(self):
        self.top: int | None = None        # högsta annons-id vid första kollen – allt över är nytt
        self.items: dict[int, dict] = {}

    def look(self, everything: list[vb.Item], matched: list[vb.Item], now: float) -> None:
        if not everything:
            return                         # tomt svar: hellre ingen kunskap än att alla räknas som sålda
        ids, reach = {i.id for i in everything}, min(i.id for i in everything)
        if len(everything) < 60:
            reach = 0                      # allt fick plats på sidan
        if self.top is None:
            self.top = max(ids)
            return
        for item in matched:
            if item.id > self.top:
                self.items.setdefault(item.id, {"title": item.title[:60], "price": item.price, "first": now, "gone": None})
        for item_id, seen in self.items.items():
            if item_id in ids:
                seen["gone"], seen["last"] = None, now
            elif item_id > reach and seen["gone"] is None:
                seen["gone"] = now

    def result(self, minutes: float) -> dict:
        gone = [s for s in self.items.values() if s["gone"]]
        return {"nya": len(self.items), "sålda": len(gone), "nya_per_dygn": round(len(self.items) / max(minutes, 1) * 1440, 1),
                "min_till_såld": sorted(round((s["gone"] - s["first"]) / 60) for s in gone),
                "sålda_exempel": [[s["title"], s["price"]] for s in gone[:12]],
                "kvar_exempel": [[s["title"], s["price"]] for s in self.items.values() if not s["gone"]][:8]}


def follow(first: dict, client, minutes: float, pause) -> dict:
    start, rounds, watched = time.time(), 0, {name: Follow() for name in first}
    while True:
        begun = time.time()
        for name, f in first.items():
            try:
                everything = client.fetch(f["search"], 1, price_cap=True)
                watched[name].look(everything, matching(everything, f["search"]), time.time())
            except vb.FetchError as e:
                print(f"{name}: {e}", file=sys.stderr, flush=True)
                time.sleep(15)
            pause()
        rounds += 1
        if time.time() - start >= minutes * 60:
            break
        time.sleep(max(0, min(begun + 480, start + minutes * 60) - time.time()))
    print(f"{rounds} varv", file=sys.stderr, flush=True)
    return {name: f["res"] | {"varv": rounds} | watched[name].result((time.time() - start) / 60) for name, f in first.items()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kandidater")
    parser.add_argument("--vanta", type=float, default=60, help="minuter mellan de två mätningarna")
    parser.add_argument("--andel", type=float, default=0.5, help="billig = under den här andelen av medianen")
    parser.add_argument("--folj", type=float, default=0, help="följ nya billiga annonser så här många minuter i stället")
    parser.add_argument("--minst", type=float, default=0, help="hoppa över märken med lägre median än så (REF är alltid med)")
    parser.add_argument("--del", dest="part", default="1/1", help="t.ex. 2/4 = andra fjärdedelen av listan")
    args = parser.parse_args(argv)
    cfg, _ = vb.load_config(vb.HERE / "config.yaml")
    client = vb.VintedClient(cfg["domain"], cfg["currency"], cfg.get("impersonate", "chrome"))
    pause = lambda: time.sleep(random.uniform(1.5, 3))  # noqa: E731
    rows, first = yaml.safe_load(Path(args.kandidater).read_text(encoding="utf-8")), {}
    nth, parts = map(int, args.part.split("/"))
    rows = rows[nth - 1::parts]
    for row in rows:
        try:
            all_items, _ = fetch(client, search_for(row, cfg), 1, False, pause)
            prices = sorted(i.price for i in all_items)
            if len(prices) < 5:
                print(f"{row['namn']}: bara {len(prices)} annonser", file=sys.stderr, flush=True)
                continue
            median = statistics.median(prices)
            times = sorted(t for i in all_items if (t := uploaded(i)))
            hours = (time.time() - times[max(0, len(times) // 10)]) / 3600 if times else 0
            if median < args.minst and not row["namn"].startswith("REF "):
                continue
            cheap = search_for(row, cfg, cap=median * args.andel)
            if args.folj:
                first[row["namn"]] = {"search": cheap, "res": {"median": round(median), "kvartil": round(prices[len(prices) // 4]),
                                                               "antal": len(prices), "billig_under": round(median * args.andel)}}
                continue
            pool, _ = fetch(client, cheap, 2, True, pause)
            first[row["namn"]] = {"row": row, "search": cheap, "pool": pool, "at": time.time(), "res": {
                "median": round(median), "kvartil": round(prices[len(prices) // 4]), "antal": len(prices),
                "per_dygn": round(len(times) * 0.9 / hours * 24, 1) if hours else None,
                "billig_under": round(median * args.andel),
                "aldrar_h": [round((time.time() - t) / 3600, 1) for i in pool if (t := uploaded(i))]}}
            print(f"{row['namn']}: median {median:.0f}, {len(pool)} billiga", file=sys.stderr, flush=True)
        except vb.FetchError as e:
            print(f"{row['namn']}: {e}", file=sys.stderr, flush=True)
            time.sleep(15)
    if args.folj:
        print(json.dumps(follow(first, client, args.folj, pause), ensure_ascii=False))
        return 0
    start = min((f["at"] for f in first.values()), default=time.time())
    time.sleep(max(0, start + args.vanta * 60 - time.time()))
    out = {}
    for name, f in first.items():
        res = out[name] = f["res"]
        try:
            again, reach = fetch(client, f["search"], 3, True, pause)
        except vb.FetchError as e:
            print(f"{name}: {e}", file=sys.stderr, flush=True)
            time.sleep(15)
            continue
        have = {i.id for i in again}
        old = [i for i in f["pool"] if i.id > reach]      # längre bak än så går inte att jämföra
        fresh = [i for i in old if (t := uploaded(i)) and f["at"] - t < 48 * 3600]
        res |= {"minuter": round((time.time() - f["at"]) / 60),
                "jämförda": len(old), "borta": sum(i.id not in have for i in old),
                "färska": len(fresh), "färska_borta": sum(i.id not in have for i in fresh),
                "nya": len([i for i in again if i.id not in {p.id for p in f["pool"]} and (uploaded(i) or 0) > f["at"] - 600]),
                "exempel": [[i.title[:60], i.price, i.condition] for i in f["pool"][:4]]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
