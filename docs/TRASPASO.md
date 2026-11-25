# Traspaso de isdown (código: Pulso) — 20-11-2026

Este documento sirve para seguir el proyecto con otro modelo o persona. Tiene tres partes:

1. **Prompt de arranque**: cópialo tal cual en la nueva conversación.
2. **Baseline**: cómo está todo hoy.
3. **Backlog**: lo que falta, en orden.

Los detalles completos están en [estado.md](estado.md) (historial por fecha), [arquitectura.md](arquitectura.md),
[fuentes.md](fuentes.md) y [publicar.md](publicar.md).

---

## 1. Prompt de arranque

```text
Eres mi compañero técnico en "isdown", un sitio público tipo "¿Está caído X?" para Chile y
Latinoamérica (bancos, apps, gobierno, telecos, proveedores de internet). Ya está publicado en
https://isdown.duckdns.org. El código está en C:\Users\flevin\Documents\Pulso (el paquete Python se
llama "pulso"; la marca pública es "isdown").

Antes de hacer nada:
1. Lee docs/TRASPASO.md completo (baseline y backlog), luego docs/estado.md y docs/arquitectura.md.
2. Corre las pruebas: .venv/Scripts/python.exe -m pytest -q  (deben pasar 189) y
   cd probe-cloudflare && node --test  (deben pasar 19).
3. Revisa que el sitio responda: https://isdown.duckdns.org/api/salud (debe decir "ok": true).

Cómo trabajo contigo:
- Respóndeme siempre en español, claro y sin jerga; explícame las decisiones como a alguien que
  aprende, pero breve.
- Diseño sobrio: nada de pills, badges ni adornos con "look de IA". El sitio es siempre oscuro, con
  "placas" negras para el estado y color solo para el estado (verde funciona, ámbar con problemas,
  rojo caído). Titulares tipo noticia con serifa.
- Verifica en el sitio real después de publicar (navegador o curl) y muéstrame capturas cuando
  cambies algo visual.
- Reglas del motor de estado: conservadoras. Nunca anunciar "Caído" sin 2 ubicaciones de acuerdo o
  la empresa declarándolo. Un 403/429, un bucle de redirecciones o una página anti-robots
  (Amazon, Incapsula, Cloudflare challenge…) es "responde", no caída. No disfrazar la sonda de
  navegador para saltarse bloqueos.
- Secretos: nunca los pidas ni los muestres en el chat. Viven en .env (local) y en
  /opt/pulso/deploy/central/.env (servidor). Cuando debas moverlos, hazlo con comandos que no los
  impriman.
- No crees cuentas a mi nombre ni hagas pagos; guíame y yo lo hago.
- Antes de cambios grandes, propón el plan corto; para cambios chicos, hazlo y cuéntame.

Empieza por decirme en 5 líneas qué entendiste del estado actual y cuál es la primera tarea del
backlog que recomiendas.
```

---

## 2. Baseline (estado al 20-11-2026)

### Producto

- **Sitio público** https://isdown.duckdns.org. La dirección vieja `https://<IP-con-guiones>.sslip.io`
  redirige ahí.
- **407 servicios** activos de Chile, Argentina, México, Perú, Colombia, Brasil y globales, en 20
  categorías. Están en `catalog/*.toml` y se editan también desde el panel `/admin` (lo del panel
  tiene prioridad).
- **Portada «Ahora»**, de arriba abajo:
  1. Barra de estado global (verde, ámbar o rojo), «En vivo» con punto que late, titular en una
     frase y bajada.
  2. Buscador predictivo y cifras grandes (funcionan, con problemas, caídos).
  3. «Fallando ahora», en tarjetas negras.
  4. «Mis servicios» (estrella, guardada en `localStorage`), «Más reportados en la última hora» y
     el mapa esquemático de Chile por región.
  5. Directorio de los 407 servicios en cajas por categoría, con cuatro servicios por vista previa,
     expansión individual o total y filtro por país. «Ir al directorio» enlaza desde arriba.
  6. La pestaña del navegador muestra «(n) …» cuando hay fallas.
- **Página de servicio `/s/<slug>`**:
  - Titular y motivos, con Actualizar, Fijar y Compartir, y la URL revisada y la página oficial.
  - Placa negra de estado: disponibilidad 24 h, respuesta, última revisión, barra de 24 h y
    estado por ubicación.
  - Opciones de reporte propias del servicio, y «Otro» con texto que solo ve el panel.
  - «¿Es solo a mí?» (prueba desde el navegador con `fetch no-cors`).
  - Línea de tiempo del incidente («Lo que pasó» o «Lo que está pasando»).
  - Reportes de 24 h y mapa de Chile.
  - Mediciones, gráficos de 24 h, página oficial y dependencias.
  - Efecto dominó en las páginas de proveedores.
  - Imagen para compartir: `/og/<slug>.png` (Pillow).
- **Otras páginas:** `/servicios` (lista con búsqueda), `/incidentes` (con su línea de tiempo),
  `/metodologia`, `/terminos`, `/api/estado`, `/api/servicios/<slug>`, `/api/buscar?q=`,
  `/api/salud`, `/sitemap.xml` y `/robots.txt`.
- **[Estado de pagos en Chile](https://isdown.duckdns.org/pagos/chile)**, con fichas de Webpay Plus,
  Mercado Pago Chile y Khipu. Muestra avisos oficiales por función y alcance, la última consulta,
  las mediciones del sitio y los reportes por etapa del pago. El historial solo presenta como
  resueltos los avisos cerrados por el proveedor.
- **Panel `/admin`**: catálogo (agregar, editar, desactivar) y `/admin/reportes`, con los textos de
  «Otro» (se pueden borrar).
- **Avisos por Telegram** al operador (bot @PulsoAlertsBot): cuando se abre, empeora o se cierra un
  incidente, y cuando las sondas dejan de reportar o vuelven.

### Arquitectura (resumen)

- Python 3.12, FastAPI con plantillas Jinja2 renderizadas en el servidor (por SEO), SQLAlchemy 2 y
  PostgreSQL 18.
- **`pulso/checker.py`** (sondas) revisa cada URL cada 60 s:
  - Protección SSRF (solo IP públicas, IP fijada, SNI, puertos 80 y 443).
  - Pide HEAD y, si hace falta, GET.
  - Sigue redirecciones, incluidas las `meta refresh` fuera de `<noscript>`.
  - Si la cadena del certificado está incompleta, reintenta sin verificarla.
  - Detecta páginas anti-robots.
  - Firma los envíos con HMAC.
- **`pulso/status.py`** (motor de estado) usa consenso entre ubicaciones, picos de reportes,
  páginas oficiales, causa común por proveedor e incidentes con hitos en la línea de tiempo.
- **`pulso/scheduler.py`** ejecuta las tareas periódicas: estado (30 s), vigía, oficiales,
  agregados, dependencias, retención y geoip.
- Módulos de la web y el producto:
  - `pulso/web/app.py`: rutas.
  - `pulso/web/admin.py`: panel.
  - `pulso/buscar.py`: búsqueda tolerante a errores.
  - `pulso/reportes.py`: opciones por servicio y limpieza del texto.
  - `pulso/regiones_cl.py`: regiones de norte a sur.
  - `pulso/web/og.py`: imagen para compartir.
- **Diseño:** `pulso/web/static/estilo.css` tiene **capas superpuestas** (Wayfind original → estilo
  C → paleta blanca → tema negro definitivo al final). **La última capa manda.** Ver la deuda
  técnica en el backlog.
- **Pagos:** `pulso/pagos.py` define componentes y alcance. El programador consulta las tres fuentes
  cada 2 min y la ficha marca la lectura como desactualizada a partir de los 8 min. Los estados
  generales de las páginas oficiales se excluyen del cálculo de disponibilidad para esas pasarelas.
- **Cobertura editorial:** `pulso/sources/noticias.py` consulta tres RSS chilenos. Las fichas muestran
  el enlace y la hora de las notas pertinentes. El motor sigue evaluando las señales operativas.
- **Pruebas:** 135 en `tests/` (`conftest.py` fuerza un entorno de pruebas sin secretos reales).

### Infraestructura

| Pieza | Dónde | Notas |
|---|---|---|
| Servidor central | Vultr Santiago, 1 vCPU / 1 GB / 2,4 GB swap, US$5/mes, IP `<IP-del-servidor>` | Ubuntu 24.04, ufw (22/80/443), SSH solo con llave, fail2ban, actualizaciones automáticas |
| Código en el servidor | `/opt/pulso` | Compose en `/opt/pulso/deploy/central` (db, web, scheduler, sonda, caddy, respaldo) |
| HTTPS | Caddy + Let's Encrypt automático | `PULSO_DOMINIO=isdown.duckdns.org`, `PULSO_DOMINIO_ANTERIOR` redirige |
| Dominio | DuckDNS `isdown` → `<IP-del-servidor>` | Cuenta del usuario. **No usar "update ip" desde casa**: pondría la IP del hogar |
| Sonda 1 | `santiago` (en el mismo Vultr) | `PULSO_CHECK_CONCURRENCY=12` (con 32 inflaba latencias) |
| Sonda 2 | `santiago-hogar`, en el PC del usuario | `deploy/sonda`, proyecto compose `pulso-sonda-prod`. Solo cuenta si el PC está prendido |
| Respaldo | `pg_dump` diario, 14 días, en `/opt/pulso/deploy/central/respaldos` | **Está en el mismo servidor** (ver backlog) |
| Llave SSH | `~/.ssh/<llave-ssh>` (en el PC del usuario) | `ssh -i ~/.ssh/<llave-ssh> root@<IP-del-servidor>` |

### Cómo publicar un cambio

```bash
cd /c/Users/flevin/Documents/Pulso
.venv/Scripts/python -m pytest -q
```

```bash
tar --exclude=__pycache__ -czf - pulso tests | ssh -i ~/.ssh/<llave-ssh> root@<IP-del-servidor> 'tar -xzf - -C /opt/pulso && cd /opt/pulso/deploy/central && docker compose up -d --build'
```

Si cambió el código de la sonda (`checker.py`), actualiza también la sonda del PC:

```bash
cd /c/Users/flevin/Documents/Pulso/deploy/sonda && docker compose -p pulso-sonda-prod up -d --build
```

- Si cambian `catalog/*.toml` o `requirements.txt`, inclúyelos en el `tar`.
- Si cambia `deploy/central/docker-compose.yml`, inclúyelo también. Si solo cambia el respaldo,
  aplica el Compose con `docker compose up -d --no-deps respaldo` desde `deploy/central`.
- Tras reiniciar `web`, el sitio da 502 durante unos 10 segundos.
- El reloj del PC del usuario va unos 3 min adelantado; el del servidor está bien.

### Producto en autoservicio (publicado el 24-11-2026)

Mi radar (`/mi-radar`), widgets (`/widgets`, `/embed/{slug}`), API v1 (`/api/v1/*`), la página
`/desarrolladores` y `/admin/metricas`. Las alertas públicas de Telegram están **apagadas** hasta el
ensayo real con un bot de prueba. Detalle en [producto.md](producto.md).

### Política de hora (desde el 23-11-2026)

- **Se guarda en UTC, se muestra en hora de Chile.** El sitio, el panel, la salud, las señales y los
  registros de los contenedores (`TZ=America/Santiago`) usan hora chilena. El servidor también está
  en `America/Santiago`.
- **No guardar hora local:** en el cambio de horario de abril se repite una hora completa, y el motor
  no podría ordenar las mediciones. La prueba `test_fechas_se_muestran_en_hora_de_chile` lo
  documenta.
- **La sincronización entre sondas no depende de la zona horaria:** cada medición viaja con su
  antigüedad, medida con un cronómetro monotónico.
- **La API pública** entrega fechas ISO 8601 con zona horaria explícita (UTC), que cualquier
  programa convierte sin ambigüedad.

### Telegram al día (25-11-2026, ~09:45 hora de Chile)

- **Token rotado:** el dueño hizo `/revoke` en @BotFather. El token nuevo está en el `.env` del servidor y en `%LOCALAPPDATA%\isdown	elegram-token.txt` del PC, nunca en el chat ni en el repositorio. El viejo responde 401.
- **Aviso al operador** (`avisos._operador`): cuando un servicio lleva `PULSO_OPERATOR_ALERT_MINUTES` (10 por omisión) caído en la página sin cumplir la regla pública, llega un aviso a `PULSO_TELEGRAM_CHAT_ID`, y otro cuando vuelve.
  - Es una vez por incidente (tabla `operator_notices`).
  - Las alertas públicas no cambian.
  - Motivo: la regla pública (5 min seguidos de fallas en 2 redes) descarta las caídas que alternan timeouts con errores 4xx. Solo 3 de 63 incidentes en 48 h llegaban a avisar.
- **Respaldos previos:**
  - `/root/pulso-codigo-antes-operador.tgz`;
  - `deploy/central/.env.antes-token-nuevo`, que contiene el token viejo, ya revocado.

### Rediseño desplegado el 24-11-2026 (16:44, hora de Chile)

- Tema Vantage de Hallmark con cobalto eléctrico como marca y Geologica alojada en el sitio.
- Portada con grafo de red en vivo. Ficha con el estado como cifra medida, cronómetro, estado «Volvió» y acción principal según el estado.
- Las sondas se muestran con nombres públicos («centro de datos de Santiago», «red residencial de Santiago»).
- Detalles y vuelta atrás en `docs/rediseno/README.md`; reglas del sistema en `design.md`.
- Las hojas y scripts llevan `?v=` calculado de su contenido (`ASSET_V` en `app.py`): no hay que cambiar versiones a mano.
- Vista previa local con datos sintéticos: `scripts/vista_demo.py normal|incidente|sin_datos` (solo SQLite).

### Incidente del 23-11-2026: web congelada ~15 h (resuelto y desplegado el 24-11-2026)

- **Causa:** el control de nonces de las sondas v2 hacía consultas bloqueantes dentro de una función
  `async`. Dos peticiones compitieron por un candado y el único bucle de eventos de uvicorn quedó
  detenido (Caddy respondía 502).
- **Corrección:** nada de base de datos en funciones `async` (se usa `run_in_threadpool`). Además:
  - PostgreSQL con `lock_timeout` de 10 s, `idle_in_transaction_session_timeout` de 1 min y
    `statement_timeout` de 2 min para la aplicación;
  - healthcheck de la web en Docker;
  - `/opt/pulso/scripts/vigilante_web.sh` en el cron del VPS, que la reinicia si queda «unhealthy»
    (registro en `/var/log/isdown-vigilante.log`);
  - la prueba `test_ninguna_funcion_asincrona_usa_la_base_directamente`.
- **Pendiente que lo habría avisado antes:** el monitor de UptimeRobot.

### Cosas que ya se aprendieron (no repetir errores)

- **Falsas alarmas reales corregidas:**
  - Bucle de redirecciones (OVH).
  - Una sola ubicación con errores (Prime Video).
  - Lentitud por la CPU saturada de la sonda.
  - Página de paso con `meta refresh` (tcchile.cl → www1.tribunalconstitucional.cl).
  - 503 anti-robots de Amazon (Prime Video).
  - ISP (ispch.cl) corta la conexión a robots: se quitó del catálogo, y `/s/isp` explica por qué.
- **«Caído»** exige al menos 2 ubicaciones y que falle al menos la mitad de las que midieron el
  servicio, salvo aviso oficial mayor o crítico. Si falla la única sonda que lo midió, queda
  **«Con problemas»**. **«Lento»** admite una sola sonda si es la única que midió el servicio.
- **`/api/salud`** puede responder `ok: true` con una sola sonda activa y el motor al día. Revisa
  `sondas_activas` para comprobar si hay dos ubicaciones disponibles.
- **Las licencias de IODA y Cloudflare Radar no permiten uso comercial:** están desactivadas
  (`docs/fuentes.md`).
- **DB-IP Lite (CC BY 4.0):** la atribución se muestra junto a «Dónde reportan».

---

### Fase 1 de confiabilidad (23-11-2026): backend desplegado; Worker de Cloudflare en canario (observación)

Detalle completo, contratos, despliegue por etapas y rollback en
[fase1-confiabilidad.md](fase1-confiabilidad.md).

- **Consenso por redes** (`PULSO_ALERT_PROBE_NETWORKS`): dos sondas en la misma red valen una.
- **Modos de sonda:** `consenso`, `observacion` o `desactivada`. Hay detección determinista de
  sondas sospechosas, que dejan de votar y se avisan al operador.
- **Protocolo v2 para sondas externas** (`/api/interno/v2/*`):
  - secreto por sonda;
  - firma HMAC con hora, nonce y hash del cuerpo;
  - lotes idempotentes;
  - hora de medición;
  - alcance explícito.
- **Tercera sonda en Cloudflare Workers Free** (`probe-cloudflare/`), en TypeScript sin
  dependencias. Medirá 5 a 10 servicios críticos cada minuto.
- **`/api/salud/detalle`**: base de datos, motor, redes votando, ingesta, tareas con error, sondas
  y respaldo externo.
- **Respaldo cifrado con llave pública, descarga al PC y prueba de restauración aislada**
  (`scripts/respaldo/`).
- **Programador:** candado contra cálculos simultáneos, y duración y último error de cada tarea.
- **Las tres sondas usan el protocolo v2**, cada una con su secreto, desde el 23-11-2026. Las
  sondas Python envían la antigüedad de cada medición con un cronómetro monotónico (el reloj de
  Docker Desktop salta). En el PC hay un `docker-compose.override.yml` temporal sin
  `no-new-privileges`, por un error de WSL (ver fase1-confiabilidad.md).
- **Comandos:** `python -m pulso.cli sondas-alcance cloudflare` y
  `python -m pulso.cli telegram-ensayo --confirmo-chat-de-prueba` (solo con base local y bot de
  prueba).

## 3. Backlog (en orden)

### P0 — Fase 1: lo que falta para operarla (requiere tu autorización o tus cuentas)

1. ~~Desplegar el backend con la sonda en observación~~ (hecho el 23-11-2026): variables en el `.env` del servidor
   (§ 9 de fase1). Agregar `PULSO_PROBE_LEGACY_REGIONS=["santiago","santiago-hogar"]`.
2. ~~Crear el Worker en Cloudflare con el canario de 5 servicios~~ (corre desde el 23-11-2026, 20:13 UTC). Falta revisar la CPU por invocación en el panel durante 24 h.
3. **Respaldo:**
   - generar las llaves (`generar_llaves.sh`);
   - copiar `publica.pem` al servidor;
   - instalar el cron de `cifrar_en_servidor.sh`;
   - registrar la tarea de Windows;
   - montar la marca y definir `PULSO_BACKUP_MARKER_PATH`;
   - una restauración desde una copia descargada.
4. **UptimeRobot:** monitores a `/api/salud` y a `/api/salud/detalle` (palabra `"listo":true`).
5. **Ensayo real de Telegram** con un bot y un chat de prueba (`telegram-ensayo`).
6. **Pasar Cloudflare a `consenso`** solo después de 24 a 48 h sin desacuerdos sin explicación.

### P0 — Pendientes del usuario (requieren sus cuentas)

1. **Revocar el token de Telegram** (quedó expuesto en un chat): `/revoke` en @BotFather. Luego
   poner el nuevo en `/opt/pulso/deploy/central/.env` (`PULSO_TELEGRAM_BOT_TOKEN`) y en el `.env`
   local, sin pegarlo en el chat (por ejemplo, desde un archivo `telegram.txt` que se lee y se
   borra).
2. **Correo de contacto público** (`PULSO_CONTACT_EMAIL`) para `/terminos`.
3. **UptimeRobot** (gratis): monitor HTTP a `https://isdown.duckdns.org/api/salud` cada 5 min.
4. **Primer commit de Git completado** (`50b5617`). Los `.env`, la base GeoIP y los respaldos
   se excluyen por `.gitignore`. Opcional: crear un repositorio privado en GitHub.

### P1 — Confiabilidad (antes de difundir)

5. **Segunda sonda 24/7 fuera del PC**, por ejemplo una Vultr de US$5 en otra ciudad o país. Sin
   ella, cuando el PC se apaga solo queda una ubicación y no se puede marcar «Caído».
6. **Respaldo fuera del servidor:** copiar el `pg_dump` diario a otro lugar (otro VPS,
   almacenamiento S3 compatible o el PC) y probar una restauración en una base aparte. El Compose
   del repositorio ya conserva el respaldo anterior y reintenta si falla el volcado. Queda aplicar
   ese cambio en el servidor.
7. **Observar 1 a 2 semanas** y anotar falsas alarmas.
   - Revisar a mano los servicios en «Sin datos» (Banco de Chile, Banorte, Getnet, Naranja X,
     Santander Argentina, Telecentro).
   - Revisar los que quedan «bloqueado» todo el tiempo.
8. **Validar con un incidente real:** línea de tiempo, efecto dominó, avisos de Telegram y la
   imagen al compartir en WhatsApp o X.
9. **Migraciones con Alembic.** Hoy `db.ensure_columns()` solo agrega columnas.
10. **Pruebas en CI** (GitHub Actions) y un chequeo de salud tras cada publicación.

### P2 — Producto (Paquete 3 y otros)

**Pagos en Chile:** fichas públicas ya publicadas. El [piloto privado de Webpay Plus](piloto-pagos.md)
procesa conteos de tiendas por CSV o por API. Queda incorporarlo a la operación con tiendas que
autoricen compartir los conteos. La retribución económica queda para después del piloto.

11. **Alertas gratis por Telegram para visitantes:** el código se publicó el 23-11-2026 y permite
    seguir servicios y gestionar las suscripciones desde el bot. Falta configurar
    `PULSO_TELEGRAM_BOT_USERNAME` y verificar una apertura y un cierre con el bot real.
12. **Historial de 90 días** por servicio (calendario de colores) y **ranking mensual** de los más
    caídos de Chile.
13. **Páginas por país y categoría** (`/chile/bancos`, `/argentina/bancos`…) para SEO.
14. **Insignia para otros sitios** («Estado: funciona», con enlace). Es el puente al plan para
    empresas.
15. **Formulario público «pide un servicio»**, que llegue al panel.
16. **Quejas en redes:** Bluesky primero (gratis); X solo con conteo y un tope de gasto.
17. **Dominio propio** (por ejemplo `isdown.cl`) y Cloudflare como CDN cuando haya visitas.
18. **Resúmenes con IA** de incidentes (opcional; hoy son plantillas).
19. **Revisión legal** de términos, uso de marcas y privacidad.

### P3 — Deuda técnica

20. **Consolidar `estilo.css`** en un solo tema oscuro, eliminando las capas viejas que se pisan.
    Hoy funciona, pero cuesta de mantener. También dejar de declarar Chivo Mono donde no se usa:
    la fuente solo la usa la imagen OG.
21. **Actualizar `docs/despliegue.md`** al despliegue actual (Vultr, DuckDNS, isdown). El README
    ya recoge la marca, el catálogo y la guía para actualizar el sitio publicado.
22. **Robustez ante saltos de reloj** y revisión de la carga de CPU si el catálogo crece. Hoy el
    ciclo toma unos 32 s con concurrencia 12 en 1 vCPU.
23. **Pruebas visuales** (capturas automáticas) para no romper el diseño al cambiar CSS.
