# Vinted-bevakaren

En bot som bevakar Vinted och skickar en notis till Telegram när ett
märkesplagg dyker upp så billigt att det går att sälja vidare med vinst:
herrjeans, fältjackor, dunjackor, jackor, tröjor och byxor från ett
fyrtiotal sökningar (Stone Island, C.P. Company, Moncler, Arc'teryx,
Ralph Lauren, Nudie, Diesel …).

Boten kör gratis i molnet med GitHub Actions var tionde minut. Ingen egen
dator behövs.

**Allt om hur den fungerar och hur du ställer in den står i
[vinted-bot/README.md](vinted-bot/README.md).**

| Fil | Vad den gör |
| --- | --- |
| [`vinted-bot/config.yaml`](vinted-bot/config.yaml) | Sökningarna, märkena och priserna |
| [`vinted-bot/vinted_bot.py`](vinted-bot/vinted_bot.py) | Själva boten |
| [`.github/workflows/vinted-bot.yml`](.github/workflows/vinted-bot.yml) | Kör boten var tionde minut |

## TechSnipes – Blocket-boten

En andra bot, för en **betald Telegram-grupp** med underprisad elektronik från
Blocket: iPhone, Samsung Galaxy, PS5, Nintendo Switch, grafikkort, AirPods och
MacBook. Varje fynd visar också vad Swappie och Fix My Phone betalar för
modellen. Allt om den står i [blocket-bot/README.md](blocket-bot/README.md).

Boten är inofficiell och har inget med Vinted att göra. Säljvärdena är
uppskattningar. Titta alltid på bilder, mått och skick innan du köper.
