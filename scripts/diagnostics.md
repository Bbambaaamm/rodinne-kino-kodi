# Diagnostika Rodinného kina

V nastavení doplňku **Rodinné kino – filmy a seriály** je v sekci **Diagnostika** přepínač pro sdílení technických chyb. Ve výchozím stavu je zapnutý a ve stejné nabídce ho lze vypnout. Při zapnutí se odesílá typ chyby, krok, platforma a verze Kodi a doplňků. Každá událost dostane náhodné ID kvůli bezpečnému opakování přenosu. Názvy titulů, odkazy, historie přehrávání a přihlašovací údaje nejsou součástí dat.

## Provoz

Pro příjem na Vercelu použij `scripts/diagnostics-host`. Před sestavením spusť
`prepare_schema.py` a jeho výstup dej do `schema.json`. K projektu připoj soukromé
úložiště Blob. Vercel a GitHub Actions potřebují stejný náhodný klíč `KODI_REPORT_KEY`.
Do soukromého repozitáře vlož `weekly.yml` jako `.github/workflows/weekly.yml`,
`publish_week.py` do kořene a nastav proměnnou `KODI_REPORT_URL` na adresu `/reports`.
Veřejný příjem Kodi používá `/events`. Stahování souhrnu vyžaduje klíč a rozhraní
vrací pouze agregované počty. Týdenní úloha zapisuje vlastním tokenem soukromého repozitáře.

## Provoz na vlastním serveru

1. Na hostingu s trvalým úložištěm spusť `python scripts/diagnostics_collector.py --db /cesta/diagnostics.db serve`. Proces poslouchá lokálně na portu 8784. Databázi ponech na neveřejném úložišti.
2. Přes HTTPS zpřístupni jen `POST /events`. Na proxy nastav limit těla 8 KiB, krátký časový limit pro příjem a omezení četnosti požadavků. Pro tuto trasu vypni přístupové logy s IP adresami.
3. Do filmového doplňku při sestavení přidej `diagnostics-endpoint.json` s hodnotou `{"endpoint":"https://diagnostika.example.org/events"}`. Použij skutečnou adresu příjmu. Když soubor v balíčku chybí, Kodi události nikam neodešle.
4. Jednou týdně spusť `python scripts/diagnostics_collector.py --db /cesta/diagnostics.db publish` s proměnnými `DIAGNOSTICS_GITHUB_REPO` a `DIAGNOSTICS_GITHUB_TOKEN`. Přístupový klíč patří pouze na server a má mít oprávnění k obsahu jediného soukromého repozitáře. Příkaz zapíše jeden souhrn uzavřeného týdne podle UTC. Opakování přepíše stejný soubor pouze při změně obsahu.

Pro kontrolu bez zápisu na GitHub použij příkaz `report`. GitHub dostává pouze agregované počty. Kodi frontu omezuje na 100 událostí a starší než 14 dní před přenosem zahazuje. Příjemce při zápisu promazává položky starší než 30 dní.
