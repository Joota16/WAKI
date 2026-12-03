# Medición local de WAKI — 7 de noviembre de 2026

Entre las 21:50:43 y las 21:52:56 (hora de Lima) se midió una instancia local de
WAKI con SQLite temporal. Los resultados corresponden a esta ejecución y a esta
muestra.

## Resultados

| Indicador | Resultado | Alcance |
|---|---|---|
| Consultas HTTP correctas | **100 %: 1.000 de 1.000** | Seis rutas, con hasta 10 solicitudes simultáneas |
| Tiempo de respuesta HTTP | **Mediana: 10,502 ms; percentil 95: 20,485 ms** | Respuesta del servidor por HTTP local |
| Sondeos de salud correctos | **100 %: 120 de 120** | Un sondeo por segundo durante aproximadamente dos minutos; comprueba servidor y conexión con SQLite |
| Recuperación de reportes offline | **100 %: 100 de 100** | Reportes con una fotografía, registrados mediante el formulario y sincronizados al recuperar la conexión |
| Duplicados por identificador de envío | **0** | Una fila en SQLite por cada identificador de los 100 reportes |

La tasa de sondeos correctos es una observación breve del entorno local.

### Recuperación offline por escenario

| Escenario | Reportes recuperados íntegros | Tiempo hasta recibir el lote completo tras reconectar |
|---|---|---|
| Abrir el formulario desde caché sin red y reconectar | 30 de 30 | 41,892 s |
| Cerrar y reabrir la página sin red y reconectar | 30 de 30 | 30,091 s |
| Cerrar y reiniciar el navegador, abrir sin red y reconectar | 40 de 40 | 45,058 s |

Se verificó que los reportes no hubieran llegado al servidor durante la
desconexión, que conservaran sus fotografías en el navegador y que mantuvieran
sus identificadores al reabrir la página o reiniciar el navegador. Después de
reconectar se observaron los reintentos de la aplicación, sin pulsar reintentar
ni invocar manualmente el envío.

La comprobación de integridad comparó el texto de la observación, la condición
seleccionada, la fecha original y el hash SHA-256 de la fotografía almacenada
contra el JPEG normalizado esperado.

Los tiempos anteriores corresponden a lotes completos, no son percentiles por
reporte. Son compatibles con el mecanismo de espera y reintento de la aplicación.

## Condiciones de la medición

- Linux, Python 3.12.3, Playwright 1.64.1 y Google Chrome 151.0.7922.71.
- Un proceso de Uvicorn, HTTP sobre `127.0.0.1` y SQLite inicialmente vacío.
- SENAMHI, inferencia de IA y notificaciones desactivados. No se midieron esos
  servicios, el hardware IoT, la batería, el servidor publicado ni su red.
- La carga HTTP se realizó antes de crear los reportes: no mide el rendimiento
  con una base de datos grande. Se excluyeron seis consultas de calentamiento.
- Rutas: `/api/health`, `/api/reports`, `/api/cameras/chillon-01/latest`,
  `/api/hydrology/chillon`, `/` y `/reportar`. Se comprobó el código HTTP y un
  contenido esperado para cada ruta, no solo la existencia de una respuesta.
- Navegador con una ventana de 390 × 844 píxeles: es una simulación del tamaño
  de pantalla móvil, no una prueba en un teléfono físico.
- Una fotografía JPEG sintética de 640 × 480 por reporte. Se utilizó el
  formulario real; el guardado offline no se sustituyó por llamadas directas
  a la base de datos o a la API.
- El formulario se preparó inicialmente con conexión. La desconexión se simuló
  con Playwright. Se desactivó Background Sync para observar el mecanismo de
  reintento con la página abierta; no se midió recuperación automática con el
  navegador completamente cerrado.

## Hallazgo en las pruebas de navegador existentes

Al habilitar los 12 casos de `tests/browser/test_offline_reports.py`, **9 pasaron
y 3 fallaron**. Se conserva la salida en
[browser-results-2026-11-07.xml](browser-results-2026-11-07.xml).

En esta combinación de Chrome y Playwright, después de navegar al formulario
desde caché, `navigator.onLine` volvió a indicar `true` aunque la red continuara
bloqueada. Esto se reprodujo en una comprobación adicional: el servidor no
recibió el reporte, el navegador conservó la foto y registró un intento fallido.
Dos casos exigían cero intentos durante la desconexión y otro exigía un único
intento total. Esas expectativas no se cumplieron.

La medición posterior de 100 reportes conservó este comportamiento, sin cambiar
la aplicación ni falsear `navigator.onLine`, y verificó su recepción efectiva
tras los reintentos.

## Evidencias y reproducción

- [Resumen de la ejecución en JSON](system-metrics-2026-11-07.json).
- [1.000 consultas HTTP individuales](system-metrics-2026-11-07.http.jsonl).
- [120 sondeos individuales](system-metrics-2026-11-07.health.jsonl).
- [Comprobación individual de 100 reportes](system-metrics-2026-11-07.offline.jsonl).
- [Script de medición](../../scripts/measure_system.py).

Se instalaron las herramientas de navegador en `/tmp/waki-pitch-deps`, sin
modificar las dependencias instaladas del proyecto. El comando utilizado fue:

```bash
PYTHONPATH=/tmp/waki-pitch-deps:. .venv/bin/python scripts/measure_system.py \
  --output docs/validation/system-metrics-2026-11-07.json
```


