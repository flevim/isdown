# Estado del proyecto (18-11-2026, actualizado)

## Despliegue de clasificación, autodiagnóstico y RUM (10-12-2026)

- **Central:** desplegado desde el árbol de trabajo; `web`, `scheduler` y `sonda` reconstruidos.
  Respaldo del código anterior: `/root/pulso-codigo-antes-sre-20261207-1741.tgz`.
- **Base:** columnas `services.contenido` y `services.render`; tabla `rum_samples`.
- **Sondas Python:** `santiago` (VPS) y `santiago-hogar` (PC) reconstruidas; ambas envían
  `autodiagnostico: ok`.
- **Workers:** los 10 (`isdown-sonda`, `isdown-sonda-1` a `isdown-sonda-9`) desplegados con
  `wrangler@4.173.0`, fragmentos 0–9, Workers Paid (1000/50/6) y secreto existente.
- **Verificado:** `/api/salud` 200; `/api/salud/detalle` con `listo=true` y tres redes votando;
  `/monitor` 200; `/api/rum/resumen` 200.
- **Rollback:** Worker anterior por `wrangler deploy` y código del servidor desde el respaldo.
  La columna y la tabla nuevas son opcionales y no rompen versiones anteriores.

## API para desarrolladores apagada en producción (10-12-2026)

- `PULSO_PUBLIC_API_ENABLED=false` por omisión.
- En producción responden **404**: `/api/v1/*`, `/desarrolladores`, `/api/docs` y `/api/openapi.json`.
- No hay enlaces en la navegación, el pie, los widgets ni el sitemap.
- Mi radar usa la ruta interna `/api/radar` (cabecera `X-Isdown-Internal`), y los widgets usan
  `/api/servicios/{slug}`. Esas rutas no son la API pública.
- Para reactivar la API: `PULSO_PUBLIC_API_ENABLED=true` y reiniciar `web`.

## Modo navegador `auto` y Tribunal Constitucional (10-12-2026)

- Se agregó `render = "auto"`: HTTP primero y navegador solo si la sonda quedó bloqueada.
- `tribunal-constitucional` quedó con `render = "auto"` y `hosts_finales` para
  `www1.tribunalconstitucional.cl`.
- Prueba desde la red residencial con Edge: el navegador siguió el `<meta refresh>` y cargó
  `www1.tribunalconstitucional.cl` (HTTP 200, «inicio - Tribunal Constitucional de Chile», 5,8 s).
- El Worker de Cloudflare sigue viendo un 200 restringido. Un navegador no corre dentro del Worker;
  para medir desde esa red haría falta un navegador en otra ventaja o Browser Rendering.
- Instalación opcional: `requirements-navegador.txt` + `playwright install chromium` (o
  `PULSO_NAVEGADOR_CANAL=msedge` en Windows). El contenedor de sonda necesita ~1 GB para Chromium.

## Sonda de Cloudflare: pasa a consenso (24-11-2026, 17:00 hora de Chile)

- **Decisión del dueño:** `PULSO_PROBE_MODES={"cloudflare":"consenso"}`. El motor vota con tres redes (`cloudflare`, `hogar` y `vultr`) en sus 5 servicios: transbank, mercado-pago, khipu, bancoestado y claveunica.
- **Evidencia de la observación (etapa B):**
  - 2.545 mediciones y 100 % de acuerdo con el VPS y el PC en 525 ventanas de 5 min: ninguna falsa alarma y ninguna caída que se le escapara.
  - CPU de 6 a 7 ms por ejecución (límite de 10 ms en el plan gratis), sin excepciones ni errores.
  - Solo unas 8,5 h válidas: hubo un hueco de 15 h por la caída del central del 23-11, no por el Worker.
  - En la ventana no hubo caídas reales de esos servicios: todavía no la hemos visto detectar una.
- **No ampliar el mismo Worker a 10 servicios:** con 5 ya usa 6 a 7 ms de 10. Para crecer, usar una segunda copia (`cloudflare-2`, `ISDOWN_FRAGMENTO=1`) con su propio presupuesto, que empiece en observación.
- **Respaldo de la configuración:** `/opt/pulso/deploy/central/.env.antes-cloudflare-consenso`.
- **Volver a observación:** `PULSO_PROBE_MODES={"cloudflare":"observacion"}` y `docker compose up -d web scheduler`.
- **Etapa D:** observar entre 24 y 48 h con voto. Si Cloudflare queda «sospechosa» o aparecen desacuerdos sin explicación, volver a observación.

## Resultados

- **41 pruebas automáticas pasan**: reglas de consenso, bloqueos, sitios nunca vistos funcionando,
  picos de reportes, aviso oficial mayor y menor, lentitud, apertura y cierre de incidentes, causa
  común por proveedor (y que un solo afectado no culpe al proveedor), catálogo, páginas, búsqueda
  sin acentos y por alias, API, reportes (límites, origen, campo trampa, IP sin guardar), firma de
  sondas, SSRF, clasificación HTTP, detección de CDN y lectores de páginas oficiales.
- **Prueba real local** (docker-compose, 2 sondas):
  - 74 servicios revisados en 5–9 s por ciclo.
  - 18 páginas oficiales leídas sin errores.
  - 119 dependencias detectadas (por ejemplo, 20 servicios usan el DNS de AWS y 19 dependen de Cloudflare).
  - Estados: 72 funcionan, Zoom en mantenimiento (lo informó su página oficial), Banco de Chile «sin datos».
- **Caso real**: Banco de Chile responde 503 a las sondas desde el primer minuto. En la primera
  versión se anunciaba "caído". Se corrigió: un sitio que nunca respondió bien no se declara caído.
  No se verificó cómo responde a un navegador normal.

## Terminado

- Sonda multi-región con SSRF, clasificación de errores, latencia y detección de CDN.
- Lectores de páginas de estado: Statuspage, Google Cloud, AWS Health y Azure.
- Mapa de dependencias: DNS (NS), alojamiento (ASN) y CDN.
- Motor de estado con consenso, incidentes y causa común por proveedor.
- Sitio público: inicio con búsqueda y filtro por país, página por servicio (estado, motivos,
  mediciones por ubicación, disponibilidad y latencia de 24 h, reportes, página oficial,
  dependencias, servicios que dependen de él, incidentes), incidentes, metodología, sitemap y robots.
- Reportes anónimos con límites.
- API pública JSON.
- docker-compose y guía de despliegue de sondas.

## Agregado el 18-11-2026 (tarde)

- **Rediseño con Hallmark** (tema Wayfind) y colores de estado: rojo caído, ámbar con problemas,
  verde funciona.
- **Barra:** buscador en las páginas internas, franja roja global en caídas grandes, barra
  inferior en celular.
- **Catálogo de 343 servicios** (antes 74), revisados con la sonda real: 263 de 271 nuevos
  respondían bien. Se corrigieron 2 URL y se quitaron Caixa y CFE, que no se pueden verificar
  automáticamente.
- **Panel de administración** `/admin`: contraseña con scrypt, sesión firmada, CSRF, límite de
  intentos y noindex. Lo editado en el panel tiene prioridad sobre los TOML.
- **Reportes por ubicación aproximada** (DB-IP o cabeceras de Cloudflare; la IP no se guarda) y
  aviso "podría ser un problema local" cuando el 60 % o más vienen de un mismo lugar.
- **Señales externas** IODA y Cloudflare Radar (desactivadas por licencia): operador con
  problemas si su red cae; franja global si cae un país.
- **Migración liviana automática** de columnas nuevas (sin Alembic todavía).
- **65 pruebas** pasan.

## Agregado el 19-11-2026

- **65 servicios públicos de Chile** (catálogo total: 408): Tribunal Constitucional y su
  tramitación, Fiscalía, Defensoría Penal, Tricel, TDLC, tribunales tributarios y ambientales,
  Contraloría, Senado, Cámara, BCN, Diario Oficial, superintendencias, Migraciones, PDI,
  Carabineros, Senapred, SHOA, Sismología, Minsal, FUAS, SAE y 8 municipios grandes. Categorías
  nuevas: Justicia y Municipios.
- **Falsas alarmas reales encontradas y corregidas:**
  - Certificados con la cadena incompleta (INDH, ISP, Superir, CFE): ahora cuentan como
    "responde" y se anota; un certificado vencido o de otro dominio sigue siendo falla.
  - Bucle de redirecciones (OVHcloud): es una respuesta del servidor, no una caída.
  - Una sola ubicación con errores (Prime Video) ya no cambia el estado público: hace falta que
    lo confirme otra ubicación, los reportes o una fuente oficial.
  - La lentitud se mide solo con respuestas normales, no con las de "filtra robots".
- **69 pruebas** pasan.

## Listo para publicar (19-11-2026, tarde)

- **Simulacro de caída real** (`python -m pulso.simulacro`): sitio de prueba que se apaga y se
  prende, con tiempos medidos. Primera corrida en local: error 503 detectado como "Con problemas"
  en 125 s y "Caído" en 160 s; vuelve a "Funciona" en 125 s; pico de reportes en 30 s; sitio sin
  respuesta "Caído" en 125 s.
- **Avisos por Telegram** de incidentes (abre, empeora, se cierra) y de problemas del propio Pulso.
- **/api/salud** para un monitor externo y **franja de "datos desactualizados"** si las sondas
  dejan de reportar. Un servicio "Sin datos" ya no cierra su incidente como si estuviera sano.
- **Kit de producción** (`deploy/central`): Caddy con HTTPS automático, sonda local, respaldo
  diario de 14 días y actualización mensual de DB-IP.
- **Kit de sonda remota** (`deploy/sonda/instalar.sh`).
- **Términos, privacidad y contacto** (`/terminos`).
- **Guía de publicación** con costo cero: [publicar.md](publicar.md).
- Márgenes de tiempo ampliados para sondas que revisan cada 2 minutos.
- **81 pruebas** pasan.

## Publicado (19-11-2026, 18:00 UTC)

- **Servidor:** Vultr Santiago, 1 vCPU, 1 GB de RAM y 2,4 GB de swap, US$5 al mes. Ubuntu 24.04,
  firewall (22, 80, 443), SSH solo con llave, fail2ban y actualizaciones automáticas.
- **Dirección:** https://isdown.duckdns.org (certificado de Let's Encrypt automático). La dirección
  anterior, https://<IP-con-guiones>.sslip.io, redirige al dominio nuevo (`PULSO_DOMINIO_ANTERIOR`). Se puede
  cambiar por un dominio propio editando `PULSO_DOMINIO`.
- Código en `/opt/pulso`, configuración en `/opt/pulso/deploy/central/.env` (secretos nuevos,
  distintos de los locales).
- **Primera medición:** 407 servicios; 400 "Funciona" a los 3 minutos. Memoria usada: ~650 MB.
  La CPU queda en ráfagas durante cada ciclo de la sonda y en ~0 % entre ciclos.
- **Falsa alarma corregida:** el ISP (ispch.cl) corta la conexión a los robots aunque funciona en
  el navegador. Se quitó del catálogo.

## Nombre isdown (19-11-2026, noche)

- El sitio público se llama **isdown**. El código sigue llamándose `pulso`, junto con las
  variables `PULSO_*`.
- **Logo:** una línea de latido que cae, en rojo, junto a la palabra «isdown». Está en la barra, en
  `static/favicon.svg` y en `static/logo.svg`.
- **Botón «Actualizar»** en la portada y en cada servicio (recarga la página), con la hora de la
  última actualización.
- **Fuentes visibles** en cada servicio: la URL revisada por las sondas, la página de estado
  oficial que leemos y un enlace a la página de cada proveedor del que depende.
- **Buscador predictivo** (`pulso/buscar.py`, `/api/buscar`): sugiere servicios mientras se
  escribe y tolera errores de tipeo («falabela», «bancoetado»), palabras incompletas, la falta de
  espacios o acentos, la dirección web («bci.cl») y los alias. Se usa con flechas, Enter y Esc.
  En la portada, si no hay coincidencia exacta, muestra «Quizás buscabas».
- **97 pruebas** pasan.

## Paquete 1: portada «Ahora» (19-11-2026, noche)

- **Portada nueva:** resumen (funcionan, lentos, con problemas, caídos), tarjetas de «Fallando
  ahora» (desde cuándo, reportes de la última hora, posible causa, lo que más reportan), «Mis
  servicios» y «Más reportados en la última hora». Los lentos van en una línea aparte, sin tapar
  lo que de verdad falla. La lista completa pasó a `/servicios`; los enlaces viejos `/?q=`
  redirigen ahí.
- **Fijar (★):** guarda servicios en el navegador (localStorage), sin cuenta ni cookies.
- **«¿Es solo a mí?»:** el navegador del visitante intenta conectarse al sitio (fetch `no-cors`) y
  compara con nuestras sondas. Primero comprueba que la persona tenga internet. Solo mide si el
  sitio responde, no si funciona el inicio de sesión o los pagos. La política CSP de las páginas de
  servicio permite `connect-src https:` para esta prueba.
- **Compartir:** botón con el menú nativo del celular o copiar el enlace, e imagen Open Graph de
  1200×630 por servicio (`/og/<slug>.png`, Pillow con la fuente del sitio, en caché 2 min).
- **Falsos «Lento» corregidos:** la sonda del servidor de 1 CPU revisaba 32 sitios en paralelo e
  inflaba sus tiempos. Ahora revisa 12 a la vez (`PULSO_CHECK_CONCURRENCY=12`, ciclo de ~32 s), y
  «Lento» exige 2 ubicaciones de acuerdo, igual que las caídas.
- **103 pruebas** pasan.

## Caída no detectada del Tribunal Constitucional (19-11-2026, 19:30 UTC)

- **Qué pasó:** www.tcchile.cl responde 200 con una página de paso de 91 bytes que redirige por
  HTML (`<meta http-equiv="refresh">`) a www1.tribunalconstitucional.cl. Ese sitio no respondía
  (25 s sin respuesta desde el PC, desde Vultr y en el navegador), pero las sondas solo pedían los
  encabezados de la página de paso y marcaban «Funciona».
- **Corrección:** si una página HTML responde 200 y es chica o no informa su tamaño, la sonda lee
  los primeros 8 KB y sigue el `meta refresh` inmediato (≤ 5 s) como una redirección normal, con
  las mismas protecciones. Ignora los que están dentro de `<noscript>` (Mercado Pago, Facebook,
  Google y X los usan para navegadores sin JavaScript). Una página revisada sin redirección no se
  vuelve a leer en 1 hora. Si la falla ocurre en otro dominio, el detalle lo dice («sin respuesta
  en 10 s en www1.tribunalconstitucional.cl»).
- **Revisión del catálogo:** 7 servicios usan esta redirección (SII, Sernac, Inacap, el TC y
  otros). Ninguno quedó con una falla nueva.
- **106 pruebas** pasan.

## Recuperación parcial del Tribunal Constitucional (26-11-2026, hora de Chile)

- El incidente se detectó a las 09:17 desde las dos redes y se dio por recuperado a las 09:42.
  La red residencial volvió a registrar tiempos de espera agotados desde las 09:43. A las 09:52
  el centro de datos recibió HTTP 200 y la red residencial agotó 10 s al conectar al destino
  `www1.tribunalconstitucional.cl`. La conexión directa al destino reprodujo esa diferencia.
- La ficha muestra **Con problemas** cuando una de las dos redes registra fallas repetidas.
  Una caída corroborada por sondas requiere respuestas recientes de dos redes y el período de
  verificación antes de anunciar una recuperación. Las mediciones muestran hora, resultado y
  diagnóstico observable. El gráfico solo señala el inicio cuando hay una caída detectada en curso.
- **Publicado a las 10:16.** La ficha y la API públicas mostraron «Con problemas» con HTTP 200
  desde el centro de datos y 10 s de espera agotada desde la red residencial. Se comprobó
  también la salud de isdown desde el PC tras actualizar la web y el programador.

## Estilo C y Paquete 2 (19-11-2026, noche)

- **Estilo C, titular de noticia:** papel cálido, titulares con serifa y la interfaz en letra del
  sistema (sin descargar fuentes), barra superior clara y bordes finos. Es una capa al final de
  `estilo.css`. La portada abre con una frase («Todo funciona con normalidad», «BancoEstado está
  caído desde hace 18 min») y una bajada; cada servicio, con su propio titular y los motivos.
- **Lista completa en la portada**, más abajo, con filtro por país y enlaces a cada categoría.
- **Línea de tiempo de cada incidente** en palabras simples: empezó, se confirmó desde 2
  ubicaciones, la gente empezó a reportar, la empresa lo reconoció, posible causa, volvió a
  responder y se cerró. Se ve en el servicio («Lo que está pasando» o «Lo que pasó», 48 h) y en
  `/incidentes`.
- **Mapa esquemático de Chile:** las 16 regiones de norte a sur, coloreadas por reportes de la
  última hora (`pulso/regiones_cl.py`). Está en la portada y en cada servicio con reportes.
- **Efecto dominó:** en la página de un proveedor, árbol con los servicios que dependen de él,
  primero los que fallan. En la portada, la tarjeta de un proveedor caído lo enlaza.
- **Opciones de reporte por servicio** (`pulso/reportes.py`): propias por categoría (banco:
  transferencias y tarjeta; teleco: sin internet, sin señal) y por servicio (Instagram: historias
  y reels). El servidor rechaza opciones de otro servicio.
- **«Otro problema» con texto:** hasta 200 caracteres; se ocultan correos, teléfonos, RUT y
  enlaces. Solo se ve en `/admin/reportes`, donde se puede borrar el texto (el reporte sigue
  contando). Nunca sale en el sitio ni en la API.
- **117 pruebas** pasan.

## Paleta blanca, modo oscuro y falsa alarma de Prime Video (19-11-2026, noche)

- **Paleta 2, blanco limpio:** fondo blanco, texto casi negro, líneas grises finas y color solo
  para el estado.
- **Modo oscuro automático** (`prefers-color-scheme`): fondo #141517 y colores de estado más
  claros. El mapa de Chile mezcla su rojo con el fondo para verse bien en los dos modos.
- **Prime Video aparecía «Caído» sin estarlo:** Amazon responde 503 con su página genérica
  («Website Temporarily Unavailable») a la mitad de las peticiones de robots y 200 a los
  navegadores, en el mismo segundo (medido: 6 de 12 contra 0 de 12). Las páginas anti-robots
  conocidas (Amazon, Incapsula, Cloudflare challenge, DataDome, PerimeterX) ahora cuentan como
  «responde, pero filtra robots», igual que un 403. No se disfraza a la sonda de navegador. Una
  caída real de esos sitios se detecta por reportes y por la página oficial.
- **119 pruebas** pasan.

## Tema negro definitivo (19-11-2026, noche)

- **Siempre oscuro, para todos.** Tiene tres capas de profundidad (fondo #0d0e10, superficie #16181c
  y elevada #1e2126) y el color reservado al estado. Contraste medido: texto 17,5:1, secundario
  9,8:1, tenue 6,4:1 y rojo 6,4:1 sobre el fondo (AA exige 4,5:1).
- **Portada:**
  - Barra de color sobre el titular según el estado general (verde, ámbar o rojo).
  - «En vivo» con un punto que late (se detiene con «reducir movimiento»).
  - Cifras grandes: funcionan, con problemas y caídos.
  - La pestaña del navegador muestra «(2) …» cuando hay fallas.
- **Placas negras** con una franja del color del estado. El botón principal va en blanco y las
  opciones de reporte se pintan de rojo al pasar el mouse.
- **Caja de estado del servicio con datos:** disponibilidad de 24 h, respuesta (mediana de las
  ubicaciones), última revisión, una barra de 24 h en bloques de 30 min y el estado de cada
  ubicación.
- **El mapa de Chile sin reportes** se muestra atenuado.

## Pendiente (en orden sugerido)

1. **Publicar siguiendo [publicar.md](publicar.md)** y observar 1 a 2 semanas sin difundir.
2. **Dominio propio y CDN** cuando haya visitas. Probar carga.
3. **Descargar la base DB-IP** y activar `PULSO_GEO_SOURCE=dbip` (o usar Cloudflare).
4. **Pedir permiso a IODA**, o decidir el uso no comercial de Cloudflare Radar.
5. **Revisar a mano** los servicios que responden 404/5xx a robots (Getnet, Naranja X, Banco
   Provincia, Movistar Colombia) y los que queden en "Sin datos".
6. **Alertas por correo** para quien se suscriba a un servicio (puente hacia el plan para empresas).
7. **Formulario público "pide un servicio"**, que llegue al panel.
8. **Migraciones con Alembic** y respaldo de la base (hoy hay una migración liviana que solo agrega columnas).
9. **Resúmenes con IA** de cada incidente (opcional; hoy hay un resumen por plantilla).
10. **Robustez ante saltos de reloj**: en la prueba, el reloj de la VM de Docker saltó ~3 min.
11. **Revisión legal** de los textos públicos (aviso de responsabilidad, uso de marcas).
