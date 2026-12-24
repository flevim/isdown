# Documentación

Índice de los documentos de isdown (código: `pulso`). Para una visión general del proyecto, ver el
[README principal](../README.md).

## Producto y arquitectura

- [arquitectura.md](arquitectura.md): piezas del sistema (sondas, web, programador, motor de estado, fuentes) y reglas con que se decide cada estado.
- [producto.md](producto.md): funciones de autoservicio publicadas: Mi radar, widgets, API v1, documentación y métricas.
- [piloto-pagos.md](piloto-pagos.md): piloto privado de Webpay Plus y cómo comparar un incidente con un período normal.

## Cómo decide el estado

- [evidencias-y-consenso.md](evidencias-y-consenso.md): taxonomía de evidencias, consenso entre sondas, circuit breaker y failover, para no contar como caída lo que es una limitación de la sonda.
- [fuentes.md](fuentes.md): fuentes de datos, sus licencias y condiciones de uso.

## Sondas y Cloudflare

- [sonda-cloudflare-completa.md](sonda-cloudflare-completa.md): sonda en Cloudflare Workers (plan Paid) que mide todo el catálogo activo cada minuto.
- [rum-y-navegador.md](rum-y-navegador.md): modo navegador honesto por servicio y muestra anónima de la experiencia real (RUM).

## Operación y despliegue

- [guia-operacion.md](guia-operacion.md): catálogo, panel de administración, ubicación de reportes y simulacro de caída.
- [despliegue.md](despliegue.md): servidor central, sondas por país y costos.
- [publicar.md](publicar.md): guía para publicar el sitio con costo cero: servidor, sondas, avisos por Telegram, respaldo y monitor externo.

## Historia y notas internas

- [estado.md](estado.md): historial de lo hecho, por fecha, y lista de pendientes.
- [TRASPASO.md](TRASPASO.md): documento de traspaso para seguir el proyecto con otra persona o modelo: prompt de arranque, línea base y backlog.
- [fase1-confiabilidad.md](fase1-confiabilidad.md): auditoría de la fase 1 de confiabilidad, decisiones y operación.
- [mejora-sre-sondas-2026-12.md](mejora-sre-sondas-2026-12.md): diseño de mejora de las sondas y del estado público (diciembre de 2026).
- [rediseno/](rediseno/README.md): bitácora del rediseño visual, con capturas de antes y después.
- [sonda-cloudflare-50.md](sonda-cloudflare-50.md): histórico, reemplazado por [sonda-cloudflare-completa.md](sonda-cloudflare-completa.md). Describe la variante gratuita de 50 servicios.
