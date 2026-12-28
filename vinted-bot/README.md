# Vinted-bevakaren

En bot som bevakar Vinted och skickar en notis till mobilen när ett
märkesplagg dyker upp så billigt att det går att sälja vidare med vinst.

Färdiga sökningar finns för:

- **Herrjeans:** Nudie Jeans (även selvage), Replay, Dondup, Diesel, Jacob Cohën och
  Tramarossa, plus bootcut-, flare-, vintage- och Y2K-sökningar (Levi's, Diesel Zatiny, True
  Religion, Evisu, Rock Revival …) och selvedge-jeans (Levi's, Naked & Famous och japanska
  märken som Momotaro, Samurai och Iron Heart)
- **Fältjackor:** hela kategorin *Militär- och bruksjackor* (Stone Island,
  C.P. Company, Ralph Lauren, Acne Studios, Barbour, Fjällräven), Barbour och
  "field jacket"/M65
- **Dunjackor:** Moncler, Canada Goose, Arc'teryx, Parajumpers, Patagonia, Colmar och
  Moose Knuckles
- **Jackor och rockar:** Barbour (quiltade och vaxjackor), Stone Island, C.P. Company,
  Burberry, Arc'teryx, Herno, Ralph Lauren, Woolrich, Patagonia, J.Lindeberg, Hollister,
  Maison Margiela och vintage fårskinnsjackor
- **Tröjor, hoodies och skjortor:** Moncler, Acne Studios, C.P. Company, Ami Paris,
  Stone Island, Burberry, Ralph Lauren (även quarter-zip och kabelstickat), J.Lindeberg,
  Abercrombie & Fitch, Hollister, Stüssy, Patagonia (fleece), Maison Margiela och Superdry
- **Skor:** Nike Shox, Valentino, Lanvin och Maison Margiela

För varje annons räknar boten ut en ungefärlig vinst:

```
säljvärde = resale × skickfaktor + plus för nyckelord (t.ex. "selvage", "Zatiny")
kostnad   = pris inkl. Vinteds köparskydd + frakt
vinst     = säljvärde − kostnad
```

Du får en notis när vinsten är minst `min_profit` för sökningen. Så här ser en
notis ut:

```
🔥 Nudie Jeans – 120 kr (≈ +298 kr)
   Nudie Grim Tim selvage W32
   💰 120 kr · 134 kr inkl. köparskydd + ~49 kr frakt
   📈 Säljvärde ≈ 480 kr → vinst ≈ 298 kr (163%)
   📏 48 | W32 · Mycket bra
   🟢 Säljare & annons: låg risk – 42 omdömen (4,9/5), 9 bilder
   ✨ selvage (+100)
   🔎 Nudie Jeans
   🏷 #Nudie #Jeans
```

Varje notis får också hashtaggar för märke och kategori, till exempel
`#Dondup #Jeans` eller `#Moncler #Dunjacka`. Trycker du på en hashtagg i
Telegram ser du alla notiser med samma tagg, så att du kan bläddra märke för
märke. Kategorierna ställs in med `tags` i `config.yaml`.

Märken som ofta kopieras (Moncler, Canada Goose, Stone Island, Maison Margiela …) får
**⚠️ Misstänkt lågt pris** när priset är under `suspicious_below`. Kontrollera
äktheten innan du köper. Tryck på **🔍 Legitcheck** under ett fynd för att få
en riskbedömning och en checklista för märket (se
[Legitcheck](#legitcheck-är-plagget-äkta)).

---

## Snabbstart

Du behöver Python 3.10 eller senare.

```bash
cd vinted-bot
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env             # Windows: copy .env.example .env
# fyll i en notiskanal i .env (se nedan)

python vinted_bot.py --test-notis   # kolla att notiserna kommer fram
python vinted_bot.py --dry-run      # visa vad som skulle bli notis just nu
python vinted_bot.py                # starta bevakningen
```

Första gången en sökning körs sparas de annonser som redan ligger ute, utan
notis. Efter det får du bara notiser om **nya** annonser och om **prissänkningar**
som gör en annons lönsam. Vill du ha notiser även för de befintliga annonserna
sätter du `notify_on_first_run: true`.

Varje sökning bedömer annonserna med sina egna priser. En Arc'teryx-dunjacka
syns till exempel både i *Arc'teryx jackor* och *Arc'teryx dun*, och blir
notis om någon av dem tycker att den är lönsam. Samma annons skickas ändå bara
en gång.

### Kommandon

| Kommando | Vad det gör |
|---|---|
| `python vinted_bot.py` | Bevakar i en loop, ett varv var fjärde minut |
| `--dry-run` | Ett varv där allt som matchar skrivs ut. Inget skickas och inget sparas |
| `--kalibrera` | Visar median och kvartiler för annonspriserna per märke |
| `--telegram` | Kopplar Telegram: kontrollerar token, hittar ditt chat-id och sparar båda i `.env` |
| `--test-notis` | Skickar en testnotis till alla kanaler du har ställt in |
| `--once` | Kör ett varv och avslutar (bra för cron) |
| `--bara TEXT` | Kör bara sökningar vars namn innehåller TEXT, t.ex. `--bara moncler` |
| `-v` | Visar varför varje annons sorterades bort |
| `--paus MIN MAX` | Sekunder att vänta mellan anropen till Vinted, t.ex. `--paus 0.5 1.5` (standard 3–7) |
| `--max-tid SEK` | Börjar inga nya sökningar efter SEK sekunder. Nästa körning fortsätter där den slutade |
| `-c FIL` | Använder en annan konfigurationsfil |

---

## Notiser

Ställ in en eller flera kanaler i `.env`. Det går också i `config.yaml`, men
`.env` hålls utanför git så att dina nycklar inte hamnar på GitHub.

### Telegram (rekommenderas)

1. Öppna Telegram och skriv till **@BotFather**: `/newbot`. Välj ett namn och
   ett användarnamn som slutar på `bot`. Kopiera **token** du får. Den ser ut
   ungefär så här: `123456789:AAHk3vZx9QeR7tYuIoPaSdFgHjKlZxCvBn0`.
2. Sök upp din nya bot i Telegram, tryck **Starta** och skriv ett meddelande,
   till exempel *hej*.
3. Kör:
   ```bash
   python vinted_bot.py --telegram
   ```
   Klistra in token när du blir tillfrågad. Kommandot kontrollerar token,
   hittar ditt chat-id, sparar båda i `.env` och skickar ett testmeddelande.

Notiserna kommer med bild och en knapp, **Öppna på Vinted**.

Dela aldrig din token, till exempel i en chatt eller på GitHub. Den som har
den kan styra din bot. Har den läckt skickar du `/revoke` till @BotFather och
får en ny.

#### Skicka fynden till en grupp

Vill du dela fynden med kompisar, eller hålla dem skilda från din privata
chatt, kan boten posta i en grupp:

1. Välj **Ny grupp** i Telegram. Lägg till din bot genom att söka på dess
   användarnamn (`@…bot`), plus de vänner du vill ha med, och skapa gruppen.
2. Klart. Nästa gång boten kör, inom en halvtimme i molnet, märker den att den
   har lagts till. Den skickar då *"Vinted-bevakaren är kopplad hit!"* i
   gruppen, och efter det kommer alla fynd dit.

Skriv `/start` till boten i er privata chatt för att få fynden dit igen. Tas
boten bort ur gruppen går fynden tillbaka till din privata chatt. Görs gruppen
om till en supergrupp följer boten med automatiskt.

Bara du, som först skrev till boten, kan flytta fynden. Andra som trycker
*Starta* på boten, skriver `/start` i gruppen eller lägger till den i sina egna
grupper påverkar ingenting.

**Måste boten vara admin?**

- I en vanlig grupp där alla medlemmar får skriva räcker det att boten är
  vanlig medlem. Det är också bäst: då får den bara kommandon och händelser
  som "tillagd" och "borttagen", inte allt ni skriver.
- I en **kanal**, eller i en grupp där medlemmar inte får skriva, måste boten
  vara **administratör** med rätten att skicka (publicera) meddelanden. Tryck
  på gruppens namn, sedan pennan, sedan *Administratörer* och *Lägg till
  administratör*.
- Får boten inte skriva i gruppen skickar den fynden till din privata chatt i
  stället, tillsammans med ett meddelande om vad som behöver ändras. Inga fynd
  försvinner. Det som inte går att skicka alls sparas och skickas vid nästa
  körning, i upp till ett dygn.

Bytet sker bara när `TELEGRAM_CHAT_ID` inte är satt; ett angivet chat-id gäller
alltid. Telegram sparar händelserna i ett dygn, så boten måste hinna köra inom
den tiden.

<details>
<summary>Hitta chat-id för hand i stället</summary>

Öppna länken nedan i webbläsaren, med din token direkt efter `bot`. Ta bort
`<` och `>` och lägg inga mellanslag:

```
https://api.telegram.org/bot123456789:AAHk3vZx9QeR7tYuIoPaSdFgHjKlZxCvBn0/getUpdates
```

| Svar | Betyder |
|---|---|
| `"chat":{"id":987654321,…` | Talet är ditt chat-id |
| `{"ok":true,"result":[]}` | Token är rätt men boten har inte fått något meddelande än. Skriv till den och ladda om sidan |
| `404 Not Found` | Länken är fel: `<` `>` är kvar, det finns ett mellanslag eller `bot` saknas före token |
| `401 Unauthorized` | Token är felkopierad. Hämta den igen hos @BotFather (`/mybots` → din bot → *API Token*) |

Lägg sedan in båda i `.env`:

```
TELEGRAM_BOT_TOKEN=123456789:AAHk3vZx9QeR7tYuIoPaSdFgHjKlZxCvBn0
TELEGRAM_CHAT_ID=987654321
```

</details>

#### Legitcheck: är plagget äkta?

I fynd-chatten (gruppen) och i din privata chatt med boten kan ni be om en
riskbedömning av en annons:

- Tryck på **🔍 Legitcheck** under ett fynd, eller
- skriv `/legit` och klistra in länken till en Vinted-annons, eller
- svara på ett fynd med `/legit`.

Svaret kommer inom några sekunder:

```
🔍 Legitcheck: Moncler – 1 422 kr
   Risk för kopia: 🔴 Hög
   ⚠️ Varningssignaler
   • Priset (1 422 kr) är under gränsen där kopior är vanliga för Moncler (1 500 kr)
   • Säljaren har inga omdömen
   ✅ Talar för
   • 15 bilder
   📋 Be säljaren om bilder och kolla (Moncler)
   • …
```

Boten väger ihop:

- **Priset** jämfört med vad märket brukar säljas för i samma kategori.
  Jämförelsen gäller bara märken som finns i `config.yaml`.
- **Säljarens omdömen och betyg.**
- **Ord i annonsen** som "replica", "1:1" eller "vet ej om äkta". Ett kvitto
  eller en QR-kod som säljaren nämner räknas som något som talar för.
- **Antal bilder.**

Sedan visar den vad du ska be säljaren fotografera för just det märket, och
länkar till märkets egen äkthetskontroll om det finns en. Märkenas
checklistor står i `legit_tips.yaml` och går att ändra.

**Boten kan inte se på bilderna om ett plagg är äkta.** Det är en
riskbedömning, inte en garanti. Erbjuder Vinted äkthetskontroll för annonsen
står det i svaret. Bara fynd-chatten och privata chattar med medlemmar i gruppen får svar.

- **Är boten inte admin i gruppen** får den bara kommandon som riktas till
  den. Skriv då `/legit@dinbot` (bottens användarnamn), eller gör boten till
  admin.
- **I molnet** svarar boten nästan hela tiden. Det finns en paus på ungefär en
  minut var tionde minut, när en körning byts mot nästa. Kommer svaret inte
  direkt, kommer det efter pausen.
- **På en egen dator** svarar boten så länge `python vinted_bot.py` kör. Kör
  den inte på en egen dator samtidigt som i molnet med samma bot – då tar de
  Telegram-meddelandena från varandra.
- **En enstaka annons utan Telegram:**
  `python vinted_bot.py --legit https://www.vinted.se/items/…`

#### Ämnen, "Jag tar den", sålda fynd och dagens bästa

**Ämnen (en flik per kategori).** Fynden kan sorteras i ämnen som
*Dunjackor*, *Jackor*, *Jeans*, *Tröjor & skjortor* och *Skor*:

1. Tryck på gruppens namn, sedan pennan (*Redigera*), och slå på **Ämnen**.
2. Gör boten till administratör med rätten **Hantera ämnen** (*Administratörer*
   → *Lägg till administratör* → din bot).

Boten skapar ämnena själv vid nästa körning. Vilka sökningar som hamnar i
vilket ämne styrs av `topics` i `config.yaml` (sökningarnas taggar). Utan
Ämnen, eller utan rätten, kommer fynden i gruppen som vanligt. `/legit` som
skrivs i ett ämne besvaras i samma ämne.

**Märkesflikar.** Med `brand_topics: true` får varje märke också en egen flik
(*Moncler*, *Stone Island* …). Varje fynd kommer både i plaggets flik och i
märkets, i märkets utan ljud, så att ingen får två notiser för samma fynd. Den
som vill ha ljud för ett visst märke skriver `/bevaka Moncler` privat till boten.
*🙋 Jag tar den* och *❌ SÅLD* visas i båda flikarna. Boten skapar högst tio nya
flikar per körning, så det tar några körningar innan alla finns. Ett märke som
tas bort ur `config.yaml` får sin flik borttagen. Sällsynta märken kan dela flik med
`brand_groups` – de japanska selvedge-märkena ligger till exempel i fliken *Selvedge-denim*.

**👋 Välkommen och 📖 Start här.** Boten skapar två låsta flikar: en kort
välkomsttext och en guide till gruppens funktioner, kommandon och märken. Texterna
fästs och uppdateras av sig själva när märkena i `config.yaml` ändras.
`info_topics: false` stänger av dem.

**💬 Snack.** En öppen flik där alla kan skriva (`chat_topic` i `config.yaml`).

**💰 Prischeck.** En öppen flik där man bara skriver plagget, t.ex. *Moncler Maya*, och
får vad det kostar på Vinted just nu: median, vanligt prisintervall och ett pris för att
sälja snabbt (samma som `/pris`). Svar till andra medlemmar i fliken lämnas ifred
(`price_topic`).

**📈 Resell Guide.** En låst flik med hur man bevakar vilka plagg som helst privat och
hur man resellar bäst: köpa rätt, sälja bra, säsonger, vad man ska undvika och kort om
skatt (`resell_topic`).

**🏆 Vinster.** En öppen flik där medlemmarna visar sina vinster med skärmdumpar. När
någon rapporterar en vinst med `/sald` skriver boten också en rad här, t.ex. *Kalle sålde
Moncler Maya för 1 200 kr – +750 kr i vinst!* (`wins_topic`).

**💰 /pris, 📝 Säljtext och 🏆 topplistan.**

- `/pris Moncler Maya` visar vad liknande plagg kostar på Vinted just nu: median,
  prisspann och ett förslag på pris för att sälja snabbt.
- Knappen *📝 Säljtext* under ett fynd skickar en färdig annonstext med prisförslag
  privat till den som trycker.
- `/sald 1200` som svar på ett fynd (eller `/sald 1200 400`: såld för, köpt för) räknar
  ut vinsten. `/topplista` visar månadens vinsttopplista, och den 1:a varje månad
  skickas förra månadens topplista.
- I fynden står hur ofta liknande fynd har sålts, t.ex. *⚡ Går fort: 63 % av liknande fynd
  såldes inom ett dygn, ofta inom 35 min*.

**📒 Bokföring.** Knappen *📒 Bokföring* (eller `/bokforing`) i den privata chatten: varje medlem skriver
in köp, försäljningar och utgifter och ser vinst, marginal (vinst / sålt för), avkastning (vinst / köpt för),
snittid till såld och vad som ligger i lager – per månad, år och totalt. Fynd man tryckt *🙋 Jag tar den* på
bokförs med ett tryck, `/sald` hamnar där automatiskt, och allt kan laddas ner som en Excel-fil. Ingen annan
medlem ser siffrorna; ett plagg kommer på topplistan bara med `/sald` eller knappen *🏆 Visa på topplistan*.
Koden finns i `bokforing.py`.

**👀 /följ.** `/följ` + länk till en Vinted-annons (eller som svar på ett fynd) ger ett
privat meddelande när priset sänks eller när annonsen blir såld. `/följer` visar
annonserna och `/avfölj 2` eller `/avfölj alla` slutar följa. Varje annons kollas ungefär
var halvtimme.

**🎯 Självjustering.** En gång per dygn höjer boten vinstgränsen för sökningar vars fynd
sällan säljs inom ett dygn, och sänker den lite där allt säljs på minuter (`auto_tune`). En
höjd gräns går tillbaka när fynden säljs bra igen, och direkt för märken med färre än två fynd om
dagen. Gränsen hålls mellan 80 och 125 % av `min_profit`. Boten väljer också vilka
sökningar som körs extra ofta: där mest vinst försvinner inom två timmar.

**⚡ / 🐢 i fynden.** När en sökning har minst åtta fynd den senaste månaden står det i fyndet
hur stor andel av liknande fynd som såldes inom ett dygn. Säljs färre än två av tio (🐢)
kommer fyndet utan ljud.

**💹 Säljvärdet kollas mot marknaden.** Boten mäter vad varje märke annonseras för, varje
sökning var tredje dag. Är `resale` i `config.yaml` högre räknas vinsten på annonspriset i
stället (`market_check`).

**🚨 Larm när något slutar fungera.** Misslyckas ett av botens jobb tre körningar i rad får
ägaren ett privat meddelande, och ett till när det fungerar igen. Ägaren får också veta när
någon kommer in i gruppen utan en godkänd ansökan.

**📊 Statistik.** En låst flik som boten uppdaterar varje dag: vilka märken bland
gruppens fynd de senaste 30 dagarna som säljs snabbast, flest sålda, störst vinst per
sålt fynd och vilka som oftast blir liggande (`stats_topic`).

**📣 /alla (bara för admins).** Telegram har ingen @everyone, och botar får inte se
gruppens medlemslista. `/alla Nya fynd ikväll!` (eller `/alla` som svar på ett
meddelande) skickar därför texten och nämner alla medlemmar boten sett: alla som
skrivit, gått med eller tryckt på en knapp sedan funktionen lades till. Vill du nå
precis alla: fäst meddelandet och välj *Meddela alla medlemmar*.

**🧹 Rena fynd-flikar.** Det medlemmar skriver i en fynd-flik tas bort, så att flikarna
bara innehåller fynd. Kommandon besvaras i General i stället, och den som chattat får en
hänvisning i Snack (högst en gång i timmen). Admins berörs inte, och svar på ett fynd
med `/legit` eller `/sald` får stå kvar (`clean_deal_topics`).

**🚨 Larm till ägaren.** Du får ett privat meddelande när boten har stått still i mer än
40 minuter, när Vinted spärrat den tre varv i rad (och när det släpper), och när inga
fynd kommit på 12 timmar (`owner_alarms`). I molnet startar dessutom *Vinted-vakten*
(`.github/workflows/vinted-vakt.yml`) boten igen om ingen körning är igång – den tittar var 30:e minut.

**🧪 Provvecka.** Den som ansöker ser *Provvecka: 49 kr för 7 dagar* i instruktionerna och skriver
"provvecka" med skärmdumpen. Du trycker **🧪 Provvecka** (eller **✅ Medlemskap**). Ett dygn innan
veckan går ut får personen en påminnelse; skickar hen en skärmdump på en ny betalning får du den
med knappen **⬆️ Gör till medlem**. Annars tas personen bort ur gruppen när veckan är slut och kan
ansöka igen. Samma person kan bara få provvecka en gång (du ser en varning). Ändras med
`trial_days` och `trial_price`. Boten behöver rätten *Bannlysa användare*. **Avstängd just nu**
(`trial_days: false`) – sätt t.ex. `trial_days: 7` för att slå på den igen.

**🎁 Veckans giveaway.** I Discord-kanalen #giveaway startar boten varje vecka en giveaway på en
månads VIP-medlemskap (`giveaway_days`). Man trycker 🎉 för att vara med, och varje vän man bjuder
in till servern under veckan ger en extra lott (högst 20). Söndagar kl. 20 dras en vinnare bland dem
som fortfarande är med i servern (inte boten, inte ägaren). Vinnaren får en engångskod (`GRATIS-…`)
privat, och ägaren får den i Telegram. Skriver vinnaren koden till boten när hen ansöker släpps hen in
direkt, utan betalning, med ett medlemskap som går ut efter en månad (påminnelse dagen innan, och
⬆️ Gör till medlem om hen betalar). Är vinnaren redan medlem kan koden ges till en vän. Stängs av med
`giveaway: false`.

**🎁 TikTok-giveaway.** Sätt `tiktok_giveaway: draw: "2027-01-03"` i `config.yaml` och kör *Bygg
Discord-servern* (skapar #giveaway om den saknas). Boten skriver ett inlägg där man ska följa er på
TikTok, gilla och reposta senaste videon och trycka 🎉. Kl. 20 den dagen dras en vinnare, en lott var.
Boten kan inte se vad någon gjort på TikTok, så vinnaren får en privat tråd där hen visar skärmdumpar.
Du får **✅ Godkänn** och **🔁 Dra ny vinnare** i Telegram; koden (`GRATIS-…`, `giveaway_days` dagar)
skickas först när du godkänt. Länken till kontot kommer från `/tiktok ditt-konto`.

**♻️ Återställ raderade meddelanden.** Telegram kan inte ångra raderade meddelanden, men boten har
sparat texten i det den skickat. Skriv `/aterstall` privat till boten (eller ändra
`restore_messages` i `config.yaml`), så lägger den upp osålda fynd från de senaste 48 timmarna igen –
utan ljud, utan bild, i rätt flik – och skriver infotexterna i flikarna på nytt. Medlemmarnas egna
meddelanden går inte att få tillbaka.

**🎟️ Ansökan med betalning.** Nya medlemmar kan ansöka via en länk och släppas in när de
betalat. Skriv privat till boten (bara ägaren kan):

- `/betalinfo Swisha 99 kr till 070-123 45 67` – vad den som ansöker ska betala och hur.
  Sparas i bottens databas, inte i koden.
- `/lank` – ansökningslänken att dela (`/lank ny` gör en ny). Boten behöver vara admin
  med rätten *Bjuda in användare via länk*.

**📥 Egen chatt för ansökningarna:** skapa en Telegram-grupp bara för dig och boten och skriv
`/ansokningar` där. Då kommer alla ansökningar och skärmdumpar dit i stället för till din privata
chatt (där dina egna bevakningar hamnar). `/ansokningar` visar också alla som väntar, med
knappar, och `/ansokningar alla` visar de 30 senaste ansökningarna med datum, status
(⏳ väntar, ✅ insläppt, ❌ nekad, 👻 återkallad) och om rabattkod använts. Att lägga till boten i en grupp till flyttar inte fynden – det gör bara `/start` i gruppen.

Den som trycker på länken skickar en ansökan. Boten skriver direkt till personen med
betalinfon och ber om en skärmdump på betalningen. Skärmdumpen kommer till dig privat med
knapparna *✅ Släpp in* och *❌ Neka*, och personen får besked. Du får också ett
meddelande när någon ansöker, med samma knappar. Ta bort gruppens gamla
inbjudningslänkar (och sätt på *Godkänn nya medlemmar* om gruppen är offentlig), annars
kan folk gå med utan att betala. Stängs av med `join_requests: false`.

**🙋 Jag tar den.** Under varje fynd i gruppen finns en knapp. Den som trycker
först får sitt namn på knappen (*"🙋 Emil tar den"*), så att inte två köper
samma plagg. Trycker samma person igen släpps fyndet. Trycker någon annan får
den veta vem som redan tagit det.

**❌ SÅLD inom 15 min.** Boten kollar varje fynd igen efter ungefär 10 och 30
minuter, och sedan efter 1, 3, 6 och 24 timmar. Är plagget sålt ändras inlägget
till *❌ SÅLD inom …* (eller *❌ BORTTAGEN* om annonsen är borta), så att ni
slipper klicka på fynd som redan är borta och ser hur snabbt fynden går.

**🟢🟡🔴 Kopierisk i fynden.** Boten öppnar varje fynd och visar säljarens
omdömen, antalet bilder och varningsord i annonsen direkt i inlägget. Priset
räknas inte in där – att det är lågt vet man redan, och märken som ofta
kopieras har en egen varning. Redan sålda annonser skickas inte alls. Tryck på
*🔍 Legitcheck* för hela bedömningen. Stängs av med `deal_risk: false`.

**🔔 Egna bevakningar.** Alla i gruppen kan få fynd i ett visst märke privat:

**Knappar i stället för kommandon.** I den privata chatten med boten ligger en knappmeny längst ner
(tryck *Starta*, eller skriv `/meny` om den inte syns): 🔔 Bevaka, 📋 Mina bevakningar, 👀 Följ, 💰 Prischeck,
🔍 Legitcheck, 📝 Säljtext och ⚙️ Mer. Man kan också bara klistra in en Vinted-länk eller skriva ett
plagg, så frågar boten vad den ska göra. Den låsta fliken *🤖 Kommandon* (`commands_topic`) visar allt, med
knappar som öppnar chatten på rätt ställe. Kommandona nedan fungerar som förut.

- `/bevaka Moncler` – alla Moncler-fynd
- `/bevaka Stone Island L` – bara storlek L (flera storlekar: `M/L`)
- `/bevaka dunjacka` – ord i titeln går också
- `/bevaka Carhartt max 600` – vilket märke som helst, även sådana som gruppen inte
  bevakar. Då söker boten efter märket själv, ungefär var 20:e minut, och skickar nya
  annonser privat – aldrig i gruppen – när de kostar högst maxpriset, eller utan maxpris
  när de ligger minst 40 % under vad märket brukar kosta på Vinted just nu.
  Skorna bevakas per modell: `/bevaka Nike Shox` ger gruppens fynd, medan
  `/bevaka Nike Dunk` söker boten efter själv.
- `/bevaka Nudie allt max 200` – **alla** nya annonser upp till priset, även för märken i
  gruppen, i stället för bara det boten bedömer som bra fynd. Man kan också trycka
  *📦 Allt under maxpriset* eller *🎯 Bara bra fynd* under bevakningen, eller i `/bevakningar`.
- `/bevakningar` visar dina bevakningar, `/sluta 2` tar bort nummer 2 och
  `/sluta alla` tar bort alla.

Boten får bara skriva till den som tryckt *Starta* hos den, så det behöver man
göra en gång. Glömmer man det säger boten till, med en knapp att trycka på.
Bevakningarna (`/bevaka`, `/bevakningar`, `/sluta`, `/följ`, `/följer`, `/avfölj`)
skrivs privat till boten, bara för medlemmar i gruppen. Skrivs de i gruppen svarar
boten med en knapp till den privata chatten. Övriga kommandon (`/legit`, `/pris`,
`/sald`, `/topplista`) skrivs i fliken General. Varje person kan ha 10 bevakningar.

**⚡ Toppmärken söks oftare.** Tills det finns statistik (se Självjustering) gäller sökningar med `hot: true` (Moncler, Canada Goose,
Parajumpers, Stone Island, C.P. Company jackor, Arc'teryx jackor och Ralph Lauren
tröjor) körs två gånger per varv. I molnet söks de dessutom igen i minuterna som blir
över innan nästa körning, ungefär var 2–3:e minut, eftersom de bästa fynden säljs på
minuter. Då kollas även de privata bevakningarna, ungefär var 10:e minut.

**🌙 Tyst natt.** Fynd mellan kl. 23 och 07 kommer utan ljud. Tiderna ändras
med `quiet_hours` i `config.yaml` (`false` stänger av).

**⭐ Dagens bästa och 📊 veckorapport.** Efter kl. 20 (svensk tid) skickar boten
en gång om dagen dygnets fem fynd med störst vinst som inte hunnit säljas, i ett
eget ämne. På söndagar kommer också veckans siffror: antal fynd, hur många som
såldes och hur snabbt, märket med flest fynd, veckans största fynd och vem som
tagit flest fynd med *🙋 Jag tar den*. Tiden ändras med `daily_summary_hour`
(`false` stänger av dagens bästa), och `weekly_report: false` stänger av
veckorapporten.

**📣 Smakprov i Discord.** Har du en gratis Discord-server kan boten visa upp gruppen där:
när ett fynd har sålts skickas det till en Discord-kanal, t.ex. *❌ SÅLD inom 15 min –
Moncler* med pris, möjlig vinst och ansökningslänken (från `/lank`). Bara sålda fynd, och
bara de som såldes inom ett dygn, så ingen får fynden gratis. Högst 12 per dag. Skapa en
webhook i Discord-kanalen (Redigera kanal › Integrationer › Webhooks › Ny webhook ›
Kopiera webhook-URL) och lägg in den som hemligheten `DISCORD_TEASER_WEBHOOK` i GitHub
(eller i `.env`). Utan den skickas inga smakprov.

**🛠️ Bygg Discord-servern automatiskt.** `discord_setup.py` skapar en färdig server för
resellers: kategorierna INFO, FYND och COMMUNITY med kanalerna #välkommen, #regler,
#vip-telegram (med ansökningslänken), #sålda-fynd, #snack, #legit-check, #mina-vinster,
#köp-sälj-byt och #tips. Info-kanalerna är låsta och har en fäst text. Gör så här:

1. Skapa en tom server i Discord (＋ › Skapa min egen).
2. Gå till <https://discord.com/developers/applications> › *New Application* › fliken *Bot* ›
   *Reset Token* och kopiera token. Lägg den som hemligheten `DISCORD_BOT_TOKEN` i GitHub.
3. Fliken *OAuth2* › *URL Generator*: kryssa i `bot` och sedan `Administrator`, öppna länken
   och välj servern.
4. Fliken *Bot* › *Privileged Gateway Intents*: slå på **Message Content Intent** och spara –
   annars ser boten inte vad som skrivs i #prischeck och #legit-check.
5. *Actions* › *Bygg Discord-servern* › *Run workflow*.

Med `DISCORD_BOT_TOKEN` skickar boten också smakproven till #sålda-fynd själv – då behövs
ingen webhook. Boten gör då dessutom det här i Discord:

- **💰 #prischeck:** skriv ett plagg och få vad det kostar på Vinted (samma som `/pris`).
  Gratis 3 gånger per person och dag, sedan en hänvisning till VIP med ansökningslänken.
  Kanalen läses var 5:e sekund medan boten kör.
- **🔍 #legit-check:** klistra in en Vinted-länk och få legitcheckens riskbedömning. Också
  3 gratis per person och dag. Annat som skrivs i kanalen lämnas åt medlemmarna.
- **👋 Välkomsthälsning:** när någon går med svarar boten på Discords "gick med"-meddelande
  med var man börjar.
- **📨 Bjud in 5 – VIP för halva priset:** boten räknar hur många som gått med via varje
  medlems egna inbjudningslänkar (kollas varje minut). Vid 5 får medlemmen en engångskod
  (`VIP50-…`) privat. Koden skrivs till Telegram-boten i ansökan, och skärmdumpen till dig
  visar då *Rabattkod: halva priset*. I #bjud-in ger knappen **🔗 Hämta min länk** var och en
  sin egen länk och visar hur många man har bjudit in.
  Stängs av med `discord_referrals: false`.
- **🤝 Partnerskap:** i #partnerskap trycker den som har över 200 följare på TikTok på **Kontakta ägaren** och fyller i
  namn och antal följare. Då öppnas en privat tråd med dig, och du får besked i ansökningschatten. Antalet är det personen
  själv uppger. Gränsen är `PARTNER_FOLLOWERS` i `vinted_bot.py`.
- **📊 Veckans inbjudare:** varje söndag de fem som bjudit in flest under veckan, i #bjud-in.
- **💎 VIP-roll:** VIP-medlemmar skriver `/discord` privat till Telegram-boten och klistrar in
  koden (`DC-…`) i #verifiera. De får då rollen 💎 VIP (guld, visas för sig) och ser den
  dolda kanalen #vip-snack. Koden tas bort direkt. En gång per dag tas rollen bort från dem
  som inte längre är med i Telegram-gruppen.
- **💎 Antal VIP-medlemmar:** överst i INFO finns röstkanalen *💎 VIP-medlemmar: 23* som alla ser (ingen
  kan gå in i den). Boten räknar medlemmarna i Telegram-gruppen (utan admins och botar) och byter
  siffran högst var 30:e minut.
- **📖 Läs guiden först:** #guide (låst, högst upp) beskriver VintedSnipes, märkena, verktygen och
  priset. Nya medlemmar ser bara #guide tills de reagerat med ✅ under den – då ger boten rollen
  ✅ Medlem och resten av servern syns (inom en halv minut medan boten kör). Alla som redan var med
  får rollen när servern låses. Låsningen kräver **Server Members Intent** (Developer Portal › Bot ›
  Privileged Gateway Intents); utan den låses servern inte. Ändras texten i `GUIDE` i
  `discord_setup.py` uppdaterar Bygg Discord-servern de fästa meddelandena.
- **💳 Kortbetalning med Stripe (valfritt):** med hemligheten `STRIPE_SECRET_KEY` får den som ansöker
  i Telegram, och köparen i #köp-vip, en egen betallänk för kort och Apple Pay – en prenumeration på
  `stripe_price` kr per `stripe_interval` (150 kr/månad). Boten kollar betalningarna var 20:e sekund medan
  den kör och släpper in direkt, utan skärmdump; du får ett meddelande i ansökningschatten. VIP50-koder
  ger halva priset första perioden. Medlemmen ändrar kort eller avslutar med `/prenumeration`. Var 6:e
  timme kollar boten prenumerationerna och tar bort den vars prenumeration avslutats eller inte betalats.
  Ingen server eller webhook behövs. Swish via `/betalinfo` finns kvar bredvid.
- **💳 Köp VIP i Discord:** i #köp-vip trycker man på knappen **💳 Köp VIP**, eller skriver *köp*.
  (Knappen kräver att boten är ansluten till Discord, se `discord_knappar.py`.)
  På samma sätt öppnar **🎫 Skapa ticket** i #support en ticket, och **✅ Jag har läst guiden** i #guide resten av servern. Boten tar bort meddelandet och öppnar
  en privat tråd (bara köparen och du ser den) med priset från `/betalinfo`. Köparen skickar en
  skärmdump på betalningen i tråden, och den kommer till din ansökningschatt i Telegram med
  ✅ Godkänn och ❌ Neka. Godkänner du skapar boten en inbjudan till gruppen som fungerar en gång
  (i 7 dagar) och skriver den i tråden. Rabattkoder (VIP50-…) fungerar också i tråden.
- **💎 VIP-förmåner i Discord** (bara för rollen 💎 VIP):
  - **#vip-fynd:** alla fynd live, samma som i Telegram-gruppen.
  - **💎 VIP · MÄRKEN:** med `brand_topics: true` en kanal per märke (#moncler,
    #stone-island …) med märkets fynd, samma som märkesflikarna i Telegram. Kör
    *Bygg Discord-servern* igen när märken läggs till eller tas bort: nya kanaler skapas
    och kanaler för märken som inte bevakas längre tas bort. Fler än 50 märken delas upp i
    flera kategorier (Discord tillåter 50 kanaler per kategori).
  - **Obegränsad** prischeck och legitcheck (gratismedlemmar har 3 per dag).
  - **#vip-säljhjälp:** klistra in en Vinted-länk och få en färdig annonstext med prisförslag.
  - **📈 Veckans marknadsrapport** i #vip-snack varje måndag: snabbast sålda märken, flest
    fynd, störst snittvinst, vad som ökar och vad som blir liggande.
- **🎭 Roller:** Bygg Discord-servern skapar 👑 Ägare (ges till dig), 🛡️ Moderator (kan ta bort
  meddelanden, ge timeout och kasta ut), 💎 VIP, 🎟️ Inbjudare (ges automatiskt vid 5
  inbjudningar), ✅ Legit-expert och ⭐ Pålitlig säljare (delas ut av dig), samt rollerna man
  väljer själv i #välj-roller genom att reagera: 🌱 Nybörjare, 🔁 Reseller, 🏆 Proffs, 🧥 Jackor &
  dun, 👖 Jeans, 👟 Skor, ⌚ Accessoarer och 🔖 Vintage. Rollerna läggs i ordning direkt under
  botens roll – botens roll måste ligga högst upp.
- **💎 framför namnet:** VIP-medlemmar får 💎 före sitt namn i servern, och det tas bort om de
  lämnar VIP. (Discord låter inte botar ändra serverägarens namn.)
- **🛡️ AutoMod:** Bygg Discord-servern slår på Discords inbyggda skydd mot spam,
  massnämningar, kända bedrägerilänkar (t.ex. "free nitro") och grova ord.
- **🏆 Veckans bästa fynd** i #sålda-fynd varje söndagskväll: veckans tre största fynd som hann säljas.
- **💡 Dagens resell-tips** i #tips varje morgon (efter kl. 8), 30 olika tips som går runt.
- **📊 Dagens fynd i VIP** i #sålda-fynd varje kväll (samma tid som Dagens bästa): antal
  fynd, total möjlig vinst, hur många som såldes och vilket som gick snabbast.

### ntfy (enklast, inget konto)

Installera appen [ntfy](https://ntfy.sh) och prenumerera på ett ämne med ett
svårgissat namn, t.ex. `vinted-fynd-k3j9x2`. Lägg sedan in samma namn i `.env`:

```
NTFY_TOPIC=vinted-fynd-k3j9x2
```

Alla som känner till ämnesnamnet kan läsa notiserna, så hitta inte på något
lättgissat.

### Discord

Gå till *Serverinställningar › Integrationer › Webhooks › Ny webhook*,
kopiera webhook-URL:en och lägg in den i `.env`:

```
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/…
```

---

## Anpassa sökningarna

Alla sökningar finns i `config.yaml`. Ett exempel:

```yaml
- name: Diesel
  query: diesel          # söktext på Vinted
  catalog: [257]         # Herr › Jeans
  max_price: 250         # hämta annonser upp till 250 kr
  min_profit: 120        # notis om uppskattad vinst ≥ 120 kr
  brands:
    diesel: 260          # vad du räknar med att kunna sälja för
  premium_keywords:
    zatiny: 300          # Zatiny är värd 300 kr mer
```

- **brands** anger vilka märken som bevakas och vad de brukar säljas för. Ett
  märke kan också ha egna gränser:
  `stone island: {resale: 2000, max_price: 1100, suspicious_below: 500}`.
  Märkesnamnen matchas ord för ord, utan hänsyn till skiftläge, accenter och
  apostrofer. `levis` matchar alltså "Levi's", `fjallraven` matchar
  "Fjällräven" och `ralph lauren` matchar "Polo Ralph Lauren".
- **resale** på själva sökningen gäller för alla märken som inte står i `brands`.
- **min_price** hoppar över annonser som är billigare än så. Det är användbart
  för Moncler och Canada Goose, där de allra billigaste nästan alltid är kopior.
- **sizes:** `[W32, W33, M]` begränsar sökningen till vissa storlekar.
- **require_keywords:** `[9060]` – minst ett av orden måste stå i titeln. Används för
  skomodeller, så att sökningen "Nike Shox" inte tar andra Nike-skor.
  Mellanslag och bindestreck spelar ingen roll ("XT-6" = "xt 6" = "XT6").
- **premium_keywords** höjer säljvärdet när ett ord finns i titeln. Negativa
  värden sänker det.
- **exclude_keywords** hoppar över annonser vars titel innehåller ordet. Den
  globala listan tar redan bort kopior och barnplagg ("barn", "kids", "junior"
  m.fl.). Fraser i **exclude_exceptions** ("barn coat", "kid mohair") räknas inte.
- **womens_keywords** ("dam", "women" m.fl.) hoppar över damplagg, utom när
  titeln också innehåller ett ord från **unisex_keywords** ("herr/dam", "unisex").
- **tags:** `[Jeans]` ger hashtaggen `#Jeans` i notisen. Märket blir alltid en hashtagg.
- **enabled: false** pausar en sökning.

Globala inställningar högst upp i filen:

| Inställning | Standard | Betydelse |
|---|---|---|
| `interval_seconds` | 240 | Tid mellan varven (± 20 % slump) |
| `shipping_estimate` | 49 | Frakten du betalar som köpare |
| `sell_fee_percent` | 0 | Avgift när du säljer. Vinted tar ingen, Tradera ungefär 10 % |
| `min_roi_percent` | 30 | Minsta avkastning på insatsen |
| `condition_multipliers` | | Skickfaktorer, t.ex. Bra = 0,85 och Ny med prislapp = 1,25 |
| `topics` | 5 ämnen | Ämne i Telegram-gruppen per tagg, se [Ämnen](#ämnen-jag-tar-den-sålda-fynd-och-dagens-bästa) |
| `daily_summary_hour` | 20 | När dagens fem bästa fynd skickas (svensk tid). `false` = av |
| `weekly_report` | true | Veckorapport på söndagar |
| `quiet_hours` | [23, 7] | Fynd utan ljud mellan de här timmarna. `false` = av |
| `deal_risk` | true | Kopierisken i varje fynd (ett anrop till hos Vinted per fynd) |

### Kalibrera säljvärdena

```bash
python vinted_bot.py --kalibrera
```

```
Moncler
   moncler   n=191 median  3 519 kr  (mitten-50 %: 2 000–5 500)   resale i config: 3 200 …
```

Det här är **annonspriser**. Det som faktiskt säljs går ofta 10–20 % under.
En bra tumregel är att välja `resale` och `min_profit` så att ett vanligt plagg
blir notis först när priset ligger bland den billigaste fjärdedelen av
annonserna, alltså det undre talet i "mitten-50 %". Annonser som är ännu
billigare har ofta en anledning: slitage, fel modell eller en kopia.

Värdena i `config.yaml` är kalibrerade mot vinted.se i oktober 2026 (skor, archive
och de populära plaggen i december 2026).

### Kategori-ID:n (Herr)

| ID | Kategori |
|---|---|
| 257 | Jeans |
| 1206 | Kappor & jackor (allt) |
| 2051 | Kappor |
| 2052 | Jackor (alla underkategorier) |
| 2535 | Militär- och bruksjackor (fält-/M65-jackor) |
| 2536 | Dunjackor |
| 79 | Tröjor, hoodies och koftor |
| 536 | Skjortor |
| 1231 | Skor |
| 5 | Hela Herr |
| 2537 | Quiltade jackor |
| 1223 | Bomberjackor |

Andra kategorier: öppna kategorin på vinted.se. Siffran i adressen
(`/catalog/2536-puffer-jackets`) är ID:t.

---

## Kör i molnet utan egen dator (GitHub Actions)

Det här passar om du bara har en webbläsare, till exempel en skol-Chromebook.
Boten körs då gratis på GitHubs servrar var tionde minut, dygnet runt, även när
din dator är avstängd.

1. Skapa boten hos @BotFather (steg 1 under [Telegram](#telegram-rekommenderas)).
2. Öppna repot på GitHub och gå till *Settings › Secrets and variables ›
   Actions › New repository secret*. Fyll i:
   - **Name:** `TELEGRAM_BOT_TOKEN`
   - **Secret:** din token från @BotFather

   Tryck **Add secret**. Chat-id behövs inte, boten hittar det själv.
3. Skriv *hej* till boten i en privat chatt. Då blir du dess ägare och fynden
   kommer dit. Ska de i stället till en grupp skriver du sedan `/vinted` i
   gruppen (se [Skicka fynden till en grupp](#skicka-fynden-till-en-grupp)).
   Gör det högst ett dygn före första körningen; äldre meddelanden har
   Telegram redan glömt.
4. Starta boten: gå till fliken **Actions**, välj **Vinted-bevakaren** och
   tryck **Run workflow**. Första körningen sparar annonserna som redan ligger
   ute och skickar *"Vinted-bevakaren är kopplad hit!"* till Telegram. Efter
   det startar varje körning själv nästa, och du får notiser om nya fynd.

Bra att veta:

- **Repot ska vara publikt.** Då är Actions-minuterna obegränsade och boten
  kan köra var tionde minut. Koden syns för alla, men din token ligger som
  hemlighet och syns aldrig. Boten körs i tyst läge (`--tyst`), så loggarna
  visar inga fynd, chattnamn eller chatt-id:n.
- **Varje körning startar nästa.** GitHubs schema (cron) startar inte på alla
  konton, så när en körning är klar väntar den tills det gått tio minuter och
  startar sedan nästa. Du behöver bara trycka **Run workflow** en gång.
  - **Stoppa boten:** fliken **Actions** › **Vinted-bevakaren** › **⋯** ›
    **Disable workflow**.
  - **Starta igen:** **Enable workflow** och sedan **Run workflow**.
  - Har boten stannat av sig själv (ingen ny körning på en kvart) trycker du
    **Run workflow**.
- **Privat repo:** ett gratiskonto har bara 2 000 Actions-minuter i månaden
  för privata repon, och varje påbörjad minut räknas. Var tionde minut skulle
  göra slut på dem på ett par dygn, och då stoppas alla Actions-körningar på
  kontot till nästa månad. Därför kör workflow-filen inte alls i ett privat
  repo.
- **Varje körning** söker i högst sju minuter (`--max-tid 420`). Sökningar som
  inte hann med tas först i nästa körning.
- **Spärrar:** Vinted kan ibland spärra GitHubs servrar. Boten försöker då igen
  vid nästa körning.

## Köra dygnet runt på egen dator

En egen dator kan söka oftare än molnet, var fjärde minut. Kör boten hemifrån,
på en dator som står på eller på en Raspberry Pi. Vinted spärrar ofta anrop
från molnservrar (datacenter-IP), så en vanlig hemuppkoppling fungerar bäst.

**Enklast på Linux, Mac och Chromebook med Linux aktiverat:** kör
`bash starta.sh`. Skriptet installerar det som behövs första gången, kopplar
Telegram och startar bevakningen. Skol-Chromebooks har oftast Linux avstängt,
så använd molnet ovan i stället.

**Linux/Raspberry Pi med systemd.** Skapa `/etc/systemd/system/vinted-bot.service`:

```ini
[Unit]
Description=Vinted-bevakaren
After=network-online.target

[Service]
WorkingDirectory=/home/pi/vinted-bevakaren/vinted-bot
ExecStart=/home/pi/vinted-bevakaren/vinted-bot/.venv/bin/python vinted_bot.py
Restart=always
RestartSec=60
User=pi

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now vinted-bot
journalctl -u vinted-bot -f      # följ loggen
```

**Windows:** låt ett terminalfönster stå öppet med `python vinted_bot.py`, eller
lägg in den i Schemaläggaren så att den startar när datorn startar.

Sedda annonser och historik över alla notiser sparas i `vinted_bot.db`
(SQLite). Tabellen `deals` går att öppna i t.ex. *DB Browser for SQLite* om du
vill se vilka fynd du har fått.

---

## Hur det fungerar

Vinted har inget öppet API. Boten hämtar samma katalogsida som webbläsaren
(`/catalog?search_text=…&catalog[]=…&price_to=…&order=newest_first`), men med
headern `RSC: 1`. Då svarar Next.js med enbart sidans data, där varje annons
ligger som JSON. Fungerar inte det läses samma data ur HTML-sidan i stället.

Paketet `curl_cffi` används eftersom det härmar Chromes TLS-fingeravtryck.
Vanliga Python-anrop stoppas av Cloudflare. Om Vinted svarar 403 eller 429
försöker boten igen med en ny session och pausar annars en stund, upp till
15 minuter.

Om Vinted ändrar sin sida kan tolkningen sluta fungera. Kör då
`python vinted_bot.py --dry-run --debug-dir debug` och titta i de sparade svaren.

## Bra att veta

- Boten är inofficiell. Automatiserad hämtning kan strida mot Vinteds villkor.
  Använd den för eget bruk och sänk inte intervallet nämnvärt, både för att inte
  belasta Vinted och för att inte bli spärrad.
- Sökningarna på vinted.se visar även annonser från andra länder, till exempel
  Polen och Danmark. Frakten kan då bli dyrare än `shipping_estimate`.
- Säljvärdet är en uppskattning. Titta alltid på bilder, mått och skick innan
  du köper.

## Tester

```bash
python -m unittest -v
```
