# Fase 1 de confiabilidad — auditoría, decisiones y operación

Fecha de la auditoría: 23-11-2026. Las afirmaciones de este documento se clasifican así:
**implementado**, **probado localmente**, **desplegado**, **verificado en producción**,
**pendiente** o **bloqueado**.

**Despliegue del 23-11-2026, 19:49 UTC: backend en producción, con Cloudflare en modo observación.**

- **Antes de desplegar:**
  - Respaldos de `.env`, Compose y código en `/root/pulso-codigo-antes-fase1.tgz`.
  - Volcado `respaldos/pulso-antes-fase1.sql.gz`.
- **Verificado en producción:**
  - `/api/salud` → 200; `/api/salud/detalle` → `listo: true`.
  - Redes votando: `vultr` y `hogar`.
  - Los endpoints v2 sin firma responden 401.
  - Las dos sondas actuales siguen reportando.
  - El respaldo con reintento quedó activo.
- **Secreto:** el primer secreto de Cloudflare se imprimió por error en la conversación y se
  **rotó** de inmediato. El vigente está solo en el `.env` del servidor y en
  `%LOCALAPPDATA%\isdown\cloudflare-secreto.txt` del PC.
- **Etapa B (canario) en marcha desde el 23-11-2026, 20:13 UTC.** El Worker `isdown-sonda` se
  publicó con `wrangler` en la cuenta Free del usuario: cron `* * * * *`, sin URL pública y con el
  secreto por `wrangler secret put`.
  - Antes de activar el cron hubo que abrir **Workers & Pages** en el panel una vez, para crear el
    subdominio `workers.dev` de la cuenta (error 10063).
  - **Verificado en producción:**
    - Latido `ok`; 5 servicios por minuto (20:13, 20:14, 20:15); 9 subsolicitudes; 3,9 s; 0
      rechazadas.
    - Las llamadas llegan desde 162.158.103.182, de la red de Cloudflare (AS13335), distinta de
      Vultr y del hogar.
    - En Transbank, Khipu y BancoEstado, las tres redes coinciden en `ok`.
    - En modo observación: no vota (`redes_votando` = hogar y vultr) y no aparece en las fichas
      públicas.
  - **Pendiente:**
    - Revisar la **CPU por invocación** en el panel (Metrics → CPU Time) durante 24 h.
    - Comparar los desacuerdos con las otras redes.
    - Decidir el paso a `consenso`.

**Migración de las sondas Python al protocolo v2: 23-11-2026, 20:30–20:55 UTC.**

- `santiago` (VPS) y `santiago-hogar` (PC) usan ahora `PULSO_PROBE_SECRET`, con un secreto propio
  cada una dentro de `PULSO_PROBE_SECRETS`.
  - Como no tienen alcance declarado, reciben todo el catálogo y envían los resultados en lotes
    de 100.
  - El protocolo antiguo queda cerrado: una sonda con secreto v2 no puede usarlo, y
    `PULSO_PROBE_LEGACY_REGIONS` solo nombra sondas ya migradas.
- Secretos en el PC, fuera de git: `%LOCALAPPDATA%\isdown\sonda-santiago.txt` y
  `sonda-santiago-hogar.txt`.
- Respaldos del entorno antes de migrar: `.env.antes-migracion-v2` en el servidor y en
  `deploy/sonda/`.
- **Problema encontrado y corregido:**
  - El reloj de la máquina virtual de Docker Desktop en el PC salta durante el ciclo. Entre el 5 % y
    el 10 % de las mediciones de `santiago-hogar` se rechazaban como «futuro»; ahora el central
    registra el motivo de cada rechazo.
  - Solución: la sonda envía `antiguedad_ms`, medida con un cronómetro monotónico, y el central
    calcula la hora de medición como «ahora − antigüedad». No depende del reloj de la sonda.
  - Después del cambio: 0 rechazos.
- **Docker Desktop 29.2 en el PC** (kernel WSL 5.15.167) ya no puede iniciar contenedores con
  `no-new-privileges` («unable to init seccomp… errno 524»).
  - Se agregó `deploy/sonda/docker-compose.override.yml`, **solo en el PC y fuera de git**, que
    quita esa opción para la sonda.
  - Se mantienen `cap_drop: ALL`, el sistema de archivos de solo lectura, el usuario sin
    privilegios y el límite de memoria.
  - Tras actualizar WSL (`wsl --update`) o reiniciar Docker Desktop, borra el archivo y comprueba
    que la sonda arranque.
- **Verificado:** 0 llamadas al protocolo antiguo y 0 rechazos en 3 minutos; latidos `ok` de las
  tres sondas; `listo: true`; 402 servicios funcionando y los 5 «Sin datos» de siempre.

**Rollback de la migración** (vuelve al protocolo antiguo sin perder datos): restaura
`.env.antes-migracion-v2` en el servidor y en `deploy/sonda/`, y ejecuta `docker compose up -d`
en ambos. Sin `PULSO_PROBE_SECRET`, la sonda usa el protocolo antiguo.

**Rollback del backend:**

```bash
cd /opt/pulso/deploy/central
cp .env.antes-fase1 .env
cp docker-compose.yml.antes-fase1 docker-compose.yml
tar -xzf /root/pulso-codigo-antes-fase1.tgz -C /opt/pulso
docker compose up -d --build
```

## 1. Estado inicial encontrado

- **Git:** rama `main`, un solo commit (`50b5617`). Hay 35 archivos modificados y 20 sin versionar
  (pagos, incidentes, noticias y Telegram para visitantes), hechos en otra sesión. No se tocaron con
  reset, checkout ni clean; esta fase trabaja encima.
- **Línea base de pruebas:** `.venv/Scripts/python.exe -m pytest -q` → **142 pasan** en 119 s.
- **Sondas:**
  - Se autentican con `X-Pulso-Region` y `X-Pulso-Firma = HMAC(checker_token, región)`.
  - Todas comparten un solo secreto, y la firma no depende del cuerpo, de la hora ni de un nonce.
    En la práctica es una contraseña fija por región que se puede reutilizar para siempre.
  - Cualquier nombre de región firmado crea una región nueva (`Region` se registra sola).
- **Ingesta (`/api/interno/resultados`):**
  - Guarda cada medición con la hora de llegada (`ts = now`), no con la hora de medición. Un lote
    atrasado cuenta como evidencia fresca.
  - No tiene idempotencia: un lote reenviado duplica revisiones.
- **Sonda activa:** la que envió resultados en los últimos `region_alive_minutes` (6 min).
- **Consenso (`status.evaluate_service`):**
  - Cuenta **regiones**, no redes. Dos sondas en la misma red (o la misma máquina con dos nombres)
    inflarían el consenso.
  - Solo el aviso por Telegram (`_sustained_failure`) agrupa por red, con
    `alert_probe_networks`.
- **Cobertura parcial:** `n_alive` ya se calcula por servicio. Pero una región activa sin
  mediciones de un servicio aparece en su ficha como «sin revisiones recientes»; para una sonda que
  solo cubre 25 servicios, eso sugiere cobertura que no existe.
- **Salud (`/api/salud`):**
  - Responde 200 con una sola sonda y el motor al día.
  - No distingue base de datos, ingesta, sondas por red ni respaldos.
  - Si PostgreSQL cae, la ruta lanza una excepción (500) en vez de un 503 claro.
- **Programador:**
  - Las tareas corren en serie en un solo hilo. `dependencias` y `telegram` corren en segundo
    plano.
  - No hay candado contra dos programadores simultáneos para `estado`; `telegram` sí lo tiene.
  - Una excepción se registra en el log, pero `SchedulerRun` no guarda el error ni la duración del
    ciclo.
- **Telegram:**
  - Ya exige 5 min de falla sostenida en 2 redes con mediciones nuevas, o un aviso oficial mayor
    fresco.
  - El cierre solo llega a quien recibió la apertura. Reintenta a los 2 min con
    `TelegramDelivery.retry_at`.
  - Hay 5 pruebas en `tests/test_incidentes_alertas.py`.
- **Respaldos:**
  - Un contenedor ejecuta `pg_dump` diario con 14 días de retención, en el mismo VPS.
  - No hay copia externa, ni cifrado, ni prueba de restauración.
- **Monitoreo externo:** no hay. UptimeRobot está pendiente desde el traspaso.

## 2. Riesgos

### Críticos (pueden producir una falsa caída pública o una alerta falsa)

1. **Lotes atrasados tratados como frescos** (`ts = now`): un reenvío tardío de una sonda puede
   mantener viva una caída que ya terminó, o crear una.
2. **Consenso por nombre de región y no por red:** una sonda duplicada cuenta dos veces.
3. **Secreto compartido sin rotación por sonda y sin protección contra replay:** si se filtra, se
   pueden inyectar mediciones con cualquier nombre de región.

### Operacionales

4. Sin copia externa ni restauración probada: perder el VPS es perder el historial.
5. `/api/salud` no detecta una ingesta detenida, ni una sola red activa, ni la base caída.
6. Dos programadores simultáneos (por ejemplo, durante un despliegue) podrían abrir incidentes
   duplicados.
7. La segunda sonda depende de que el PC esté prendido: sin ella, con una sola red no se puede
   confirmar «Caído».

### Causas posibles de falsos positivos

- Una sonda con la CPU saturada (ya ocurrió), su ruta de red o su IP bloqueada.
- Páginas anti-robots que devuelven 5xx (Amazon) y meta refresh (TC): ya mitigados.
- Relojes desfasados entre sondas y central.

### Seguridad

- La protección SSRF está en la sonda Python (solo IP públicas). En la ingesta, el central
  solo acepta `service_id` activos, así que las sondas no pueden imponer URLs. Bien.
- El token de Telegram quedó expuesto en un chat anterior: sigue pendiente revocarlo (P0).

## 3. Cambios realizados (mínimos y compatibles)

| Área | Cambio | Archivos |
|---|---|---|
| Registro de sondas | Secreto **por sonda** para el protocolo v2, modo `consenso` / `observacion` / `desactivada`, alcance (lista de slugs), red y tamaño de lote por configuración. Lista blanca opcional para las regiones del protocolo antiguo | `pulso/config.py`, `pulso/sondas.py` |
| Ingesta v2 | `/api/interno/v2/objetivos`, `/resultados` y `/latido`, con firma HMAC sobre método, ruta, hora, nonce y hash del cuerpo. Rechaza nonces repetidos, lotes duplicados (idempotente), mediciones viejas o del futuro, servicios fuera de alcance y cuerpos grandes. Guarda la **hora de medición** | `pulso/web/sondas_v2.py`, `pulso/models.py` |
| Consenso | Cuenta **redes**, no nombres. Las sondas en observación o desactivadas no votan. Una sonda no aparece en servicios fuera de su alcance | `pulso/status.py` |
| Sondas defectuosas | Regla determinista: una sonda que ve fallar ≥ 30 % de lo que mide, mientras otras redes ven ≤ 5 % en los mismos servicios, queda **sospechosa** y no vota en ese ciclo. Se reevalúa cada 30 s y se informa en la salud y por Telegram al operador | `pulso/status.py`, `pulso/scheduler.py`, `pulso/salud.py` |
| Salud | `/api/salud` sigue igual, pero da 503 si la base cae. Nuevo `/api/salud/detalle` con base, motor, duración del ciclo, ingesta, redes activas, sondas sospechosas, cobertura de cada sonda y edad del respaldo externo | `pulso/salud.py`, `pulso/web/app.py` |
| Programador | Candado de PostgreSQL para `estado` (evita dos cálculos simultáneos). Guarda la duración y el último error de cada tarea | `pulso/scheduler.py` |
| Worker | Sonda de Cloudflare en TypeScript, sin dependencias de ejecución, con presupuesto de subsolicitudes, concurrencia ≤ 4, timeouts, plazo global y redirecciones manuales restringidas a los hosts autorizados por el central | `probe-cloudflare/` |
| Respaldos | Cifrado en el servidor con la **llave pública** del PC; descarga desde Windows con verificación SHA-256, retención y marca de última copia externa; prueba de restauración en un contenedor aislado | `scripts/respaldo/` |

El detalle de cada pieza está en las secciones siguientes.

## 4. Tercera sonda: Cloudflare Workers Free

### Límites verificados en la documentación oficial (23-11-2026)

| Límite (Free) | Valor | Consecuencia en isdown |
|---|---|---|
| Invocaciones | 100.000 / día | Un cron por minuto = 1.440 / día (1,4 %) |
| Subsolicitudes | 50 por invocación; **cada redirección cuenta** | 3 reservadas (objetivos, resultados, latido); presupuesto de 40 para revisiones |
| Conexiones simultáneas | 6 | La concurrencia del Worker es 4 |
| CPU | 10 ms por invocación; esperar la red **no** cuenta | Lectura de cuerpo limitada a 8 KB; sin dependencias. **Hay que medirlo en el canario** |
| Duración del cron | 15 min | Plazo propio de 25 s por ejecución |
| Cron Triggers | 5 por cuenta | Se usa 1 |
| Cobros | El plan Free se limita, no se factura | No se activa Workers Paid |

Fuentes: <https://developers.cloudflare.com/workers/platform/limits/>,
<https://developers.cloudflare.com/workers/platform/pricing/>,
<https://developers.cloudflare.com/workers/configuration/cron-triggers/> y
<https://developers.cloudflare.com/workers/configuration/secrets/>.

### Por qué solo un subconjunto

El motor solo cuenta como fresca una medición de menos de 150 s, y exige 2 de las 3 últimas
revisiones para dar por caída una ubicación. Para votar, Cloudflare tiene que medir cada servicio
**cada minuto**. Con 40 subsolicitudes y redirecciones posibles, un cron alcanza para unos 8 a 10
servicios por minuto.

Por eso la cobertura de Cloudflare es una lista explícita (`PULSO_PROBE_SCOPES`). El resto del
catálogo no aparece como monitoreado por Cloudflare. Ampliar a más servicios requiere medir la CPU
real primero, y después agregar fragmentos (otro cron, hasta 5) o bajar la frecuencia de esos
servicios, que entonces **no votarían**.

### Lista inicial (slugs reales del catálogo)

- **Canario (etapa B):** `transbank` (Webpay Plus), `mercado-pago` (Mercado Pago Chile),
  `khipu`, `bancoestado` y `claveunica`.
- **Piloto (etapa C, hasta 10):** se suman `sii`, `santander-chile`, `bci`, `whatsapp` y
  `flow`.
- **Banco de Chile queda fuera:** bloquea a las sondas y hoy figura «Sin datos». Medirlo desde
  Cloudflare no agregaría evidencia.

Los slugs `webpay-plus` y `mercado-pago-cl` **no existen**: los nombres reales en el catálogo son
`transbank` y `mercado-pago`. Antes de cambiar la lista, ejecuta
`python -m pulso.cli sondas-alcance cloudflare`: termina con error si algún slug no existe.

**Pagos:** la sonda mide el **sitio web** de la pasarela. El procesamiento de transacciones sigue
saliendo solo del componente oficial (`pulso/pagos.py`). Una caída web abre un incidente del sitio
(«Sitio web de Khipu»), no uno de pagos. Lo comprueba `test_pagos_web_caida_no_es_procesamiento_de_pagos`.

### Independencia de red

- Cloudflare sale desde su propia red (AS13335), distinta de Vultr (AS20473) y de la conexión del
  hogar. Se declara como red `cloudflare` en `PULSO_ALERT_PROBE_NETWORKS`.
- **No es una región geográfica fija:** el cron corre en un centro de datos que elige Cloudflare.
  En una ejecución programada, Cloudflare no informa cuál (no hay `request.cf`). Por eso isdown no le
  asigna ciudad ni país: el campo `colo` del latido queda vacío.
- Riesgo conocido: muchos sitios usan Cloudflare como CDN y pueden tratar distinto a un Worker. Lo
  que el Worker no puede medir queda como «bloqueado» o como error del propio Worker
  (`otro: worker`), y nunca como caída.

## 5. Contrato de ingesta v2

Todas las llamadas llevan estas cabeceras:

```
X-Isdown-Probe: cloudflare
X-Isdown-Ts: <segundos Unix>
X-Isdown-Nonce: <16 a 64 caracteres [A-Za-z0-9_-]>
X-Isdown-Signature: hex(HMAC-SHA256(secreto_de_la_sonda,
                    METODO \n RUTA \n TS \n NONCE \n hex(SHA256(cuerpo))))
```

- Rechazos con 401: la sonda no existe en `PULSO_PROBE_SECRETS`, la firma no coincide, la hora
  difiere en más de `PULSO_PROBE_MAX_SKEW_SECONDS` (300) o el nonce ya se usó (se guardan 15 min).
- Con 403: la sonda está desactivada.

### `GET /api/interno/v2/objetivos?fragmento=0`

```json
{"lote": [{"id": 12, "slug": "webpay-plus", "url": "https://...", "hosts": ["www.transbank.cl"]}],
 "limite_subsolicitudes": 40, "concurrencia": 4, "timeout_ms": 8000, "plazo_ms": 25000}
```

El central decide las URL y los hosts a los que se permite redirigir. El Worker no acepta otros.

### `POST /api/interno/v2/resultados`

```json
{"lote_id": "uuid", "medido_en": "2026-11-23T15:00:05Z",
 "resultados": [{"service_id": 12, "kind": "ok", "status_code": 200, "latency_ms": 310,
                 "detail": "HTTP 200", "medido_en": "2026-11-23T15:00:04Z"}]}
```

- Respuesta `{"guardados": n, "rechazados": m, "duplicado": false}`.
- Si se repite `lote_id`, responde `duplicado: true` y no guarda nada.
- Una medición de hace más de `PULSO_PROBE_MAX_AGE_SECONDS` (180) se rechaza: no es evidencia
  fresca.
- Un servicio fuera del alcance de la sonda se rechaza.
- Máximo 100 resultados y 64 KB por lote.

### `POST /api/interno/v2/latido`

```json
{"ejecucion": "uuid", "estado": "ok|parcial|error", "revisados": 5, "subsolicitudes": 9,
 "duracion_ms": 2300, "error": "", "colo": "SCL"}
```

El latido actualiza la salud de la sonda. **No** la marca como activa para el consenso: eso solo lo
hacen mediciones válidas. Un Worker que no puede medir aparece como «sonda con errores» y no
produce caídas.

## 6. Consenso y antigüedad de la evidencia

- **Red:** `PULSO_ALERT_PROBE_NETWORKS` asigna cada sonda a una red (por ejemplo
  `{"santiago":"vultr","santiago-hogar":"hogar","cloudflare":"cloudflare"}`). Sin asignación, la red
  es el nombre de la sonda (el comportamiento anterior).
- **«Caído» por sondas:** fallan ≥ 2 **redes** y al menos la mitad de las redes que midieron el
  servicio. Una red falla si 2 de sus 3 últimas revisiones fallaron.
- **Antigüedad:** cuenta la medición de menos de 150 s (`sample_gap`), dentro de una ventana de
  8 min. Con el protocolo v2, la hora es la de medición, así que un lote atrasado no rejuvenece.
- **Modos:**
  - `consenso`: vota.
  - `observacion`: se guarda y se ve en el detalle de salud, pero no vota.
  - `desactivada`: se rechaza.
- **Sospechosa:** ≥ 15 servicios medidos, ≥ 30 % fallando, otras redes con ≥ 10 servicios en común
  y ≤ 5 % fallando. No vota mientras dure. Si no hay con quién comparar, no se marca (para no
  perder cobertura en silencio).

### Escenarios cubiertos por pruebas (`tests/test_fase1.py`)

| Escenario | Resultado esperado | Prueba |
|---|---|---|
| A: falla solo el VPS | No hay caída global | `test_escenario_a_solo_vps_falla` |
| B: fallan el VPS y Cloudflare, el PC responde | Caído (2 de 3 redes, ≥ la mitad) | `test_escenario_b_dos_de_tres_redes` |
| C: PC apagado, fallan el VPS y Cloudflare | Caído con 2 redes frescas | `test_escenario_c_pc_apagado` |
| D: Cloudflare bloqueado por anti-robots | No es caída | `test_escenario_d_bloqueo_no_es_caida` |
| E: medición de Cloudflare de hace 20 min | No cuenta; la ingesta la rechaza | `test_escenario_e_medicion_vieja` |
| F: una sola sonda | «Con problemas», no «Caído» | `test_escenario_f_una_sola_sonda` |
| G: Cloudflare cubre pocos servicios | Los demás no la muestran | `test_escenario_g_cobertura_parcial` |
| H: aviso oficial crítico sin verificación de sondas | Caído por fuente oficial, con la fuente indicada | `test_escenario_h_oficial_sin_sondas` |
| Sondas duplicadas en la misma red | Cuentan una vez | `test_sondas_misma_red_no_inflan` |
| Sonda en observación | No vota | `test_sonda_en_observacion_no_vota` |
| Sonda defectuosa | Sospechosa y excluida | `test_sonda_sospechosa_excluida` |

## 7. Seguridad y amenazas

| Amenaza | Mitigación |
|---|---|
| Robo del secreto de una sonda | Secreto distinto por sonda; se revoca quitándolo de `PULSO_PROBE_SECRETS` y reiniciando `web` |
| Replay de una petición capturada | Hora (± 5 min) más nonce de un solo uso guardado 15 min |
| Lote reenviado o duplicado | `lote_id` único por sonda (idempotente) |
| Mediciones viejas presentadas como nuevas | `medido_en` obligatorio, con un máximo de 180 s de antigüedad |
| Inyección de URL o SSRF desde la sonda | El central entrega las URL; el Worker solo acepta https, puertos 443/80, hosts no IP y redirecciones a hosts autorizados |
| Cuerpo enorme | Límite de 64 KB y 100 resultados |
| Sonda inventada con el token antiguo | `PULSO_PROBE_LEGACY_REGIONS` limita los nombres aceptados |
| Secretos en logs | No se registran cabeceras ni cuerpos; el Worker usa `wrangler secret` |

## 8. Presupuesto para seguir en US$0

- Un cron cada minuto: 1.440 invocaciones al día, muy por debajo de 100.000.
- Por invocación: ≤ 3 llamadas al central y ≤ 40 a los sitios, contando cada redirección.
- **No activar** Workers Paid, Logpush, Analytics Engine, KV, D1, R2 ni Durable Objects: no se usan.
- Si el panel de Cloudflare muestra errores 1027 o de límite de CPU, bajar
  `PULSO_PROBE_BATCH` o desactivar la sonda (§ 11).

## 9. Despliegue progresivo

**Etapa A, local** (hecha: implementado y probado localmente):

```bash
cd <carpeta-del-proyecto>
.venv/Scripts/python.exe -m pytest -q
cd probe-cloudflare && node --test
```

**Etapa B, canario** (pendiente: requiere tu autorización y tu cuenta de Cloudflare):

1. Genera el secreto en tu PC sin mostrarlo, por ejemplo con
   `python -c "import secrets;print(secrets.token_urlsafe(32))" > cf.txt`.
2. En el servidor, agrega a `/opt/pulso/deploy/central/.env` (los valores de los secretos no van
   en git):
   ```
   PULSO_PROBE_SECRETS={"cloudflare":"<contenido de cf.txt>"}
   PULSO_PROBE_MODES={"cloudflare":"observacion"}
   PULSO_PROBE_SCOPES={"cloudflare":["transbank","mercado-pago","khipu","bancoestado","claveunica"]}
   PULSO_ALERT_PROBE_NETWORKS={"santiago":"vultr","santiago-hogar":"hogar","cloudflare":"cloudflare"}
   PULSO_PROBE_LEGACY_REGIONS=["santiago","santiago-hogar"]
   ```
3. Publica el backend y comprueba que `python -m pulso.cli sondas-alcance cloudflare` no informe
   slugs inexistentes.
4. Publica el Worker:
   ```bash
   cd probe-cloudflare
   npx wrangler login
   npx wrangler secret put ISDOWN_PROBE_SECRET < ../cf.txt
   npx wrangler deploy
   ```
   Después borra `cf.txt`.
5. Durante al menos 24 h revisa `/api/salud/detalle` (latido y mediciones de `cloudflare`) y, en el
   panel de Cloudflare, la CPU por invocación y los errores.

**Etapa C, piloto:** amplía la lista a 10 y compara los resultados con el VPS y el PC. Cuando los
resultados coincidan, cambia el modo a `consenso` solo si en la observación no aparecieron
desacuerdos sin explicación.

**Etapa D, operación:** observa entre 24 y 48 h con el modo `consenso`. Documenta la decisión en
`docs/estado.md`.

## 10. Rollback (sin borrar datos)

| Qué | Cómo |
|---|---|
| Sacar a Cloudflare del consenso | `PULSO_PROBE_MODES={"cloudflare":"observacion"}` y reiniciar `web` y `scheduler` |
| Rechazar todo lo que envíe | `"desactivada"`, o quitarla de `PULSO_PROBE_SECRETS` |
| Detener el cron | `npx wrangler triggers deploy` con `crons = []`, o eliminar el trigger desde el panel |
| Volver atrás por completo | Las otras sondas usan el protocolo antiguo, que no cambió. Sus revisiones e historial quedan intactos |

## 11. Respaldo y restauración

- **Objetivos:**
  - RPO en el servidor: 24 h (un `pg_dump` diario).
  - RPO externo: 24 h más el tiempo que el PC pase apagado. **El PC intermitente no garantiza una
    copia externa continua.**
  - RTO: unos 60 min (crear un VPS, restaurar el volcado y apuntar DuckDNS).
- **Flujo:**
  1. Cifrado en el servidor: `scripts/respaldo/cifrar_en_servidor.sh` se ejecuta con cron en el
     VPS. Cifra el volcado más reciente con la **llave pública** (`openssl cms`, AES-256) y escribe
     su `.sha256`. La llave privada vive solo en tu PC.
  2. Descarga: `scripts/respaldo/descargar.ps1` se ejecuta como tarea programada de Windows al
     iniciar sesión y cada 6 h. Usa SFTP/SCP con tu llave SSH y verifica el SHA-256.
  3. Retención: conserva los últimos 14 archivos.
  4. Marca de copia externa: después de verificar el SHA-256 de la copia más reciente, el
     descargador publica el día UTC del volcado en `respaldos-cifrados/.ultima_copia_externa`.
     La fecha permanece igual cuando se vuelve a comprobar el mismo volcado. La salud calcula
     su antigüedad desde las 00:00 UTC de ese día y el programador avisa al operador si supera 72 h.
- **Prueba de restauración:** `scripts/respaldo/probar_restauracion.sh` descifra en tu PC, levanta
  un PostgreSQL **temporal y aislado** (sin puertos publicados), restaura y verifica tablas y
  conteos. Después borra el contenedor. Nunca toca producción.
- **Estado:** probado localmente de punta a punta el 23-11-2026 con un volcado de la base local
  (10 MB):
  - Cifrado con el script del servidor, idempotente («ya cifrado» en la segunda ejecución).
  - Sin la llave, ninguna tabla legible.
  - SHA-256 verificado.
  - Restauración en un contenedor sin red: 11 tablas, 408 servicios activos, 980.430 revisiones y
    79 incidentes.
  - Un archivo alterado en un byte se rechaza («SHA-256 distinto»).

  **Restauración del respaldo de producción (24-11-2026):** con autorización del operador,
  se cifró el volcado del día en el VPS para transferirlo al PC y se comprobó su SHA-256 contra
  el original. PostgreSQL 18.1 restauró el contenido en un contenedor sin red y recuperó 25
  tablas, 407 servicios activos, 1.594.599 mediciones y 166 incidentes. Se eliminaron la copia
  temporal, su llave y el contenedor con su volumen.

  **Copia externa recurrente (24-11-2026):**

  - El cron `/etc/cron.d/isdown-respaldo-cifrado` comprueba cada hora si hay un nuevo volcado
    diario y ejecuta `/usr/local/sbin/isdown-cifrar-respaldo` con el certificado público. Usa
    `flock` para evitar que se solapen ejecuciones.
  - La tarea `isdown - descargar respaldo` descarga al iniciar sesión en Windows y cada seis
    horas mientras la sesión esté activa. Su primera ejecución terminó con código 0. La copia
    queda en `%LOCALAPPDATA%\isdown-respaldo`.
  - La llave privada cifrada queda en `%USERPROFILE%\.isdown-respaldo` y su frase está protegida
    con DPAPI para el usuario de Windows. Con esa llave se descifró la copia permanente y se
    comprobó que corresponde, byte por byte, al volcado que se restauró. La recuperación tras
    perder el perfil de Windows requiere conservar la llave y su frase en un lugar seguro.
  - El servidor recibe la marca de la copia verificada. Sigue pendiente exponerla en
    `/api/salud/detalle` y usarla para avisos, lo que requiere configurar la ruta y montar el
    directorio en el contenedor web además del programador.

## 12. Monitoreo externo

| Señal | Dónde |
|---|---|
| La página responde | Monitor HTTP a `https://isdown.duckdns.org/` |
| FastAPI, PostgreSQL, motor reciente y al menos una sonda | `GET /api/salud` → 200 o 503 |
| Al menos 2 redes, ingesta reciente, programador y respaldo si se configuró | `GET /api/salud/detalle` → `listo: true/false` (siempre 200, para leerlo) |

Mientras la copia externa esté sin configurar, `respaldo_externo` devuelve `null` y `listo`
puede seguir en `true`. Al configurar la marca, un archivo ausente o vencido afecta `listo`.

**UptimeRobot Free** (pendiente; lo haces tú):

1. Crea un monitor *HTTP(s)* a `https://isdown.duckdns.org/api/salud` cada 5 min, con alerta
   por correo.
2. Crea un monitor *Keyword* a `https://isdown.duckdns.org/api/salud/detalle` cada 5 min, con
   la palabra `"listo":true`. Configura la alerta para cuando **no** exista.

No afirmo que estén configurados.

## 13. Pruebas controladas de Telegram

- **Automáticas** (`tests/test_fase1.py` y `tests/test_incidentes_alertas.py`, con red simulada):
  - apertura solo con persistencia y 2 redes;
  - sin duplicados en ciclos seguidos;
  - reintento tras un error 500 o un timeout;
  - corte del lote ante 429;
  - el cierre solo llega a quien recibió la apertura y sigue suscrito.
- **Real** (pendiente; requiere tu autorización y **un bot y un chat de prueba distintos de los de
  producción**):
  1. Crea un bot de prueba con @BotFather y un chat privado contigo.
  2. En tu PC, con la base **local** (nunca la de producción), define
     `PULSO_TELEGRAM_BOT_TOKEN` y `PULSO_TELEGRAM_CHAT_ID` de prueba en el `.env` local.
  3. Ejecuta `python -m pulso.cli telegram-ensayo`. Crea un servicio sintético `ensayo-telegram`
     inactivo en la portada, fuerza la apertura y el cierre, envía ambos mensajes al chat de prueba
     y después lo borra.
  4. Confirma en el chat que llegaron una apertura y un cierre, sin duplicados.

## 14. Diagnóstico de fallas frecuentes

| Síntoma | Revisar |
|---|---|
| `/api/salud/detalle` muestra `redes_activas` < 2 | ¿El PC está apagado? ¿Hay latido de Cloudflare? |
| Cloudflare con latido `error` | `error` en el latido: un 401 suele ser un secreto distinto o la hora; un 403, que está desactivada |
| Cloudflare sospechosa | Ver qué servicios falla solo ella. Si son sitios detrás de Cloudflare que tratan distinto a los Workers, quitarlos de su alcance |
| Programador sin cálculo reciente | `docker compose logs scheduler`; `ultimo_error` en el detalle de salud |
| Respaldo externo viejo | ¿Corrió la tarea de Windows? Ver `%LOCALAPPDATA%\isdown-respaldo\registro.txt` |

## 15. Pruebas y su alcance

| Comando | Resultado (23-11-2026) |
|---|---|
| `.venv/Scripts/python.exe -m pytest -q` | **184 pasan** (142 de base + 42 de esta fase) |
| `cd probe-cloudflare && node --test` | **19 pasan** (Node 24 ejecuta TypeScript sin compilar) |
| Ensayo de contrato: backend FastAPI real en local + código TypeScript del Worker (`probe-cloudflare/scripts/ensayo-local.ts`) | Midió 2 servicios con 4 subsolicitudes; el backend guardó `khipu ok` y `bancoestado http_5xx` y registró el latido; con un secreto equivocado, 401 y nada guardado |
| Respaldo cifrado y restauración aislada (§ 11) | Verificado con datos locales; un archivo alterado se rechaza |

Lo que cubren las pruebas nuevas:

- **Autenticación:** firma, secreto, sonda, hora, nonce corto, replay, cuerpo manipulado, ruta
  firmada, sonda desactivada, lista blanca antigua y bloqueo del protocolo antiguo para sondas v2.
- **Ingesta:** idempotencia, hora de medición, rechazo de mediciones viejas, futuras, fuera de
  alcance, repetidas o con un tipo inventado, y límites de tamaño. Un latido sin mediciones no
  activa la sonda.
- **Consenso:** escenarios A–H, sondas de la misma red, modo observación, modo mal escrito y pagos
  web frente a procesamiento.
- **Sondas sospechosas:** detección, caída masiva real (no se marca) y falta de comparación (no se
  marca). Esta prueba encontró un error real en la primera versión de la regla, que marcaba
  sospechosas a dos sondas durante una caída verdadera vista por dos de tres redes. Está corregido.
- **Salud:** exige 2 redes, 503 con la base caída, errores de tareas visibles hasta el siguiente
  éxito, aviso único de sonda sospechosa y edad del respaldo externo.
- **Programador:** retención de nonces y lotes.
- **Telegram:** reintento tras un 500 sin duplicar, timeout de red sin perder el aviso, 429
  detiene el lote, ensayo controlado con API simulada y negativa a correr en producción o sin bot de
  prueba.
- **Worker:** firma idéntica a la de Python (vector compartido), SSRF, clasificación (200, 403, 429,
  503, anti-robots, 404), 52x omitido, redirecciones (subdominio, destino ajeno y bucle; cada salto
  cuenta), timeout, error de red, presupuesto agotado, concurrencia ≤ 4, peor caso ≤ 50
  subsolicitudes y ≤ 6 conexiones, central caído y configuración incompleta.

**No medido:** la CPU real por invocación en Cloudflare. Las pruebas locales no la reflejan. Se
mide en el canario (etapa B) desde el panel de Workers.

## 16. Decisiones y sus costos

| Decisión | Por qué | Costo |
|---|---|---|
| El central asigna las URL y la sonda v2 no decide nada | Una sola autoridad; un Worker comprometido no puede apuntar a otros destinos | El Worker no sigue `meta refresh` (se mantiene liviano en CPU). Para sitios así, el alcance debe usar la URL final |
| Cobertura de Cloudflare por lista explícita, cada minuto | Las reglas de antigüedad exigen 2 de 3 muestras en 8 min; medir 407 servicios cada 15 min no aportaría votos | Cobertura pequeña (5 a 10 servicios) |
| Consenso por red | Evita que dos sondas en la misma máquina o red inflen el consenso | Hay que declarar la red de cada sonda en la configuración |
| HMAC con hora, nonce y hash del cuerpo (sin JWT ni mTLS) | Web Crypto nativo en Workers y `hmac` estándar en Python; sin dependencias ni criptografía propia | Requiere relojes razonables (± 5 min) |
| Las sondas antiguas siguen con su protocolo | Desplegar sin tocar las dos sondas que ya funcionan | El secreto antiguo sigue compartido; mitigado con la lista blanca. Migrarlas a v2 queda en el backlog |
| Cuarentena automática pero reversible en cada ciclo | Bajar falsos positivos sin perder cobertura en silencio: se avisa por Telegram y se ve en la salud | Una sonda en una red con problemas reales y aislados puede quedar fuera hasta que se normalice |
| Respaldo cifrado con llave pública en el servidor | El VPS nunca tiene con qué descifrar; si lo roban, los respaldos no sirven | Perder la llave privada (y su frase) es perder los respaldos: guárdala en el gestor de contraseñas |
| PC como almacenamiento externo | US$0 | RPO externo variable: depende de cuándo esté encendido |
