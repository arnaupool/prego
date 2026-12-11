# Pregó

Pregó lee cada día el **Butlletí de novetats PROP** de la Generalitat Valenciana, guarda cada convocatoria y cada trámite con todas las fases que van saliendo, y te avisa por **Telegram** o **correo**:

- **Candidatos:** cuando sale un proceso nuevo que encaja con tus filtros, te llega una sola vez, con botones para seguirlo o ignorarlo.
- **Seguimiento:** de los procesos que sigues te llega cada fase nueva (bases, listas, exámenes, adjudicaciones…).
- **Un resumen al día**, a la hora que elijas. Si no hay novedades, no se envía nada.

Analiza los boletines con reglas fijas, sin IA: la plantilla del boletín marca cada parte con una clase CSS. Si la GVA la cambia y un boletín sale sin convocatorias, los administradores reciben un aviso.

Es multiusuario: todos ven los mismos correos y procesos, y cada uno tiene sus propios filtros, seguimientos y avisos.

La interfaz y los avisos están en valenciano. La página de inicio muestra el boletín de cada día y se puede ir de un día a otro con las flechas.

## Instalación en Unraid

1. **Docker → Add Container** y, en *Template*, pega la URL de la plantilla:
   `https://raw.githubusercontent.com/arnaupool/prego/main/unraid/prego.xml`
   También puedes rellenarlo a mano: imagen `ghcr.io/arnaupool/prego:latest`, puerto `8080`, volumen `/data`.
2. Pon una **contraseña de administrador** (`ADMIN_PASSWORD`). Mínimo 8 caracteres; si es más corta, la pantalla de entrada lo indica. Solo se usa en el primer arranque; después se cambia desde la web.
3. Arranca el contenedor y entra en `http://IP-del-unraid:8080`.

Con Docker Compose:

```yaml
services:
  prego:
    image: ghcr.io/arnaupool/prego:latest
    ports: ["8080:8080"]
    volumes: ["./data:/data"]
    environment:
      ADMIN_USER: admin
      ADMIN_PASSWORD: cambia-esto
      TZ: Europe/Madrid
    restart: unless-stopped
```

## Puesta en marcha

### 1. Un buzón para los boletines

Lo más sencillo es crear una **cuenta de Gmail nueva** solo para Pregó:

1. Activa la **verificación en dos pasos** en esa cuenta.
2. Crea una **contraseña de aplicación** (Cuenta de Google → Seguridad → Contraseñas de aplicaciones).
3. Haz que le lleguen los boletines. Hay dos maneras:
   - Suscribe esa dirección al Butlletí de novetats PROP en la sede de la GVA.
   - O, desde el Gmail donde ya los recibes, crea un filtro `from:subscripcion_prop@gva.es` → *Reenviar a* la cuenta nueva. Gmail pedirá confirmar el reenvío desde la cuenta nueva.

Pregó solo **lee** el buzón: no marca nada como leído ni borra correos. Si el contenedor está apagado unos días, al volver procesa todo lo que haya llegado mientras tanto. Recuerda el último correo leído y descarta los repetidos por `Message-ID`.

Vale cualquier otro buzón con IMAP (por ejemplo, uno de tu dominio).

#### Opcional: alertas del DOGV

Pregó también lee las **alertas del Portal del DOGV** (`portal_dogv@gva.es`), por ejemplo una alerta de la sección *II. Autoritats i personal — A) Ofertes d'ocupació pública, oposicions i concursos*. Para que lleguen al mismo buzón, pon su dirección en tu cuenta del DOGV o reenvíalas con un filtro `from:portal_dogv@gva.es`.

- Cuando una disposición cita una convocatoria de la Generalitat que también está en el PROP (mismo tipo y número, mismo órgano y, si los dos lo llevan, mismo código de cuerpo, como `Convocatòria 42/26` y `A2-04-03`), se añade a la ficha de ese proceso y quien lo sigue la recibe en su resumen. Funciona también si el DOGV llega antes que el PROP.
- Las demás (universidades, ayuntamientos, consorcios…) quedan como disposiciones del DOGV: se filtran como el resto (en el filtro, «Què» → *Disposicions del DOGV*) y avisan una sola vez.
- En **Inici**, cada día muestra el boletín PROP y, debajo, el DOGV.

### 2. Configuración de administrador

En **Configuració**, las pestañas de *Administració*:

- **Bústia (IMAP):** servidor `imap.gmail.com`, puerto `993`, la dirección y la contraseña de aplicación. Pulsa *Provar la connexió* y después *Comprovar ara*.
- **Correu d'eixida (SMTP):** `smtp.gmail.com`, puerto `465`. Si dejas el usuario y la contraseña vacíos, usa los del buzón.
- **Bot de Telegram:** crea un bot con [@BotFather](https://t.me/BotFather) (`/newbot`) y pega aquí su token. El bot consulta a Telegram por su cuenta (long polling), así que no hace falta exponer Pregó a Internet.
- **General → URL de Pregó:** la dirección con la que entras (por ejemplo `http://192.168.1.10:8080`). Se usa en los enlaces de los avisos.
- **Importar:** sube .eml antiguos para tener histórico desde el primer día (en Gmail: ⋮ → *Descargar mensaje*). Los importados no generan avisos.

Los usuarios se crean en **Usuaris**. No hay registro abierto.

### 3. Cada usuario

- **Configuració → Avisos → Connectar el meu Telegram:** se abre el bot; pulsa *Iniciar* y la página se actualiza sola. El administrador conecta el bot una vez para todos; cada usuario conecta su propio chat.
- **Configuració → Avisos:** elige los canales (Telegram y/o correo) y la hora del resumen.
- **Filtres:** crea uno o varios. Mientras escribes, la vista previa muestra lo que habría encajado en el histórico.

## Cómo funcionan los filtros

Los criterios que rellenes tienen que cumplirse todos. No distinguen mayúsculas ni acentos, y basta con un trozo de palabra (`tecnic` encaja con «Tècnic/a»).

| Campo | Cómo se aplica |
|---|---|
| Palabras | Una línea por opción. Encaja si alguna línea tiene **todas** sus palabras en el título o en el órgano. |
| Excluir | Igual; si alguna línea encaja, el filtro no coincide. |
| Qué | Empleo público y/o procedimientos y trámites. |
| Ámbito, tipo, provincia | Valores tal como salen en el boletín (se eligen de una lista que crece sola; los aparecidos en los últimos 30 días van marcados como «nou» y los administradores reciben un aviso cuando sale uno nunca visto). |
| Órgano / fase contiene | Una línea por opción, por ejemplo `Oliva` u `obertura de termini`. |

Un proceso que encaja te llega como candidato **una sola vez**. Sus fases siguientes solo te llegan si pulsas **📌 Seguir**, en Telegram o en la web.

## Mapa

La pestaña **Mapa** pone cada proceso en el municipio del órgano que convoca, con un periodo a elegir (30 días, 3, 6 o 12 meses, los últimos N meses o todo). Al pulsar un municipio se abre la lista de sus procesos, o la ficha directamente si solo hay uno. Los procesos que ignoras no aparecen y los que sigues pintan el círculo de otro color.

- **Localidad:** sale del órgano. Los ayuntamientos llegan con el nombre oficial del INE en el PROP («Romana, la», «Alcoi/Alcoy») o como «Ajuntament de…» en el DOGV. Las universidades van a su campus principal. Las consellerias, otras comunidades, mancomunidades y consorcios no tienen municipio y se listan aparte («sense localitat»).
- **Límites municipales:** los 542 municipios de la Comunitat, simplificados, van dentro de la imagen (IGN, CC BY 4.0).
- **Mapa de fondo (opcional):** calles y nombres de OpenStreetMap. Un administrador lo descarga una vez en *Configuració → Mapa de fons*: un recorte de la Comunitat (unos 120 MB) de la build diaria de [Protomaps](https://protomaps.com), sin cuentas ni claves, a `/data/mapa/osm.pmtiles`. Después, ver el mapa no hace ninguna petición fuera de Pregó. El botón también sirve para actualizarlo.

## Estadísticas

La pestaña **Dades** resume las publicaciones de un periodo (los mismos que el mapa): total, días con boletín, media por día y procesos nuevos del PROP, más gráficas de publicaciones por día (PROP y DOGV), por tipo, por tipo de proceso, y los municipios y órganos con más publicaciones. Cada gráfica tiene su tabla con los mismos datos. Una disposición del DOGV que cita dos procesos cuenta como una sola publicación.

Los tipos agrupan las fases que publica el PROP en familias estables (bases y plazos, comisión y tribunal, pruebas, listas y resultados, adjudicaciones, otros) y las del DOGV por clase de disposición. Las reglas están en `app/fases.py`: una fase nueva que no encaje en ninguna cae en «Altres». Las mismas familias son los botones que filtran la lista de un día en **Inici** y la de un correo.

## Datos

En `/data`:

- `prego.db`: SQLite con usuarios, filtros, procesos, fases y ajustes. Las contraseñas del buzón, del SMTP y del bot se guardan aquí.
- `emails/`: una copia de cada boletín (.eml), unos 60 KB por boletín.
- `mapa/osm.pmtiles`: el mapa de fondo, si se ha descargado. Se puede borrar y volver a descargar.

Para hacer una copia de seguridad, basta con copiar la carpeta.

## Desarrollo

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest
PREGO_DATA=./data-dev ADMIN_PASSWORD=algo-largo .venv/bin/uvicorn app.main:app --reload
```

- `app/parser.py`: analizador del boletín. Los tests usan boletines reales de `tests/fixtures/`.
- `app/ingest.py`: guarda cada boletín, actualiza los procesos y pone los avisos en cola.
- `app/background.py`: comprobación del buzón, resúmenes y bot de Telegram.
- `app/geo.py` y `app/basemap.py`: localidad de cada proceso y descarga del mapa de fondo. Para probar la descarga en local hace falta la herramienta [`pmtiles`](https://github.com/protomaps/go-pmtiles) en el `PATH` o en `PREGO_PMTILES`.

Código de terceros incluido: htmx (0BSD), MapLibre GL JS (BSD-3), PMTiles (BSD-3), capas de estilo de Protomaps basemaps (BSD-3), fuentes Noto Sans (OFL), iconos de Protomaps (MIT) y Chart.js (MIT, `app/static/vendor/chartjs/LICENSE.md`). Ver `app/static/mapa/LLICENCIES.md`.

Cada push a `main` pasa los tests y publica la imagen `ghcr.io/arnaupool/prego:latest` con una GitHub Action.
