# Registro de cambios

Todos los cambios relevantes del proyecto se anotan aquí. El formato sigue
[Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).

## [0.1.0] - 2026-12

Primera versión publicada. Más detalle por fecha en [docs/estado.md](docs/estado.md).

### Agregado

- Sondas con protección contra SSRF, clasificación de errores, medición de latencia y detección de CDN. Las sondas Python usan el protocolo v2 con firma.
- Sonda en Cloudflare Workers que vota en el consenso junto con las demás redes ([docs/sonda-cloudflare-completa.md](docs/sonda-cloudflare-completa.md)).
- Lectores de páginas de estado oficiales (Statuspage, Google Cloud, AWS Health y Azure) y mapa de dependencias por DNS, alojamiento y CDN.
- Motor de estado con consenso entre sondas, incidentes y causa común por proveedor ([docs/arquitectura.md](docs/arquitectura.md)).
- Evidencias, consenso con restricciones, circuit breaker y failover, para no contar como caída las limitaciones de una sonda ([docs/evidencias-y-consenso.md](docs/evidencias-y-consenso.md)).
- Sitio público: portada con búsqueda y filtro por país, ficha por servicio, incidentes, metodología, sitemap y robots, con rediseño visual propio ([docs/rediseno/README.md](docs/rediseno/README.md)).
- Reportes anónimos con límites y sin guardar la IP.
- Mi radar (favoritos sin cuenta), widgets, API v1 y métricas ([docs/producto.md](docs/producto.md)). La API para desarrolladores está apagada en producción y las alertas públicas de Telegram también.
- Estado de pagos en Chile y piloto privado de Webpay Plus ([docs/piloto-pagos.md](docs/piloto-pagos.md)).
- Avisos al operador por Telegram, incluidos los problemas parciales de pagos y las caídas de 10 minutos que no cumplen la regla pública.
- Modo navegador por servicio (`render = "browser"` o `"auto"`) y muestra anónima de la experiencia real (RUM) ([docs/rum-y-navegador.md](docs/rum-y-navegador.md)).
- Clasificación de contenido y autodiagnóstico de las sondas.
- Despliegue con Docker, guía para publicar con costo cero y respaldo con reintento ([docs/publicar.md](docs/publicar.md), [docs/despliegue.md](docs/despliegue.md)).
- Pruebas automáticas y flujo de integración continua en GitHub Actions.

### Corregido

- Congelamiento de la web por consultas bloqueantes dentro de funciones `async`.
- Caída no detectada del Tribunal Constitucional.
- Un sitio que nunca respondió bien a las sondas ya no se declara caído: queda «sin datos».

### Cambiado

- Las horas se muestran en hora de Chile y se guardan en UTC.
