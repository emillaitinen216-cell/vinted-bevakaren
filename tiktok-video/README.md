# TikTok-videor

Tre videor om dagen av gruppens riktiga, redan sålda fynd. De skickas färdiga till ägaren privat i Telegram, med bildtext.

| Tid (svensk) | Stil | Innehåll |
|---|---|---|
| 12 | `fynd` | Som VintedSnipes_Remotion: dagens fynd varvat med de riktiga skärminspelningarna |
| 16 | `salt` | Samma stil, om fynden som såldes snabbast |
| 19 | `topp5` | Som topp5-fynd-discord: dagens fem bästa, sorterade efter marginal |

- **Göra en direkt:** Actions › TikTok-video › Run workflow.
- **Stoppa:** Actions › TikTok-video › ⋯ › Disable workflow.
- `tiktok.py` väljer fynden (olika märken, inget fynd två gånger på 14 dagar, inga bilder med ansikten) och skickar videon.
- `src/` är videomallarna (Remotion, gratis för privatpersoner och företag med högst tre anställda).
- `public/broll/` är klipp ur skärminspelningarna där privata chattar redan är suddade. Lägg aldrig in oklippta inspelningar här.
