# TikTok-videor

En video om dagen, strax efter kl. 16, av gruppens riktiga, redan sålda fynd. De skickas färdiga till ägaren privat i Telegram, med bildtext.

| Turordning | Stil | Innehåll |
|---|---|---|
| Dag 1 | `fynd` | Som VintedSnipes_Remotion: dagens fynd varvat med de riktiga skärminspelningarna |
| Dag 2 | `salt` | Samma stil, om fynden som såldes snabbast |
| Dag 3 | `topp5` | Som topp5-fynd-discord: dagens fem bästa, sorterade efter marginal |

- **Göra en direkt:** Actions › TikTok-video › Run workflow.
- **Tre om dagen (kl. 12, 16, 19):** ändra `TIKTOK_PER_DAG` till 3 i `.github/workflows/vinted-bot.yml`.
- **Stoppa:** Actions › TikTok-video › ⋯ › Disable workflow.
- `tiktok.py` väljer fynden (olika märken, inget fynd två gånger på 14 dagar, inga bilder med ansikten) och skickar videon.
- `src/` är videomallarna (Remotion, gratis för privatpersoner och företag med högst tre anställda).
- `public/broll/` är klipp ur skärminspelningarna där privata chattar redan är suddade. Lägg aldrig in oklippta inspelningar här.

## Statistik

- Ägaren skriver `/tiktok kontonamn` till boten privat. Inför varje video läser `statistik.py` den öppna profilen (visningar, gilla,
  kommentarer, delningar) med yt-dlp. Ingen inloggning, och inget läggs upp.
- Videorna känns igen på bildtexten. De jämförs på visningarna när de legat ute i två dygn.
- Öppningsrader, märken och plagg som gått bra väljs oftare. När varje stil har fyra mätta videor görs den bästa två gånger av tre,
  och de andra två turas om däremellan.
- Rapporten kommer söndagskvällar. Direkt: Actions › TikTok-video › Run workflow › `statistik`.
- Allt sparas i `anvanda.json` i Actions-cachen (nyckel `tiktok-anvanda-`).
