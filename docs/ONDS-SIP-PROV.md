# ONDS mot Alpaca SIP

Kod och syntetiska tester är förberedda. Verklig körning är spärrad tills aktuell
konto-, rättighets-, identitets- och kvotgranskning har stöd. Ett booleskt
godkännande i en profil är en dokumenterad granskningsuppgift, inte ett intyg
från leverantören.

Provet jämför 1507 låsta ONDS-datum i minnet. Twelve none och Alpaca SIP raw/USD
används. Symbolmappning är avstängd (asof=-); historisk identitet granskas separat.
Resultatet beskriver dagens källsvar, inte vad som var känt vid ett historiskt beslut.
Inga order, databasinsättningar eller råa pris- och volymrader sparas.

## Tester som Issam kör

GitHub Actions kör enbart syntetiska tester med falska HTTP-svar och kontouppgifter.
Arbetsflödet installerar projektets befintliga Python-beroenden. De senaste
ändringarna är inte testade. Tidigare åtta gröna tester gäller en äldre kodversion.

Docker-alternativ från projektroten på servern:

    docker run --rm --network none --read-only --user 1000:1000 --mount type=bind,src=/home/billy/trading-bot/review,dst=/code/review,readonly --mount type=bind,src=/home/billy/trading-bot/ingestion,dst=/code/ingestion,readonly --mount type=bind,src=/home/billy/trading-bot/scripts,dst=/code/scripts,readonly --mount type=bind,src=/home/billy/trading-bot/tests,dst=/code/tests,readonly --workdir /code --env PYTHONPATH=/code:/code/ingestion:/code/scripts --entrypoint python sha256:78f0f569838e695f40b713ce9f4d12fe993d9bd33ef7bd4135dd0a2fb0ea9288 -B -m unittest discover -s tests -p 'test_onds_sip_*.py' -v

Docker startar en tillfällig container med befintliga Python-beroenden. Koden
monteras skrivskyddat; network none hindrar nätverksanrop. unittest hittar enbart
ONDS-proven. Grönt visar syntetisk funktion, inte kontobehörighet, leverantörssvar
eller historisk priskvalitet.

## Privat körväg

Startfilen och profilerna stannar utanför Git. Startfilen överför bara två
Paper-nyckelfält via standardindata. Hela .env monteras inte i containern.
Twelve använder befintlig kvotbok; SIP har ett granskat lokalt anropstak och
beständiga reservationsmarkeringar. Dessa ersätter inte kontroll av kontots
faktiska kvot eller parallell användning.

Profilerna är utkast med godkännande avstängt. De behöver daterade referenser för
rättigheter, ONDS-identitet och kvot samt aktuell Twelve-profil innan ett prov.
Fyll inte i godkännande enbart för att kringgå ett stopp. Ingen skarp kontokontroll
har gjorts under förberedelsen.

Provet tillåter ett Twelve-anrop och högst två SIP-sidor med 1000 rader per sida.
Leverantören kan returnera färre rader per sida; då stoppar taket utan att
godkänna ett delresultat. Ingen automatisk återkörning. Fel, fel symbol, fel basis,
ofullständig kalender, dubblett/tokenfel och felaktig OHLCV stoppar jämförelsen.
En beständig startmarkering hindrar återkörning. Radera inte markeringar för att
försöka igen utan granskning. Resultatet innehåller aggregat, svarshashar och
försöksmetadata utan råvärden.

API-referenser:
- https://docs.alpaca.markets/us/reference/stockbarsingle-1
- https://docs.alpaca.markets/us/docs/market-data-faq
- https://twelvedata.com/terms

## Publiceringsurval

Endast ONDS-moduler, deras syntetiska tester, arbetsflödet, det generiska
Python-startprogrammet och detta dokument. Privata profiler, startfiler, .env,
nycklar, kvotbok och verkliga resultat ingår inte. Kodgranskningen ersätter inte
testkörningsresultat.
