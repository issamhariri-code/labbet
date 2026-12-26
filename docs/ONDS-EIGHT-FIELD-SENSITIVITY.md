# ONDS – låst känslighetsprov för åtta prisfält

Status: provram och syntetiska tester förberedda. Verklig analysåterspelning är
inte ansluten. Det finns därför inget skarpt provkommando i denna leverans.

## Fråga och låsning

Ändras den befintliga analysen om endast de åtta diagnostiserade prisfälten ändras
från Twelve till SIP? Inget byte av volym, marknadsdata, händelser, universum,
kostnader, portfölj, kalibreringsfönster, beslutsgränser eller riskregler.

Källor: research-signals-v1 och befintliga Study.calibrate/decide/settle.
Nuvarande källfiler hashbinds i den privata planen före körning. Det är ingen
tillåtelse att införa nya indikatorer eller optimera parametrar.

Diagnosrapporten med åtta fynd ska hashverifieras. Baslinjens råa indata måste
återhämtas med godkända rättigheter och kvot eftersom tidigare prov bara sparade
differenser. Ett nytt svar måste bindas till den tidigare källobservationen eller
uttryckligen betraktas som ett nytt experiment. Ingen sådan hämtning ingår nu.

## Tre delar

1. Signaler: samma historikfönster, marknadsregim, händelser och täckning. Redovisa
   ändrade beräkningsvillkor, signaler, kandidater och datum separat.
2. Kalibrering: samma tidsordnade träningsrader, grupper och första beslutsgräns.
   Bara rader som var tillåtna före beslut får användas. Ändringar i
   öppning/stängning kan ändra open-to-close-avkastning och gruppestimat även när
   en signal är oförändrad. Redovisa exakta skillnader, inte bara ett ja/nej.
3. Beslut och utfall: samma urval, kandidater, beslutsjournal, tidpunkter,
   ordergränser, kostnader, portfölj och riskgränser. Redovisa ändrad rangordning,
   storlek, möjlig fyllnad och utfall. Prispåverkan på utfall är inte bevis för
   att samma dags senare utfall var tillåtet beslutsunderlag.

Det verkliga arkiverade kontextunderlaget och adaptern till dessa befintliga
funktioner återstår att binda. Provramens callback är ett gränssnitt, inte en
implementerad strategiåterspelning. Saknade underlag ersätts inte med påhittade
nyheter, standardportfölj, riskgränser eller antagna avgifter.

## Fall, precision och kriterier

- Baslinje, alla åtta fält gemensamt och åtta kontrollfall med ett fält i taget.
- Samma femårskalender med 253 uppvärmningssessioner och 1254 utvärderingsdagar.
  Uppvärmningsrader tas inte bort därför att de ligger före utvärderingen.
- Exakta Decimal-prisdifferenser och rationella beräkningsdifferenser. Ingen
  avrundning till cent som skulle dölja 0,0199 eller 0,025 USD.
- Samma besluts- och mätpopulation i båda körningarna; saknade resultat tas inte
  bort ur nämnaren. Ändrade regler eller nyckelmängder stoppar jämförelsen.
- Varje observerad ändring flaggas som påverkad. Numeriska skillnader rapporteras
  exakt; ingen ny godtycklig gräns för ekonomisk betydelse införs.
- Oförändrad kräver lika resultat i alla mätpunkter för den prövade delen.
  Saknad replay, tom mätmängd eller nödvändiga indata betyder inte prövad.
- Om en isolerad ändring ger ogiltig OHLC stoppas provet. Justera inte andra fält
  för att få scenariot att gå igenom.
- Hela analysen får endast betecknas oförändrad om samtliga tre delar är prövade
  och oförändrade i alla nio alternativ. Ett sådant resultat gäller den låsta
  analysen, inte andra regler, generell datakvalitet eller paper-beredskap.

## Tester och publicering

Befintligt ONDS-workflow hittar test_onds_sip_sensitivity.py. Issam kör testerna.
Testerna är syntetiska och använder små falska replayfunktioner för att verifiera
provramen. De bevisar inte att den verkliga analysen är opåverkad.
Inga nya beroenden, API-anrop, databasinsättningar eller handelsfunktioner ingår.

Publiceringsurval:
- review/onds_sip_sensitivity.py
- tests/test_onds_sip_sensitivity.py
- docs/ONDS-EIGHT-FIELD-SENSITIVITY.md

Privata referensrapporter, plan och rådata stannar utanför Git. Rapportgränssnittet
skriver ändrade mätnycklar och exakta differenser, inte ursprungliga prisrader.
