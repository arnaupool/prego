// Service worker de Pregó. Es servix des de /sw.js (abast: tota l'aplicació) i el servidor
// hi posa la versió en __VERSION__: cada versió nova té la seua memòria cau i esborra les velles.
//
// Què fa:
//   - Fitxers estàtics (/static/...): primer la memòria cau, i si no hi són, de la xarxa.
//   - Pàgines: sempre de la xarxa. Si no hi ha connexió, la pàgina «Sense connexió».
//   - Res més: les dades, els formularis i htmx van directament al servidor i no es guarden mai,
//     perquè són privats de cada usuari i han d'estar sempre al dia.

const VERSION = "__VERSION__";
const CACHE = "prego-" + VERSION;
const OFFLINE = "/offline";
const PRECACHE = [
  OFFLINE,
  "/static/style.css?v=" + VERSION,
  "/static/app.js?v=" + VERSION,
  "/static/vendor/htmx.min.js",
  "/static/icon.svg",
];

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE).then(function (c) { return c.addAll(PRECACHE); }).then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) { return k.startsWith("prego-") && k !== CACHE; })
        .map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener("fetch", function (event) {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Pàgines: xarxa; sense connexió, la pàgina d'avís
  if (req.mode === "navigate") {
    event.respondWith(fetch(req).catch(function () {
      return caches.match(OFFLINE, { cacheName: CACHE });
    }));
    return;
  }

  // Estàtics: memòria cau i, si no hi són, xarxa (i es guarden per a la pròxima vegada).
  // El fons del mapa (PMTiles, molt gran) no passa per ací: es demana a /mapa/osm.pmtiles.
  if (url.pathname.startsWith("/static/")) {
    event.respondWith(caches.open(CACHE).then(function (c) {
      return c.match(req).then(function (hit) {
        return hit || fetch(req).then(function (res) {
          if (res.ok && res.type === "basic") c.put(req, res.clone());
          return res;
        });
      });
    }));
  }
});
