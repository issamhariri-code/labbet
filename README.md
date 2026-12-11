# Labbet · Trading Bot

> Från tillförlitliga marknadsdata till spårbara beslut.

**Linux · Docker · Python · PostgreSQL · SQLite**

Lärandeprojekt under aktiv utveckling · Uppdaterat 11 december 2026

[Status](#status-och-fokus) · [Milstolpar](#milstolpar) · [Teknik](#teknik-och-ansvar) · [Projektstruktur](#projektstruktur) · [Verifiering](#tester-och-verifiering) · [Vision](#vision-och-principer) · [Nästa steg](#plan-framåt)

---

Ett långsiktigt lärande- och utvecklingsprojekt inom **Linux, Docker, Python och PostgreSQL**. Målet är att bygga en tradingbot med tillförlitliga marknadsdata, begripliga beslutsregler, spårbara resultat och oberoende riskkontroll. Jag skriver normalt koden för hand för att förstå hur delarna fungerar. AI-stöd används för arkitektur, avgränsad implementation, granskning och verifiering.

## Status och fokus

Projektet har gått från ett första API-till-databas-flöde till ett prisarkiv där flera instrument kan läsas vid en gemensam bryttid och exakt samma prisrevisioner kan återspelas från ett sparat kvitto. Det aktiva arbetskortet gäller **samlad portföljprövning före det första portföljbacktestet**.

| Område | Nuläge |
| --- | --- |
| Kod på GitHub | `main` omfattar Alpha Vantage- och Twelve Data-adaptrarna, frysta begäranden, versionsstyrd prisprecision, gruppvis historikläsning, revisionskvitton, tidsgränser vid låsväntan och tillhörande tester. |
| Kontrollerad drift | Alpha Vantage är godkänd för manuell hämtning av en vald ticker till PostgreSQL. Twelve Data har använts i avgränsade kontoprov. Det utökade prisschemat har prövats i separat databas och väntar på ett eget driftinförande. |
| Lokal utvecklingsversion | Källjämförelsen för vald ticker och arbetskortet för beslutstid och handelsfönster är klara. Portföljkortets första prov av gemensam kapitaltilldelning och beständiga reservationer är verifierade. Plattformen är i förberedelsefasen inför strategibacktest och paper trading. |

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
| 11 december 2026 · portföljprövning, kort 3 | Två samtidiga köp konkurrerade om samma kassa och gav samma tilldelning i omvänd ankomstordning. Beslut och reservation sparades atomiskt. Omstart, delavslut, okänt utfall och annullering provades. Den senaste grundkörningen gav 9 av 9 godkända metoder. Kortet pågår. |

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
├── scripts/
│   └── build_xnas_calendar_2026.py
├── sql/
│   ├── 001_create_prices.sql
│   ├── 002_api_provenance.sql
│   ├── 003_ingestion_role.sql
│   ├── 004_request_provenance.sql
│   └── 005_exact_price_precision.sql
└── tests/
    ├── fixtures/
    ├── image_harness/
    └── test_*.py
```

</details>

Körkonfiguration, nycklar, databaser och säkerhetskopior hanteras lokalt. API-tillägget använder en privat källprofil under den Git-undantagna katalogen `config/`. Migrationerna är separata driftsteg. [API-drift](docs/API-DRIFT.md)

## Tester och verifiering

| Körning | Omfattning och resultat |
| --- | --- |
| Fryst API-version, 21 november | **966 av 966** testmetoder i isolerad Docker med tillfällig PostgreSQL och lokal TLS. Noll fel, överhoppade tester och varningar. Samtliga 135 arkiverade begäranden kunde granskas med samma hash efter återställning. |
| Belastningsprov, 21 november | Under fem minuter slutfördes 2 580 startförsök och 104 hämtningar lagrades. Inga jobb blev kvar. Vid hög last tog 965 hela försök längre än 1,2 sekunder. |
| Riktad kontroll av publicerad kod, 11 december | **104 godkända tester**, exitkod 0, från ett skrivskyddat Git-arkiv i Docker utan externt nätverk. Urvalet täckte CLI, klient, profiler, transportens felgräns och båda dagsdataadaptrarna. |
| Beslutstid och portfölj, 11 december | **68 av 68** för beslut och handelsfönster i en isolerad miljö med Python 3.13.16 och PostgreSQL 18.6. **9 av 9** i den senaste lokala portföljkörningen med syntetiska köp, delavslut och reservationer. |

Testantalen gäller olika kodversioner och urval. Den breda API-regressionen använder isolerad databas och syntetisk TLS. De verkliga kontoproven redovisas separat som observationer av avgränsade instrument och datum. [API-skydd och verifieringsgränser](docs/API-SKYDD.md) · [Testfixturer](tests/fixtures/README.md)

## Vision och principer

Jag vill bygga en bot som kan väga samman pris och volym med historisk instrumentidentitet, bolagshändelser, rapporter, finansieringsrisk, marknadsläge och nyheter. Varje ny källa behöver visa vilken information den tillför och när den blev tillgänglig. Rättelser och symbolbyten ska kunna följas över tid.

En gemensam beslutskärna ska på sikt kunna användas vid historisk utvärdering, paper trading och eventuell senare drift. Strategier ska jämföras med enkla baslinjer över samma handelsmöjligheter och med realistiska avgifter, likviditetskrav och genomförandekostnader. Riskkontrollen ska kunna stoppa ett förslag oberoende av strategi och språkmodell. Versionsbyten och riskgränser beslutas av människor.

## Plan framåt

1. **Slutför samlad portföljprövning.** Bind kassans observationstid till portföljbilden och pröva koncentrationsgräns, gemensam pris- och likviditetschock samt riskhantering av öppna innehav när ett instrument får sena data.
2. **Lås underlaget för strategivärdering.** Behåll alla behöriga beslutstillfällen i utvärderingens nämnare, även vid datalucka, riskavslag, uteblivet avslut eller olöst värdering. Jämför med en baslinje under samma villkor och verifiera en syntetisk aktiesplit genom både signalserie och portfölj.
3. **Komplettera de verkliga källbevisen.** AAPL:s faktiska publiceringstid är fortfarande obelagd. MNST:s kontoprov väntar på den saknade ojusterade handelsdagen och därefter verifiering av de båda prisserierna runt spliten.
4. **Pröva primärkällan utan order före paper trading.** Lås instrumentmängd, strategins beslutstid och toleranser för täckning och aktualitet. Mät om hela underlaget hinner bli synligt och följ hur riskkontrollen hanterar sena eller saknade rader.
5. **Bygg vidare mot historisk utvärdering och paper trading.** Strategi- och portföljbacktest följer respektive verifierade förkrav. Paper trading kräver dessutom godkända käll-, risk- och driftprov. Mäklaranslutning och verklig handel ligger i senare faser.
