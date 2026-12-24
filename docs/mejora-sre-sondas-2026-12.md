# Mejora SRE de sondas y estado público — diciembre 2026

Diseño para las tres comprobaciones de isdown: **página pública**, **salud interna** y
**experiencia de usuarios**. Parte de lo ya implementado (consenso por red, evidencias restringidas,
circuit breaker, failover, capa de red y avisos de Telegram) y propone los cambios que faltan para
que el estado público refleje la experiencia real sin convertir cada bloqueo antibot en una caída.

> **Alcance y ética.** Todo lo de este documento asume autorización del operador del sitio para
> medirlo y, cuando corresponda, para configurar una excepción. No se resuelven CAPTCHAs, no se
> rota IP, no se usan proxies residenciales ni se disfraza la sonda de navegador para evadir
> controles. Una sonda que se identifica y pide acceso es más creíble —y más vendible— que una que
> intenta parecer humana.

**Estado de implementación (7-12-2026).** Ya están en el código: clasificación de 200 con reto,
mantenimiento y contenido inesperado; `<meta refresh>` también tras GET; marcadores de contenido
opcionales por servicio; autodiagnóstico de la sonda Python; exclusión de la sonda de borde para
sitios Cloudflare; ficha parcial inmediata; recuperación con 3 OK; página `/monitor` y User-Agent
con contacto; **modo navegador honesto** (`render = "browser"`, Playwright opcional) y **RUM anónimo**
(`POST /api/rum`, beacon muestreado). Detalle operativo en
[rum-y-navegador.md](rum-y-navegador.md). **Desplegado en producción el 10-12-2026:** central,
sondas Python y los 10 Workers. Las propuestas de más redes siguen pendientes.

---

## 0. Diagnóstico: qué existe y qué falta

### 0.1 Lo que ya está resuelto

| Pieza | Dónde | Estado |
|---|---|---|
| Taxonomía de evidencias (16 códigos) | `pulso/evidencia.py` | Implementado |
| Consenso por **red**, no por nombre | `pulso/status.py` | Implementado |
| Restricciones (403/429/reto) fuera del denominador | `pulso/status.py`, `pulso/evidencia.py` | Implementado |
| Capa de red (TCP + TLS) cuando el HTTP está bloqueado | `pulso/checker.py` | Implementado |
| Redirección por `<meta refresh>` y páginas anti-robots | `pulso/checker.py` | Implementado, con huecos |
| Circuit breaker por par (servicio, sonda) y failover | `pulso/breaker.py`, `pulso/failover.py` | Implementado |
| Salud detallada de isdown | `pulso/salud.py` | Implementado |
| Telegram: 5 min, 2 redes, cierre solo a quien recibió apertura | `pulso/status.py`, `pulso/avisos.py` | Implementado |
| Recuperación de una caída global exige 2 redes | `pulso/status.py:639-644` | Implementado |

### 0.2 Los huecos que este diseño cierra

1. **Un reto antibot con HTTP 200 se clasifica como `ok`.** `_classify_status()` devuelve `ok` para
   cualquier código < 400 y `es_anti_robots()` solo se evalúa cuando el código es 4xx/5xx
   (`pulso/checker.py:353`). Una página «Just a moment...» servida con 200 hoy sería «Funciona».
2. **El `<meta refresh>` solo se busca cuando se usó HEAD.** El bloque que lee el cuerpo y detecta la
   redirección HTML está dentro de `if via_head` (`pulso/checker.py:292-310`). Si el sitio no acepta
   HEAD y la sonda cae a GET, la página de paso con 200 no se sigue.
3. **No hay verificación de contenido esperado.** Se comprueba código HTTP, no que la página final
   sea la página real: un 200 de mantenimiento, un 200 con «Application Error» o un 200 de un destino
   equivocado pasan como buenos.
4. **La independencia de red es una etiqueta, no una propiedad verificada.**
   `PULSO_ALERT_PROBE_NETWORKS` agrupa sondas, pero nada impide que dos «redes» compartan ASN, prefijo
   o salida. Un Worker de Cloudflare (AS13335) cuenta como red distinta incluso si el sitio medido
   también está detrás de Cloudflare.
5. **El operador recibe «volvió» con la primera muestra sana.** `recovered_at` se fija en el primer
   `healthy_since` (`pulso/status.py:712-716`) y `_operador()` lo usa como señal de recuperación
   (`pulso/avisos.py:325-340`), antes de los 5 min de cierre. El anuncio público sí espera al cierre,
   pero el operador no.
6. **No existe salud interna por servicio.** Solo se mide la página pública. No hay endpoint
   autenticado, excepción de seguridad scoped ni latido emitido por el sitio.
7. **La ficha no muestra una falla parcial como estado.** `regional_only` solo cubre un caso estrecho
   (`pulso/status.py:416-418`); en el caso real «centro de datos 200 / casa timeout», la ficha puede
   decir «Funciona» mientras una red residencial no conecta.

---

## 1. Modelo: red independiente, evidencia y estados

### 1.1 Qué cuenta como red independiente

Una red es independiente para un servicio cuando difiere en **al menos dos** de estas dimensiones y
no comparte el mismo punto de falla:

| Dimensión | Cómo se registra | Por qué importa |
|---|---|---|
| ASN | `asn` de la sonda | Un mismo ASN comparte políticas y, a menudo, incidentes |
| Prefijo IP | `/24` IPv4 o `/48` IPv6 | Evita contar dos sondas del mismo bloque como dos redes |
| Resolución DNS | IP y ASN del resolver | Un resolver caído o geo-dirigido explica fallas selectivas |
| Tipo de ventaja | `datacenter`, `residencial`, `movil`, `edge-worker` | La experiencia de un usuario residencial no es la de un VPS |
| Borde CDN | `colo` / `cf-ray` / ASN del CDN | Si la sonda y el sitio comparten borde, comparten destino de falla |

Regla operativa: **se agrupa por `(asn, prefijo, resolver)` y cada grupo vale un voto**. Dos sondas
en la misma casa, o dos VPS del mismo proveedor en regiones distintas, no son dos redes para el
consenso (aunque sí sirven para medir cobertura).

### 1.2 Los cuatro estados públicos

| Estado | Significado | Evidencia mínima |
|---|---|---|
| **Funciona** | La página final cargó y el contenido esperado está presente desde al menos una red; o el sitio solo rechaza a las sondas pero la capa de red responde | 1 red con contenido verificado, o todas restringidas con TCP/TLS correctos |
| **Con problemas** | Hay una falla real desde al menos una red, o el contenido no es el esperado, pero no hay confirmación multisonda de caída | 1 red independiente con falla sostenida, o 2 redes con señales contradictorias |
| **Caído** | Falla confirmada desde ≥ 2 redes independientes (y al menos la mitad de las que miden), o fuente oficial mayor/crítica | 2 redes independientes con falla sostenida |
| **Sin datos** | No hay medición utilizable: sondas apagadas, sin muestras frescas, o el sitio nunca respondió bien | 0 redes con evidencia; nunca se deduce «Caído» de la ausencia |

Subestados de presentación: **En mantenimiento** (se muestra como «Con problemas» si hay impacto, o
como banda informativa si es programado) y **Lento** (se muestra como «Con problemas» cuando lo
confirman ≥ 2 redes). El estado público de cuatro valores no pierde el detalle: la ficha muestra el
subtítulo, el alcance y la confianza.

### 1.3 Confianza

| Nivel | Cuándo | Texto en la ficha |
|---|---|---|
| `confirmado` | ≥ 2 redes independientes coinciden en el resultado | «Confirmado desde 2 redes» |
| `parcial` | Solo 1 red independiente midió o discrepa | «Desde 1 red; aún sin confirmación» |
| `restringido` | El sitio rechaza a las sondas (reto, 403, 429) | «Alcanzable; contenido no verificable» |
| `sin_alcance` | Una red falla de forma sostenida y ≥ 2 redes ven bien el sitio | «Esta red no alcanza el sitio» |
| `insuficiente` | Sin datos frescos | «Sin datos» |

---

## 2. Comprobación 1 — página pública

### 2.1 HEAD, GET con límite o navegador

| Situación | Método recomendado | Qué obtiene | Coste |
|---|---|---|---|
| HTML estático, sin marcador de contenido, solo interesa disponibilidad | **HEAD** | Código, cabeceras, TLS, latencia; no cuerpo | 1 petición, ~1 KB |
| HTML con marcador de contenido, mantenimiento o error blando | **GET con límite** (32–64 KB, cortar al encontrar el marcador) | Código + cuerpo suficiente para verificar | 1 petición, 32–64 KB |
| JSON/API | **GET con límite** + parseo del esquema | Claves y valores esperados | 1 petición pequeña |
| HEAD rechazado (403/405/501/5xx) o sin cuerpo útil | **GET con límite** | Lo que ve un cliente sin JS | Igual que el anterior |
| Página renderizada por JS, SPA o flujo con cookies | **Navegador sintético** (Playwright/Chromium) cada 5–15 min, no cada minuto | DOM final, errores de consola, peticiones fallidas, CWV | 1–3 s de CPU y 200–400 MB por navegador |
| Reto antibot | **GET con límite**; si hay `cf-mitigated: challenge`, clasificar como restringido y **no** intentar resolverlo. Navegador solo para confirmar que es un reto, nunca para evadirlo | Evidencia de restricción | Bajo |
| Login/checkout | **Navegador con cuenta sintética autorizada**, nunca con credenciales reales de usuarios | Flujo completo | Alto; solo canario |
| Catálogo completo (400+ servicios) | **HEAD/GET** para todos; **navegador** solo para una lista canario | Cobertura vs. realismo | Presupuesto acotado |

**Regla de escalada:** no se usa el navegador por defecto. Se usa cuando (a) el servicio está
marcado `render = "browser"`, (b) el HTTP y el navegador discrepan de forma repetida, o (c) se está
validando un cambio de clasificador en un canario. El navegador es 50–100 veces más caro que un GET
y no debe consumir el presupuesto de las 400 páginas.

### 2.2 Verificar que cargó el contenido del destino final

La comprobación debe responder «¿la página final es la página que el visitante espera?», no solo
«¿el servidor respondió?». Contrato mínimo por servicio:

```toml
[servicio]
slug = "bancoejemplo"
url = "https://www.bancoejemplo.cl/"
render = "http"                      # http | browser
hosts_finales = ["www.bancoejemplo.cl", "bancoejemplo.cl"]
tipo_contenido = "text/html"
debe_contener = ["Banco Ejemplo", "Iniciar sesión"]   # 1–3 marcadores estables
no_debe_contener = ["Just a moment", "Application Error", "mantenimiento programado"]
titulo_regex = "(?i)banco ejemplo"
min_bytes = 2048
max_redirecciones = 5
```

Orden de verificación:

1. **Cadena de redirecciones**: cada salto 3xx debe tener `Location`; se registran los hosts. Al
   final, el host debe estar en `hosts_finales` (o en el mismo dominio registrable, si se permite
   `mismo_dominio = true`). Un destino fuera de la lista es `REDIRECCION_INESPERADA`, no «Caído».
2. **Código final**: 2xx (o el código esperado configurado, p. ej. 401 para una API que exige auth).
3. **Tipo de contenido**: `text/html`, `application/json`, etc.
4. **Tamaño mínimo**: evita el 200 vacío o el 200 de una página de error mínima.
5. **Marcadores**: `debe_contener` presentes y `no_debe_contener` ausentes. Los marcadores se eligen
   del HTML servido, no del DOM renderizado, salvo `render = "browser"`.
6. **Título** (si se configuró) y, en navegador, un selector visible.
7. **Huella estable** (opcional): hash del bloque de marcadores. Un cambio de hash no es falla; es
   una señal para revisar el marcador, no para abrir un incidente.

Un marcador ausente se clasifica como `CONTENIDO_INESPERADO` (falla funcional), no como
`HTTP_ERROR`. Es un síntoma: puede ser un despliegue, una caché, un A/B test o un WAF. No se afirma
la causa raíz sin una segunda fuente.

### 2.3 Reconocer redirección, reto, mantenimiento y error con 200

| Caso | Señales que se deben mirar | Clasificación | ¿Es caída? |
|---|---|---|---|
| **Redirección HTTP** | 301/302/303/307/308 + `Location`; cadena ≤ 5; host final permitido | `REDIRECT` (se sigue) | Solo si el destino final falla |
| **Redirección HTML** | 200 + `<meta http-equiv="refresh" content="0; url=...">` inmediato (≤ 5 s), fuera de `<noscript>` | `REDIRECT_HTML` (se sigue) | Solo si el destino final falla |
| **Redirección JS** | `window.location`, `location.replace`, framework router | `INTERSTICIAL_JS` | No verificable por HTTP; navegador o «Sin datos» |
| **Bucle de redirecciones** | Se supera `max_redirecciones` o vuelve al mismo destino | `REDIRECT_LOOP` | No: suele exigir cookies/JS; restringido |
| **Reto antibot** | `cf-mitigated: challenge` (cualquier código), `cf-chl-*`, `challenge-platform`, «Just a moment...», `captcha-delivery`, `px-captcha`, `_Incapsula_Resource` | `BOT_CHALLENGE` | **No**: el sitio responde y protege |
| **Bloqueo WAF** | 403/429 sin señales de reto; `Retry-After`; página «Access denied» | `ACCESS_RESTRICTED` / `RATE_LIMITED` | **No** |
| **Mantenimiento** | 503 + `Retry-After`, o 200 con marcador de mantenimiento, o estado oficial `maintenance` | `MAINTENANCE` | No es «Caído»; es «En mantenimiento» |
| **Error con 200** | 200 pero falta el marcador, título de error, cuerpo vacío, JSON `{"error":...}`, «Application Error» | `CONTENIDO_INESPERADO` | Sí, funcional; confirmar con 2 redes o navegador |
| **Soft 404** | 200 con «no encontrado» o redirección a home | `CONTENIDO_INESPERADO` | Depende: si la URL cambió, es configuración, no caída |

**Importante sobre `server: cloudflare`:** no es una señal de reto. Muchos sitios usan Cloudflare y
responden 200 normalmente. Solo `cf-mitigated: challenge` (valor documentado) o las firmas de la
página de reto justifican `BOT_CHALLENGE`. El código actual ya evita suponer «todo 403 es
Cloudflare»; hay que extender esa prudencia a los 200.

### 2.4 Cambios concretos en el código actual

| Cambio | Archivo | Detalle |
|---|---|---|
| Evaluar `es_anti_robots()` también en 2xx | `pulso/checker.py` | Mover la comprobación fuera del bloque `http_5xx/http_4xx`; mirar `r.extensions["cuerpo"]` y `cf-mitigated` en todos los códigos |
| Detectar `<meta refresh>` también tras GET | `pulso/checker.py:292-310` | El cuerpo ya se leyó en el GET; reutilizarlo en vez de releer, y aplicar `meta_refresh()` sin depender de `via_head` |
| Verificar host final y marcadores | `pulso/checker.py` | Añadir `Resultado.host_final`, `contenido_ok`, `marcador_faltante`; no cambiar el esquema de `checks` en la primera fase: guardar el resumen en `detail` |
| Nueva evidencia `CONTENIDO_INESPERADO` y `MAINTENANCE` | `pulso/evidencia.py` | Se deduce de `kind`/`detail`; no requiere migración |
| No abrir incidente por `BOT_CHALLENGE` ni `MAINTENANCE` | `pulso/status.py` | Ya ocurre con `restringida`; ampliar a mantenimiento |
| Mostrar falla parcial en la ficha | `pulso/status.py` | Ver §6; cambiar `regional_only` por una regla explícita de «1 red independiente con falla sostenida» |
| Presupuesto de cuerpo configurable | `pulso/config.py` | `PULSO_CONTENT_MAX_BYTES` (32–64 KB) y `PULSO_CONTENT_TIMEOUT_SECONDS` |

Mapeo de las evidencias nuevas: `CONTENIDO_INESPERADO` entra en `FALLAS_DEL_SERVICIO` (es una falla
funcional, no una restricción); `MAINTENANCE` no es falla ni restricción: se traduce al estado
`mantenimiento`; `REDIRECT_LOOP` y `REDIRECT_INESPERADA` se tratan como `ACCESS_RESTRICTED` para el
consenso (no suman a «Caído»), pero se muestran con su motivo propio; `BOT_CHALLENGE` sigue siendo
restricción.

**No** se propone leer el cuerpo completo de todas las páginas: eso multiplica el ancho de banda y
rompe la cortesía. Se lee hasta el marcador o hasta el límite, y se corta.

### 2.5 Presupuesto y cortesía

- Una petición por servicio y minuto; GET limitado solo cuando HEAD no basta.
- `User-Agent` honesto: `Mozilla/5.0 (compatible; isdownMonitor/1.0; +https://isdown.../monitor)`.
- Sin cookies, sin JavaScript en modo HTTP, sin proxies del entorno.
- Respetar `Retry-After` y el circuit breaker; no reintentar un reto.
- Navegador: concurrencia ≤ 2, timeout 15 s, sin descargas, sin credenciales, egress allowlist.
- Registrar `bytes_leidos` y `metodo` para auditar el costo real.

---

## 3. Comprobación 2 — salud interna

### 3.1 Comparación de las tres opciones

| Opción | Qué falla detecta | Punto ciego | Cómo limitar el acceso de la sonda | Cuándo usarla |
|---|---|---|---|---|
| **Endpoint autenticado de salud** (`/__isdown/health`) | Proceso de aplicación, base de datos, caché, cola, migraciones, dependencias internas, versión/compilación; permite saber *por qué* falla el origen | DNS, TLS, CDN, WAF, balanceador, ruta de usuario, último kilómetro; un health superficial puede devolver 200 con la app rota; una caché puede servir un 200 viejo | Token/HMAC por sonda, timestamp + nonce, `Cache-Control: no-store`, 404 sin auth, IP allowlist, rate limit, respuesta mínima sin secretos, ruta no enlazada | Clientes con SLA y servicios propios; cuando la página pública falla y se necesita distinguir origen de borde |
| **Excepción de seguridad limitada a una ruta** | Si el WAF/bot protection es la causa del bloqueo; permite que la sonda llegue al origen y verifique contenido sin desactivar el resto | No detecta fallas del origen (las verá, pero no las explica); una regla demasiado amplia abre un agujero; en Cloudflare Free, Bot Fight Mode no se puede saltar por ruta; la IP de la sonda puede cambiar | Regla por ruta exacta + método + lista de IPs + cabecera secreta; `Skip` solo de `http_request_sbfm`, `http_ratelimit` y managed rules; logging; alerta si el volumen de coincidencias sube; revisión trimestral | Sitios propios o clientes que autorizan la excepción; cuando el reto impide verificar contenido |
| **Señal periódica emitida por el servidor** (heartbeat) | Proceso/scheduler vivo, conectividad saliente, jobs retrasados, transacción canario; detecta fallas que bloquean la entrada pero no la salida | Ruta de entrada (DNS/TLS/LB/WAF), experiencia real del visitante, red del usuario; un proceso colgado puede seguir emitiendo; reloj/desfase; replay | Solo salida (sin puerto entrante), token por sitio, HMAC + timestamp + secuencia, TLS, ventana de replay, límite de frecuencia, sin PII | Clientes con jobs/colas; complemento del endpoint, no sustituto |

### 3.2 Combinación recomendada

Para cada servicio, en este orden:

1. **Página pública** (siempre): responde «¿puede un visitante cargar la página y ver el contenido?».
2. **Endpoint de salud** (solo si el cliente lo expone y autoriza): responde «¿el origen y sus
   dependencias están sanos?». Se consulta cada 1–5 min, no cada 30 s.
3. **Heartbeat** (solo si el cliente lo emite): responde «¿el proceso sigue haciendo su trabajo?».
   Se espera cada 30–60 s; si falta 3 intervalos, `SIN_LATIDO`, no `CAÍDO`.

La regla de interpretación es:

| Página pública | Salud interna | Heartbeat | Interpretación |
|---|---|---|---|
| OK | OK | OK | Funciona |
| Falla | OK | OK | Falla de borde/red (DNS, TLS, WAF, CDN, ruta); investigar por capas |
| Falla | Falla | OK | Falla del origen/aplicación; el heartbeat del sidecar no basta |
| Falla | Falla | Sin latido | Falla del host/proceso; prioridad alta |
| OK | Falla | Falla | Contradicción: puede ser health superficial o heartbeat de un componente no crítico; no anunciar «Caído» sin más evidencia |
| Sin datos | OK | OK | El sitio responde al origen pero no a las sondas: restricción o ruta; no es caída |

### 3.3 Contrato del endpoint de salud

```http
GET /__isdown/health HTTP/1.1
Host: cliente.example
X-Isdown-Probe: santiago-hogar
X-Isdown-Ts: 1765000000
X-Isdown-Nonce: 8f3...
X-Isdown-Signature: hex(HMAC-SHA256(secreto,
  "GET\n/__isdown/health\n1765000000\n8f3...\n" + sha256("")))
```

Respuesta 200:

```json
{
  "status": "ok",
  "version": "2026.12.1",
  "ts": "2026-12-07T12:00:00Z",
  "checks": {
    "db":    {"ok": true, "ms": 3},
    "cache": {"ok": true, "ms": 1},
    "queue": {"ok": true, "lag_s": 1}
  }
}
```

Respuesta 503:

```json
{"status":"fail","version":"2026.12.1","checks":{"db":{"ok":false,"error":"timeout"}}}
```

Reglas:

- Sin auth válida: **404** (no 401, para no revelar la ruta) o 401 si el cliente prefiere.
- `Cache-Control: no-store`, `X-Robots-Tag: noindex`, `Content-Type: application/json`.
- Sin secretos, sin rutas internas, sin nombres de host internos, sin PII.
- Solo `GET`; rate limit 1 req/10 s por token; timeout interno 2 s.
- Un componente no crítico no debe tumbar el 200; se marca `degraded` y se explica.
- El token se guarda en el gestor de secretos del cliente, no en el catálogo ni en git.

### 3.4 Excepción de seguridad: cómo hacerla sin abrir el sitio

**Cloudflare (sitio del cliente o propio):**

- Lo correcto es una regla `Skip` **scoped**: ruta exacta `/__isdown/health`, método `GET`, IP de la
  sonda en una lista, y solo las fases necesarias (`http_request_sbfm`, `http_ratelimit`,
  `http_request_firewall_managed`). No usar «All remaining custom rules» ni desactivar el WAF.
- **Límite real:** en el plan Free, **Bot Fight Mode no se puede saltar con reglas WAF**. La
  documentación lo dice explícitamente. La alternativa es una **IP Access Rule de tipo Allow** para
  la IP dedicada de la sonda (Bot Fight Mode no se dispara si la regla de IP coincide primero), pero
  esa regla bypassa custom rules, rate limiting y managed rules **para esa IP en todo el sitio**. Es
  una exención más amplia: úsese solo con una IP de salida dedicada, documentada y monitorizada.
- Si se necesita una excepción por ruta y el sitio está en Free, la vía limpia es **Pro** (US$20/mes
  con facturación anual o US$25/mes mensual) para tener Super Bot Fight Mode + `Skip` por ruta. Es
  un costo del sitio, no de isdown, y solo se justifica si el reto impide verificar contenido.
- Alternativa sin tocar el WAF: publicar la salud en un **hostname separado** con el mismo token,
  fuera de la protección de bots, y mantener el resto del sitio protegido. Añade superficie DNS/TLS;
  se compensa con auth, IP allowlist y rate limit.
- Si el cliente usa otro WAF: AWS WAF con scope-down statement + IP set; Fastly con `VCL` y
  `X-Isdown`; nginx con `location = /__isdown/health { allow ...; deny all; auth_request ...; }`.
  El principio es el mismo: **ruta exacta, auth, IP, logs, sin desactivar el resto**.

Checklist para conservar las protecciones:

- [ ] La excepción aplica solo a una ruta y un método.
- [ ] La IP de la sonda es dedicada y estable; si cambia, se actualiza la lista.
- [ ] Hay un token/HMAC además de la IP (la IP sola no autentica).
- [ ] La regla está logueada y se alerta si el volumen de coincidencias se dispara.
- [ ] No se desactiva Bot Fight Mode ni el WAF global.
- [ ] Se prueba en una zona/entorno controlado antes de producción.
- [ ] Se revisa cada trimestre y se revoca al dar de baja al cliente.

### 3.5 Heartbeat: contrato mínimo

```http
POST /api/interno/latido-cliente
Authorization: Bearer <token-del-sitio>
Content-Type: application/json

{"sitio":"cliente-x","ts":"2026-12-07T12:00:00Z","seq":1842,
 "estado":"ok","checks":{"db":true,"queue_lag_s":1},
 "firma":"hex(HMAC-SHA256(secreto, sitio|ts|seq|estado))"}
```

- Ventana de reloj ±120 s; `seq` estrictamente creciente; nonce o `(sitio, seq)` único.
- Si no llega en 3 intervalos: `SIN_LATIDO` (no `CAÍDO`). Se combina con la página pública.
- El central no abre puertos hacia el cliente: solo recibe.
- Si el heartbeat dice `fail` y la página pública está OK, se muestra «Con problemas» con la
  explicación «el propio sitio informa una falla interna»; es evidencia fuerte, pero se confirma con
  el endpoint si existe.

---

## 4. Comprobación 3 — experiencia de usuarios

### 4.1 ¿Otro ISP, navegador sintético o RUM?

| Opción | Qué añade | Sesgo / punto ciego | Costo aproximado | Veredicto |
|---|---|---|---|---|
| **Otro ISP (residencial/móvil)** | Diversidad de último kilómetro, DNS del ISP, CGNAT, routing local; detecta el caso «desde mi casa no conecta» | No es una muestra representativa de todos los usuarios; una sola casa no cubre a todos los ISP; mantenimiento físico | Mini PC US$60–150 una vez + US$3–8/mes de electricidad; SIM 4G US$5–10/mes; o un VPS en otro ASN US$5–6/mes (pero no es último kilómetro) | **Sí**, una o dos redes residenciales; es la evidencia que falta para el caso real |
| **Navegador sintético** | JS, cookies, service workers, CWV, errores de consola, retos, flujos de checkout | Sigue siendo un bot; caro; frágil; no representa dispositivos/redes reales; puede ser bloqueado igual | Playwright/Chromium en un VPS 2 GB: US$10–12/mes; Cloudflare Browser Rendering: US$0.09/hora de navegador + US$2/navegador concurrente; gestionado: US$50–200/mes | **Sí, como canario** para 20–50 servicios, no para todo el catálogo |
| **RUM con datos anonimizados** | La experiencia real: TTFB, LCP, INP, CLS, errores de recursos/fetch, ISP/ASN/dispositivo; detecta fallas que las sondas no ven | Solo mide a quien pudo cargar el beacon; adblockers, CSP, bots; sesgo de supervivencia; privacidad | Cloudflare Web Analytics: gratis en todos los planes; propio: 1–2 semanas de desarrollo + almacenamiento mínimo | **Sí**, como corroboración; nunca como única fuente |

### 4.2 Cómo comprobar que las redes aportan evidencia independiente

1. **Fingerprint de red**: `(asn, prefijo /24 o /48, resolver, tipo de ventaja, borde CDN)`.
   Se agrupa por fingerprint; un grupo = un voto.
2. **Matriz de co-falla** de 30 días por par de sondas:
   - `N`: observaciones conjuntas.
   - `φ` (phi): correlación de fallas. `φ > 0.8` con el mismo ASN/prefijo sugiere destino común.
   - `divergencias`: ocasiones en que una falla y la otra no. Un par sin divergencias históricas no
     ha demostrado independencia.
3. **Camino**: primeros 3 saltos ASN de un `traceroute`/MTR desde cada sonda; si comparten salida y
   últimos saltos, se tratan como una.
4. **DNS**: comparar respuestas A/AAAA y el resolver usado; un sitio con geo-DNS puede dar IPs
   distintas por diseño, no por falla.
5. **Prueba de inyección de falla** (la única prueba fuerte): bloquear el destino solo en una sonda
   (firewall/egress), y verificar que solo esa sonda falla y que el estado no pasa a «Caído» sin
   quórum. Repetir con dos sondas independientes y comprobar que sí pasa. Esto se hace en el entorno
   controlado, no en producción.
6. **Revalidación trimestral**: si un par deja de divergir o cambia de ASN, se fusiona su voto.

### 4.3 El caso Cloudflare: sonda y sitio en la misma red

Un Worker de Cloudflare sale por **AS13335**. Si el sitio medido también está detrás de Cloudflare:

- La petición del Worker y la del visitante pueden atravesar el **mismo borde** y depender del mismo
  control plane. Un incidente de Cloudflare puede tumbar la sonda y el sitio a la vez.
- Cloudflare trata el tráfico de Workers de forma particular (mismo ASN, posibles reglas de bot
  management, y restricciones como el error 1042 al intentar fetch desde otro Worker de la misma
  zona). No es una ventana neutral.
- Por tanto, **el Worker no cuenta como red independiente para sitios Cloudflare-fronted**. Sirve
  como canario de borde y para medir sitios que no están en Cloudflare, pero el quórum de «Caído» y
  de recuperación debe venir de al menos una red no-Cloudflare (VPS y/o residencial).
- Si el sitio y la sonda comparten ASN, se marca `same_asn = true` y se excluye del denominador de
  redes independientes; se muestra en la ficha como «sonda de borde, no independiente».
- Para sitios que no están en Cloudflare, el Worker sí puede ser una red independiente (AS13335 vs.
  ASN del sitio), siempre que el prefijo y el resolver también difieran.

### 4.4 Recomendación

- **Esta semana:** mantener las tres sondas; añadir una cuarta temporal (portátil con hotspot 4G o
  una casa con otro ISP) para medir el caso real durante 7 días. No se necesita hardware nuevo si se
  reutiliza un equipo; el costo es ~US$0–10.
- **Clientes de pago:** 5–7 ventajas: 2 cloud en ASN distintos, 2 residenciales en ISP distintos, 1
  móvil, 1 navegador canario, y el Worker como borde (no quórum para Cloudflare). RUM propio al 1–5 %
  de sesiones. Esto permite afirmar «falla desde 2 de 3 redes independientes» con propiedad.

---

## 5. Matriz evidencia → estado

Notación: `F` = redes independientes con falla; `S` = redes independientes con éxito verificado.
«1 red» significa que solo una red independiente tiene evidencia; no que solo exista una sonda.

| # | Caso | Síntoma medido | Clasificación de la sonda | 1 red independiente | ≥ 2 redes independientes | Estado público | Causa raíz confirmada |
|---|---|---|---|---|---|---|---|
| 1 | **DNS** | `NXDOMAIN`, `SERVFAIL` o timeout de resolución | `DNS_ERROR` | Con problemas (parcial) | Caído si `F ≥ 2` y `F ≥ S` | Con problemas / Caído | Solo con NS/SOA autoritativos, registrador o DNSSEC; un resolver local no confirma la causa |
| 2 | **TLS** | Certificado vencido, hostname mismatch, handshake fallido | `TLS_ERROR` | Con problemas (parcial) | Caído si `F ≥ 2` | Con problemas / Caído | Sí con `openssl s_client`/CT y 2 redes; cadena incompleta no es falla (el navegador la completa) |
| 3 | **Timeout al conectar** | TCP SYN sin respuesta en 10 s; `timeout (conexión)` | `TIMEOUT` | Con problemas (parcial) | Caído si `F ≥ 2` | Con problemas / Caído | No por sí solo: puede ser ruta, firewall, DDoS mitigation o geo-bloqueo; confirmar con MTR/looking glass y otra sonda del mismo ISP |
| 4 | **HTTP 5xx** | 500/502/503/504 | `SERVER_ERROR` / `UPSTREAM_ERROR` | Con problemas (parcial) | Caído si `F ≥ 2` | Con problemas / Caído | Solo con cuerpo/upstream/status oficial; 503 + `Retry-After` + marcador = mantenimiento, no caída |
| 5 | **Reto antibot** | `cf-mitigated: challenge`, «Just a moment...», 403/429 con firma de reto | `BOT_CHALLENGE` / `RATE_LIMITED` | Funciona (restringido) | Funciona (restringido) si la capa de red es OK | Funciona; contenido no verificable | Es protección, no caída; confirmar con la cabecera y el HTML del reto |
| 6 | **Sin datos de una sonda** | Sonda apagada, sin muestras frescas, latido viejo | `PROBE_OFFLINE` | Sin datos para esa red; el resto decide | Sin datos si todas faltan | Sin datos (global) o Funciona (parcial) | No se deduce caída de la ausencia; revisar salud de la sonda |
| 7 | **Resultados contradictorios** | 1 OK + 1 timeout + 1 5xx | Falla + éxito | Con problemas (parcial) | Caído si `F ≥ 2` y `F ≥ S`; si el OK es de la misma ASN/CDN, no cuenta | Con problemas / Caído | La contradicción es el síntoma; la causa se confirma por capa (DNS/TLS/TCP/HTTP) y por independencia |
| 8 | **200 con contenido inesperado** | 200 pero falta el marcador, título de error, cuerpo vacío, JSON de error | `CONTENIDO_INESPERADO` | Con problemas (parcial) | Caído funcional si `F ≥ 2` | Con problemas / Caído | No sin navegador/RUM/notas de despliegue; puede ser caché, A/B, WAF o error de marcador |
| 9 | **Redirección / página de paso** | 3xx en cadena, `<meta refresh>` a destino caído, host final inesperado, bucle | `REDIRECT` / `REDIRECT_HTML` / `REDIRECT_LOOP` | Con problemas si el destino falla o el host es inesperado | Caído si el destino falla desde ≥ 2 redes | Con problemas / Caído | El destino final se mide; la página de paso sola no es caída; un bucle suele ser restricción |
| 10 | **Lentitud** | Mediana > 3× la base de 24 h y > 3 s, sin timeout | `DEGRADED` | Funciona con nota de latencia | Con problemas (Lento) si ≥ 2 redes | Funciona / Con problemas | No sin comparar TTFB, conexión y TLS; puede ser origen, CDN o ruta |

### 5.1 Síntoma vs. causa raíz

| Síntoma (lo que mide la sonda) | No confirma por sí solo | Qué lo confirma |
|---|---|---|
| «No resuelve» | Que el dominio esté caído | NS/SOA autoritativos, registrador, DNSSEC, resolución desde 2 resolvers independientes |
| «No conecta en 10 s» | Que el sitio esté caído | MTR/traceroute desde esa red, looking glass del ISP, otra sonda del mismo ISP, BGP |
| «Certificado vencido» | Que todos los usuarios fallen | `openssl s_client` desde 2 redes, CT logs, fecha de expiración |
| «HTTP 503» | Que la aplicación esté caída | Cuerpo, cabeceras de upstream, status oficial, logs del cliente |
| «200 sin el marcador» | Que el sitio esté roto | Navegador, captura, RUM, release notes; descartar marcador obsoleto |
| «Reto antibot» | Que el sitio esté caído | `cf-mitigated`, HTML del reto, logs del WAF; es una restricción, no una falla |
| «Una red no conecta» | Que el sitio esté caído | Que las otras redes sean independientes y estén estables; historial de divergencia |

La ficha debe mostrar el síntoma en lenguaje claro («No conecta desde la red residencial») y, solo
cuando exista, la causa confirmada («Certificado vencido», «Mantenimiento informado por el
proveedor»). Si no hay causa confirmada, se dice «causa en investigación»; no se inventa.

---

## 6. Reglas de escalamiento: ficha, incidente y Telegram

### 6.1 Tres niveles, tres velocidades

| Señal | Ficha (público) | Incidente | Telegram |
|---|---|---|---|
| 1 muestra fallida en cualquier red | **Con problemas**, inmediato, con alcance y confianza | No | No |
| 1 red independiente con falla sostenida (3 muestras consecutivas, ≈2 min) | **Con problemas** con «desde 1 red» | **Incidente parcial** (alcance de esa red) | Solo operador, tras 10 min |
| 2 redes independientes con falla sostenida (2 de las últimas 3 muestras, ≈1–2 min) | **Caído** | **Incidente global** inmediato | Apertura tras 5 min sostenidos y muestras frescas |
| Fuente oficial mayor/crítica | **Caído** | **Global** inmediato | Inmediato |
| Reto antibot | **Funciona** (restringido) | No | No |
| Mantenimiento (503 + marcador o estado oficial) | **En mantenimiento** | No; se registra como ventana | No |
| Sonda sin datos / apagada | **Sin datos** para esa red | No | Alerta de salud de la sonda al operador |
| Recuperación: 1 muestra OK | **Recuperación en observación** | Sigue abierto | Operador: «posible recuperación (1/3)» |
| Recuperación: 3 OK + 5 min + 2 redes | **Funciona** | **Cerrado** | «Volvió a funcionar» verificado |

### 6.2 Reglas concretas

**Abrir incidente:**

- Global: `F ≥ 2` redes independientes con falla sostenida (2 de las últimas 3 muestras, incluida la
  más reciente), y `F ≥ S`; o fuente oficial `major`/`critical`; o contenido inesperado confirmado
  por 2 redes.
- Parcial: `F = 1` red independiente con 3 muestras fallidas consecutivas (≈2 min) y falla de
  servicio (DNS/TLS/conexión/5xx/contenido), **no** reto, mantenimiento ni sonda sospechosa.
- No abrir por: un solo paquete perdido, un reto, un mantenimiento informado, una sonda sin datos,
  una latencia alta desde una sola red, o una sonda marcada sospechosa.

**Cerrar incidente:**

- Global: 3 muestras OK consecutivas por cada una de las 2 redes requeridas (≥ 5 min estables),
  contenido verificado (no solo 200), sin `unresolved_failure`.
- Parcial: 3 muestras OK de la red afectada (≥ 3 min), sin fallas de otras redes.
- Si vuelve a fallar durante la ventana: se cancela el cierre, se mantiene abierto y no se envía
  «volvió».

**Telegram:**

- Apertura pública: solo incidente global, ≥ 5 min sostenidos, 2 redes independientes con muestras
  frescas, ninguna restringida/sospechosa; o fuente oficial mayor/crítica.
- Parcial: solo al operador, tras 10 min; nunca a suscriptores.
- Sin duplicados: una apertura y un cierre por incidente y chat (`TelegramDelivery` ya lo garantiza).
- Anti-flapping: si el servicio tuvo ≥ 2 incidentes en 24 h, subir la persistencia a 10 min y
  suprimir una nueva apertura durante 30 min tras el cierre, salvo que la severidad suba a «Caído».
- Ventanas de mantenimiento y despliegues: no enviar Telegram; la ficha sí muestra el estado.
- Límites de Telegram: ≤ 1 mensaje/s por chat, ≤ 20/min en grupo, ~30/s en difusión; agrupar y
  respetar `429`/`Retry-After` (el código actual ya reintenta a los 2 min y corta el lote ante 429).

### 6.3 Recuperación con evidencia

El cambio clave es separar **candidato** de **verificado**:

- `recovered_at` (actual) pasa a significar «primera muestra sana» y solo se usa para el operador.
- `recovery_verified_at` (nuevo, o `ended_at` como fuente de verdad) se fija cuando se cumplen 3 OK
  + 5 min + 2 redes + contenido OK.
- La **ficha no se fuerza a «Con problemas»** mientras se espera la segunda red: si ya responde, se
  muestra lo medido y el incidente queda como «Recuperando». El aviso público y el cierre sí esperan
  la evidencia completa.
- El mensaje «Volvió a funcionar» se envía **solo** con `recovery_verified_at`. Antes, el operador
  recibe «posible recuperación (1/3 muestras); no anunciado».
- Si el incidente fue parcial, la recuperación la confirma la red afectada; si fue global, las 2
  redes. El código actual ya exige 2 redes para cerrar una caída global (`status.py:639-644`); se
  mantiene y se le añade el conteo de muestras y la verificación de contenido.

### 6.4 Ejemplo real: 200 en el centro de datos, timeout en casa

1. **T+0**: Vultr y Cloudflare reciben 200; la red residencial agota 10 s al conectar.
   - Ficha: «Con problemas desde la red residencial» (parcial). No hay incidente global.
   - Operador: nota informativa; no Telegram público.
2. **T+2 min**: la red residencial sigue fallando (3 muestras). Se abre **incidente parcial** con
   alcance «red residencial». La ficha dice «No conecta desde la red residencial; otras 2 redes
   responden».
3. **T+10 min**: sigue igual. Telegram solo al operador: «posible problema de ruta/ISP». Se ejecuta
   MTR desde esa red y se compara con otra sonda del mismo ISP.
4. **T+60 min**: si las otras 2 redes llevan estables y la residencial no tiene ningún OK, se marca
   `sin_alcance` («probable restricción por país o por red»), no «Caído». El estado global vuelve a
   «Funciona» con la nota de alcance. Si no se cumplen las condiciones, sigue «Con problemas».
5. **Recuperación**: la residencial devuelve 3 OK consecutivos; se cierra el incidente parcial y se
   informa «recuperación verificada desde la red residencial».

Esto evita el peor resultado: decir «Funciona» cuando una parte real de los visitantes no puede
entrar, y también decir «Caído» cuando solo una ruta tiene un problema.

---

## 7. Propuesta A — aplicable esta semana (3 sondas)

**Objetivo:** cerrar los falsos positivos/negativos del clasificador y separar ficha, incidente y
Telegram, sin cambiar de infraestructura.

**Implementado en el repositorio (7-12-2026):** puntos 1–4 de este alcance, con pruebas. Queda
desplegar y observar en sombra. Los puntos de infraestructura de la propuesta B siguen pendientes.

### 7.1 Alcance

1. **Clasificador v3** en `pulso/checker.py` + `pulso/evidencia.py`:
   - 200 con reto → `BOT_CHALLENGE`; 200 con mantenimiento → `MAINTENANCE`; 200 sin marcador →
     `CONTENIDO_INESPERADO`.
   - `<meta refresh>` también tras GET; host final y cadena de redirecciones.
   - Marcadores solo para 20–30 servicios de alto valor; el resto sigue por código HTTP.
2. **Independencia explícita**: nueva `PULSO_PROBE_IDENTIDAD` con `asn`, `prefijo`, `resolver` y
   `tipo`, sin cambiar el formato actual de `PULSO_PROBE_NETWORKS`; el Worker se marca
   `independiente: false` para sitios Cloudflare.
3. **Reglas de tres niveles** en `pulso/status.py` y `pulso/avisos.py`:
   - Ficha parcial inmediata.
   - Incidente parcial a los ≈2 min; global a los ≈1–2 min con 2 redes.
   - Telegram global a los 5 min; recuperación verificada a los 5 min con 3 OK y 2 redes.
   - `recovered_at` (candidato) vs. cierre verificado.
4. **Modo sombra 7 días**: calcular el estado v3 y guardarlo, pero seguir mostrando el estado actual.
   Comparar discrepancias; solo entonces activar.
5. **Entorno controlado**: `docker compose` con sitios de prueba (200 reto, 200 mantenimiento, 200
   error, meta refresh a destino caído, 5xx, timeout, TLS vencido) y `PULSO_SIMULACRO_HOST`.

### 7.2 Costo y esfuerzo

| Concepto | Costo |
|---|---|
| Software | US$0 (código propio) |
| Infraestructura | US$0: las 3 sondas actuales; opcional US$5/mes de VPS de pruebas |
| Cloudflare Pro (solo si el sitio propio está en Free y Bot Fight Mode bloquea) | US$20/mes anual o US$25/mes mensual |
| Esfuerzo | 3–5 días de una persona + 1 día de pruebas |
| Riesgo | Bajo: flags, sombra y rollback |

### 7.3 Cambios necesarios

| Archivo | Cambio |
|---|---|
| `pulso/checker.py` | Clasificación 2xx, meta refresh tras GET, host final, marcadores, `bytes_leidos` |
| `pulso/evidencia.py` | `CONTENIDO_INESPERADO`, `MAINTENANCE`, `REDIRECT_*` |
| `pulso/status.py` | Regla de falla parcial, incidente parcial, recuperación con 3 OK, exclusión de no independientes |
| `pulso/avisos.py` | `recovered_at` candidato vs. cierre verificado; anti-flapping; Telegram solo global |
| `pulso/config.py` | `PULSO_CONTENT_MAX_BYTES`, `PULSO_CONTENT_TIMEOUT_SECONDS`, `PULSO_NETWORK_INDEPENDENCE` |
| `catalog/servicios.toml` | `debe_contener`, `no_debe_contener`, `hosts_finales`, `render` para 20–30 servicios |
| `tests/` | `test_checker_contenido.py`, `test_estado_parcial.py`, `test_recuperacion.py`, `test_independencia.py` |
| `docs/` | Este documento + runbook de rollback |

### 7.4 Pruebas de aceptación

- [ ] Fixture 200 + `cf-mitigated: challenge` → `BOT_CHALLENGE`, «Funciona (restringido)», sin
      incidente ni Telegram.
- [ ] Fixture 200 + marcador de mantenimiento → `MAINTENANCE`, «En mantenimiento», sin Telegram.
- [ ] Fixture 200 + «Application Error» o sin marcador → `CONTENIDO_INESPERADO`; ficha «Con
      problemas»; incidente solo tras 2 muestras/2 redes.
- [ ] Fixture 200 + `<meta refresh>` a destino caído → se sigue y se reporta el fallo del destino
      con su host; no se queda en «Funciona».
- [ ] Fixture 301/302 en cadena → host final correcto; host inesperado → «Con problemas».
- [ ] Fixture 503 + `Retry-After` + mantenimiento → «En mantenimiento»; 503 sin marcador → 5xx.
- [ ] DNS/TLS/timeout/5xx → códigos y textos correctos; TLS con cadena incompleta no es falla.
- [ ] 1 red con timeout + 2 OK → «Con problemas» parcial, sin Telegram; 2 redes independientes con
      falla + 1 OK → «Caído»; el OK del Worker en sitio Cloudflare no cuenta.
- [ ] Sonda apagada → «Sin datos» para esa red; no «Caído».
- [ ] Recuperación: 1 OK no anuncia; 3 OK + 5 min + 2 redes sí; si vuelve a fallar, no se anuncia.
- [ ] Telegram: sin duplicados, reintento a los 2 min, 429 corta el lote, cierre solo a quien recibió
      la apertura.
- [ ] Prueba de independencia: bloquear el destino en una sola sonda; solo esa falla; el estado no
      pasa a «Caído»; bloquear dos independientes; sí pasa.
- [ ] WAF controlado: en una zona de pruebas, Bot Fight Mode bloquea; la IP Access Rule Allow lo
      desbloquea; documentar que el `Skip` por ruta requiere Pro. Verificar que el resto de rutas
      sigue protegido.
- [ ] Sombras 7 días: discrepancias v3 vs. actual < 1 %, todas explicadas.

### 7.5 Despliegue y rollback

1. Rama + pruebas locales; `pytest -q` y `node --test`.
2. Entorno de simulacro con Docker; no tocar producción.
3. Desplegar con `PULSO_EVIDENCIA_V3=observacion`; el estado público no cambia.
4. Canario: 5 servicios con contenido y 1 cliente con salud interna.
5. Activar `PULSO_EVIDENCIA_V3=on` por servicio, no global.
6. Rollback: volver la variable a `observacion` o `off`; no hay migración destructiva.

---

## 8. Propuesta B — clientes de pago

**Objetivo:** poder afirmar «falla confirmada desde 2 de 3 redes independientes», medir la
experiencia real y cumplir un SLA, sin que el costo operativo se dispare.

### 8.1 Arquitectura

- **5–7 ventajas:** 2 cloud en ASN distintos (Vultr US$5/mes + otro US$5–6/mes), 2 residenciales en
  ISP chilenos distintos (mini PC US$60–150 c/u + US$3–8/mes de electricidad), 1 móvil 4G/5G
  (SIM US$5–10/mes), 1 navegador canario (VPS 2 GB US$10–12/mes), Worker de Cloudflare como borde
  (no quórum para sitios Cloudflare).
- **Onboarding por cliente:** `url_salud`, `salud_modo`, `debe_contener`, `hosts_finales`,
  `render`, ventanas de mantenimiento, SLA y contactos.
- **Navegador sintético:** Playwright + Chromium, 1–2 workers, 20–50 URLs cada 5 min; captura DOM,
  consola, peticiones fallidas y CWV. No para las 400 páginas.
- **RUM:** beacon first-party, 1–5 % de sesiones, Navigation/Resource Timing, errores de fetch/JS,
  service worker; agregado por ruta/ASN/país/dispositivo; sin cookies ni IP; retención 30 días crudo
  y 1 año agregado.
- **SLO y alertas:** objetivo por cliente, error budget, canales Telegram/email/webhook, guardia,
  página de estado.
- **Independencia:** registro de fingerprints, matriz de co-falla, informe mensual y prueba de
  inyección de falla trimestral.

### 8.2 Costo y esfuerzo

| Concepto | Costo aproximado |
|---|---|
| 2 VPS cloud | US$10–12/mes |
| 2 mini PC residenciales | US$120–300 una vez |
| Electricidad/connectividad residencial | US$6–16/mes |
| SIM 4G/5G | US$5–10/mes |
| VPS navegador | US$10–12/mes |
| Workers Paid | US$5/mes (ya en uso) |
| RUM/almacenamiento | US$0–10/mes |
| **Total** | **US$30–60/mes + US$150–300 una vez** |
| Esfuerzo | 6–8 semanas (1–2 personas) |
| Alternativa gestionada de navegador | US$50–200/mes; no necesaria al inicio |

### 8.3 Cambios necesarios

| Área | Cambio |
|---|---|
| Red | Registro de ASN/prefijo/resolver/tipo; agrupación por fingerprint; exclusión de no independientes |
| Sondas | Cuarta y quinta sonda; despliegue automatizado; actualización de secretos; health de la propia sonda |
| Navegador | Cola de trabajos, concurrencia, timeouts, sandbox, egress allowlist, captura de evidencia |
| Salud | Endpoint autenticado, heartbeat, onboarding y verificación de la excepción WAF |
| RUM | Beacon, agregación, retención, panel, política de privacidad |
| Alertas | SLO, anti-flapping, guardia, escalado, canales, plantillas |
| Producto | Ficha con alcance/confianza, histórico de independencia, informe mensual |

### 8.4 Pruebas de aceptación

- [ ] 99,9 % de disponibilidad de las sondas (medida externa) durante 30 días.
- [ ] Detección p95 < 2 min para fallas de servicio; < 5 min para parciales.
- [ ] Tasa de falsos positivos < 1 por semana por cada 100 servicios.
- [ ] Recuperación verificada < 10 min desde el primer OK, con 3 muestras y 2 redes.
- [ ] Prueba de independencia: cada par de redes diverge al menos una vez en la inyección de falla;
      el quórum no cuenta dos sondas del mismo ASN/prefijo.
- [ ] Sitio Cloudflare + Worker: el Worker no cuenta como red independiente; el estado sigue
      requiriendo una red no-Cloudflare.
- [ ] Onboarding WAF: la excepción es solo por ruta, IP y token; el resto del sitio sigue bloqueando
      un escaneo de prueba.
- [ ] RUM: cobertura > 5 % de sesiones, sin PII, sin cookies, con DNT/GPC respetados; CSP OK.
- [ ] Carga: 10× el catálogo actual sin superar el presupuesto de CPU/subrequests; costo por 100
      servicios documentado.
- [ ] Rollback: desactivar una sonda o el navegador no deja el estado en «Caído» ni pierde datos.

### 8.5 Fases

1. **Piloto (2 clientes, 2 semanas):** salud interna + contenido + una red residencial adicional.
2. **Producción temprana (10 clientes, 4 semanas):** navegador canario + RUM + SLO.
3. **Autoservicio (8 semanas):** onboarding, panel, facturación, soporte.

---

## 9. Pruebas controladas antes de desplegar

### 9.1 Matriz de inyección de fallas

| Falla a simular | Cómo | Qué debe pasar |
|---|---|---|
| DNS | Resolver de una sonda apunta a un servidor que devuelve NXDOMAIN | Solo esa sonda falla; ficha parcial; no «Caído» |
| TLS vencido | Servidor local con certificado vencido; `hosts` solo en una sonda | Esa sonda `TLS_ERROR`; las otras OK; no «Caído» |
| Timeout al conectar | `iptables`/firewall bloquea la IP del destino en una sonda | Esa sonda `TIMEOUT (conexión)`; las otras OK; parcial |
| 5xx | Fixture devuelve 500 | `SERVER_ERROR`; confirmación con 2 redes |
| 200 reto | Fixture devuelve 200 + `cf-mitigated: challenge` + HTML de reto | `BOT_CHALLENGE`; «Funciona restringido»; sin incidente |
| 200 mantenimiento | Fixture devuelve 200 + marcador | `MAINTENANCE`; «En mantenimiento»; sin Telegram |
| 200 error | Fixture devuelve 200 + «Application Error» | `CONTENIDO_INESPERADO`; parcial; incidente tras 2 muestras |
| Meta refresh a destino caído | Fixture 200 + `<meta refresh>` a un host que no responde | Se sigue; falla atribuida al destino; host en el detalle |
| Sonda sin datos | Detener una sonda | «Sin datos» para esa red; no «Caído» |
| Contradicción | 2 fixtures: uno 200, otro 500 | `F/S` decide; si el 200 es de la misma ASN, no cuenta |
| Recuperación | Volver a 200 | 1 OK no anuncia; 3 OK + 5 min + 2 redes sí |

### 9.2 Modo sombra y canario

- **Sombra:** 7 días con `PULSO_EVIDENCIA_V3=observacion`; guardar `diagnostico_v3` y comparar con el
  estado actual. Criterio de salida: < 1 % de discrepancias, todas explicadas.
- **Canario:** 5 servicios con contenido + 1 cliente con salud interna + 1 servicio con navegador.
- **Activación por servicio:** no global; empezar por los de mayor tráfico y por los que hoy dan
  «Sin datos» por restricción.
- **Rollback:** variable de entorno; no hay migración destructiva; los checks históricos quedan.

---

## 10. Riesgos y decisiones que no se toman

| Riesgo | Mitigación |
|---|---|
| Marcador de contenido obsoleto → falso «Con problemas» | Empezar con 2–3 marcadores estables; modo sombra; revisión mensual; el marcador ausente es «parcial», no «Caído» |
| Excepción WAF demasiado amplia | Ruta exacta + método + IP + token; logs; alerta de volumen; revisión trimestral; nunca desactivar BFM global |
| Endpoint de salud filtra información | JSON mínimo, auth, 404 sin auth, `no-store`, rate limit, sin PII ni rutas internas |
| Navegador caro o inestable | Canario 20–50 URLs; concurrencia ≤ 2; timeout; reintentos; no para todo el catálogo |
| RUM con sesgo o problemas de privacidad | Muestreo, sin cookies/IP, agregación, DNT/GPC, retención; usar como corroboración |
| Sonda y sitio en Cloudflare | Worker no cuenta como independiente; exige red no-Cloudflare para el quórum |
| Telegram duplicado o tardío | Idempotencia por incidente/chat; reintento 2 min; 429 con `Retry-After`; anti-flapping |
| Costo de leer cuerpos | Límite 32–64 KB; cortar al marcador; solo 20–30 servicios en la fase A |

**No se hace:** resolver retos, rotar IP, usar proxies residenciales, desactivar el WAF del cliente o
medir con credenciales reales de usuarios. La credibilidad del estado público depende de que la
sonda sea honesta y de que la excepción sea explícita y autorizada.

---

## 11. Fuentes oficiales

Consultadas el **7 de diciembre de 2026**. Las fechas `dateModified` son las que publica el sitio.

| Tema | Fuente | Fecha |
|---|---|---|
| Semántica HTTP (HEAD/GET, redirecciones) | [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110.html) | Vigente |
| Límites de Workers (CPU 10 ms Free, 50 subrequests, 6 conexiones, 5 crons) | [Cloudflare Workers — Limits](https://developers.cloudflare.com/workers/platform/limits/) | 2026-11-25 |
| Precio de Workers (US$5/mes mínimo en Paid) | [Cloudflare Workers — Pricing](https://developers.cloudflare.com/workers/platform/pricing/) | 2026-12-03 |
| Cron Triggers (15 min de duración, 5 por cuenta en Free) | [Cloudflare Workers — Cron Triggers](https://developers.cloudflare.com/workers/configuration/cron-triggers/) | 2026-11-18 |
| Acción `Skip` en reglas WAF | [Cloudflare WAF — Skip action](https://developers.cloudflare.com/waf/custom-rules/skip/) | 2026-08-03 |
| Opciones de `Skip` (fases y productos) | [Cloudflare WAF — Skip options](https://developers.cloudflare.com/waf/custom-rules/skip/options/) | 2026-10-13 |
| Bot Fight Mode: no se puede saltar con WAF; IP Access Rule sí puede preceder | [Cloudflare — Bot Fight Mode](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/) | 2026-08-03 |
| Super Bot Fight Mode: se puede exceptuar con `Skip`; incluido en Pro | [Cloudflare — Super Bot Fight Mode](https://developers.cloudflare.com/bots/get-started/super-bot-fight-mode/) | 2026-08-03 |
| IP Access Rules: `Allow` bypassa custom/rate/managed para esa IP | [Cloudflare — IP Access rules](https://developers.cloudflare.com/waf/tools/ip-access-rules/) | 2026-08-14 |
| `cf-mitigated: challenge` en cualquier código, content-type HTML | [Cloudflare — Detect a Challenge Page response](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/) | 2026-05-05 |
| Verified Bots incluye servicios de monitoreo; alta vía BotBase | [Cloudflare — Verified bots](https://developers.cloudflare.com/bots/concepts/bot/verified-bots/) | 2026-11-12 |
| Web Analytics sin cookies, en todos los planes | [Cloudflare Web Analytics](https://developers.cloudflare.com/web-analytics/) | 2026-04-16 |
| Error 1042: fetch entre Workers de la misma zona | [Cloudflare Workers — Errors](https://developers.cloudflare.com/workers/observability/errors/) | Vigente |
| Precio de Cloudflare Pro (US$20/mes anual, US$25/mes mensual) | [Cloudflare — Network & CDN pricing](https://www.cloudflare.com/plans/network-cdn) | 2026-12 |
| Browser Rendering (US$0.09/hora, US$2/navegador concurrente) | [Cloudflare — Plans](https://www.cloudflare.com/plans/) | 2026-12 |
| Límites de Telegram (1 msg/s por chat, 20/min grupo, ~30/s difusión) | [Telegram Bots FAQ](https://core.telegram.org/bots/faq#broadcasting-to-users) | Vigente |
| Precio de Vultr Cloud Compute (US$5/mes, 1 vCPU/1 GB) | [Vultr — Pricing](https://www.vultr.com/pricing/) | 2026; confirmar en el panel |

> Los precios son de lista y pueden cambiar. La página de Vultr bloqueó la lectura automatizada
> desde este entorno; el valor de US$5/mes para 1 vCPU/1 GB es el precio público habitual y debe
> confirmarse en el panel antes de presupuestar.

---

## 12. Cómo desplegar esta versión (sin ejecutarlo todavía)

1. **Respaldo** de `deploy/central/.env` y del código actual.
2. **Central:** reconstruir y reiniciar `web` y `scheduler`. Al arrancar, `ensure_columns()` agrega
   `services.contenido` (columna opcional, sin borrar nada). No hay migración manual.
3. **Configuración nueva (opcional):**
   ```
   PULSO_PROBE_PUBLIC_IPS=["<IP-del-servidor>"]
   PULSO_PROBE_IDENTIDAD={"cloudflare":{"asn":13335,"tipo":"edge-worker"},"santiago":{"asn":20473,"tipo":"datacenter"},"santiago-hogar":{"tipo":"residencial"}}
   PULSO_PROBE_EDGE=["cloudflare"]
   PULSO_PROBE_SELF_CHECK=true
   ```
4. **Workers:** redesplegar los 10 para que usen el clasificador nuevo. El comando está en
   `docs/sonda-cloudflare-completa.md`. No cambia el contrato de firma.
5. **Verificar:** `/monitor` responde; `/api/salud/detalle` muestra `autodiagnostico`; un servicio
   con `contenido` en el catálogo devuelve `contenido:ok` o el motivo; un 200 con reto aparece como
   «Restringido».
6. **Rollback:** volver a desplegar el Worker anterior y reiniciar el central. La columna
   `contenido` puede quedarse: es opcional y no afecta a las versiones anteriores.

---

## 13. Resumen de decisiones

1. **La página pública se mide con HEAD/GET limitado por defecto; el navegador es un canario, no la
   norma.** Un 200 no es «Funciona» si el contenido no es el esperado, si hay reto, si hay
   mantenimiento o si el destino final no es el previsto.
2. **La salud interna es una segunda opinión, no un sustituto.** Endpoint autenticado + excepción
   WAF scoped + heartbeat; cada uno detecta una capa distinta y tiene un punto ciego distinto.
3. **La independencia se verifica, no se declara.** ASN + prefijo + resolver + tipo de ventaja; el
   Worker de Cloudflare no cuenta para sitios Cloudflare. La prueba de inyección de falla es el
   criterio de aceptación.
4. **La ficha muestra fallas parciales de inmediato; el incidente espera ≈2 min; Telegram espera 5 min
   y 2 redes.** La recuperación se anuncia solo con 3 OK, 5 min y 2 redes; antes es «en observación».
5. **Primero en sombra y en un entorno controlado.** Propuesta A: 3–5 días, US$0–25/mes. Propuesta B:
   6–8 semanas, US$30–60/mes + hardware, cuando haya clientes de pago.
