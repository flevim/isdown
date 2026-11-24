# Rediseño «Network Observatory» con material Vantage (rama `rediseno-observatory`, 24-11-2026)

> **Segunda vuelta, por pedido del dueño:** los botones y el estado «caído» no convencían. Se cambió el
> material al tema **Vantage** de Hallmark:
> - fondo azul-negro y tinta de acero;
> - Geologica alojada en el sitio;
> - botones en píldora (cobalto eléctrico para la acción principal: es el color de marca, elegido por el dueño en lugar del lima de Vantage; el favicon y el logo también pasan a cobalto);
> - cada sección en su propia superficie, para que se vea dónde empieza y termina;
> - marcos con esquinas;
> - el grafo hecho de puntos, con un barrido;
> - el estado de cada ficha como una cifra medida, con cronómetro y un corte de puntos de 24 h que marca cuándo empezó la falla.
>
> La estructura, los datos y las rutas no cambiaron.

**Estado:** desplegado en producción el 24-11-2026 a las 16:44 (hora de Chile), con autorización del dueño. `main` se adelantó hasta la rama `rediseno-observatory`.

Respaldos previos en el servidor:
- código: `/root/pulso-codigo-antes-rediseno.tgz`;
- base: `respaldos/pulso-antes-rediseno.sql.gz`.

**Para volver atrás:**

```bash
ssh -i ~/.ssh/<llave-ssh> root@<IP-del-servidor> 'cd /opt/pulso && tar -xzf /root/pulso-codigo-antes-rediseno.tgz && cd deploy/central && docker compose up -d --build'
```

## Tercera vuelta: experiencia (24-11-2026)

1. **Acción principal según el estado.** Si el servicio está caído, con problemas o lento, el botón principal es «Me pasa a mí, reportar»: baja al formulario y deja el foco en la primera opción. Si funciona, el botón principal vuelve a ser «Agregar a mi radar».
2. **Estado «Volvió».**
   - En la ficha: «X volvió a funcionar» y «Volvió hace 9 min. Estuvo caído 45 min.», con enlace al incidente.
   - En la portada: «Volvieron hace poco», con lo recuperado en las últimas 2 horas.
   - Usa la hora de recuperación del incidente (`incidentes.recuperacion`).
3. **Nombres públicos de las sondas.** «santiago», «santiago-hogar» y «cloudflare» se muestran como «centro de datos de Santiago», «red residencial de Santiago» y «red de Cloudflare». Lo resuelven los filtros `ubicacion` y `publico` (`pulso/web/app.py`) a partir de la red asignada a cada sonda. La API no cambia.
4. **Redacción.**
   - «lo normal es 0,0», con coma decimal.
   - «X está caído (recién detectado)» en vez de «desde hace menos de 1 min».
5. **Tiempos que avanzan solos.** Los `<time data-hace>` se actualizan cada 30 s sin recargar.
6. **Portada móvil más corta.** Bajo 52rem, el directorio completo se reemplaza por «Ver los 407 servicios, con filtros»; la página pasa de unos 10.500 px a unos 4.400 px.

Pruebas nuevas en `tests/test_ux.py`.

## Direcciones exploradas

| Dirección | Qué aporta | Qué se descartó |
|---|---|---|
| Network Observatory | Grafo de red en vivo en la portada, núcleo con el reparto de estados, pulsos de medición | Brillos, glassmorphism y animación permanente sin significado |
| Technical Minimalism | Tipografía sans del sistema, cifras y horas en mono, bordes finos, una superficie por nivel | Tarjetas grandes idénticas, sombras, serifa de titulares |
| Modern Operations Center | «Fallando ahora» como feed denso, directorio con filtros de estado, líneas de tiempo | Paneles tipo NOC con demasiados números juntos |

Se combinaron: el observatorio da la portada, el minimalismo da el sistema y el centro de operaciones da la densidad de listas.

## Qué cambió

- **Portada:** titular de noticia, buscador, barra de reparto y cifras (con contadores que solo cambian cuando llegan datos nuevos) junto al **grafo en vivo**.
  - El grafo incluye 13 servicios clave reales y suma los que estén fallando.
  - El color de cada nodo viene del motor y se actualiza cada minuto.
  - Una ficha aparece al pasar el puntero, enfocar con teclado o tocar.
  - Las líneas punteadas son solo dependencias detectadas por DNS (tabla `dependencies`). Nunca se inventan.
  - Sin datos frescos no hay pulsos.
- **«Fallando ahora»:** feed con el estado, el nombre y la evidencia separada por fuente: medición isdown, reportes de personas y fuente oficial.
- **Pagos:** recorrido «¿Dónde puede fallar un pago?» con cuatro etapas: cliente, comercio, pasarela y banco o procesador.
  - Cada etapa dice qué se mide y qué no.
  - Las pasarelas muestran su estado oficial por función.
- **Directorio:** filtros por país y por estado, también sin JavaScript (`/servicios?estado=caido`). Filas densas con la forma del estado.
- **Ficha de servicio:** cabecera de estado con las fuentes por separado, navegación interna, gráficos con ejes y un explorador de intervalos de 5 minutos con tabla accesible.
- **Incidentes:** lista y detalle reorganizados con el mismo sistema.
- **Sistema:** `tokens.css` (color, tipo, espacio, forma, movimiento), `base.css` e `interfaz.css` (componentes). Hay un módulo por página: `observatorio`, `pagos-observatorio`, `directorio-observatorio` y `ficha-observatorio`. Las reglas están en `design.md`, en la raíz.
- **Datos de demostración:** `scripts/vista_demo.py normal|incidente|sin_datos` llena una base SQLite local y deja que el motor real calcule los estados. Se niega a correr contra PostgreSQL.

## Verificación

- **Pruebas:** 233 de Python pasan (las 232 originales sin tocar, más una nueva del filtro de estado). Las 19 del Worker pasan.
- **Navegador (Chrome sin interfaz):** 7 páginas × 6 anchos (360, 390, 768, 1024, 1440 y 1920 px). Ninguna desborda horizontalmente y no hubo errores de JavaScript.
- **Estados revisados:** incidente (3 caídos, 1 con problemas, 3 lentos, aviso de pagos), todo funciona, datos desactualizados (motor detenido) y sin conexión con isdown (aviso y se conserva lo último conocido). También el movimiento reducido: no hay pulsos ni animaciones.
- **Rendimiento local (1440 px):**
  - Portada: LCP 220 ms, 325 KB y 12 peticiones.
  - Ficha: LCP 204 ms.
  - Pagos: LCP 136 ms.
  - El widget pesa 3 KB.
  - El JS nuevo es `red.js` (12 KB) y `ficha-observatorio.js` (4 KB), sin bibliotecas.
- **Revisión Hallmark:** se corrigieron las etiquetas tipo «eyebrow», los guiones como valor vacío, las cifras sin ancho fijo y los botones de reporte a 320 px.
  - Lo que queda son falsos positivos: parciales Jinja revisados sin `base.css`, y los tokens propios del widget en `embed.css`.
- **Capturas:**
  - `antes/`: estado original.
  - `despues/`: 42 capturas nuevas y `metricas.json`.
  - `verificar.mjs`: repite la revisión.

## Decisiones técnicas

- Sin frameworks: Jinja2, CSS y JS nativo. Las animaciones usan Web Animations API y solo animan `transform` y `opacity`. Se pausan con la pestaña oculta o el grafo fuera de pantalla.
- La CSP no cambió (`style-src 'self'`). Las barras proporcionales son SVG con atributos, no estilos en línea.
- Una sola consulta nueva y liviana: las dependencias de los nodos visibles en la portada, y el estado web de las 3 pasarelas en `/pagos/chile`. El navegador no hace peticiones extra: el grafo se alimenta del mismo `/api/estado` que ya se pedía cada minuto.
- El estado nunca depende solo del color. Cada estado tiene su palabra y su forma: círculo funciona, triángulo con problemas, cruz caído, anillo sin datos.

## Backlog

1. Mini barras de disponibilidad en el directorio. Requiere un resumen diario precalculado por el programador, para no consultar 407 × 288 agregados por visita.
2. Recorrido de pagos por pasarela con su propio estado en cada etapa (hoy la etapa «pasarela» resume las tres).
3. Portada móvil más corta: plegar el directorio completo detrás de «Ver los 407 servicios».
4. Revisar en producción la etiqueta «407 servicios» del núcleo a 1024 px, y las dependencias reales que se dibujen.
5. Consolidar `estilo.css` como un solo índice de módulos y retirar los estilos del panel de administración que siguen heredados.
6. Probar con lector de pantalla real (NVDA y VoiceOver) la ficha del grafo y el explorador de intervalos.

## Para publicar (requiere tu autorización)

Fusionar la rama en `main`, desplegar como en las fases anteriores (respaldo previo en el servidor) y revisar la portada con datos reales.
