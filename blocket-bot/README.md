# TechSnipes – Blocket-boten

En betald Telegram-grupp med underprisad elektronik från Blocket. Boten söker
var tionde minut efter iPhone, Samsung Galaxy, PlayStation 5, Nintendo Switch,
grafikkort, AirPods och MacBook. Den lägger upp annonser som ligger klart under
vad samma modell brukar kosta.

Varje fynd visar:

- 📉 hur mycket under **Blocket-priset** annonsen ligger. Blocket-priset är
  mittpriset för samma modell och lagring bland privata annonser de senaste
  21 dagarna.
- 💰 ungefärlig vinst om man säljer vidare på Blocket.
- 🏷️ vad **Swappie** och **Fix My Phone** betalar som mest för modellen. Då
  kan man sälja direkt utan att vänta på en köpare. Det gäller iPhone,
  Samsung Galaxy och MacBook. Konsoler, grafikkort och AirPods har inga
  öppna prislistor hos inköpssajterna.
- knapparna **Öppna på Blocket**, **🙋 Jag tar den** och **Sälj till Swappie**.

Fynd som säljs markeras med **❌ SÅLD**.

Boten hoppar över trasiga, låsta och spärrade mobiler, attrapper, bytesannonser
och liknande. Den läser både rubriken och beskrivningen. "Inga sprickor" och
"inte låst" räknas inte som fel.

## Kom igång (en gång)

1. **Skapa boten.** Skriv `/newbot` till @BotFather i Telegram och välj ett
   namn. Du får en token. Klistra aldrig in den i en chatt.
2. **Lägg in token på GitHub.** Gå till repot och välj Settings › Secrets and
   variables › Actions › New repository secret. Namn:
   `BLOCKET_TELEGRAM_TOKEN`, värde: token från BotFather.
3. **Starta.** Gå till Actions › Blocket-boten › Run workflow. Sedan rullar den
   av sig själv var tionde minut.
4. **Bli ägare.** Skriv `/start` till din nya bot privat. Den första som skriver
   blir ägare, så gör det direkt.
5. **Skapa gruppen.** Skapa en Telegram-grupp och slå på **Ämnen** (Topics). Lägg
   till boten som admin med rätt att bjuda in användare, hantera ämnen och ta
   bort meddelanden. Boten skapar då ämnena 📱 Mobiler, 🎮 Konsoler,
   🖥️ Grafikkort, 🎧 AirPods, 💻 MacBook och 📖 Start här.
6. **Betalinfo.** Skriv till boten: `/betalinfo Swish 07X-XXX XX XX (Ditt namn)`.
   Det visas bara för den som vill gå med.
7. **Länken.** Skriv `/lank` till boten. Du får en ansökningslänk att dela på
   TikTok, Instagram och liknande.

Svaren kommer inom tio minuter, eftersom boten kör i omgångar.

## Så går det till för en köpare

1. Hen trycker på länken och ansöker om att gå med.
2. Boten skickar betalinfon privat.
3. **Swish:** hen skickar en skärmdump till boten. Du får den med **✅ Godkänn**
   och **❌ Neka**. Godkänd = inne i 30 dagar. Tre dagar innan det går ut kommer
   en påminnelse, och när tiden är slut åker hen ut automatiskt.
4. **Kort (valfritt):** finns hemligheten `STRIPE_SECRET_KEY` (samma som för
   Vinted-boten) får köparen även en kortlänk. Den är en månadsprenumeration,
   och köparen släpps in direkt när betalningen gått igenom. Säger hen upp
   prenumerationen tas hen bort.

## Kommandon (bara för dig som ägare)

| Kommando | Vad det gör |
| --- | --- |
| `/betalinfo …` | Swish-uppgifterna som visas för köpare |
| `/lank` | Ny ansökningslänk till gruppen |
| `/medlemmar` | Vilka som är med och när de går ut |
| `/status` | Fynd senaste veckan och hur många modeller boten har priser för |

## Bra att veta

- **Första körningen lär sig priserna** i tysthet, så fynden kommer först efter en
  stund. Varje modell behöver minst 8 annonser innan boten jämför.
- Ändra pris, sökningar och gränser i [`config.yaml`](config.yaml).
  Gruppnamnet `TechSnipes` och priset 149 kr/mån går att byta där.
- Mellan 23 och 07 skickas fynden utan ljud.
- Loggarna på GitHub visar inga fynd, namn eller chatt-id:n, eftersom repot är
  publikt.
- Stoppa: Actions › Blocket-boten › ⋯ › Disable workflow.

Boten är inofficiell och har inget med Blocket, Swappie eller Fix My Phone att
göra. Priserna är uppskattningar. Inköpssajternas "upp till" gäller bästa skick.
Be alltid om bilder och kvitto, och använd hellre Blockets köpskydd än Swish i
förväg.

## För utvecklare

```bash
pip install -r requirements.txt
python -m unittest -v            # testerna
python blocket_bot.py --dry-run  # skriver fynden i terminalen i stället för Telegram
python blocket_bot.py --marknad  # visar marknadspriserna
```
