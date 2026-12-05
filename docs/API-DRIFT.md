# API-drift: konfiguration, kontroll och återhämtning

Detta är driftrutinen för den nya API-vägen. Den beskriver ett kommande, kontrollerat införande. Produktions-API:er har inte anropats, produktionsdatabasen har inte migrerats och någon produktionsimage har inte byggts genom detta arbete. Slutresultatet från de isolerade integrationstesterna dokumenteras i STATE; detta dokument är inget driftgodkännande.

## 1. Förbered konfigurationen före drift

`config/api_sources.example.json` är en mall som avsiktligt stoppas av kontrollerna. Den saknar verifierade rättigheter och instrument. Kopiera den till `config/api_sources.json` först inom det överenskomna införandet och fyll i granskade uppgifter. Lägg aldrig nyckelvärden i JSON-filen.

Den vanliga körvägen kräver `environment: production`, ett entydigt instrument och adaptern `alphavantage-daily-v1`. Den tillåter för denna adapter endast `https://www.alphavantage.co/query`. Andra leverantörer kräver en egen implementerad och verifierad adapter; ett nytt källnamn i filen är inte tillräckligt.

Kontrollera följande tillsammans med ansvarig för respektive konto:

| Uppgift | Vad som behöver granskas |
| --- | --- |
| Källa och konto | Unikt `source_id`, korrekt `account_ref`, `owner`, läsändamål och rätt produktionsmiljö. |
| Nyckel | `credential_env` anger miljövariabelns namn. `credential_version` identifierar dess version. Ange `credential_expires_at` som Unix-tid när en faktisk utgångstid är känd; hitta inte på en giltighetstid. |
| Rättigheter | Sätt `rights_verified` först efter faktisk kontroll. Ange `rights_review_date`, `review_due_date` och gärna `verification_reference` till den granskning eller leverantörsdokumentation som beslutet bygger på. |
| Region och nätväg | Granska kontoregion, endpointregion, eventuella tillåtna regioner och leverantörens IP-regler separat. Land kan inte utläsas ur nyckeln. |
| Kvot | Ange faktisk `quota_scope`, antal tillåtna försök, tidsfönster och samtidighet. Mallens gränser är exempel och bevisar inte leverantörens kontokvot. Två nycklar får inte ges separata kvoter om leverantören räknar dem tillsammans. |
| Datakontrakt | Instrument-ID, symbol, handelsplats, valuta, råa/justerade priser, API-/schemaversion och marknadens tidszon ska stämma överens mellan profil och instrument. |
| Kalender | Ange en granskad, versionsbunden lista med handelssessioner och tidszonsmedvetna stängningstider, inklusive helgdagar, sommartid och korta handelsdagar. Kalendern måste täcka de accepterade kursraderna och dagens bedömning. |
| Aktualitet och storlek | Välj rimlig dataålder, minsta antal kompletta sessioner, antal rader, svarsbytes och total tidsbudget från det faktiska behovet. |

`runtime_ip` är en konfigurerad uppgift, inte en automatisk mätning av serverns utgående IP. Den måste verifieras och hållas aktuell av operatören. Simulerade tester bevisar varken regional åtkomst, licens, abonnemang eller faktisk leverantörskvot. HTTP 403 rapporteras som en okänd behörighetsorsak när säkert underlag saknas; ingen reservnyckel eller annan region provas för att kringgå avslaget.

Koden läser nyckeln från processens miljö vid körning. Den öppnar ingen `.env`-fil. Befintlig Compose-konfiguration använder miljöinterpolation; hemligheter ska fortsatt hanteras genom den överenskomna driftrutinen, utan att skrivas i kommandorader, dokument, testloggar eller Git. Ingen `.env` behöver läsas för att granska denna kod eller köra de syntetiska testerna.

## 2. Separat lagring för API-tillstånd och kursdata

Två olika lagringar har olika uppgifter:

- SQLite-filen `/var/lib/labbet-api/state.sqlite` håller kvoter, pauser, arbetstillfällen, nyckelversioner/spärrar, konfigurationshistorik och hälsostatus. Den innehåller inga nyckelvärden.
- PostgreSQL-schemat `labbet_api` håller fullständiga batcher, spårbara prisrevisioner och aktuella referenser. Den nya skrivvägen skriver inte till den äldre tabellen `daily_prices`.

`compose.api.yaml` är ett valfritt tillägg till befintlig `compose.yaml`. Det monterar den ifyllda konfigurationen skrivskyddat och volymen `api_state` på `/var/lib/labbet-api`. Tillägget har inte aktiverats automatiskt. API-state måste vara beständig och delas av samtliga processer som delar kvot; en ny tom fil per container skulle förlora samordningen. Använd samma lokala SQLite-fil på samma server, inte en fristående kopia per arbetare eller en oprövad nätverksdisk.

Tillståndskatalogen ska ha rätt ägare och privata rättigheter. På Linux skapas databasen med läge `0600`; grupp-/världsläsbara databasfiler och befintliga journal-/WAL-/SHM-filer avvisas. Operatören behöver även skydda katalog och säkerhetskopior. Windows kräver motsvarande privata katalogrättigheter via ACL.

Databasen innehåller ett privat HMAC-fingeravtryck och slumpvärde som gör att ändrad nyckel under samma version kan upptäckas efter omstart. Varken nyckelvärde, HMAC eller slumpvärde visas av inventeringen. En stulen tillståndsfil skulle ändå kunna användas för att kontrollera gissningar på en nyckel; behandla därför filen och dess säkerhetskopior som privat driftmaterial.

Säkerhetskopiera API-state konsistent med SQLite:s backupfunktion eller under en kontrollerad paus när inga processer skriver. Spara även den granskade konfigurationsversionen separat från hemligheterna. Återställning får inte rulla tillbaka senare nyckelspärrar eller kvotpauser: samla och tillämpa dessa innan något jobb återupptas. En borttagen state-fil eller en gammal backup är ingen metod för att återställa en kvot.

## 3. Bygge och databasinförande kräver egna steg

Den ändrade Dockerfilen installerar `ingestion/requirements.txt`, inklusive `tzdata`, och kopierar samtliga `*.py`-moduler. Ett nytt imagebygge krävs före verklig användning. Att tester monterar aktuell kod i en befintlig image uppdaterar inte imagelagren.

`sql/002_api_provenance.sql` måste granskas och tillämpas kontrollerat före den första verkliga insättningen. Den skapar det separata schemat `labbet_api`; den ersätter inte äldre data. Detta har inte körts mot produktionsdatabasen. Databasrättigheter, säkerhetskopia, genomförande och efterkontroll ingår i ett särskilt införandesteg. Skapa inte schemat automatiskt när ett API-jobb startar.

Start av vanlig ingestion innebär ett externt API-anrop och, vid godkänd data, en databastransaktion. Administrationskommandona nedan gör inga sådana anrop eller PostgreSQL-skrivningar. De kan däremot uppdatera lokal hälsostatus eller en uttryckligen beställd nyckelspärr.

## 4. Läs hälsa och inventering

Följande kommandon är avsedda att köras i `/app` i en godkänd, uppdaterad ingestioncontainer där den befintliga API-state-volymen är monterad. De förutsätter att införandet ovan redan är gjort. CLI:t kräver en absolut sökväg och skapar inte en ny tillståndsfil om den angivna filen saknas.

```sh
python -m api_admin --state /var/lib/labbet-api/state.sqlite inventory
```

Inventeringen visar registrerad konfigurationshistorik, källor, versionsfingeravtryck, nyckelreferenser och granskningsuppgifter. Den visar inga nyckelvärden. Granska att rätt källa, endpoint, version och omprövningsdatum finns registrerade.

```sh
python -m api_admin --state /var/lib/labbet-api/state.sqlite health --source alphavantage --max-silence 86400 --max-data-age 345600
```

Tiderna i exemplet är enbart valda exempel, i sekunder. Besluta dem från marknadens kalender och den förväntade leveransen innan de används för driftuppföljning.

Kommandot ger JSON och exitkod `0` bara när både hämtning och bekräftad lagring uppfyller kontrollen. Exitkod `1` betyder ett avvikande läge eller fel. Kontrollera särskilt:

- `health.status`, `last_success` och `data_age_seconds`: hämtningens utfall och den kontrollerade datans ålder.
- `health.storage_status`: `pending` före bekräftad lagring, `stored` efter commit eller `failed` efter lagringsfel.
- `last_storage_success`, `last_storage_failure` och begäransidentifierarna: en äldre lyckad insättning får inte göra en ny, ännu osparad hämtning grön.
- `healthy`, `storage_healthy`, `stale` och `storage_stale`: den samlade bedömningen under de angivna tidsgränserna.

Ett lyckat API-svar bevisar inte att PostgreSQL-transaktionen har lyckats. Lagringsframgång registreras först efter den yttre transaktionens commit. Om skrivningen av själva hälsotillståndet sedan misslyckas kan kursdata redan vara sparade; utred transaktion och begärans-ID före omkörning.

Vid parallella jobb för samma källa kan ett äldre jobb som avslutas sist ge ett försiktigt avvikande hälsobesked trots att båda har sparats. Begäranskopplingen prioriterar att aldrig ge falskt grönt. Utred båda begärans-ID:na; databasskyddet mot att äldre observationer ersätter nyare påverkas inte av hälsobeskedet.

Ingen schemaläggare eller meddelandetjänst skapas av detta arbete. Återkommande hälsokontroller, ansvarig mottagare, tolerans för pågående jobb och sammanslagning av upprepade larm behöver väljas av operatören. `health` utför en kontroll när kommandot körs.

## 5. Byt eller spärra en nyckel

Planerad rotation:

1. Pausa nya jobb för den berörda källan och notera vilka begärans-ID:n som fortfarande kör.
2. Gör den nya nyckeln tillgänglig genom den namngivna miljövariabeln. Skicka inte nyckeln som CLI-argument.
3. Uppdatera både `credential_version` och `config_version` i den granskade konfigurationen. Uppdatera känd utgångstid och rättighetsuppgifter. Spara konfigurationsfilen atomiskt; håll jobben pausade medan miljö och fil uppdateras.
4. Vid nästa inläsning installeras den nya nyckelversionen och den aktiva versionspekaren byts atomiskt i SQLite. Ett återläst gammalt versionsnummer kan inte automatiskt bli aktivt igen. Att byta nyckelvärde utan nytt versionsnummer avvisas även efter omstart.
5. Återuppta enligt det godkända införandet och verifiera både rätt konfigurationsversion och en komplett hämtning med bekräftad lagring. Spärra därefter den gamla versionen när det är rätt enligt rotationsplanen.

Ett redan påbörjat jobb behåller sin fasta nyckelversion. Rotation ensam låter den versionens pågående resultat prövas enligt kontraktet. En uttrycklig spärr stoppar även accepterande av dess sena resultat. Ett redan skickat nätverksanrop kan inte göras oskickat, och spärrning återkallar inte ett svar som redan har godkänts och lämnats vidare.

Spärra en känd, installerad version:

```sh
python -m api_admin --state /var/lib/labbet-api/state.sqlite revoke --source alphavantage --version v1
```

Detta är en faktisk lokal tillståndsändring. Spärren överlever omstart. Den återkallar inte automatiskt nyckeln hos leverantören; vid misstänkt exponering måste ansvarig även använda leverantörens återkallningsfunktion. CLI:t avvisar okända käll-/versionspar i stället för att ge ett missvisande kvitto vid felskrivning.

Rotation flyttar inte jobb till en ny kvot och används inte för att komma runt ett avslag. Kvotpauser består när nyckeln byts.

## 6. Hantera stopp utan att förlora kontrollen

| Läge | Åtgärd |
| --- | --- |
| Konfigurations- eller rättighetsfel | Pausa berörd källa, granska uppgifterna och skapa en ny konfigurationsversion när innehållet ändras. Ett 403 räcker inte som geografisk diagnos. |
| Kvot, paus eller öppen felbrytare | Respektera den sparade pausen. Admission kan avvisas direkt; det finns ingen dold beständig jobbkö. Operatör eller senare beslutad schemaläggare får planera en ny körning. |
| Tillfälligt nätverks-/serverfel | Klienten äger de begränsade återförsöken. Den samlade tiden och kvoten gäller även om fler försök vore möjliga. Starta inte ett separat, obegränsat retrylager ovanpå. |
| Fel metadata, gammal data eller ofullständig hämtning | Stoppa beroende arbete och granska instrument, kalender och leverantörssvar. Ingen delmängd räknas automatiskt som en komplett batch. |
| PostgreSQL- eller commitfel | Kontrollera lagringsstatus, transaktionsutfall och begärans-ID. Omkörning och konflikter hanteras enligt de verifierade reglerna, inte genom att tömma tabeller. |
| State-fel, fel filrättigheter eller tillbakahoppad klocka | Pausa, återställ korrekt åtkomst/tid och kontrollera bestående spärrar innan återstart. Skapa inte en tom ersättningsfil för att tysta felet. |

Totalbudgeten mäts monotont. Transportens avbrutna barnprocess stängs och inväntas; städningen har en liten dokumenterad tolerans. SQLite-lås kan dessutom behöva upp till den konfigurerade väntetiden. Ett avvisat eller för sent resultat får inte bli godkänd kursdata.

API:t för uttryckligt godkänd reservkälla finns i klienten, men den vanliga JSON-körkonfigurationen aktiverar ingen automatisk reservkälla. Det finns inga automatiska byten av land, endpoint eller nyckel. Andra adaptertyper, paginering och komprimerade svar är inte generellt aktiverade genom detta arbete.

För Alpha Vantage motsvarar `observed_at` här den granskade handelssessionens stängningstid. Det är inte en bevisad publicerings- eller revisionstid från leverantören. Mottagningstid och innehållsfingeravtryck lagras separat. Motstridiga innehåll med samma observationstid stoppas för granskning i stället för att tyst ersätta tidigare data.

## 7. Före gemensamt driftgodkännande

Kontrollera slutligt testresultat och filversioner i STATE, granskad konfiguration, giltig kalender, verkliga konto-/regionsvillkor, beständig privat state, kontrollerat databasinförande och en uppdaterad image. Bevis från simulerade nycklar och lokala testservrar ska hållas isär från verklig leverantörsbehörighet och obevakad drift. Arbetskortets gemensamma granskning kvarstår tills dessa återstående begränsningar har hanterats eller uttryckligen avgränsats.
