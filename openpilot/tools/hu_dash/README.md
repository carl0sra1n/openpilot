# Feed del cuadro Honda para nrdr

Port local de [Honda HU Dash Map, 154d242](https://github.com/trung791997/openpilot/tree/154d242ef0bf3e8f86ac4b847ced64e4b081bad1). `hu_feed.py`, `road_tiles.py` y `traffic_tiles.py` vienen de StarPilot, con su licencia preservada. El lector usa exclusivamente suscripciones de cereal. El manager supervisa el proceso opcional en el comma. El proceso solo lee cereal.

## Mapa y diagnóstico en local

```sh
python3 -m unittest openpilot.tools.hu_dash.test_feed -v
python3 -m openpilot.tools.hu_dash.import_htile /ruta/a/map_tiles /ruta/a/sprt
```

El conversor acepta HTL1 y HTL2 y genera `x/y.sprt` a zoom 14. Conserva geometría, clases básicas, vías férreas y nombres cuando existen. Los campos que HTL no almacena, como carriles, capas y semáforos, requieren otros mosaicos SPRT. El feed acepta mosaicos SPRT 1–6 preparados por separado y usa la versión anunciada por el receptor.

## Arranque administrado en el comma

El manager inicia el feed automáticamente en el comma. Anuncia el puerto UDP 47312
por broadcast en la red local. Al abrir la vista de Honda Hack, aaroad responde
desde su propia dirección y el feed le envía los datos mientras siga enviando
saludos. El descubrimiento también funciona cuando el Civic cambia de IP.

Colocar los mosaicos en `/data/hu_dash/tiles`. El feed lee `IsMetric` y,
cuando `liveMapDataSP` está vigente, envía la calle y el límite de velocidad
publicado por mapd. Para `gpsLocation` de Qualcomm, el lector acepta un fix
vigente con `hasFix` cuando el productor deja la precisión horizontal en cero.
Si el auto está detenido y todavía no hay rumbo utilizable, abre el mapa con el
norte arriba hasta disponer de un rumbo. Consume `/data/hu_dash/navigation.json` cuando existe.

## Ejecución manual para diagnóstico

Con el Civic y el comma en la misma Wi‑Fi, y desde el checkout en el comma:

```sh
python3 -m openpilot.tools.hu_dash.run_feed --tiles-dir /ruta/a/sprt
```

`--peer` permite filtrar por una IP concreta durante el diagnóstico. El emisor usa UDP 47312 y detiene el envío de datos cuando el receptor deja de saludar. La página personalizada de Honda Hack debe estar abierta para que el APK solicite el feed y dibuje el mapa. La marcha, la dirección y el freno se leen de nrdr para la representación. El proceso no usa el canal de Android Auto. `MAPBOX_ACCESS_TOKEN` habilita el proveedor opcional de tráfico; no es necesario para los mosaicos locales.

## Entradas opcionales de ruta y música

`--navigation-file` consume un JSON con `nav` en el formato de aaroad, `route` como pares `[lat, lon]`, `route_id`, y opcionalmente `congestion` por punto y `limit` en m/s.

```json
{"nav":{"type":"turn","modifier":"left","distance":250,"road":"Álvaro Obregón"},"route_id":"test-1","route":[[24.81,-107.39],[24.811,-107.39]],"congestion":[1,2]}
```

`--media-file` consume un JSON con `title`, `artist`, `source`, `status` (playing o paused), `durationMs` y `position` (`ms`, `at` en época Unix en ms, `speed` opcional). `artwork` admite una URL HTTP(S) de carátula. Los productores deben actualizar los archivos mediante reemplazo atómico. Los archivos de más de 10 segundos dejan de publicarse.

Estas entradas ya se pueden probar con datos de ejemplo. La ruta en vivo requiere un productor. El APK integra la música de CarPlay directamente desde AV en el Civic. La entrada de música por JSON queda disponible para pruebas manuales. La ejecución con cereal real, la red entre dispositivos y el montaje de la vista en el Civic quedan pendientes de la prueba en banco. Sin una fuente de ruta, el proceso sigue enviando posición y calles.

Fuentes del protocolo y los proveedores originales: [StarPilot HU feed](https://github.com/trung791997/openpilot/blob/154d242ef0bf3e8f86ac4b847ced64e4b081bad1/openpilot/starpilot/system/starport/hu_feed.py) y [aaroad Feed.java](https://github.com/trung791997/openpilot/blob/154d242ef0bf3e8f86ac4b847ced64e4b081bad1/tools/head_unit/aaroad/src/com/starpilot/aaroad/Feed.java).
