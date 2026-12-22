# ONDS – diagnos av prisavvikelser

Separat engångsprov efter jämförelsen av 1507 datum. Samma datum, rå prisbasis,
USD och gräns: absolut skillnad strikt större än 0,01 USD.

Provet behöver hämta båda källorna igen eftersom det tidigare provet inte sparade
råvärden. Högst en Twelve-kredit och två SIP-sidor. Inga omförsök. Den tidigare
körningens markeringar och resultat återanvänds inte som ny körkatalog.

Rapporten innehåller datum, OHLC-fält, SIP minus Twelve i USD samt absolut
skillnad, tillsammans med sammanräkningarna. Inga ursprungliga priser eller
volymrader sparas. Högst 32 fynd; fler ger stopp och ingen ofullständig fyndlista.

Baslinjen är föregående resultat med låst SHA-256. Om hela svarshasharna matchar
är det samma svarsinnehåll. Om de skiljer sig är detta en ny observation;
metadata kan ändra hash även när priser är oförändrade. Rapporten anger även om
antalet större prisavvikelser fortfarande är åtta. Anpassa inte datumen eller
gränsen för att få exakt åtta.

Nya testfall upptäcks av det befintliga ONDS-arbetsflödet. Issam kör testerna.
Tidigare gröna tester gäller inte dessa ändringar. För Docker används samma
nätlösa kommando som i ONDS-SIP-PROV.md; testmönstret omfattar även diagnosen.

Den privata körvägen, rättighetsprofilen och baslinjen stannar utanför Git.
Kör först efter godkända tester och inom profilens UTC-datum. Vid fel: bevara
försöksmarkeringarna och granska innan eventuell ny körning.
