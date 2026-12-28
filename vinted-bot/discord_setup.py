"""Bygger en Discord-server för resellers: kategorier, kanaler, behörigheter och färdiga texter.

Kör den när du skapat en tom server och bjudit in din Discord-bot (med rätten Administratör):

    DISCORD_BOT_TOKEN=... python discord_setup.py

I GitHub körs den med knappen Actions › Bygg Discord-servern › Run workflow. Den går att köra
igen: kanaler som redan finns lämnas som de är, men botens egna fästa inlägg uppdateras till de
senaste texterna (bara de som ändrats).
"""
from __future__ import annotations

import argparse
import json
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


MAX_EMBED, MAX_FIELD = 4096, 1024  # Discords gränser för texten i en ruta och i ett fält


def card(title: str, *text: str, fields: list[tuple] = (), color: int = vb.DISCORD_COLOR, footer: str = "") -> dict:
    """En ruta (embed). fields: (rubrik, text) – eller (rubrik, text, True) för att ligga bredvid varandra."""
    out: dict = {"title": title, "description": "\n".join(text), "color": color}
    if fields:
        out["fields"] = [{"name": f[0], "value": f[1], "inline": len(f) > 2 and bool(f[2])} for f in fields]
    if footer:
        out["footer"] = {"text": footer}
    return out


def message(*cards: dict, buttons: list[tuple[str, str]] = (), react: tuple = ()) -> dict:
    """Ett fäst inlägg: en eller flera rutor, länkknappar (text, "#kanal" eller adress) och emojis att trycka på."""
    return {"embeds": list(cards), "buttons": list(buttons), "react": list(react)}


def payload_for(msg: dict, channels: dict[str, str], guild_id: str) -> dict:
    """Inlägget som det skickas till Discord: <#kanalnamn> blir klickbara länkar och knapparna får sina adresser."""
    text = json.dumps({"content": "", "embeds": msg["embeds"]}, ensure_ascii=False)
    for name, cid in channels.items():
        text = text.replace(f"<#{name}>", f"<#{cid}>")
    out = json.loads(text)
    buttons = []
    for label, target in msg["buttons"]:
        if target.startswith("id:"):  # en riktig knapp som boten svarar på, se discord_knappar.py
            emoji, _, text = label.partition(" ")
            buttons.append({"type": 2, "style": 3, "label": text, "emoji": {"name": emoji}, "custom_id": target[3:]})
            continue
        if target.startswith("#"):
            target = f"https://discord.com/channels/{guild_id}/{channels[target[1:]]}" if target[1:] in channels else ""
        if target:
            buttons.append({"type": 2, "style": 5, "label": label, "url": target})
    out["components"] = [{"type": 1, "components": buttons[i:i + 5]} for i in range(0, len(buttons), 5)]
    out["flags"] = 0  # äldre inlägg skickades utan rutor (flagga 4) – den måste bort för att rutorna ska synas
    return out


def looks(msg: dict) -> tuple:
    """Det som syns i ett inlägg – för att bara ändra inlägg som verkligen skiljer sig."""
    s = lambda v: "\n".join(line.rstrip() for line in str(v or "").strip().splitlines())  # noqa: E731
    return (s(msg.get("content")),
            [(s(e.get("title")), s(e.get("description")), e.get("color"), s((e.get("footer") or {}).get("text")),
              [(s(f.get("name")), s(f.get("value")), bool(f.get("inline"))) for f in e.get("fields") or []])
             for e in msg.get("embeds") or []],
            [(b.get("label"), b.get("url") or b.get("custom_id")) for row in msg.get("components") or [] for b in row.get("components") or []],
            int(msg.get("flags") or 0) & 4)


def price_text(cfg: dict | None) -> str:
    """VIP-priset i korten. Under ett erbjudande står slutdagen och det vanliga priset med."""
    cfg = cfg or {}
    text = f"**{vb.vip_price(cfg)} kr**"
    if offer := vb.current_offer(cfg):
        text = f"🎄 {text} t.o.m. {vb.offer_until(offer)} (ordinarie {vb.base_price(cfg)} kr)"
    return text


def vip_card(link: str, cfg: dict | None = None) -> dict:
    return message(card(
        "💎 VIP – fynden direkt i mobilen",
        "Boten söker igenom Vinted dygnet runt och skickar underprisade märkesplagg till vår Telegram-grupp, "
        "**inom några minuter** efter att de lagts upp.",
        color=vb.DISCORD_GOLD,
        fields=[
            ("Det här får du", "\n".join([
                "• Fynd med uträknad vinst och kopierisk",
                "• Egna bevakningar på vilket märke som helst",
                "• Prischeck och legitcheck utan gräns",
                "• Färdig annonstext när du ska sälja",
                "• Egen bokföring: vinst, marginal och lager",
                "• Alla fynd live här i Discord också"])),
            ("Pris", price_text(cfg) + f", eller **{vb.reduced_price(cfg or {})} kr** med en kod från <#bjud-in>", True),
            ("Vad har sålts?", "Se <#sålda-fynd>", True),
            ("Så blir du medlem", "\n".join([
                "**Här i Discord:** gå till <#köp-vip> och tryck på **Köp VIP**",
                "**I Telegram:** " + ("tryck på **Ansök i Telegram** här under" if link else "fråga en admin om länken")])),
        ]), buttons=[("Köp VIP", "#köp-vip")] + ([("Ansök i Telegram", link)] if link else []))


def guide(topics: dict[str, dict[str, bool]] | None = None, searches: int = 0,
          cfg: dict | None = None) -> list[dict]:
    """De fyra fästa inläggen i #guide. topics: flik -> {märke: söks extra ofta}, ur config.yaml.
    Inga kanallänkar eller kanalknappar här: för den som inte tryckt på knappen längst ner än
    visar Discord dem som ”Ingen behörighet”. Kanalernas namn skrivs därför som vanlig text."""
    looking = f"{searches} sökningar på herrkläder och skor" if searches else "Herrkläder och skor"
    brands = [f"**{t}**\n" + ", ".join(n + (" ⚡" if hot else "") for n, hot in b.items()) for t, b in (topics or {}).items()]
    return [
        message(
            card("📖 VintedSnipes – guiden",
                 "👇 **Ser du bara den här kanalen?** Tryck på den gröna knappen längst ner, så öppnas resten av servern.",
                 "",
                 "**Underprisade märkesplagg från Vinted, direkt i mobilen.** En bot söker igenom Vinted dygnet runt och "
                 "skickar plagg som går att köpa billigt och sälja vidare med vinst.",
                 "",
                 vb.vip_count_text("–") + " i Telegram-gruppen.",
                 fields=[("1. Boten hittar fyndet", f"{looking}, ungefär var tionde minut. Toppmärkena söks oftare."),
                         ("2. Du får det i Telegram", "I rätt flik, med vinsten räknad efter köparskydd och frakt."),
                         ("3. Du köper och säljer vidare", "Med legitcheck, prisförslag och en färdig annonstext.")]),
            card("🔥 Moncler – 900 kr (≈ +1 100 kr)",
                 "*Exempel på hur ett fynd ser ut*", "Moncler Maya dunjacka herr L",
                 fields=[("💰 Pris", "900 kr · 953 kr inkl. köparskydd + ~49 kr frakt"),
                         ("📈 Vinst", "Säljvärde ≈ 2 100 kr → vinst ≈ 1 100 kr"),
                         ("🟢 Kopierisk", "Låg – 42 omdömen, 9 bilder")],
                 footer="🟢🟡🔴 kopierisk · ⚠️ misstänkt lågt pris · ⚡ säljs snabbt · 📉 prissänkt · ❌ sålt"),
            card("📊 Fynden säljer",
                 "Två veckor i december 2026:",
                 fields=[("Fynd per dygn", "ca 110", True), ("Sålda", "44 %", True),
                         ("Hälften av dem sålda inom", "ca 70 min", True)],
                 footer="Hur fort plaggen såldes på Vinted efter att boten hittat dem. Ingen garanti för framtiden.")),
        message(
            card("📱 Telegram-gruppen",
                 "Fynden kommer i flikar efter plagg, och varje märke har en egen flik utan ljud.",
                 fields=[("⭐ Dagens bästa", "Dygnets fem bästa kl. 20, veckorapport på söndagar", True),
                         ("💰 Prischeck", "Skriv ett plagg och få vad det kostar", True),
                         ("📊 Statistik", "Vilka märken som säljs snabbast", True),
                         ("📈 Resell Guide", "Köpa rätt, fota och sälja snabbt", True),
                         ("🏆 Vinster", "Medlemmarnas vinster och topplistan", True)]),
            card("🤖 Boten gör jobbet åt dig",
                 "Allt sköts med knappar i den privata chatten med boten. Du behöver inte kunna några kommandon.",
                 fields=[("🔔 Bevaka", "Ditt märke, din storlek, ditt maxpris. Fynden skickas privat till dig."),
                         ("👀 Följ en annons", "Besked när priset sänks eller plagget säljs."),
                         ("🔍 Legitcheck", "Riskbedömning av vilken annons som helst."),
                         ("📝 Säljtext", "Färdig annonstext med prisförslag under varje fynd.")]),
            *([card("🏷️ Märkena", "\n\n".join(brands)[:MAX_EMBED], footer="⚡ = söks extra ofta")] if brands else [])),
        message(
            card("💬 Gratis för alla",
                 fields=[("Prischeck", "**#prischeck**, 3 per dag", True), ("Legitcheck", "**#legit-check**, 3 per dag", True),
                         ("Sålda fynd", "**#sålda-fynd**", True)]),
            card(f"💎 VIP – {vb.vip_price(cfg or {})} kr",
                 *([f"{price_text(cfg)}."] if vb.current_offer(cfg or {}) else []),
                 f"Med en rabattkod från **#bjud-in** betalar du **{vb.reduced_price(cfg or {})} kr**. Du betalar med Swish.",
                 color=vb.DISCORD_GOLD,
                 fields=[("Du får", "\n".join([
                             "• Telegram-gruppen med allt ovan",
                             "• Alla fynd live i **#vip-fynd** och en kanal per märke",
                             "• Prischeck och legitcheck utan gräns",
                             "• Egen bokföring i Telegram: vinst, marginal och lager",
                             "• Annonstext i **#vip-säljhjälp** och marknadsrapport varje måndag"])),
                         ("Köp här i Discord", "Tryck på knappen **Köp VIP** i **#köp-vip**. Du får en privat tråd med pris och betalning, och "
                                               "inbjudan till Telegram-gruppen när betalningen är godkänd."),
                         ("Köp via Telegram", "Ansökningslänken finns i **#vip-telegram**. Har du en rabattkod (VIP50-…) "
                                              "skriver du den först."),
                         ("Halva priset", "Bjud in 5 vänner som går med här. Se **#bjud-in**.")]),
            card("🎫 Hjälp och bra att veta",
                 "Problem eller frågor? Tryck på **Skapa ticket** i **#support**, så får du en privat ticket.",
                 "",
                 "• Gör en legitcheck och be om bilder på etiketterna innan du köper.",
                 "• Betala alltid med **Köp nu** på Vinted, aldrig med Swish eller länkar i chatten.",
                 "• Tryck på 🙋 **Jag tar den** innan du köper, så att inte två köper samma plagg.",
                 "• Vinted rapporterar den som säljer minst 30 saker eller för minst 2 000 euro per år till Skatteverket.",
                 footer="VintedSnipes är fristående och inte kopplat till Vinted. Vinsterna är uppskattningar, inga löften.")),
        message(
            card(f"✅ {vb.GATE_MARK}",
                 "Tryck på knappen här under, så öppnas resten av servern direkt.",
                 footer="Händer inget? Vänta en minut, så öppnas den ändå."),
            buttons=[(f"{vb.GATE_EMOJI} Jag har läst guiden", f"id:{vb.GATE_BUTTON}")]),
    ]


def layout(link: str, pinned: list[dict] | None = None, cfg: dict | None = None) -> list[tuple[str, list[tuple[str, str, bool, object]]]]:
    """[(kategori, [(kanal, ämnesrad, bara läsa, inlägg som fästs: ett, en lista eller "")])]."""
    return [
        ("📌 INFO", [
            ("guide", "Vad VintedSnipes är och vad vi erbjuder", True, pinned or guide(cfg=cfg)),
            ("välkommen", "Börja här", True, message(
                card("👋 Välkommen till VintedSnipes",
                     "Här hjälper vi varandra att köpa billigt och sälja med vinst på Vinted, Tradera och Sellpy.",
                     fields=[("📜 Läs först", "<#regler>", True), ("🎭 Välj roller", "<#välj-roller>", True),
                             ("💬 Säg hej", "<#snack>", True), ("🔥 Vad har sålts?", "<#sålda-fynd>", True),
                             ("💰 Gratis prischeck", "<#prischeck>", True), ("🎫 Behöver du hjälp?", "<#support>", True)]),
                buttons=[("Se VIP", "#vip-telegram"), ("Prischeck", "#prischeck"), ("Snacka", "#snack")])),
            ("regler", "Läs innan du skriver", True, message(
                card("📜 Regler",
                     "**1.** Var schysst. Inga påhopp, ingen spam.",
                     "**2.** Inga kopior, varken att sälja eller tipsa om.",
                     "**3.** Betala alltid via Vinted eller plattformen du köper på, aldrig Swish till okända.",
                     "**4.** Ingen reklam för andra grupper eller servrar utan lov.",
                     "**5.** Du handlar på egen risk. Kolla äktheten innan du köper.",
                     footer="Bryter du mot reglerna kan du bli utkastad."))),
            ("vip-telegram", "Fynden direkt i mobilen", True, vip_card(link, cfg)),
            ("support", "Behöver du hjälp? Skriv här så öppnas en privat ticket", False, message(
                card("🎫 Support",
                     "**Tryck på knappen här under**, eller skriv din fråga i kanalen.",
                     "",
                     "Du får en **privat tråd (ticket)** som bara du och ägaren ser. Svaret kommer i tråden.",
                     fields=[("Vill du köpa VIP?", "Gå till <#köp-vip> i stället.")]),
                buttons=[(f"{vb.TICKET_EMOJI} Skapa ticket", f"id:{vb.TICKET_BUTTON}"), ("Köp VIP", "#köp-vip")])),
            ("partnerskap", "Samarbeta med oss på TikTok", "knapp", message(
                card("🤝 Partnerskap",
                     f"Har du **över {vb.PARTNER_FOLLOWERS} följare på TikTok** och vill samarbeta med VintedSnipes?",
                     "",
                     "**1.** Tryck på knappen här under.",
                     "**2.** Fyll i ditt TikTok-namn och hur många följare du har.",
                     "**3.** Du får en **privat tråd** med ägaren, där ni pratar om upplägget.",
                     color=vb.DISCORD_GOLD),
                buttons=[("🤝 Kontakta ägaren", f"id:{vb.PARTNER_BUTTON}")])),
            ("välj-roller", "Reagera för att få roller", True, message(
                card("🎭 Välj dina roller",
                     "Tryck på emojin under det här inlägget. Tryck igen för att ta bort rollen.",
                     "",
                     *[f"{emoji}  {role.split(' ', 1)[1]}" for emoji, role in vb.REACTION_ROLES.items()],
                     footer="Det kan ta några minuter innan rollen kommer."),
                react=tuple(vb.REACTION_ROLES))),
        ]),
        ("🔥 FYND", [
            ("sålda-fynd", "Fynd som VIP-medlemmarna hann köpa", True, message(
                card("🔥 Sålda fynd",
                     "Fynd som redan har sålts, så att du ser hur snabbt de bästa plaggen går och vad det går att tjäna.",
                     "",
                     "Vill du få dem **innan** de säljs? Då är det <#vip-telegram> som gäller."),
                buttons=[("Se VIP", "#vip-telegram")])),
        ]),
        ("💬 COMMUNITY", [
            ("snack", "Prata om allt som har med resell att göra", False, ""),
            *([("giveaway", "Vinn VIP", True, "")] if (cfg or {}).get("tiktok_giveaway") else []),
            ("prischeck", "Skriv ett plagg – boten svarar vad det kostar på Vinted", False, message(
                card("💰 Gratis prischeck",
                     "Skriv märke och modell här, t.ex. `Moncler Maya` eller `Stone Island tröja`.",
                     fields=[("Du får", "Medianpris, vanligt prisintervall och vad du bör sätta för att sälja snabbt."),
                             ("Gratis", "3 per dag", True), ("💎 VIP", "Utan gräns", True)]))),
            ("bjud-in", "Bjud in 5 – få VIP för halva priset", False, message(
                card("📨 Bjud in 5 vänner – VIP för halva priset",
                     "**1.** Tryck på knappen här under och kopiera din egen länk.",
                     "**2.** Skicka den till kompisar som gillar att köpa och sälja kläder.",
                     "**3.** När 5 har gått med via *din* länk skickar boten en rabattkod till dig privat.",
                     color=vb.DISCORD_GOLD,
                     footer="Knappen visar också hur många du har bjudit in. Bara du ser svaret."),
                buttons=[("🔗 Hämta min länk", f"id:{vb.INVITE_BUTTON}")])),
            ("legit-check", "Osäker på om något är äkta? Lägg upp bilder här", False, message(
                card("🔍 Legitcheck",
                     "**Klistra in en Vinted-länk**, så svarar boten med en riskbedömning.",
                     fields=[("Boten kollar", "Säljarens omdömen, bilderna, varningsord och vad du ska be säljaren fota."),
                             ("Har du köpt något?", "Lägg upp bilder på etiketter, tvättlapp, sömmar, dragkedja och logga, "
                                                    "så hjälper andra till."),
                             ("Gratis", "3 per dag", True), ("💎 VIP", "Utan gräns", True)]))),
            ("mina-vinster", "Visa vad du tjänat", False, message(
                card("🏆 Mina vinster",
                     "Visa dina bästa resells: en bild, och vad du köpte och sålde för.",
                     "",
                     "T.ex. *Köpt 450, såld 1 200*", color=vb.DISCORD_GOLD))),
            ("köp-sälj-byt", "Sälj och byt med varandra", False, message(
                card("🤝 Köp, sälj och byt",
                     "Skriv vad du säljer eller letar efter, med bild, storlek och pris.",
                     footer="Gör affärer på egen risk. Använd gärna Vinted, så att ni har köparskydd."))),
            ("tips", "Tips om att köpa och sälja", False, message(
                card("💡 Tips", "Dela det du lärt dig: bra märken, prissättning, bilder, frakt och säsonger."))),
        ]),
        ("💎 VIP", [
            ("köp-vip", "Köp VIP här – skriv köp så öppnas en privat tråd", False, message(
                card("💳 Köp VIP",
                     "**Tryck på knappen här under**, eller skriv `köp` i kanalen.",
                     "",
                     "Du får en **privat tråd** som bara du och ägaren ser, med pris och hur du betalar.",
                     color=vb.DISCORD_GOLD,
                     fields=[("1. Betala", "Skicka en skärmdump på betalningen i tråden."),
                             ("2. Gå med", "När betalningen är godkänd får du inbjudan till Telegram-gruppen i tråden."),
                             ("3. Få rollen 💎 VIP här", "Skriv `/discord` till Telegram-boten (eller tryck på **⚙️ Mer** › "
                                                         "**💎 Koppla Discord**) och klistra in koden i <#verifiera>.")],
                     footer="🎟️ Har du en rabattkod (VIP50-…)? Skriv den i tråden innan du betalar."),
                buttons=[(f"{vb.BUY_EMOJI} Köp VIP", f"id:{vb.BUY_BUTTON}")])),
            ("verifiera", "VIP i Telegram? Koppla ditt Discord-konto här", False, message(
                card("💎 Koppla ditt VIP",
                     "**1.** Öppna den privata chatten med Telegram-boten och skriv `/discord` (eller tryck på **⚙️ Mer** › "
                     "**💎 Koppla Discord**).",
                     "**2.** Klistra in koden du får här, t.ex. `DC-K7Q2MX`.",
                     "**3.** Du får rollen **💎 VIP** och ser VIP-kanalerna.",
                     color=vb.DISCORD_GOLD, footer="Koden tas bort direkt efter att du skickat den."),
                buttons=[("Inte VIP än?", "#vip-telegram")])),
            ("vip-fynd", "Fynden live – samma som i Telegram-gruppen", "vip-ro", message(
                card("🔥 VIP-fynd",
                     "Fynden direkt när boten hittar dem, med pris, uppskattad vinst och kopierisk.",
                     color=vb.DISCORD_GOLD, footer="Slå på aviseringar för kanalen, så missar du inget."))),
            ("vip-säljhjälp", "Klistra in en Vinted-länk – få en färdig annonstext", "vip", message(
                card("📝 Säljhjälp",
                     "**Klistra in länken till plagget du köpt**, så får du en färdig annonstext med titel, beskrivning "
                     "och prisförslag.",
                     color=vb.DISCORD_GOLD, footer="Ta egna bilder i dagsljus. Kopiera inte säljarens."))),
            ("vip-snack", "Bara för VIP-medlemmar", "vip", message(
                card("💎 VIP-snack", "Här pratar VIP-medlemmarna fynd, strategier och vad som säljer just nu.",
                     color=vb.DISCORD_GOLD))),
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
          brands: list[str] = (), lock: bool = True, pinned: list[dict] | None = None,
          cfg: dict | None = None) -> list[str]:
    """Skapar det som saknas. Returnerar namnen på kanalerna som skapades. brands: en VIP-kanal per märke
    (märkeskanaler för märken som inte längre bevakas tas bort). pinned: inläggen i #guide, se guide()."""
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
    texts: list[tuple[str, list[dict]]] = []
    by_brand = brand_categories(list(brands)) if brands else []
    brand_home = {row[0]: category for category, rows in by_brand for row in rows}  # märkeskanal -> kategori
    for position, (category, rows) in enumerate(layout(link, pinned, cfg) + by_brand):
        if category not in categories:
            categories[category] = str(api(token, "POST", f"/guilds/{guild_id}/channels",
                                           {"name": category, "type": 4, "position": position})["id"])
        for name, topic, read_only, text in rows:
            if text:
                texts.append((name, text if isinstance(text, list) else [text]))  # en lista = flera inlägg (#guide)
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
            elif read_only == "knapp":  # bara knappen, men man kan skriva i den privata tråden som boten öppnar
                payload["permission_overwrites"] = [{"id": guild_id, "type": 0, "deny": str(SEND | CREATE_THREADS)}]
            elif read_only:  # @everyone-rollen har samma id som servern
                payload["permission_overwrites"] = [{"id": guild_id, "type": 0, "deny": str(READ_ONLY)}]
            channels[name] = str(api(token, "POST", f"/guilds/{guild_id}/channels", payload)["id"])
            created.append(name)
    me = str((api(token, "GET", "/users/@me") or {}).get("id") or "")
    updated = [name for name, posts in texts  # efter att alla kanaler finns, så att länkarna mellan dem fungerar
               if refresh_posts(token, guild_id, name, posts, channels, me, api) and name not in created]
    if updated:
        print(f"Uppdaterade de fästa inläggen i {len(updated)} kanaler: {', '.join(updated)}.")
    remove_old_brand_channels(token, guild_id, existing, by_brand, api)
    if not any(str(c.get("name") or "").startswith(vb.VIP_COUNT_PREFIX) for c in existing):
        # Röstkanal överst i INFO som boten döper om till "💎 VIP-medlemmar: 23" – alla ser den, ingen kan gå in.
        api(token, "POST", f"/guilds/{guild_id}/channels", {
            "name": f"{vb.VIP_COUNT_PREFIX}: –", "type": 2, "parent_id": categories["📌 INFO"], "position": 0,
            "permission_overwrites": [{"id": guild_id, "type": 0, "allow": str(VIEW), "deny": str(CONNECT)}]})
        created.append(f"{vb.VIP_COUNT_PREFIX} (räknare)")
    if "guide" in channels and lock:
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


def refresh_posts(token: str, guild_id: str, name: str, posts: list[dict], channels: dict[str, str], me: str, api) -> bool:
    """Håller botens fästa inlägg i en kanal likadana som texterna här: ändrar det som skiljer sig, skriver och fäster
    det som saknas och ser till att emojin att trycka på finns. Andras fästa inlägg rörs aldrig."""
    channel, changed = channels[name], False
    ours = [m for m in api(token, "GET", f"/channels/{channel}/pins") or []
            if (m.get("author") or {}).get("bot") and (not me or str(m["author"].get("id") or me) == me)]
    ours.sort(key=lambda m: int(m["id"]))  # äldst först: det fasta inlägget skrevs när kanalen skapades
    for n, post in enumerate(posts):
        payload = payload_for(post, channels, guild_id)
        msg = ours[n] if n < len(ours) else None
        if msg:
            if (have := vb.VIP_COUNT_LINE.search(vb.discord_text(msg))):  # behåll siffran som boten satt
                for e in payload["embeds"]:
                    e["description"] = vb.VIP_COUNT_LINE.sub(have.group(0), e["description"], count=1)
            if looks(msg) != looks(payload):
                api(token, "PATCH", f"/channels/{channel}/messages/{msg['id']}", payload)
                changed = True
        else:
            msg = api(token, "POST", f"/channels/{channel}/messages", payload)
            changed = True
            try:
                api(token, "PUT", f"/channels/{channel}/pins/{msg['id']}")
            except vb.NotifyError:
                pass  # fästa är bara en bonus
        if post["react"] or any(t.startswith("id:") for _, t in post["buttons"]):
            # boten reagerar först, så att man bara behöver trycka. Har emojin blivit en knapp tas alla tryck på den bort.
            full = api(token, "GET", f"/channels/{channel}/messages/{msg['id']}") or {}  # fästa-listan saknar reaktioner
            mine = {(r.get("emoji") or {}).get("name") for r in full.get("reactions") or [] if r.get("me")}
            for emoji in mine - set(post["react"]):
                api(token, "DELETE", f"/channels/{channel}/messages/{msg['id']}/reactions/{urllib.parse.quote(emoji)}")  # allas
                changed = True
            for emoji in post["react"]:
                if emoji not in mine:
                    try:
                        api(token, "PUT", f"/channels/{channel}/messages/{msg['id']}/reactions/{urllib.parse.quote(emoji)}/@me")
                    except vb.NotifyError:
                        pass
    return changed


def lock_server(token: str, guild_id: str, guide: str, api) -> bool:
    """Nya medlemmar ser bara #guide tills de tryckt på knappen under guiden (då får de rollen ✅ Medlem av boten).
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
        print(f"Servern är låst: nya medlemmar ser bara #guide tills de tryckt på knappen under guiden. "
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
        created = build(token, os.environ.get("DISCORD_GUILD_ID") or None, link, brands=vb.brand_topics(searches, cfg),
                        pinned=guide(vb.brands_by_topic(searches, cfg), len(searches), cfg), cfg=cfg)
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
