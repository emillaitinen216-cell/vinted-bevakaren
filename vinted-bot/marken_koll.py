"""Hur bra säljer ett märke på Vinted? Mäter kandidater innan de läggs till i config.yaml.

    python marken_koll.py kandidater.yaml --vanta 60 > resultat.json

För varje kandidat: vad det annonseras för (median), hur många nya annonser det blir per dygn, och hur många av de
billiga annonserna (under --andel av medianen) som försvinner medan mätningen väntar – alltså säljs. Märken som
boten redan bevakar är med som jämförelse, eftersom man vet hur deras fynd säljs.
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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kandidater")
    parser.add_argument("--vanta", type=float, default=60, help="minuter mellan de två mätningarna")
    parser.add_argument("--andel", type=float, default=0.5, help="billig = under den här andelen av medianen")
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
            cheap = search_for(row, cfg, cap=median * args.andel)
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
