# Dades i codi de tercers del mapa

| Arxius | Origen | Llicència |
|---|---|---|
| `municipis.geojson`, `municipis.json` | Línies límit municipals de l'IGN (BDLJE), via el conjunt «georef-spain-municipio» d'Opendatasoft. Simplificades amb mapshaper; un punt interior per municipi. | CC BY 4.0, © Instituto Geográfico Nacional |
| `estil-clar.json`, `estil-fosc.json` | Capes generades amb `@protomaps/basemaps` 5.7.2 (`layers("osm", namedFlavor(...), {lang: "ca"})`) | BSD-3-Clause |
| `fonts/` | Noto Sans (Regular, Medium, Italic) de `protomaps/basemaps-assets`, rangs 0-255, 256-511 i 8192-8447 | SIL Open Font License 1.1 (`fonts/OFL.txt`) |
| `sprites/` | Icones v4 clar i fosc de `protomaps/basemaps-assets`, derivades de tangrams/icons | MIT |
| `../vendor/maplibre/` | MapLibre GL JS 6.22.0 | BSD-3-Clause (`LICENSE.txt`) |
| `../vendor/pmtiles.js` | pmtiles 4.5.0 | BSD-3-Clause |
| `/data/mapa/osm.pmtiles` (es descarrega) | Build diària de Protomaps a partir d'OpenStreetMap | ODbL, © col·laboradors d'OpenStreetMap |
