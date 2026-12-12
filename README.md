# Labbet · Trading Bot

> Från tillförlitliga marknadsdata till spårbara beslut.

**Linux · Docker · Python · PostgreSQL · SQLite**

Lärandeprojekt under aktiv utveckling · Uppdaterat 12 december 2026

[Status](#status-och-fokus) · [Milstolpar](#milstolpar) · [Backtesting](#backtesting-i-dagsläget) · [Teknik](#teknik-och-ansvar) · [Projektstruktur](#projektstruktur) · [Verifiering](#tester-och-verifiering) · [Vision](#vision-och-principer) · [Nästa steg](#plan-framåt)

---

Ett långsiktigt lärande- och utvecklingsprojekt inom **Linux, Docker, Python och PostgreSQL**. Målet är att bygga en tradingbot med tillförlitliga marknadsdata, begripliga beslutsregler, spårbara resultat och oberoende riskkontroll. Jag skriver normalt koden för hand för att förstå hur delarna fungerar. AI-stöd används för arkitektur, avgränsad implementation, granskning och verifiering.

## Status och fokus

Projektet har ett prisarkiv där flera instrument kan läsas vid en gemensam bryttid och de valda prisrevisionerna kan återspelas från ett sparat kvitto. De första efterhandsproven med verkliga priser för ett instrument är avslutade. **Dagens fokus är att verifiera datagrunden för ett flerårigt backtest över flera instrument.** En orderfri mätning av primärkällans synlighet planeras separat. Paper trading och verklig handel ligger i senare faser.

| Område | Nuläge |
| --- | --- |
| Kod på GitHub | `main` omfattar Alpha Vantage- och Twelve Data-adaptrarna, frysta begäranden, versionsstyrd prisprecision, gruppvis historikläsning och revisionskvitton. Den senaste publiceringen lade till [kapitaltilldelning](risk/portfolio.py), [portföljstress](risk/portfolio_stress.py), [split- och utdelningshantering](strategies/split_basis.py) och tre syntetiska testfiler. |
| Kontrollerad drift | Alpha Vantage används för manuell hämtning till PostgreSQL. Twelve Data har använts i avgränsade källprov. Schemat för full begäransproveniens och den uppdaterade inläsningen har verifierats i isolering. Driftinförandet återstår. |
| Lokal utvecklingsversion | Beslutstid, handelsfönster, portföljprövning och utvärdering med fast nämnare är verifierade inom sina offlineprov. En orderfri forskningskedja har testats med syntetiska data. Historiklängd, källrättigheter och verkliga synlighetskvitton avgör när ett större backtest kan starta. |

## Milstolpar

```text
Alpha Vantage → Python → PostgreSQL → separat SQL-läsning
```

| Period | Milstolpe |
| --- | --- |
| 4–7 oktober 2026 | Första sammanhängande dataflödet och första publika kodversionen. 100 dagsrader för en vald symbol verifierades med separat SQL-läsning. |
| 8–14 oktober 2026 | Validering av datum, OHLC-priser och volym färdiggranskades. Slutkontrollen för arbetskortet omfattade 32 godkända testmetoder. |
| 15–18 oktober 2026 | API-profiler, transportskydd, återförsök och lagring verifierades med 197 testmetoder. Manuell Alpha-hämtning godkändes i avgränsad drift efter verklig lagring av 100 handelsdagar och isolerad återläsning av säkerhetskopian för API-tillstånd. |
| 22–30 oktober 2026 | Explicit källval och kreditbaserad kvotbokföring infördes. Samtidiga kvotfönster, beräknad väntetid och kompatibla JSON-profiler verifierades i den samlade sviten med 277 metoder. |
| 30 oktober–1 november 2026 | Ett gemensamt adapterregister knöt ihop källprofil, loader, resolver och klient. Samlad verifiering nådde 397 metoder. Frysta typer för handelssessioner och datatillgänglighet provades separat. |
| 2 november 2026 | Källbundna tidsspärrar och frysta mål-sessioner kopplades in med 523 verifierade metoder. Därefter började kontrakt och begäransunderlag lagras atomiskt med prisrevisionerna. Den samlade sviten nådde 726 metoder och omfattade isolerad dump och återställning. |
| 21 november 2026 · historik och återspelning | Historisk avläsning fick uttrycklig mottagningsbryttid och revisionsreferenser. Den första läsaren verifierades med 755 metoder. Gruppavläsning med en gemensam databasbild nådde 818 metoder. Versionsbundna kvitton gjorde det möjligt att återspela exakt valda revisioner. |
| 21 november 2026 · Twelve Data och prisprecision | Tre samtidiga instrument och gemensam kreditbudget verifierades i 781-testerssteget. Fryst begäran genom hämtning och arkiv samt exakt prislagring tog sviten till 809 metoder. AAPL och MSFT klarade kontoprovens datumkontroll. Ett separat ONDS-prov matchade 100 datum, 400 priser och 100 volymer mot den validerade representationen av samma svar. Ett pris hade sju decimaler. |
| 21 november 2026 · regression och belastning | 966 unika testmetoder passerade på den frysta API-versionen. Samtliga sex tabeller och granskningen av 135 arkiverade begäranden stämde efter återställning. Ett femminutersprov omfattade lokal TLS, samtidiga jobb och låsväntan i SQLite. |
| 21–26 november 2026 · öppna källfrågor | AAPL:s publiceringsprov klarade 205 isolerade testmetoder, och det avsedda kontofönstret passerade utan mätning. För MNST bekräftade Twelve Data att en ojusterad dagsrad saknades. Den verkliga jämförelsen av priserna kring spliten väntar på den raden. |
| 25–27 november 2026 | Mottagningskvittona för AAPL, MSFT och ONDS återspelades med gemensam bryttid. ONDS-inventeringen band 76 överlappande datum till arkiverade Alpha-revisioner. Den separata jämförelsevägen verifierades med skrivskyddad databas, beständig kvotbok och engångsspärr efter att det första kontoförsöket stannat före ett HTTP-svar. |
| 5–11 december 2026 · publicering | Den granskade serien med 36 filcommits publicerades på GitHub. Serien innehåller bland annat Twelve Data-adaptern, grupphistoriken, revisionskvitton, kalenderstöd, precisionsmigrationen och drift- och skyddsdokumentationen. |
| 11 december 2026 · källjämförelse, kort 1 | En ny Twelve-observation jämfördes i minnet med arkiverade Alpha-revisioner för ONDS. Samtliga 380 fältpar över 76 datum bedömdes. 295 var exakt lika och 85 hade oförklarade avvikelser. Alla stängningspriser matchade och samtliga volymer skilde sig. Källorna hålls åtskilda och volymernas jämförbarhet är fortsatt öppen. |
| 11 december 2026 · beslutstid, kort 2 | Ett fryst arkivurval band beslutet till de revisioner som faktiskt var synliga. Versionerade handelsfönster och låsta beslutsunderlag provades i syntetiska fall, inklusive sen rättelse, ändrad slutvolym och en dagsrad där både stopp och mål träffades. Slutkontrollen gav 68 av 68 godkända metoder. |
| 11 december 2026 · portföljprövning, kort 3 | Offlinekortet slutfördes med 79 av 79 godkända tester. Proven täckte gemensam kassa, atomiska reservationer, omstart, delavslut, annullering och fortsatt riskprövning vid sena data. En gemensam pris- och likviditetschock följde både värdefall och andelar som modellen inte kunde avveckla. |
| 11 december 2026 · fast nämnare och bolagshändelser, kort 4 | Offlinekortet slutfördes med 133 av 133 tester. Dataluckor, riskavslag, uteblivna avslut och olösta utfall kan ligga kvar i jämförelsens nämnare. En syntetisk split verifierades i signalserien och portföljvärderingen. Det verkliga splitprovet återstår. |
| 11–12 december 2026 · första efterhandsproven | Två låsta fönster med 76 respektive 30 beslut återspelades med samma prisrevisioner och kontrollerades med oberoende SQL. En explorativ intradagsvariant prövades på de redan använda perioderna och arkiverades. |
| 11–12 december 2026 · orderfri källmätning | Begäransproveniens och synlighetskvitton verifierades från inläsning till återspelning i isolerad miljö. Kontrollerade prov omfattade sen data, uteblivet jobb och omstart. En verklig mätning med tio förregistrerade beslut planeras till januari 2027. |
| 12 december 2026 · forskningskedja | Ett syntetiskt flerinstrumentprov gick från synliga pris- och händelsedata via signal, jämförelse och portföljrisk till simulerat utfall. Kedjan provade även kostnadsstress och uppföljning av uteblivna affärer. |
| 12 december 2026 · flerårig historik | En daterad kalender, ett historiskt kandidaturval och två marknadsreferenser låstes för en femårsplan. Isolerade prov verifierade återspelning efter senare prisrevisioner, hantering av flera splitar och utdelningar, stopp vid oklar instrumentidentitet, atomisk inläsning och avgränsad arkivläsning vid många överlappande batcher. |
| 12 december 2026 · verkligt uppvärmningsprov | Twelve Data levererade 2 024 dagsrader för åtta serier i ett minnesprov. Kalenderdatum, svarsmetadata och OHLCV kontrollerades utan luckor eller dubbletter. Raderna sparades inte i prisarkivet. |
| 12 december 2026 · publicering | Sex granskade filcommits för kapitaltilldelning, portföljstress, splitjustering och tillhörande tester verifierades på GitHub. |

## Backtesting i dagsläget

| Prov | Resultat | Vad som återstår |
| --- | --- | --- |
| Första utvecklingsprovet · 76 ONDS-beslut | Alla 76 jämförelser kunde värderas. Momentumregeln gav lägre simulerat netto än dagligt köp och presterade även sämre än de flesta slumpurval med lika många köpdagar. | Priserna hämtades efter beslutsperioden. Samtida synlighet saknas för alla 76 beslut. |
| Tidsordnat uppföljningsprov · 30 ONDS-beslut | Alla 30 jämförelser kunde värderas. Utmanaren avstod varje dag, gav noll i netto och klarade därför inte förhandskravet på positivt eget netto. Regeln arkiverades. | Endast ett beslut hade hela signalfönstret mottaget före bryttiden. Samtida läskvitton saknas och perioden är förbrukad för strategiurval. |
| Explorativ kontroll · 106 redan använda beslut | Att skilja tidigare intradagsrörelser från nattgap gav inget stöd för bättre val av köpdagar. | En ny hypotes behöver en orörd period och jämförelser med samma kostnader och kontrollerad exponering. |
| Flerårig flerinstrumentstudie | Planen omfattar minst fem kalenderår per serie plus uppvärmning. Första fönstret har 1 254 utvärderingsdagar och 253 föregående sessioner per serie. En bred marknadsreferens och en småbolagsreferens ska vara tillgängliga vid samma beslutstid. | Det beständiga arkivet saknar fortfarande kompletta gemensamma jämförelsedatum. Slutligt instrumenturval, varaktig inläsning och effektstudie återstår. |

**Vad minnesprovet visade.** Alla planerade uppvärmningsrader kom tillbaka med rätt datum och svarsmetadata. De är äldre priser som hämtades nu. Uppvärmningsprovet behöver fortfarande kompletteras med oberoende priskontroll, bekräftad rå prisbas, historiska instrumentkopplingar vid emittentbyten, daterade bolagshändelser och verifierad rätt till lagring och säkerhetskopiering.

**Vad januarimätningen ska visa.** Målet är komplett data i tid för alla tio förregistrerade beslut, med ett faktiskt läskvitto för varje tillfälle. Försenade och uteblivna tillfällen ligger kvar i nämnaren. Mätningen gäller datans synlighet. En bedömning av handelsfördelen kräver ett eget försök med verkliga priser, tidsriktiga underlag och förutbestämda jämförelser.

## Vad grunden kan hantera

### Källor, kvoter och prisprecision

- Registret kopplar varje profil till rätt adapter, adresser och kontrakt. Frysta begäranden binder instrument, börssegment, prisgrund och handelssessioner till både API-frågan och arkivet.
- En beständig SQLite-bok håller gemensam kreditbudget över flera kvotfönster och följer samtidiga jobb, spärrar och nyckelversioner. Klienten kontrollerar tidsbudgeten även när den måste vänta på skrivlåset.
- Transporten använder kontrollerad HTTPS och begränsade återförsök. En konfigurerad reservkälla måste uppfylla sitt eget kontrakt och täcka samma frysta begäran.
- Prisarkivets kontrakt styr den exakta decimalskalan. Äldre kontrakt använder sex decimaler och det utökade kontraktet stöder upp till elva. Prisrevision och begäransproveniens lagras tillsammans i PostgreSQL.

### Tid, arkiv och exakt återspelning

Börsstängning, tidigaste tillåtna användning, faktisk mottagning och synlighet i beslutsprocessens databasbild är olika tidpunkter. En källregel anger när en dagsrad tidigast får användas. Faktisk leverantörspublicering behöver observation.

Den publicerade historikläsaren väljer revisioner för en eller flera prisströmmar vid en gemensam mottagningsbryttid. Saknade dagar, motstridiga revisioner och skadat underlag stoppar urvalet. Ett sparat revisionskvitto gör att det ursprungliga urvalet kan återspelas även efter senare rättelser.

I den lokala utvecklingsversionen kan ett beslut dessutom frysa den arkivbild som faktiskt var läsbar när beslutet började. Journalen skiljer faktisk infångning från historisk rekonstruktion och binder underlaget till strategiversion, ordertyp och handelsfönster. De lokala portföljproven använder samma princip med en fryst kapitalbild och beständiga reservationer.

## Teknik och ansvar

| Del | Roll i projektet |
| --- | --- |
| Linux och Docker Compose | Bygg- och körmiljö med separata tjänster, nätverk och beständiga volymer. |
| Python | Källbindning, hämtning, datakontrakt, validering och historikurval. |
| PostgreSQL | Prisrevisioner, transaktioner, arkiverat begäransunderlag och revisionsläsning. |
| SQLite | Beständigt API-tillstånd för kvoter, körningar och spärrar. Den lokala portföljprototypen använder en separat SQLite-bok för beslut och reservationer. |

Koden delar ansvaret mellan [adapterregistret](ingestion/api_adapters.py), [API-klienten](ingestion/api_client.py), [transporten](ingestion/api_transport.py), [proveniensen](ingestion/api_provenance.py), [lagringen](ingestion/api_storage.py), [historikläsaren](ingestion/api_history.py) och [revisionsurvalet](ingestion/api_history_selection.py).

## Projektstruktur

<details>
<summary>Visa huvuddelarna i den publicerade koden</summary>

```text
.
├── compose.yaml
├── compose.api.yaml
├── compose.twelve.yaml
├── SELECT.sql
├── docs/
│   ├── API-DRIFT.md
│   └── API-SKYDD.md
├── ingestion/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py
│   ├── market_data.py
│   └── api_*.py
├── risk/
│   ├── portfolio.py
│   └── portfolio_stress.py
├── scripts/
│   └── build_xnas_calendar_2026.py
├── sql/
│   ├── 001_create_prices.sql
│   ├── 002_api_provenance.sql
│   ├── 003_ingestion_role.sql
│   ├── 004_request_provenance.sql
│   └── 005_exact_price_precision.sql
├── strategies/
│   └── split_basis.py
└── tests/
    ├── fixtures/
    ├── image_harness/
    └── test_*.py
```

</details>

Körkonfiguration, nycklar, databaser och säkerhetskopior hanteras lokalt. Migrationerna är separata driftsteg. [API-drift](docs/API-DRIFT.md)

## Tester och verifiering

| Körning | Omfattning och resultat |
| --- | --- |
| Fryst API-version, 21 november | **966 av 966** testmetoder i isolerad Docker med tillfällig PostgreSQL och lokal TLS. Noll fel, överhoppade tester och varningar. Samtliga 135 arkiverade begäranden kunde granskas med samma hash efter återställning. |
| Belastningsprov, 21 november | Under fem minuter slutfördes 2 580 startförsök och 104 hämtningar lagrades. Inga jobb blev kvar. Vid hög last tog 965 hela försök längre än 1,2 sekunder. |
| Riktad kontroll av publicerad kod, 11 december | **104 godkända tester**, exitkod 0, från ett skrivskyddat Git-arkiv i Docker utan externt nätverk. Urvalet täckte CLI, klient, profiler, transportens felgräns och båda dagsdataadaptrarna. |
| Beslutstid, portfölj och utvärdering, 11 december | **68 av 68** för beslutstid och handelsfönster, **79 av 79** för portföljkortet och **133 av 133** för den efterföljande offlineleveransen med fast nämnare och splitprov. |
| Isolerad driftsättningsgranskning, 11 december | **117 av 117** för bland annat migrering på arkivkopia, lokal HTTPS, bevarade äldre rader, databasroller och återspelning. |
| Forskningskedja och flerårig datagrund, 12 december | **218 av 218** efter omstartsprovet med journal och läskvitto. Den bredare regressionen med historik, överlappande batcher och atomisk inläsning gav **299 av 299**. En efterföljande isolerad ETF-kontraktskontroll gav **20 av 20**. |
| Senast publicerade beräkningsmoduler, 12 december | **16 av 16** för kapitaltilldelning, portföljstress och splitjustering från den granskade Git-versionen i skrivskyddad Docker utan nätverk. |

Testantalen gäller olika kodversioner och urval. Den breda API-regressionen använder isolerad databas och syntetisk TLS. De verkliga kontoproven redovisas separat som observationer av avgränsade instrument och datum. [API-skydd och verifieringsgränser](docs/API-SKYDD.md) · [Testfixturer](tests/fixtures/README.md)

## Vision och principer

Jag vill bygga en bot som kan väga samman pris och volym med historisk instrumentidentitet, bolagshändelser, rapporter, finansieringsrisk, marknadsläge och nyheter. Varje ny källa behöver visa vilken information den tillför och när den blev tillgänglig. Rättelser och symbolbyten ska kunna följas över tid.

En gemensam beslutskärna ska på sikt kunna användas vid historisk utvärdering, paper trading och eventuell senare drift. Strategier ska jämföras med enkla baslinjer över samma handelsmöjligheter och med realistiska avgifter, likviditetskrav och genomförandekostnader. Riskkontrollen ska kunna stoppa ett förslag oberoende av strategi och språkmodell. Versionsbyten och riskgränser beslutas av människor.

## Plan framåt

1. **Verifiera källorna och hela uppvärmningen.** Bekräfta historiska instrumentidentiteter, rå prisbas, bolagshändelser och lagringsrätt. Slutför det separata verkliga splitprovet och lås sedan ett reproducerbart urval på samma historiska underlag för alla kandidater.
2. **Förbered och genomför den orderfria synlighetsmätningen.** Slutför driftinförandet av den granskade inläsningen och begäransproveniensen. Verifiera att schemaläggare, arkiv och journal håller ihop även efter omstart. Samla därefter de tio verkliga läskvittona enligt januariplanen.
3. **Bygg en komplett flerårig datamängd.** Fyll de låsta fönstren för instrument och referenser. Kontrollera återspelning, bolagshändelser och prestanda med verklig historik innan backtestgrunden slutgranskas.
4. **Pröva strategier i en ny, orörd tidsperiod.** Lås hypoteser, urval, kostnads- och likviditetsantaganden samt riskkrav före utfallsberäkningen. Jämför med enkla baslinjer och nollposition, och behåll alla planerade beslut i nämnaren.
5. **Gå vidare till paper trading efter godkända data-, strategi-, risk- och driftprov.** Mäklaranslutning för verkliga order och handel med kapital kommer senare.
