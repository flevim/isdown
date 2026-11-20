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
| Sonda | `pulso/checker.py` | Cada minuto hace HEAD (o GET de 32 KB) a la página de inicio de cada servicio. Clasifica el resultado (ok, bloqueado, DNS, tiempo agotado, conexión, TLS, 5xx), mide la latencia y detecta el CDN por cabeceras. Protección SSRF: solo IP públicas, se conecta a la IP ya validada y revisa cada redirección. |
| Web | `pulso/web/app.py` | Páginas HTML renderizadas en el servidor (buenas para buscadores), API pública, reportes anónimos y API interna firmada para las sondas. |
| Programador | `pulso/scheduler.py` | Estado cada 30 s, páginas oficiales cada 2 min, agregados de 5 min, dependencias cada 6 h, limpieza cada hora. |
| Motor de estado | `pulso/status.py` | Reglas de consenso, incidentes y causa común por proveedor. |
| Fuentes | `pulso/sources/` | Lectores de páginas oficiales y mapa de dependencias (NS + ASN). |
| Catálogo | `catalog/servicios.toml` | Lista de servicios vigilados, editable a mano. |

## Reglas de estado

| Estado | Cuándo |
|---|---|
| **Caído** | Fallan ≥ 2 ubicaciones y al menos la mitad de las activas; o la página oficial declara una falla mayor o crítica. |
| **Con problemas** | Fallan 2 ubicaciones (sin llegar a la mitad); o hay un pico de reportes (≥ 5 en 15 min y ≥ 4 veces lo normal); o una señal externa en su red; o la única sonda activa falla. **Una sola ubicación con errores, mientras las demás responden, no cambia el estado.** |
| **Lento** | Responde, pero con más de 3 veces su latencia mediana de 24 h (y más de 3 s). |
| **Mantenimiento** | La empresa lo informa. |
| **Sin datos** | Sin mediciones; o el sitio nunca respondió bien a las sondas en 48 h; o falla ≥ 95 % del tiempo en 6 h (bloqueo permanente a robots). |

Una ubicación "falla" si al menos 2 de sus 3 últimas revisiones fallaron. Un 403 o 429 ("bloqueado"),
un bucle de redirecciones o un certificado con la cadena incompleta cuentan como respuesta, no como caída. Un aviso oficial "menor" se muestra, pero no cambia el estado:
Cloudflare y AWS casi siempre tienen alguno activo.

**Causa común**: un proveedor es causa probable si su página oficial declara una falla mayor, si él
mismo está con problemas, o si fallan ≥ 3 servicios que dependen de él (y ≥ 30 % de ellos).

**Incidentes**: se abren al pasar a "con problemas" o "caído" y se cierran tras 5 minutos sanos.
Guardan una línea de tiempo.

## Datos y privacidad

- Revisiones crudas: 48 h. Agregados de 5 min: 90 días. Reportes: 30 días.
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
