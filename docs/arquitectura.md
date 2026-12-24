# Arquitectura

```
  Sonda Santiago ─┐                         ┌─ Páginas de estado oficiales
  Sonda São Paulo ┼─ HTTPS + firma HMAC ──▶ │  (Statuspage, GCP, AWS, Azure)
  Sonda Virginia ─┘     (resultados)        │
                                    ┌───────▼────────┐      ┌────────────┐
   Personas ── reportes ──────────▶ │  web (FastAPI) │ ───▶ │ PostgreSQL │
   Navegador ◀── páginas HTML ───── │  + programador │ ◀─── │            │
   Buscadores ◀── sitemap ───────── └────────────────┘      └────────────┘
```

| Pieza | Archivo | Qué hace |
|---|---|---|
| Sonda | `pulso/checker.py` | Cada minuto hace HEAD (o GET de 32 KB) a la página de inicio de cada servicio. Clasifica el resultado (ok, bloqueado, DNS, tiempo agotado, conexión, TLS, 5xx, contenido inesperado, mantenimiento), mide la latencia y detecta el CDN por cabeceras. Protección SSRF: solo IP públicas, se conecta a la IP ya validada y revisa cada redirección. |
| Navegador opcional | `pulso/navegador.py` | Para `render = "browser"`: Chromium con User-Agent honesto, sin stealth, sin resolver retos y con bloqueo de IP no públicas. Si no está instalado, se mide por HTTP y se anota. |
| RUM | `pulso/rum.py`, `pulso/web/rum.py` | Muestra anónima de la experiencia real (TTFB, LCP, INP, CLS, errores), sin cookies ni IP, con muestreo; agregado por ruta en `/api/rum/resumen`. |
| Web | `pulso/web/app.py` | Páginas HTML renderizadas en el servidor (buenas para buscadores), API pública, reportes anónimos y API interna firmada para las sondas. |
| Programador | `pulso/scheduler.py` | Estado cada 30 s, páginas oficiales cada 2 min, agregados de 5 min, dependencias cada 6 h, limpieza cada hora. |
| Motor de estado | `pulso/status.py` | Reglas de consenso, incidentes y causa común por proveedor. |
| Fuentes | `pulso/sources/` | Lectores de páginas oficiales y mapa de dependencias (NS + ASN). |
| Catálogo | `catalog/servicios.toml` | Lista de servicios vigilados, editable a mano. |

## Reglas de estado

| Estado | Cuándo |
|---|---|
| **Caído** | Fallan ≥ 2 ubicaciones y al menos la mitad de las activas; o la página oficial declara una falla mayor o crítica. |
| **Con problemas** | Hay fallas repetidas desde dos redes, una sola red falla (se muestra como parcial de inmediato, con su alcance), hay un pico de reportes (≥ 5 en 15 min y ≥ 4 veces lo normal), existe una señal externa o la página responde con contenido inesperado. La apertura de un incidente global requiere corroboración. |
| **Lento** | Responde, pero con más de 3 veces su latencia mediana de 24 h (y más de 3 s). |
| **Mantenimiento** | La empresa lo informa. |
| **Sin datos** | Sin mediciones; o el sitio nunca respondió bien a las sondas en 48 h; o falla ≥ 95 % del tiempo en 6 h (bloqueo permanente a robots). |

Una ubicación "falla" si al menos 2 de sus 3 últimas revisiones fallaron. Un 403 o 429 ("bloqueado"),
un bucle de redirecciones o un certificado con la cadena incompleta cuentan como respuesta, no como caída. Un aviso oficial "menor" se muestra, pero no cambia el estado:
Cloudflare y AWS casi siempre tienen alguno activo.

**Causa común**: un proveedor es causa probable si su página oficial declara una falla mayor, si él
mismo está con problemas, o si fallan ≥ 3 servicios que dependen de él (y ≥ 30 % de ellos).

**Incidentes**: se abren al pasar a «Con problemas» o «Caído». El enlace `/incidentes/{id}` conserva los hitos, el inicio detectado, la recuperación observada y el cierre tras verificar que se mantuvo estable. La duración observada excluye la espera de cierre.

**Telegram**: el operador y quienes siguen un servicio reciben un aviso cuando el fallo persiste durante cinco minutos con nuevas mediciones de dos redes, o cuando una fuente oficial reciente declara una falla mayor o crítica. En las pasarelas de pagos, una interrupción mayor del componente de producción vigilado se registra con alcance «Pagos». Cada chat recibe el cierre solamente si se registró el envío de la apertura. Los mensajes de salud de isdown son independientes.

## Datos y privacidad

- Revisiones crudas: 48 h. Agregados de 5 min: 90 días. Reportes: 30 días.
- Las solicitudes de corrección quedan en el panel privado y tienen la misma retención que los reportes. No cuentan como señal de caída.
- Reportes: no se guarda la IP, solo `sha256(sal + fecha + IP)`, que cambia cada día. Sin cookies.
  Límites: 1 reporte por servicio cada 10 min y 10 por hora por conexión. Solo se aceptan desde el
  propio sitio (cabecera `Origin`) y hay un campo trampa para robots.
- Sitio: CSP estricta (sin scripts de terceros), sin rastreadores.

## Decisiones

- **HTML desde el servidor** en vez de una SPA: el tráfico de una página así viene de búsquedas
  como "¿se cayó BancoEstado?", y los buscadores indexan mejor HTML ya renderizado. Además no hay
  paso de compilación.
- **Sondas desacopladas**: solo necesitan la URL central y el token. Se instalan en VPS baratos de
  distintos países sin acceso a la base de datos.
- **Reutilizado de Vigía**: la protección SSRF de la sonda, la idea de vigilancia de salud con
  alertas que se abren y cierran solas, el uso de RDAP/ASN y la estructura del proyecto.

## Sondas y confiabilidad (fase 1)

Consenso por redes, modos de sonda, sondas sospechosas, protocolo v2 firmado para la sonda de
Cloudflare Workers, salud detallada y respaldo cifrado: ver [fase1-confiabilidad.md](fase1-confiabilidad.md).

## Protección de /api/*

Las rutas `/api/*` existen para el propio sitio; la API para desarrolladores (`/api/v1`) está apagada
(`PULSO_PUBLIC_API_ENABLED=false`). Un middleware (`proteger_api`, `pulso/web/app.py`) limita las rutas internas a
120 solicitudes por minuto y 5000 por hora por IP (IPv6 por bloque /64) y rechaza con 403 las que otro sitio dispara desde un
navegador (`Sec-Fetch-Site: cross-site`). Quedan fuera las sondas (firmadas con HMAC), el monitor externo
(`/api/salud`), la analítica y la API pública, que tienen su propio control. El límite es en memoria, de un solo
proceso: si algún día hay varios, hay que moverlo al proxy o a la base de datos. Esto frena el uso abusivo; una clave
por usuario solo tiene sentido cuando exista la API para desarrolladores.
