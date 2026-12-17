"""Bygger en Discord-server för resellers: kategorier, kanaler, behörigheter och färdiga texter.

Kör den när du skapat en tom server och bjudit in din Discord-bot (med rätten Administratör):

    DISCORD_BOT_TOKEN=... python discord_setup.py

I GitHub körs den med knappen Actions › Bygg Discord-servern › Run workflow. Den går att köra
igen: kanaler som redan finns lämnas som de är, och texter skrivs bara i nya kanaler.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import urllib.parse
from pathlib import Path

import vinted_bot as vb

VIEW = 1 << 10                     # se kanalen
SEND = 1 << 11                     # skicka meddelanden
HISTORY = 1 << 16                  # läsa äldre meddelanden
THREADS = (1 << 35) | (1 << 38)    # skapa trådar och skriva i dem
READ_ONLY = SEND | THREADS
CREATE_THREADS = (1 << 35) | (1 << 36)  # skapa offentliga och privata trådar
ADMIN = 1 << 3
CONNECT = 1 << 20                  # gå in i en röstkanal
VIP_ROLE = vb.DISCORD_VIP_ROLE
KICK, MANAGE_MESSAGES, MODERATE = 1 << 1, 1 << 13, 1 << 40
# Serverns roller, högst upp först: (namn, färg, egen grupp i medlemslistan, rättigheter)
ROLES = [
    ("👑 Ägare", 0xE74C3C, True, 0),
    ("🛡️ Moderator", 0x3498DB, True, KICK | MANAGE_MESSAGES | MODERATE),
    (VIP_ROLE, 0xF1C40F, True, 0),
    (vb.DISCORD_INVITER_ROLE, 0x9B59B6, False, 0),
    ("✅ Legit-expert", 0x2ECC71, False, 0),
    ("⭐ Pålitlig säljare", 0x1ABC9C, False, 0),
    ("🏆 Proffs", 0xE67E22, False, 0),
    ("🔁 Reseller", 0x95A5A6, False, 0),
    ("🌱 Nybörjare", 0x7BC67B, False, 0),
] + [(name, 0, False, 0) for name in list(vb.REACTION_ROLES.values())[3:]]

# AutoMod: Discords inbyggda skydd mot spam och bedragare. (namn, regel)
AUTOMOD = [
    ("Spam", {"event_type": 1, "trigger_type": 3,
              "actions": [{"type": 1, "metadata": {"custom_message": "Meddelandet stoppades som spam."}}]}),
    ("Massnämningar", {"event_type": 1, "trigger_type": 5,
                       "trigger_metadata": {"mention_total_limit": 5, "mention_raid_protection_enabled": True},
                       "actions": [{"type": 1, "metadata": {"custom_message": "För många nämningar i ett meddelande."}}]}),
    ("Bedrägerilänkar", {"event_type": 1, "trigger_type": 1,
                         "trigger_metadata": {"keyword_filter": [
                             "*free nitro*", "*gratis nitro*", "*discord.gift*", "*discordgift*", "*nitro-gift*",
                             "*steamcommunity.com/gift*", "*steam-gift*", "*airdrop*", "*claim your prize*"]},
                         "actions": [{"type": 1, "metadata": {
                             "custom_message": "Meddelandet liknar ett känt bedrägeri och stoppades."}}]}),
    ("Grova ord", {"event_type": 1, "trigger_type": 4, "trigger_metadata": {"presets": [2, 3]},
                   "actions": [{"type": 1, "metadata": {"custom_message": "Håll god ton i servern."}}]}),
]


def vip_text(link: str) -> str:
    apply = f"👉 **Ansök här:** {link}" if link else "👉 Fråga en admin hur du går med."
    return "\n".join([
        "💎 **VIP – fynden direkt i mobilen**",
        "",
        "Vår bot söker igenom Vinted dygnet runt och skickar underprisade märkesplagg – Moncler, Stone Island, "
        "Canada Goose, Ralph Lauren, jeans och mycket mer – till vår Telegram-grupp **inom några minuter** efter "
        "att de lagts upp.",
        "",
        "✅ Fynd med uträknad vinst och kopierisk",
        "✅ Egna bevakningar på vilket märke som helst",
        "✅ Prischeck, legitcheck och resell-guide",
        "✅ Topplista och vinster från andra medlemmar",
        "",
        "Se <#sålda-fynd> för vad medlemmarna hann köpa.",
        "",
        apply,
        "💳 Eller köp direkt här i Discord: skriv **köp** i <#köp-vip>.",
        "När du ansökt skriver boten till dig med pris och hur du betalar. Medlemskapet kostar – priset får du "
        "innan du betalar något.",
    ])


GUIDE = [
    "\n".join([
        "# 📖 VintedSnipes – guiden",
        "**Underprisade märkesplagg från Vinted, direkt i mobilen.** En bot söker igenom Vinted dygnet runt och "
        "skickar plagg som går att köpa billigt och sälja vidare med vinst – med pris, uträknad vinst och kopierisk.",
        "",
        vb.vip_count_text("–") + " i Telegram-gruppen – och fler blir det varje vecka.",
        "",
        "## Så funkar det",
        "**1. Boten hittar fyndet.** 51 sökningar på herrkläder och skor, var tionde minut. Toppmärkena söks oftare.",
        "**2. Du får det i Telegram.** I rätt flik, med vinsten räknad efter köparskydd och frakt.",
        "**3. Du köper och säljer vidare.** Med legitcheck, prisförslag och en färdig annonstext.",
        "",
        "## Ett fynd ser ut så här (exempel)",
        "> 🔥 **Moncler – 900 kr (≈ +1 100 kr)**",
        "> Moncler Maya dunjacka herr L",
        "> 💰 900 kr · 953 kr inkl. köparskydd + ~49 kr frakt",
        "> 📈 Säljvärde ≈ 2 100 kr → vinst ≈ 1 100 kr",
        "> 🟢 Låg kopierisk – 42 omdömen, 9 bilder",
        "> [Öppna på Vinted] [🔍 Legitcheck] [🙋 Jag tar den] [📝 Säljtext]",
        "",
        "🟢🟡🔴 kopierisk · ⚠️ misstänkt lågt pris · ⚡ märket säljs snabbt · 📉 prissänkt · ❌ SÅLD när det är sålt",
        "",
        "## Fynden säljer",
        "Två veckor i november–december: **~100 fynd per dygn**, **35 % sålda inom ett dygn**, hälften av de sålda "
        "inom **~3 timmar**, **~350 kr** uppskattad vinst per fynd i snitt. Vinsten är en uppskattning, ingen garanti.",
    ]),
    "\n".join([
        "## Telegram-gruppen",
        "Fynden kommer i flikar efter plagg: **Dunjackor, Jackor, Jeans, Tröjor & skjortor, Skor**. Varje märke har "
        "också en egen flik (utan ljud), så att du kan följa bara dina märken.",
        "⭐ **Dagens bästa** – dygnets 5 bästa fynd kl. 20 och veckorapport på söndagar",
        "💰 **Prischeck** – skriv ett plagg och få vad det kostar på Vinted",
        "📊 **Statistik** – vilka märken som säljs snabbast och med störst vinst",
        "📈 **Resell Guide** – köpa rätt, fota, sätta pris och sälja snabbt",
        "🏆 **Vinster** – medlemmarnas vinster och månadens topplista",
        "",
        "## Märkena",
        "**Dunjackor:** Moncler ⚡, Canada Goose ⚡, Parajumpers ⚡, Arc'teryx, Colmar, Moose Knuckles, Patagonia",
        "**Jackor:** Stone Island ⚡, C.P. Company ⚡, Arc'teryx ⚡, Barbour, Burberry, Acne Studios, Fjällräven, Herno, "
        "Hollister, J.Lindeberg, Maison Margiela, Patagonia, Ralph Lauren, Woolrich, vintage fårskinnsjackor",
        "**Jeans:** Nudie Jeans, Diesel, Dondup, Evisu, Jacob Cohën, Levi's, Replay, Rock Revival, Tramarossa, "
        "True Religion, bootcut och selvedge",
        "**Tröjor & skjortor:** Ralph Lauren ⚡, Stone Island ⚡, Moncler, C.P. Company, Burberry, Acne Studios, Ami Paris, "
        "Abercrombie & Fitch, Hollister, J.Lindeberg, Maison Margiela, Patagonia, Stüssy, Superdry",
        "**Skor:** Maison Margiela, Valentino, Lanvin, Nike Shox",
        "⚡ = söks extra ofta",
        "",
        "## Dina egna verktyg i Telegram",
        "`/bevaka Moncler L` – ditt märke och din storlek, privat med ljud",
        "`/bevaka Carhartt max 600` – vilket märke som helst, boten söker själv",
        "`/följ` + länk – besked när priset sänks eller annonsen säljs",
        "`/legit` + länk – riskbedömning av vilken annons som helst",
        "`/pris Moncler Maya` – vad plagget kostar just nu",
        "📝 **Säljtext** – färdig annonstext med prisförslag under varje fynd",
    ]),
    "\n".join([
        "## Discord – gratis och 💎 VIP",
        "**Gratis för alla:** prischeck i <#prischeck> och legitcheck i <#legit-check> (3 per dag), sålda fynd i "
        "<#sålda-fynd>, snack, tips och vinster, och veckans giveaway i <#giveaway> där du kan vinna en månads VIP.",
        "**💎 VIP:** alla fynd live i <#vip-fynd> och en kanal per märke, obegränsad pris- och legitcheck, färdig "
        "annonstext i <#vip-säljhjälp>, marknadsrapport varje måndag – och Telegram-gruppen med allt ovan.",
        "🎟️ Bjud in 5 vänner som går med här, så får du VIP för **halva priset** (se <#bjud-in>).",
        "",
        "## Pris",
        "💎 **VIP kostar 150 kr** (Swish). Med en rabattkod från <#bjud-in> betalar du **75 kr**. "
        "Exakt hur du betalar får du i tråden eller i ansökan.",
        "",
        "## Bli medlem",
        "**Direkt här i Discord:** skriv **köp** i <#köp-vip>. Boten öppnar en privat tråd med pris och betalning, och "
        "när betalningen är godkänd får du inbjudan till Telegram-gruppen där.",
        "**Via Telegram:** ansökningslänken i <#vip-telegram>. Boten skriver till dig med pris och hur du betalar.",
        "Har du en rabattkod (VIP50-…) skriver du den först.",
        "",
        "## Hjälp",
        "🎫 Problem eller frågor? Skriv i <#support> – du får en privat ticket som bara du och ägaren ser.",
        "",
        "## Bra att veta",
        "• Gör alltid en legitcheck och be om bilder på etiketter innan du köper.",
        "• Betala alltid med **Köp nu** på Vinted – aldrig Swish eller länkar i chatten.",
        "• Tryck 🙋 **Jag tar den** innan du köper, så att inte två köper samma plagg.",
        "• Vinted rapporterar den som säljer minst 30 saker eller för minst 2 000 euro per år till Skatteverket.",
        "",
        "-# VintedSnipes är fristående och inte kopplat till Vinted. Vinsterna är uppskattningar, inga löften.",
    ]),
    "\n".join([
        f"## ✅ {vb.GATE_MARK}",
        f"Reagera med {vb.GATE_EMOJI} här under, så låses resten av servern upp inom en halv minut.",
    ]),
]


def layout(link: str) -> list[tuple[str, list[tuple[str, str, bool, str]]]]:
    """[(kategori, [(kanal, ämnesrad, bara läsa, text som fästs)])]."""
    return [
        ("📌 INFO", [
            ("guide", "Vad VintedSnipes är och vad vi erbjuder", True, GUIDE),
            ("välkommen", "Börja här", True, "\n".join([
                "👋 **Välkommen till communityn för resellers!**",
                "",
                "Här delar vi tips, legitchecks och vinster – och hjälper varandra att köpa billigt och sälja med "
                "vinst på Vinted, Tradera och Sellpy.",
                "",
                "📖 Läs <#regler>",
                "🔥 Se vad som sålts i <#sålda-fynd>",
                "💎 Få fynden direkt i <#vip-telegram>",
                "💬 Säg hej i <#snack>!",
            ])),
            ("regler", "Läs innan du skriver", True, "\n".join([
                "📜 **Regler**",
                "",
                "1. Var schysst – inga påhopp, ingen spam.",
                "2. Inga kopior eller fejkade plagg – varken att sälja eller tipsa om.",
                "3. Betala alltid via Vinted eller plattformen du köper på – aldrig Swish till okända.",
                "4. Ingen reklam för andra grupper eller servrar utan lov.",
                "5. Handla på egen risk – kolla äktheten innan du köper.",
                "",
                "Bryter du mot reglerna kan du bli utkastad.",
            ])),
            ("vip-telegram", "Fynden direkt i mobilen", True, vip_text(link)),
            ("support", "Behöver du hjälp? Skriv här så öppnas en privat ticket", False, "\n".join([
                "🎫 **Support**",
                "",
                "Har du problem med en betalning, VIP, Telegram-gruppen eller något annat? **Skriv din fråga här.**",
                "",
                "Boten flyttar den direkt till en **privat tråd (ticket)** som bara du och ägaren ser, och ägaren "
                "får besked. Svaret kommer i tråden – håll koll på den i kanallistan.",
                "",
                "Vill du köpa VIP? Skriv **köp** i <#köp-vip> i stället.",
            ])),
            ("giveaway", "Veckans giveaway – vinn VIP", True, "\n".join([
                "🎁 **Veckans giveaway**",
                "",
                "Varje vecka lottar vi ut VIP-medlemskap. Tryck 🎉 på veckans giveaway-inlägg här för att vara med.",
                "📨 Varje vän du bjuder in till servern under veckan ger en extra lott.",
                "⏰ Dragning söndagar kl. 20. Vinnaren får en kod privat av boten och skriver den när hen ansöker "
                "till VIP-gruppen – då släpps hen in direkt.",
                "",
                "Gratis att vara med – inget köp krävs.",
            ])),
            ("välj-roller", "Reagera för att få roller", True, "\n".join(
                ["🎭 **Välj dina roller** – tryck på emojin under det här meddelandet:", ""]
                + [f"{emoji} – {role.split(' ', 1)[1]}" for emoji, role in vb.REACTION_ROLES.items()]
                + ["", "Tryck igen för att ta bort rollen. Det kan ta upp till några minuter innan den kommer."])),
        ]),
        ("🔥 FYND", [
            ("sålda-fynd", "Fynd som VIP-medlemmarna hann köpa", True, "\n".join([
                "🔥 **Sålda fynd**",
                "",
                "Här lägger boten upp fynd som redan har sålts – så att du ser hur snabbt de bästa plaggen går och "
                "vad det går att tjäna. Vill du få fynden *innan* de säljs: <#vip-telegram>.",
            ])),
        ]),
        ("💬 COMMUNITY", [
            ("snack", "Prata om allt som har med resell att göra", False, ""),
            ("prischeck", "Skriv ett plagg – boten svarar vad det kostar på Vinted", False, "\n".join([
                "💰 **Gratis prischeck**",
                "",
                "Skriv märke och modell här, t.ex. *Moncler Maya* eller *Stone Island tröja*, så svarar boten vad "
                "det kostar på Vinted just nu: median, vanligt prisintervall och vad du bör sätta för att sälja snabbt.",
                "",
                "Du har 3 gratis prischeckar per dag. Obegränsat i <#vip-telegram>.",
            ])),
            ("bjud-in", "Bjud in 5 – få VIP för halva priset", False, "\n".join([
                "📨 **Bjud in 5 vänner – få VIP för halva priset!**",
                "",
                "1. Högerklicka på servern (eller tryck på servernamnet) › **Bjud in folk** › kopiera din länk.",
                "2. Skicka länken till kompisar som gillar att köpa och sälja kläder.",
                "3. När 5 har gått med via *din* länk skickar boten en rabattkod till dig privat.",
                "",
                "Skriv vad som helst här för att se hur många du har bjudit in.",
            ])),
            ("legit-check", "Osäker på om något är äkta? Lägg upp bilder här", False, "\n".join([
                "🔍 **Legit check**",
                "",
                "Klistra in en Vinted-länk så svarar boten med en riskbedömning: säljarens omdömen, bilderna, "
                "varningsord och vad du ska be säljaren fota (3 gratis per dag, obegränsat i <#vip-telegram>).",
                "",
                "Har du köpt något? Lägg upp bilder på etiketter, tvättlapp, sömmar, dragkedja och logga, så hjälper "
                "andra till.",
            ])),
            ("mina-vinster", "Visa vad du tjänat", False, "\n".join([
                "🏆 **Mina vinster**",
                "",
                "Visa dina bästa resells: bild + vad du köpte och sålde för, t.ex. *Köpt 450, såld 1 200*.",
            ])),
            ("köp-sälj-byt", "Sälj och byt med varandra", False, "\n".join([
                "🤝 **Köp, sälj & byt**",
                "",
                "Skriv vad du säljer eller letar efter, med bild, storlek och pris. Gör affärer på egen risk – "
                "använd gärna Vinted så att ni har köparskydd.",
            ])),
            ("tips", "Tips om att köpa och sälja", False, "\n".join([
                "💡 **Tips**",
                "",
                "Dela det du lärt dig: bra märken, prissättning, bilder, frakt och säsonger.",
            ])),
        ]),
        ("💎 VIP", [
            ("köp-vip", "Köp VIP här – skriv köp så öppnas en privat tråd", False, "\n".join([
                "💳 **Köp VIP här i Discord**",
                "",
                "Skriv **köp** i den här kanalen, så öppnar boten en **privat tråd** som bara du och ägaren ser. "
                "Där står priset och hur du betalar.",
                "",
                "1. Betala och skicka en **skärmdump** på betalningen i tråden.",
                "2. När betalningen är godkänd får du en **inbjudan till Telegram-gruppen** i tråden – där kommer fynden.",
                "3. Skriv **/discord** privat till Telegram-boten och klistra in koden i <#verifiera> för rollen 💎 VIP här.",
                "",
                "🎟️ Har du en rabattkod (VIP50-…)? Skriv den i tråden innan du betalar.",
            ])),
            ("verifiera", "VIP i Telegram? Koppla ditt Discord-konto här", False, "\n".join([
                "💎 **Är du VIP i Telegram-gruppen?**",
                "",
                "1. Skriv **/discord** privat till Telegram-boten.",
                "2. Klistra in koden du får (t.ex. `DC-K7Q2MX`) här.",
                "3. Du får rollen **💎 VIP** och tillgång till <#vip-snack>.",
                "",
                "Koden tas bort direkt efter att du skickat den. Inte VIP än? Se <#vip-telegram>.",
            ])),
            ("vip-fynd", "Fynden live – samma som i Telegram-gruppen", "vip-ro", "\n".join([
                "🔥 **VIP-fynd**",
                "",
                "Här kommer fynden direkt när boten hittar dem – med pris, uppskattad vinst och kopierisk. "
                "Slå på aviseringar för kanalen (klockan uppe till höger) så missar du inget.",
            ])),
            ("vip-säljhjälp", "Klistra in en Vinted-länk – få en färdig annonstext", "vip", "\n".join([
                "📝 **Säljhjälp**",
                "",
                "Klistra in länken till plagget du köpt, så gör boten en färdig annonstext med titel, beskrivning "
                "och prisförslag. Ta egna bilder i dagsljus – kopiera inte säljarens.",
                "",
                "Prischeck och legitcheck är dessutom obegränsade för dig som är 💎 VIP.",
            ])),
            ("vip-snack", "Bara för VIP-medlemmar", "vip", "\n".join([
                "💎 **Välkommen till VIP-snacket!**",
                "",
                "Här pratar VIP-medlemmarna fynd, strategier och vad som säljer just nu.",
            ])),
        ]),
    ]


BRAND_CATEGORY = "💎 VIP · MÄRKEN"
MAX_PER_CATEGORY = 50  # Discords gräns för kanaler i en kategori


def brand_categories(brands: list[str]) -> list[tuple[str, list[tuple[str, str, str, str]]]]:
    """En VIP-kanal per märke (bara läsa) – fynden i märket, samma som märkets flik i Telegram.
    Fler än 50 märken delas upp i flera kategorier, t.ex. "💎 VIP · MÄRKEN A–L"."""
    rows = list({vb.discord_brand_channel(b): (vb.discord_brand_channel(b), f"{b}-fynden live – samma som i Telegram",
                                               "vip-ro", "") for b in brands}.values())
    chunks = [rows[i:i + MAX_PER_CATEGORY] for i in range(0, len(rows), MAX_PER_CATEGORY)]
    if len(chunks) == 1:
        return [(BRAND_CATEGORY, chunks[0])]
    return [(f"{BRAND_CATEGORY} {c[0][0][0].upper()}–{c[-1][0][0].upper()}", c) for c in chunks]


def build(token: str, guild_id: str | None, link: str, api=vb.discord_api, pause: float = 1.0,
          brands: list[str] = (), lock: bool = True) -> list[str]:
    """Skapar det som saknas. Returnerar namnen på kanalerna som skapades. brands: en VIP-kanal per märke
    (märkeskanaler för märken som inte längre bevakas tas bort)."""
    raw_api = api

    def api(*args, **kwargs):  # lugnt tempo – Discord begränsar hur snabbt kanaler får skapas
        if args[1] != "GET" and pause:
            time.sleep(pause)
        return raw_api(*args, **kwargs)

    guilds = api(token, "GET", "/users/@me/guilds") or []
    if guild_id is None:
        if len(guilds) != 1:
            raise SystemExit(f"Boten är med i {len(guilds)} servrar – sätt DISCORD_GUILD_ID till rätt server.")
        guild_id = str(guilds[0]["id"])
    roles = ensure_roles(token, guild_id, api)
    existing = api(token, "GET", f"/guilds/{guild_id}/channels") or []
    categories = {c["name"]: str(c["id"]) for c in existing if c.get("type") == 4}
    channels = {c["name"]: str(c["id"]) for c in existing if c.get("type") == 0}
    parents = {c["name"]: str(c.get("parent_id") or "") for c in existing if c.get("type") == 0}
    created: list[str] = []
    texts: list[tuple[str, str]] = []
    by_brand = brand_categories(list(brands)) if brands else []
    brand_home = {row[0]: category for category, rows in by_brand for row in rows}  # märkeskanal -> kategori
    for position, (category, rows) in enumerate(layout(link) + by_brand):
        if category not in categories:
            categories[category] = str(api(token, "POST", f"/guilds/{guild_id}/channels",
                                           {"name": category, "type": 4, "position": position})["id"])
        for name, topic, read_only, text in rows:
            if name in channels:
                if brand_home.get(name) == category and parents.get(name) != categories[category]:
                    # märket har bytt kategori (t.ex. när märkena delas upp i A–L och M–Ö)
                    api(token, "PATCH", f"/channels/{channels[name]}", {"parent_id": categories[category]})
                continue
            payload = {"name": name, "type": 0, "parent_id": categories[category], "topic": topic}
            if read_only in ("vip", "vip-ro"):  # dold för alla utom VIP-rollen (vip-ro: bara läsa)
                vip = {"id": roles[VIP_ROLE], "type": 0, "allow": str(VIEW | HISTORY | (SEND if read_only == "vip" else 0))}
                if read_only == "vip-ro":
                    vip["deny"] = str(READ_ONLY)
                payload["permission_overwrites"] = [{"id": guild_id, "type": 0, "deny": str(VIEW)}, vip]
            elif read_only:  # @everyone-rollen har samma id som servern
                payload["permission_overwrites"] = [{"id": guild_id, "type": 0, "deny": str(READ_ONLY)}]
            channels[name] = str(api(token, "POST", f"/guilds/{guild_id}/channels", payload)["id"])
            created.append(name)
            if text:
                texts.append((name, text))
    for name, text in texts:  # efter att alla kanaler finns, så att länkarna mellan dem fungerar
        for body in (text if isinstance(text, list) else [text]):  # en lista = flera meddelanden (t.ex. #guide)
            for other, cid in channels.items():
                body = body.replace(f"<#{other}>", f"<#{cid}>")
            msg = api(token, "POST", f"/channels/{channels[name]}/messages",
                      {"content": body[:2000], "flags": 4})  # 4 = utan förhandsvisning av länkar
            try:
                api(token, "PUT", f"/channels/{channels[name]}/pins/{msg['id']}")
            except vb.NotifyError:
                pass  # fästa är bara en bonus
        if name == "välj-roller":  # boten reagerar först, så att man bara behöver trycka
            for emoji in vb.REACTION_ROLES:
                try:
                    api(token, "PUT", f"/channels/{channels[name]}/messages/{msg['id']}/reactions/"
                                      f"{urllib.parse.quote(emoji)}/@me")
                except vb.NotifyError:
                    pass
    remove_old_brand_channels(token, guild_id, existing, by_brand, api)
    if not any(str(c.get("name") or "").startswith(vb.VIP_COUNT_PREFIX) for c in existing):
        # Röstkanal överst i INFO som boten döper om till "💎 VIP-medlemmar: 23" – alla ser den, ingen kan gå in.
        api(token, "POST", f"/guilds/{guild_id}/channels", {
            "name": f"{vb.VIP_COUNT_PREFIX}: –", "type": 2, "parent_id": categories["📌 INFO"], "position": 0,
            "permission_overwrites": [{"id": guild_id, "type": 0, "allow": str(VIEW), "deny": str(CONNECT)}]})
        created.append(f"{vb.VIP_COUNT_PREFIX} (räknare)")
    if "guide" in channels:
        refresh_guide(token, channels, api)
        if lock:
            lock_server(token, guild_id, channels["guide"], api)
    no_member_threads(token, guild_id, api)
    automod(token, guild_id, api)
    return created


def no_member_threads(token: str, guild_id: str, api) -> list[str]:
    """Ingen utom administratörer får skapa egna trådar – trådarna i #köp-vip och #support skapar boten,
    och där kan köparen ändå skriva. (Rollen ✅ Medlem fick Discords standardrättigheter, som tillåter trådar.)"""
    changed = []
    for role in api(token, "GET", f"/guilds/{guild_id}/roles") or []:
        perms = int(role.get("permissions") or 0)
        if role.get("managed") or perms & ADMIN or not perms & CREATE_THREADS:
            continue  # botar, administratörer och roller som redan saknar rätten
        api(token, "PATCH", f"/guilds/{guild_id}/roles/{role['id']}", {"permissions": str(perms & ~CREATE_THREADS)})
        changed.append(str(role.get("name")))
    if changed:
        print(f"Tog bort rätten att skapa trådar för: {', '.join(changed)}.")
    return changed


def refresh_guide(token: str, channels: dict[str, str], api) -> None:
    """Håller de fästa meddelandena i #guide likadana som GUIDE (t.ex. nytt pris), och ✅ under det sista."""
    channel = channels["guide"]
    pins = sorted((m for m in api(token, "GET", f"/channels/{channel}/pins") or [] if (m.get("author") or {}).get("bot")),
                  key=lambda m: int(m["id"]))
    gate = None
    for n, text in enumerate(GUIDE):
        for other, cid in channels.items():
            text = text.replace(f"<#{other}>", f"<#{cid}>")
        if n < len(pins):
            msg = pins[n]
            if (have := vb.VIP_COUNT_LINE.search(str(msg.get("content") or ""))):
                text = vb.VIP_COUNT_LINE.sub(have.group(0), text, count=1)  # behåll siffran som boten satt
            if str(msg.get("content") or "") != text[:2000]:
                api(token, "PATCH", f"/channels/{channel}/messages/{msg['id']}", {"content": text[:2000]})
        else:
            msg = api(token, "POST", f"/channels/{channel}/messages", {"content": text[:2000], "flags": 4})
            try:
                api(token, "PUT", f"/channels/{channel}/pins/{msg['id']}")
            except vb.NotifyError:
                pass
        gate = msg
    if gate and not any(r.get("me") for r in gate.get("reactions") or []):
        api(token, "PUT", f"/channels/{channel}/messages/{gate['id']}/reactions/{urllib.parse.quote(vb.GATE_EMOJI)}/@me")


def lock_server(token: str, guild_id: str, guide: str, api) -> bool:
    """Nya medlemmar ser bara #guide tills de reagerat med ✅ (då får de rollen ✅ Medlem av boten).
    Alla som redan är med får rollen först, så att ingen blir utelåst. Kräver Server Members Intent."""
    roles = api(token, "GET", f"/guilds/{guild_id}/roles") or []
    everyone = next((r for r in roles if str(r.get("id")) == str(guild_id)), None)
    if everyone is None:
        return False
    perms = int(everyone.get("permissions") or 0)
    member_role = next((r for r in roles if r.get("name") == vb.DISCORD_MEMBER_ROLE), None)
    if member_role is None:
        member_role = api(token, "POST", f"/guilds/{guild_id}/roles", {
            "name": vb.DISCORD_MEMBER_ROLE, "color": 0, "hoist": False, "mentionable": False,
            "permissions": str((perms | VIEW) & ~CREATE_THREADS)})
        print(f"Skapade rollen {vb.DISCORD_MEMBER_ROLE}.")
    role = str(member_role["id"])
    members, after = [], "0"
    try:
        while True:
            page = api(token, "GET", f"/guilds/{guild_id}/members?limit=1000&after={after}") or []
            members += page
            if len(page) < 1000:
                break
            after = str(page[-1]["user"]["id"])
        for m in members:
            user = m.get("user") or {}
            if not user.get("bot") and role not in [str(r) for r in m.get("roles") or []]:
                api(token, "PUT", f"/guilds/{guild_id}/members/{user['id']}/roles/{role}")
    except vb.NotifyError as e:
        print(f"Kunde inte ge alla medlemmar rollen {vb.DISCORD_MEMBER_ROLE} (Discord svarade {e.status}). Servern låstes "
              "inte. Slå på Server Members Intent (Developer Portal › Bot › Privileged Gateway Intents) och kör igen.")
        return False
    want = {"id": str(guild_id), "type": 0, "allow": str(VIEW | HISTORY), "deny": str(READ_ONLY)}
    channel = api(token, "GET", f"/channels/{guide}") or {}
    have = next((o for o in channel.get("permission_overwrites") or [] if str(o.get("id")) == str(guild_id)), None)
    if not have or (str(have.get("allow")), str(have.get("deny"))) != (want["allow"], want["deny"]):
        api(token, "PUT", f"/channels/{guide}/permissions/{guild_id}", {k: want[k] for k in ("type", "allow", "deny")})
    if perms & VIEW:
        api(token, "PATCH", f"/guilds/{guild_id}/roles/{guild_id}", {"permissions": str(perms & ~VIEW)})
        print(f"Servern är låst: nya medlemmar ser bara #guide tills de reagerat med {vb.GATE_EMOJI}. "
              f"De {len(members)} som redan var med fick rollen {vb.DISCORD_MEMBER_ROLE}.")
    return True


def remove_old_brand_channels(token: str, guild_id: str, existing: list[dict], by_brand: list, api) -> list[str]:
    """Tar bort märkeskanaler för märken som inte bevakas längre (bara i märkeskategorierna – där skriver
    bara boten), och märkeskategorier som blivit tomma."""
    wanted = {row[0] for _, rows in by_brand for row in rows}
    ours = {str(c["id"]) for c in existing if c.get("type") == 4 and str(c.get("name", "")).startswith(BRAND_CATEGORY)}
    removed = []
    for c in existing:
        if c.get("type") == 0 and str(c.get("parent_id") or "") in ours and c.get("name") not in wanted:
            api(token, "DELETE", f"/channels/{c['id']}")
            removed.append(str(c["name"]))
    keep = {name for name, _ in by_brand}
    for c in existing:
        if str(c["id"]) in ours and c.get("name") not in keep:
            if not any(str(o.get("parent_id") or "") == str(c["id"]) and o.get("name") in wanted for o in existing):
                api(token, "DELETE", f"/channels/{c['id']}")
    if removed:
        print(f"Tog bort {len(removed)} märkeskanaler som inte används längre: {', '.join(removed)}.")
    return removed


def ensure_roles(token: str, guild_id: str, api) -> dict[str, str]:
    """Skapar rollerna som saknas, ger dem rätt färg och lägger dem i ordning direkt under botens roll
    (boten kan bara dela ut roller som ligger under dess egen). Ägaren får 👑 Ägare."""
    all_roles = api(token, "GET", f"/guilds/{guild_id}/roles") or []
    by_name = {r.get("name"): r for r in all_roles}
    roles: dict[str, str] = {}
    for name, color, hoist, perms in ROLES:
        role = by_name.get(name)
        if role is None:
            role = api(token, "POST", f"/guilds/{guild_id}/roles",
                       {"name": name, "color": color, "hoist": hoist, "permissions": str(perms), "mentionable": False})
            print(f"Skapade rollen {name}.")
        elif role.get("color") != color or bool(role.get("hoist")) != hoist:
            api(token, "PATCH", f"/guilds/{guild_id}/roles/{role['id']}", {"color": color, "hoist": hoist})
        roles[name] = str(role["id"])
    me = api(token, "GET", "/users/@me") or {}
    member = api(token, "GET", f"/guilds/{guild_id}/members/{me.get('id')}") or {}
    all_roles = api(token, "GET", f"/guilds/{guild_id}/roles") or all_roles  # nya roller flyttar de andra uppåt
    positions = {str(r["id"]): int(r.get("position") or 0) for r in all_roles}
    mine = {str(r) for r in member.get("roles") or []}
    top_role = max(mine, key=lambda r: positions.get(r, 0), default=None)
    top = positions.get(top_role, 0) if top_role else 0
    # Nya roller får ofta samma platsnummer i Discord, så "högst upp" = ingen annan roll ligger högre.
    if top_role and all(p <= top for r, p in positions.items() if r not in mine):
        ours = [roles[name] for name, *_ in ROLES]
        others = sorted((r for r in positions if r not in mine and r not in ours and r != str(guild_id)),
                        key=lambda r: -positions[r])
        order = ours + others
        wanted = [{"id": r, "position": len(order) - n} for n, r in enumerate(order)]
        if top <= len(order) or any(positions.get(w["id"]) != w["position"] for w in wanted[:len(ours)]):
            try:  # boten överst, sedan rollerna i ordning (platsnumren görs unika)
                api(token, "PATCH", f"/guilds/{guild_id}/roles", wanted + [{"id": top_role, "position": len(order) + 1}])
                print("Ordnade rollerna under botens roll.")
            except vb.NotifyError:
                try:
                    api(token, "PATCH", f"/guilds/{guild_id}/roles", wanted)
                    print("Ordnade rollerna under botens roll.")
                except vb.NotifyError as e:
                    print(f"Kunde inte ordna rollerna (Discord svarade {e.status}).")
    else:
        print("Botens roll ligger för långt ner – dra Vinted-Bevakaren högst upp under Serverinställningar › Roller "
              "och kör Bygg Discord-servern igen.")
    try:  # ägaren får 👑 Ägare
        owner = (api(token, "GET", f"/guilds/{guild_id}") or {}).get("owner_id")
        if owner:
            api(token, "PUT", f"/guilds/{guild_id}/members/{owner}/roles/{roles['👑 Ägare']}")
    except vb.NotifyError:
        pass
    return roles


def automod(token: str, guild_id: str, api) -> list[str]:
    """AutoMod – Discords skydd mot spam och bedragare. Varje regel för sig, så att ett fel inte stoppar resten."""
    try:
        rules = api(token, "GET", f"/guilds/{guild_id}/auto-moderation/rules") or []
        existing = {r.get("name") for r in rules}
        types = {r.get("trigger_type") for r in rules}
    except vb.NotifyError as e:
        print(f"Kunde inte läsa AutoMod (Discord svarade {e.status}) – gör det under Serverinställningar › AutoMod.")
        return []
    made = []
    for name, rule in AUTOMOD:
        if name in existing or (rule["trigger_type"] in (3, 5) and rule["trigger_type"] in types):
            continue  # spam- och nämningsregler får bara finnas en av varje – Discord har ofta redan en
        payload = {"name": name, "enabled": True, **rule}
        for attempt in (payload, {**payload, "actions": [{"type": 1}]}):  # utan eget meddelande om det nekas
            try:
                api(token, "POST", f"/guilds/{guild_id}/auto-moderation/rules", attempt)
                print(f"Slog på AutoMod: {name}.")
                made.append(name)
                break
            except vb.NotifyError as e:
                reason = " ".join(e.detail.split())[:200]
        else:
            print(f"Kunde inte slå på AutoMod-regeln {name} – Discord svarade: {reason}")
    return made


def join_link(db: Path) -> str:
    """Ansökningslänken från /lank, om boten har skapat en."""
    if not db.exists():
        return ""
    store = vb.Store(db)
    try:
        return next((v for _, v in store.settings_starting_with("join:link:")), "")
    finally:
        store.db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=str(Path(__file__).with_name("vinted_bot.db")))
    args = parser.parse_args(argv)
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        print("Lägg in din Discord-bots token som hemligheten DISCORD_BOT_TOKEN först.")
        return 1
    link = os.environ.get("JOIN_LINK", "").strip() or join_link(Path(args.db))
    cfg, searches = vb.load_config(vb.HERE / "config.yaml")
    try:
        created = build(token, os.environ.get("DISCORD_GUILD_ID") or None, link, brands=vb.brand_topics(searches, cfg))
    except vb.NotifyError as e:
        hint = {401: "Fel token – kopiera en ny under Bot › Reset Token.",
                403: "Boten saknar rättigheter – bjud in den med rätten Administratör.",
                429: "Discord begränsar just nu – vänta en kvart och kör igen. Det som redan skapats ligger kvar."
                }.get(e.status, "")
        print(f"Discord svarade {e.status}. {hint}")
        if e.status == 429:  # vad Discord sa (innehåller inga hemligheter) – visar om det är en tillfällig spärr
            print("Discords svar:", " ".join(e.detail.split())[:200])
        return 1
    print(f"Klart! Skapade {len(created)} kanaler: {', '.join(created) or 'inga nya'}.")
    if not link:
        print("Ingen ansökningslänk hittades – skriv /lank till boten i Telegram och kör igen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
