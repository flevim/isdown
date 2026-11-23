# Fuentes de datos y licencias

Revisado el 18-11-2026. Antes de cobrar por Pulso (publicidad, plan para empresas), vuelve a revisar
cada condición: un uso "no comercial" deja de serlo cuando hay ingresos.

| Fuente | Para qué | Licencia / condiciones | Estado en Pulso |
|---|---|---|---|
| Sondas propias | Disponibilidad y latencia de cada servicio | Datos propios. Una petición liviana por minuto por región, con User-Agent identificado | Activa |
| Páginas de estado oficiales (Statuspage, Google Cloud, AWS Health, Azure) | Lo que informa cada empresa | Páginas públicas; se leen cada 2 min y se cita la fuente | Activa |
| Team Cymru IP→ASN (DNS) | Mapa de dependencias (alojamiento) | Servicio público gratuito por DNS | Activa |
| Reportes de usuarios | Picos de reportes y dónde ocurren | Datos propios; sin IP ni cookies | Activa |
| RSS de La Tercera, Cooperativa y Diario Financiero | Enlaces recientes sobre fallas en servicios seleccionados | Canales publicados por los propios medios. Se muestra el titular, la fecha y un enlace directo | Cobertura editorial |
| **DB-IP City Lite** | Ciudad/región aproximada de cada reporte | **CC BY 4.0**: gratis, también comercial, con mención "IP Geolocation by DB-IP" y enlace a db-ip.com en las páginas que usan el resultado (Pulso lo muestra en "Dónde reportan"). Base mensual, menos precisa que la pagada. [Descarga](https://db-ip.com/db/download/ip-to-city-lite) | **Lista para activar**: falta descargar la base (`python scripts/descargar_geoip.py`) y poner `PULSO_GEO_SOURCE=dbip` |
| Cabeceras de ubicación de Cloudflare (`cf-ipcountry`, `cf-region`, `cf-ipcity`) | Alternativa a DB-IP si el sitio está detrás de Cloudflare | Parte del servicio de Cloudflare ("Add visitor location headers") | Opcional: `PULSO_GEO_SOURCE=cloudflare`, **solo** si el origen acepta tráfico únicamente desde Cloudflare |
| **IODA** (Georgia Tech) | Caídas de internet por país y por red (ASN) | Las respuestas de su API dicen "Copyright Georgia Tech Research Corporation. All Rights Reserved"; el catálogo de CAIDA indica licencia "Not Provided". [Sitio](https://ioda.inetintel.cc.gatech.edu/) · [CAIDA](https://catalog.caida.org/dataset/ioda) | **Desactivada.** Pide permiso a sus autores antes de activar (`PULSO_IODA_ENABLED=true`) |
| **Cloudflare Radar** (anotaciones de caídas) | Caídas de internet por país y operador | Datos de la API bajo **CC BY-NC 4.0** (sin uso comercial); requiere token gratuito de Cloudflare. [Acerca de Radar](https://radar.cloudflare.com/about) · [Docs](https://developers.cloudflare.com/radar/) | **Desactivada.** Se activa con `PULSO_CLOUDFLARE_RADAR_TOKEN` solo mientras Pulso no tenga ingresos |

## Cómo se usan las señales externas

- Una caída en la **red (ASN) de un operador** del catálogo lo pone "Con problemas", con el motivo
  y la fuente ("IODA detecta una caída en la red de Movistar Chile (AS7418) desde las 14:02 UTC").
- Una caída de **todo un país** aparece en la franja roja de todas las páginas.
- La página **Incidentes** lista las señales de los últimos dos días con enlace a la fuente.
- Combinadas con la ubicación de los reportes, permiten decir "Movistar con problemas; la mayoría
  de los reportes vienen de Valparaíso".

## Cobertura de prensa

El programador consulta cada cinco minutos los RSS de [La Tercera](https://www.latercera.com/arc/outboundfeeds/rss/?outputType=xml),
[Cooperativa](https://www.cooperativa.cl/noticias/site/tax/port/all/rss_3___1.xml) y
[Diario Financiero](https://www.df.cl/noticias/site/list/port/rss.xml). La ficha muestra enlaces de
las últimas seis horas cuando el titular describe una falla y corresponde al servicio. Por ejemplo,
para Mercado Pago Chile exige una referencia a pagos online y a Chile. El cálculo de estados usa las
sondas, reportes y avisos oficiales. La búsqueda pública general de Bluesky respondió 403 desde el
entorno de verificación, por lo que se dejó fuera del lector.

Los ASN de los operadores del catálogo se verificaron contra Team Cymru el 18-11-2026. No se
incluyeron los de WOM ni Claro Argentina porque no se pudo confirmar a qué red corresponden.
