# Evidencias, consenso multisonda, circuit breaker y failover

Problema que resuelve: algunos sitios (eBay, por ejemplo) devuelven HTTP 403 a una de las redes de
medición y 200 a las demás. Un 403 aislado dice algo de **la sonda**, no del servicio, y no debe contarse
ni como caída ni como disponibilidad.

## Decisiones de arquitectura

1. **Una taxonomía central, sin migrar la base** (`pulso/evidencia.py`). Cada medición se traduce a una de
   16 evidencias a partir de lo que ya se guarda (`kind`, código HTTP, detalle). Se separan tres mundos:
   - el servicio funciona: `HEALTHY`;
   - el servicio falla de verdad: `SERVER_ERROR`, `UPSTREAM_ERROR`, `TIMEOUT`, `DNS_ERROR`, `TLS_ERROR`,
     `CONNECTION_ERROR`, `CONTENIDO_INESPERADO`;
   - el servicio no deja medirlo (limitación de la sonda): `ACCESS_RESTRICTED`, `AUTH_REQUIRED`,
     `BOT_CHALLENGE`, `RATE_LIMITED`.
   - `MAINTENANCE` es una ventana informada (no es caída); `ENDPOINT_NOT_FOUND`, `PROBE_OFFLINE` y
     `UNKNOWN` completan la lista.

   `ENDPOINT_NOT_FOUND`, `PROBE_OFFLINE` y `UNKNOWN` completan la lista.
2. **Un 403 no se asume de Cloudflare.** Las sondas anotan en el detalle las pistas de las cabeceras
   (`cf-mitigated: challenge`, `server: cloudflare`, `Retry-After`). Sin pistas es una restricción genérica;
   con `cf-mitigated` es un reto (`BOT_CHALLENGE`); con `Retry-After` o 429, `RATE_LIMITED`.
3. **Consenso** (`pulso/status.py`). Una red restringida **no es evidencia de nada**: no suma a «funciona», no
   suma a «caído» y no entra al denominador de redes activas. Se conservan las reglas anteriores: «caído»
   necesita 2 redes independientes y al menos la mitad de las activas, y dos sondas de una misma red cuentan
   como una. Si **todas** las redes están restringidas, el sitio **respondió** (un 403, un reto o un límite
   son respuestas del servidor): está alcanzable, pero su contenido no se pudo verificar. El estado sigue
   siendo «funciona», con el nivel `restringido`, confianza «limitada» y **cero redes que corroboran**: nunca se
   presenta como confirmación multisonda ni como caída. Si el sitio cayera de verdad, lo veríamos como
   timeout, 5xx, reportes o su página oficial. Una sonda desconectada simplemente no mide: no es un fallo.
4. **Niveles de verificación** (`evidencia.resumen`), calculados al mostrar, sin guardar nada nuevo:

   | Nivel | Significa |
   |---|---|
   | `confirmado` | 2 o más redes independientes confirman que funciona |
   | `incidente` | 2 o más redes independientes confirman la falla |
   | `parcial` | una sola red respondió (no es confirmación multisonda) |
   | `restringido` | el sitio rechaza a todas las sondas |
   | `insuficiente` | no hay medición |
5. **Circuit breaker por (servicio, sonda)** (`pulso/breaker.py`, tabla `probe_breakers`). Solo reacciona a
   restricciones persistentes, nunca a caídas, y nunca apaga una sonda entera.
   - `CLOSED` → `OPEN` tras `PULSO_BREAKER_THRESHOLD` restricciones seguidas (3).
   - En `OPEN` la sonda no recibe ese servicio. Enfriamiento: `PULSO_BREAKER_BASE_COOLDOWN_SECONDS` (300) con
     retroceso exponencial y jitter ±20 %, tope `PULSO_BREAKER_MAX_COOLDOWN_SECONDS` (900). Si el sitio
     envió `Retry-After`, se respeta.
   - Cumplido el enfriamiento pasa a `HALF_OPEN`: una medición de prueba. Si responde, vuelve a `CLOSED`; si
     sigue restringida, vuelve a `OPEN` esperando más.
6. **Failover** (`pulso/failover.py`). Las revisiones periódicas de todas las sondas siguen siendo
   independientes. Además, una sonda de respaldo (`PULSO_PROBE_FALLBACK`) recibe un servicio vetado solo si
   **otra red recibió una restricción en los últimos 10 minutos**, con el breaker permitiendo y como mucho
   una vez cada `PULSO_FAILOVER_MIN_INTERVAL_SECONDS` (300). Esto evita bucles y sobrecarga.
7. **El veto (`PULSO_PROBE_EXCLUDE`) ahora se aplica en el protocolo v2**, además del antiguo. Hasta esta
   versión solo se aplicaba en el antiguo, y la sonda de casa (que usa v2) seguía midiendo los servicios
   vetados aunque el motor ignorara esas mediciones.

## Configuración nueva

```
PULSO_PROBE_EXCLUDE={"santiago-hogar":["servicio-vetado","servicio-vetado-2","muni-santiago","ebay"]}
PULSO_PROBE_FALLBACK={"santiago-hogar":["ebay"]}   # opcional: la red de casa solo como segunda opinión
PULSO_BREAKER_THRESHOLD=3
PULSO_BREAKER_BASE_COOLDOWN_SECONDS=300
PULSO_BREAKER_MAX_COOLDOWN_SECONDS=900
PULSO_FAILOVER_MIN_INTERVAL_SECONDS=300
```

Todo servicio de `PULSO_PROBE_FALLBACK` debe estar también en `PULSO_PROBE_EXCLUDE`. El Tribunal
Constitucional **no** debe ir en el respaldo: así nunca se mide desde la red de casa.

## Red sin alcance

Una red puede fallar de forma sostenida un sitio que otras redes ven bien (p. ej. una sonda fuera de Chile ante un sitio
que restringe por país). Eso no es una caída del sitio. Una red R está **sin alcance** para un servicio cuando:

1. no tiene ninguna medición `ok` en los últimos `PULSO_DIVERGENCIA_MINUTOS` (60 por omisión), pero sí mediciones
   recientes que fallan y lleva midiendo ese servicio durante toda la ventana (no es falta de datos); y
2. al menos **2 redes independientes distintas** (`PULSO_ALERT_PROBE_NETWORKS`) tienen su última medición reciente `ok`.

Si no se cumplen ambas (p. ej. un sitio medido solo por 2 redes) no cambia nada. Una red con varias sondas solo queda sin alcance
si fallan todas. La región se guarda en `ServiceState.regions` con `estado: "sin_alcance"` y se trata como las restringidas:
fuera del consenso, de «Falla desde…», de la caída y de la exigencia de «recuperación verificada desde dos redes».
El estado lo deciden las otras redes y se añade el motivo «<red> no alcanza este sitio desde hace más de 1 h, pero otras
2 redes sí (probable restricción por país o por red)». Se reevalúa en cada ciclo: con una medición `ok` de esa red, o si
otra red deja de ver bien el sitio, vuelve al consenso. Una caída real (todas las redes, o 2 de 3) no cambia.

**Histéresis (evita el vaivén).** Para *entrar* a «sin alcance», las otras 2 redes deben llevar estables: ninguna medición no ok en los
últimos `PULSO_DIVERGENCIA_ESTABLE_MINUTOS` (15 por omisión; 0 quita la exigencia). Así, si las 3 redes cayeron y las otras 2 ya
se recuperaron pero Cloudflare tarda más, no se la saca del consenso de inmediato. Para *mantenerse* (la región ya lo estaba en el
estado anterior) basta con que cada una de las otras 2 redes tenga un ok en los últimos 10 min: una falla suelta no la devuelve al
consenso, pero sin ningún ok de una de ellas durante 10 min sí. Un par pausado por el breaker, vetado o restringido no cuenta como red
que responde. El estado previo se lee de `ServiceState.regions`; no hay tablas nuevas.
`PULSO_DIVERGENCIA_MINUTOS=0` apaga la regla; la ventana debe caber en `raw_checks_hours` (48 h).

La historia sale de **una** consulta agregada por ejecución del motor (mínimo y último `ok` por servicio y sonda en la
ventana, por el índice de `checks.ts`), sin tablas nuevas. La ficha muestra «No alcanza este sitio» en tono neutro y
`/api/metricas` cuenta los pares servicio-red en `redes_sin_alcance` (total y por red).

## Interfaz y API

- La ficha de cada servicio muestra, por red, el resultado y el **motivo** de una restricción («Restringido:
  el sitio rechaza el acceso de esta sonda»), el nivel de verificación, la confianza, cuántas redes lo
  corroboran y la última comprobación. Un 403 aislado no aparece como caída.
- `GET /api/metricas` (JSON, 24 h): restricciones por sonda y por servicio–sonda, latencia por sonda,
  cobertura efectiva (servicios con 2 o más redes), activaciones de failover, estado y aperturas de los
  breakers y `falsos_positivos_evitados` (mediciones restringidas que ya no se cuentan como evidencia).

## Efectos a tener en cuenta

- Un sitio que rechaza a **todas** las sondas sigue como «funciona», pero ahora con su verificación marcada como
  limitada en la ficha. La portada no cambia; `/api/metricas` los cuenta como nivel `restringido`.
- Los Workers de Cloudflare deben redesplegarse para anotar las cabeceras en el detalle (`probe.ts`). Hasta
  entonces sus 403 se clasifican como restricción genérica, que se trata igual en el consenso.
- Las pruebas están en `tests/test_evidencia.py` (36 casos): taxonomía, caso eBay con Cloudflare en 403 y las
  demás redes en 200, todas las redes restringidas, una sola red exitosa, sonda desconectada, breaker
  (abrir, medio abierto, recuperar, `Retry-After`, aislamiento por par), failover y veto en v2, métricas y ficha.

## Qué hacer con los sitios que rechazan a las sondas

Experimento del 26-11-2026, desde el servidor, sobre los 64 sitios que rechazaban a todas las redes:

| Variante (una petición por sitio) | Responde bien |
|---|---|
| La actual: `HEAD`, User-Agent `isdownMonitor/1.0` | 20 |
| `GET` con cabeceras de navegador y User-Agent honesto | 6 |
| `GET /robots.txt` | 18 |
| **Solo DNS + conexión TCP + certificado TLS** | **64** |

Conclusión: el rechazo viene de la reputación de la IP y de la protección anti-robots, no de cómo se escribe la
petición. Cambiar las cabeceras casi no ayuda. Lo que ninguna protección web filtra es la **capa de red**, porque
ocurre antes de cualquier petición HTTP.

### Escalera de evidencias (implementada)

1. **HTTP**, como siempre: si responde, es la evidencia más completa.
2. **Capa de red**: si el sitio rechaza HTTP, la sonda comprueba conexión TCP y certificado TLS (como mucho una vez
   cada 5 minutos por sitio, hacia IP públicas, sin enviar ninguna petición) y lo anota en el detalle (`red:ok`).
3. El motor muestra el sitio como **«Funciona»** con nivel `alcanzable` («Alcanzable: conexión y certificado
   verificados; el sitio protege su contenido»), confianza media con 2 o más redes. No se llama «sin datos» ni
   «no verificado»: el usuario sabe qué se comprobó y qué no.
4. Una caída real sigue viéndose: sin conexión, certificado vencido, DNS, timeouts, 5xx, reportes y páginas oficiales.

### Qué no se hace

No se disfraza la sonda de navegador, no se rotan IP ni se usan proxies residenciales, no se resuelven retos ni
CAPTCHAs. Además de ser frágil, sería evasión de controles de acceso y arruinaría la credibilidad ante los clientes.

### Camino para llegar a verificación completa (sin pedir permiso sitio por sitio)

- **Verified Bots de Cloudflare**: una sola solicitud cubre a todos los sitios detrás de Cloudflare. Pide una página
  pública que describa el monitor (`/monitor`), IP de salida estables y un User-Agent con enlace. Es la misma ruta
  que usan los monitores comerciales.
- **Página `/monitor` y User-Agent con contacto**: `Mozilla/5.0 (compatible; isdownMonitor/1.0; +URL)`. Muchos
  equipos de seguridad lo autorizan al ver quién es y para qué sirve.
- **Clientes**: al vender el servicio, la incorporación incluye autorizar las IP de las sondas (lista corta y estable)
  o exponer una URL de salud. Con eso el cliente pasa a verificación completa. Es una ventaja comercial, no un parche.
- **`url_salud` por servicio en el catálogo**: una dirección pública que el sitio sí atiende (estado, API o recurso
  estático) en lugar de la portada.
- **Medición desde el navegador real de los visitantes** (widget): agrega evidencia que ningún bloqueo de IP afecta.
- **Fuentes oficiales y reportes** ya alimentan el estado y siguen siendo la red de seguridad.
