# ONDS – avgränsat prisprov, alternativ 1

Status: förberett för Issams tester. Inga nya dataanrop eller tester körda av agenten.
Detta prov kräver inte att alternativ 2 genomförs.

## Låst fråga

Med samma femårskalender och 253 uppvärmningsdagar: ändras befintliga prisberoende
villkor eller dagliga öppning–stängningsavkastningar när endast de åtta
diagnostiserade fälten ändras från Twelve till de tidigare observerade SIP-värdena?

Nio alternativ jämförs med samma baslinje: alla åtta tillsammans och ett i taget.
Övriga priser och samtliga volymer hålls oförändrade. Inga nya indikatorer införs.

## Vad som prövas

- price_evidence har lyfts ut oförändrad från befintlig evidence och används av
  båda kodvägarna: trend, rebound, positive_move, volymvillkoret spike och H3.
- Dessa beräknas på exakt de 253 avslutade sessionerna före var och en av de
  1254 utvärderingsdagarna. Samma dags senare priser används aldrig som tidigare
  beslutsunderlag. Uppvärmning får påverka senare fönster.
- Ändring i 20-sessioners stängningsavkastning redovisas också.
- Daglig öppning–stängningsavkastning jämförs på alla 1507 datum och märks som
  uppvärmning eller utvärdering. Det är en indataundersökning, inte kalibrerade
  förväntningsvärden och inte en handelsavkastning efter kostnader.

Alla beräkningar jämförs exakt med heltal/rationella tal. Ingen skillnad rundas
bort i bedömningen. Rapporten sparar ändrade datum/regler, riktning och grova
storleksintervall för avkastningsskillnader: högst 1 baspunkt, över 1 till 10
baspunkter, eller över 10 baspunkter. En baspunkt är 0,01 procentenhet.
Intervallen är rapportering, inte toleranser eller godkännandekriterier.
Exakta avkastningskvoter sparas inte eftersom de tillsammans med kända
prisdifferenser kan göra underliggande källpriser rekonstruerbara.

Oförändrat betyder exakt lika för samtliga mätpunkter i den prövade delen.
Varje ändrat villkor eller tal ger påverkad, även inom minsta rapportintervallet.
Ogiltig OHLC, luckor, annan kalender, regelhash eller ändrat källsvar stoppar.

## Vad som inte prövas

Marknadsregim, nyhets-/händelseregler, fulla signaler, kalibrerade estimat,
rangordning, orderfyllnad, kostnader, portföljrisk och paper-beredskap prövas inte.
De redovisas uttryckligen som inte prövat. Ett stabilt prisprov kan stödja de
låsta prisreglerna, men får inte automatiskt godkänna andra regler eller handel.

## Hämtning och privat körväg

Ett nytt Twelve-anrop behövs eftersom baslinjens råpriser inte sparats.
Högst en kredit reserveras i ordinarie kvotbok; inga SIP-anrop och inga
Alpaca-nycklar används. Baslinjens Twelve-svarshash måste matcha exakt.
Avvikande hash stoppar med blocked_source_changed. Byt inte baslinje automatiskt.

Diagnos, kalender och regelkällor är hashbundna i den privata planen. Separat
körkatalog och beständig startmarkering bevarar äldre prov. Inga automatiska
omförsök. Vid stopp bevara markeringarna och granska före ny körning.
Profilerna gäller bara angivet UTC-datum.

Råa pris- och volymrader finns endast i minnet. Rapporten innehåller
förändringsklassificeringar och källhash, aldrig ursprungliga priser.

## Tester och filurval

Issam kör Actions. Arbetsflödet kör även befintliga research_signals-tester
eftersom den gemensamma prisfunktionen lyfts ut. Syntetiska tester täcker
öppningspris utan signaländring, uppvärmningspåverkan på H3, stängningsprisets
tidsordning, ofullständiga data, otillåtna fält och exakt Twelve-tolkning.

Publiceringsurval:
- .github/workflows/onds-sip.yml
- strategies/research_signals.py
- review/onds_sip_price_probe.py
- scripts/run_onds_price_probe.py
- tests/test_onds_sip_price_probe.py
- docs/ONDS-PRICE-PROBE.md

Tidigare ofärdiga fullreplay-utkast är bevarade privat och ingår inte i urvalet.
