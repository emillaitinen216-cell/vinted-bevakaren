"""Varför ett märke får få fynd: hämtar de nyaste annonserna och räknar vad de sorteras bort på.

    python varfor.py "Superdry" "Field jacket"      # delar av sökningarnas namn i config.yaml; en siffra = antal sidor
    python varfor.py "ord:stickad tröja" "kategori:79"   # en privat bevakning, och underkategorierna

Bara öppna annonsuppgifter. Sista raden visar hur många fynd olika vinstkrav hade gett.
"""
import random
import re
import sys
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

import vinted_bot as vb


def tally(items: list, search, cfg: dict) -> tuple[Counter, dict[int, int]]:
    why = Counter()
    for item in items:
        deal, reason = vb.evaluate(item, search, cfg)
        reason = "FYND" if deal else reason
        reason = re.sub(r"^(vinst|ROI) .*", r"för låg \1", re.sub(r"^pris .* utanför", "pris utanför", reason))
        why[reason] += 1
    levels = {}
    for level in sorted({60, 85, 115, 150, 200, 300, 400, 600, 800, round(search.min_profit)}):
        levels[level] = sum(vb.evaluate(i, replace(search, min_profit=level), cfg)[0] is not None for i in items)
    return why, levels


def private_words(query: str, client, cfg: dict, searches: list, pages: int) -> None:
    """Vad en privat bevakning (/bevaka) ser: hur många annonser Vinted ger, och hur många som har orden i titeln."""
    looking = vb.private_search(query, 150, True)
    garment = looking.garment
    search = vb.build_search({"name": "ord", "query": looking.query, "resale": 1, "max_price": looking.cap or 1_000_000, "min_profit": 0,
                              "catalog": list(garment.catalogs) if garment else sorted({c for s in searches for c in s.catalog_ids})}, cfg)
    items = {}
    for page in range(1, pages + 1):
        items |= {i.id: i for i in client.fetch(search, page, price_cap=bool(looking.cap))}
        time.sleep(random.uniform(1.5, 3))
    newest = client.fetch(search, 1, price_cap=bool(looking.cap))
    time.sleep(120)
    fresh = [i for i in client.fetch(search, 1, price_cap=bool(looking.cap)) if i.id not in {n.id for n in newest}]
    print(f"\n{len(fresh)} nya på två minuter")
    hits = [i for i in items.values() if vb.watch_matches(query, [], i, garment)]
    print("  bort: " + " | ".join(i.title[:40] for i in items.values() if i not in hits)[:1500])
    print(f"\n== ord ”{query}”: {len(items)} annonser, {len(hits)} har orden, {sum(i.price <= 150 for i in items.values())} "
          f"kostar högst 150 kr (av dem {sum(i.price <= 150 for i in hits)} med orden)")
    print("  vanligaste orden: " + ", ".join(f"{w} {n}" for w, n in Counter(
        w for i in items.values() for w in set(vb.words(i.title))).most_common(60)))
    for i in list(items.values())[:25]:
        print(f"    {i.price:.0f} kr {i.size} | {i.brand} | {i.title[:70]}")


def categories(client, parent: int) -> None:
    """Underkategorierna till en kategori, så som Vinteds sida anger dem."""
    for url in (f"/catalog?catalog[]={parent}", "/catalog"):
        text = client.session.get(client.base + url, timeout=client.timeout).text.replace('\\"', '"')
        found = dict(re.findall(r'"id":(\d+),"title":"([^"]{2,60})"', text))
        print(f"\n== kategorier i {url}: {len(found)} st, {len(text)} tecken")
        at = text.find(f'"id":{parent},')
        print("  " + re.sub(r'"(url|photo|icon|code)[^,]*,', "", text[at:at + 6000])[:3500] if at >= 0 else "  hittar inte kategorin")
        time.sleep(2)


def main(names: list[str], pages: int = 2) -> int:
    cfg, searches = vb.load_config(Path(vb.HERE / "config.yaml"))
    client = vb.VintedClient(cfg["domain"], cfg["currency"], cfg["impersonate"])
    for name in [n for n in names if n.startswith(("ord:", "kategori:"))]:
        names.remove(name)
        kind, value = name.split(":", 1)
        try:
            private_words(value.strip(), client, cfg, searches, pages) if kind == "ord" else categories(client, int(value))
        except Exception as e:
            print(f"{name}: {type(e).__name__} {e}")
    for search in (s for s in searches if any(n.lower() in s.name.lower() for n in names)):
        items = {}
        try:
            for page in range(1, pages + 1):
                items |= {i.id: i for i in client.fetch(search, page)}
                time.sleep(random.uniform(1.5, 3))
        except vb.FetchError as e:
            print(f"{search.name}: {e}")
        prices = sorted(i.price for i in items.values())
        print(f"\n== {search.name}: {len(items)} annonser, mitten {prices[len(prices) // 2]:.0f} kr" if prices else f"\n== {search.name}: 0")
        why, levels = tally(list(items.values()), search, cfg)
        for reason, n in why.most_common(9):
            print(f"  {n:4} {reason}")
        other: dict[str, list] = {}
        for i in items.values():
            if search.rule_for(i.brand) is None and i.brand:
                other.setdefault(i.brand, []).append(i.price)
        if top := sorted(((len(p), b, sorted(p)) for b, p in other.items() if len(p) >= 4), reverse=True)[:14]:
            print("  andra märken (antal, lägre fjärdedel/mitten): " + ", ".join(
                f"{b} {n} st {p[len(p) // 4]:.0f}/{p[len(p) // 2]:.0f}" for n, b, p in top))
        print(f"  fynd vid vinstkrav (nu {search.min_profit:.0f}): " + ", ".join(f"{k}: {n}" for k, n in levels.items()))
        fate, left = Counter(), [i for i in items.values() if vb.evaluate(i, search, cfg)[0]][:12]
        for i in left:  # samma koll som boten gör på annonssidan innan fyndet skickas
            time.sleep(random.uniform(1, 2))
            try:
                body = client.fetch_listing_page(i.id)
                page = vb.parse_listing(body, client.base, i.id) if body else None
                fate["borta" if body is None else "oläslig" if not page else f"inte herr {page.catalog_ids[:3]}"
                     if not vb.is_mens(page, cfg) else "såld" if page.sold else "skickas"] += 1
            except Exception as e:
                fate[type(e).__name__] += 1
        print(f"  annonssidan för {len(left)} fynd: " + ", ".join(f"{k}: {n}" for k, n in fate.items()))
        near = [i for i in items.values() if vb.evaluate(i, search, cfg)[1].startswith(("vinst", "ROI"))]
        for i in sorted(near, key=lambda i: i.price)[:4]:
            print(f"    {i.price:.0f} kr {i.condition} | {i.title[:60]} | {vb.evaluate(i, search, cfg)[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main([a for a in sys.argv[1:] if not a.isdigit()], next((int(a) for a in sys.argv[1:] if a.isdigit()), 2)))
