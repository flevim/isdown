# RUM y modo navegador (7-12-2026)

Dos formas de acercar la medición a la experiencia real sin saltarse protecciones.

## 1. Modo navegador honesto

Se activa por servicio en el catálogo:

```toml
render = "browser"   # siempre navegador
render = "auto"      # primero HTTP; navegador solo si el HTTP quedó bloqueado
```

`auto` es el modo recomendado para sitios que a veces bloquean: no gasta navegador en todo el
catálogo, solo en el servicio bloqueado. El Worker de Cloudflare sigue midiendo por HTTP y omite
`render = "browser"`; `auto` sí lo mide por HTTP y, si queda restringido, no tiene navegador para
reintentar.

El central envía `render` en los objetivos v2 y la sonda Python abre Chromium si Playwright está
instalado. El Worker **no** lo intenta: omite esos servicios con la nota «requiere navegador», porque
un Worker no ejecuta un navegador.

Qué hace:

- User-Agent de isdown, locale es-CL, sin cookies de sesión, sin login, sin descargas.
- Espera `domcontentloaded` + 800 ms para dejar pintar el contenido inicial.
- Bloquea recursos que no sean `http/https` o que resuelvan a IP no públicas (SSRF).
- Si aparece `cf-mitigated: challenge` o una página anti-robots, devuelve `bloqueado`; **no** resuelve
  el reto.
- Aplica los mismos marcadores `debe_contener`, `no_debe_contener`, `mantenimiento` y `hosts_finales`.

Qué no hace: stealth, proxies residenciales, rotación de IP, CAPTCHA, iniciar sesión con cuentas de
usuarios. Si el sitio no permite el acceso automatizado, el resultado correcto es «Restringido».

Instalación opcional:

```bash
pip install -r requirements-navegador.txt
playwright install chromium
```

Sin Playwright, la sonda mide por HTTP y anota «navegador no disponible, medición HTTP»; no inventa
una caída.

Para probar en Windows sin descargar Chromium se puede usar el Edge instalado:

```powershell
$env:PULSO_NAVEGADOR_CANAL="msedge"
python -c "from pulso import navegador; print(navegador.revisar('https://www.tcchile.cl/'))"
```

Ejemplo real del 10-12-2026: desde la red residencial, el navegador siguió el `<meta refresh>` del
Tribunal Constitucional y terminó en `www1.tribunalconstitucional.cl`, HTTP 200, título «inicio -
Tribunal Constitucional de Chile», en ~5,8 s. El Worker de Cloudflare seguía recibiendo un 200
restringido: el navegador no corre dentro del Worker, así que ese bloqueo no se resuelve con este
modo.

El contenedor actual de la sonda tiene `mem_limit: 300m`, insuficiente para Chromium. Para usar el
modo navegador hay que subir el límite a ~1 GB (o usar una sonda separada solo para esos servicios).
No se cambia por omisión: el modo HTTP sigue siendo el barato y el que cubre el catálogo completo.

## 2. RUM: experiencia real de visitantes

El navegador envía **una** muestra al salir de la página, solo si el muestreo aleatorio lo decide
(5 % por omisión). No hay cookies, IP, user-agent ni URL completa.

Qué se guarda:

| Campo | Ejemplo | Para qué |
|---|---|---|
| `route` | `/s/banco` | Ruta, sin query ni hash |
| `ttfb_ms` | 420 | Tiempo hasta el primer byte |
| `lcp_ms` | 1800 | Largest Contentful Paint |
| `inp_ms` | 120 | Interaction to Next Paint (si el navegador lo soporta) |
| `cls` | 0,02 | Layout shift |
| `errores` | 1 | Errores JS / promesas rechazadas |
| `recursos_fallidos` | 2 | Recursos que no cargaron |
| `dispositivo` | `movil` | Tamaño de pantalla, no identidad |
| `conexion` | `4g` | `navigator.connection.effectiveType` |

Privacidad:

- Respeta `Do Not Track` y `Global Privacy Control`.
- No guarda IP; el límite por conexión usa el mismo hash diario que los reportes.
- No guarda cookies ni identificadores; no usa localStorage para RUM.
- Retención: `PULSO_RUM_DAYS` (30 por omisión).
- El endpoint exige el mismo origen para `site=isdown`; para sitios externos, hay que declarar el
  origen en `PULSO_RUM_ORIGINS`.

Consulta:

```bash
curl "https://isdown.duckdns.org/api/rum/resumen?site=isdown&horas=24"
```

Devuelve muestras, p50/p95 de TTFB y LCP, errores y recursos fallidos por ruta. No expone muestras
individuales.

Sesgo conocido: solo mide a quien pudo cargar el beacon. Adblockers, CSP mal configurada, navegadores
viejos y visitantes que nunca cargan la página no aparecen. Por eso el RUM **corrobora** a las sondas;
no las reemplaza.

## 3. Configuración

```env
PULSO_RUM_ENABLED=true
PULSO_RUM_SAMPLE_RATE=0.05
PULSO_RUM_SITES=["isdown"]
PULSO_RUM_DAYS=30
# PULSO_RUM_ORIGINS=["https://cliente.example"]
```

El beacon se activa en `base.html` con `data-rum`, `data-rum-muestreo` y `data-rum-sitio`; no hay
scripts de terceros ni cambios en la CSP (`connect-src 'self'`).

## 4. Pruebas

- `tests/test_rum_navegador.py`: clasificación de una página renderizada (200, reto, contenido
  inesperado), alta de una muestra, agregado por ruta, rechazo de sitio/cuerpo inválido y verificación
  de que no se guarda la URL completa.
- `tests/test_checker_contenido.py`: 200 con reto, mantenimiento, meta refresh y contenido.

## 5. Límites honestos

- El modo navegador no evita un reto; solo renderiza JavaScript.
- El RUM no ve a quien no pudo cargar la página.
- Un sitio que bloquea a todas las sondas sigue siendo «Restringido»; para verificarlo hace falta
  autorización del dueño (IP allowlist, ruta de salud o `Skip` scoped) o datos de visitantes reales.
