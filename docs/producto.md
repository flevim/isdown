# Producto en autoservicio — publicado el 24-11-2026, 09:40 (hora de Chile)

**En producción:** Mi radar, widgets, API v1, documentación y métricas.

- **Verificado en el sitio real:**
  - Todas las rutas responden.
  - Cabeceras: solo `/embed/*` permite mostrarse en otros sitios; las fichas siguen con `DENY`.
  - La API v1 entrega datos reales con su límite de solicitudes y CORS.
  - El radar muestra el estado actual.
  - Se crearon las tablas `telegram_links`, `telegram_chats` y `eventos_diarios`.
- **Alertas públicas de Telegram:** siguen apagadas (`/api/alertas/vinculo` → 404, sin botones).
- **Respaldos previos en el servidor:** `/root/pulso-codigo-antes-producto.tgz`,
  `respaldos/pulso-antes-producto.sql.gz` y `.env.antes-producto`.

| Pieza | Rutas | Estado |
|---|---|---|
| Mi radar (favoritos sin cuenta, en `localStorage` `isdown:fijados`) | `/mi-radar` (`/favoritos` redirige), `GET /api/v1/radar?servicios=a,b` | Implementado y probado localmente |
| Alertas por Telegram en autoservicio | `POST /api/alertas/vinculo` → `t.me/<bot>?start=v_<token>`; comandos `/pausar`, `/reanudar`, `/mis_servicios`, `/parar` | Implementado y probado con API simulada. **Apagado:** `PULSO_PUBLIC_ALERTS=false`; apagado, el bot ignora a todo chat salvo el del operador y los de `PULSO_TELEGRAM_ALLOWED_CHATS`; cada chat tiene un tope de 20 comandos por minuto |
| Widgets (iframe), familia nueva | `/embed/{slug}?v=senal\|compacto\|tarjeta`, `/embed/radar?servicios=a,b&titulo=…`, `/embed/pagos`, `/embed/aviso?servicios=…&vacio=oculto\|linea`; generador en `/widgets` | Implementado y probado. Personalización: `tema`, `acento` (hex), `fondo`, `marco`, `esquinas`, `tamano`, `letra`, `sin`. El color llega por `/embed/acento.css` (sin estilos en línea). Las URL antiguas (`v=compacto\|tarjeta&tema=…`) siguen funcionando |
| API pública v1 | `/api/v1/servicios`, `/api/v1/servicios/{slug}`, `/api/v1/servicios/{slug}/incidentes`; documentación en `/desarrolladores` | **Apagada en producción** con `PULSO_PUBLIC_API_ENABLED=false` (404). Mi radar usa `/api/radar` interno; `/api/estado` y `/api/servicios/{slug}` siguen igual |
| Analítica anónima | `POST /api/eventos` (lista blanca); panel `/admin/metricas` | Implementado; contadores diarios sin IP ni identificadores |
| SEO | Canonical, sitemap con `/widgets`, `/desarrolladores` e incidentes confirmados de 90 días | Implementado |

## Reglas clave

- **Una sola fuente:** `pulso/publico.py` lee el estado ya calculado. El tráfico público nunca mide ni
  crea incidentes. Categorías: `responde`, `parcial`, `incidente`, `mantenimiento` y `sin_datos`.
  - «responde» aclara que no garantiza todas las funciones.
  - Un `operativo` sin medición fresca se muestra como `sin_datos`.
- **Límites y caché** (`pulso/limites.py`): en memoria, válidos porque la web corre en un solo
  proceso.
  - API: 60 solicitudes por minuto; widgets: 120; eventos: 30; vínculos: 5.
  - Caché de 30 s.
- **Widgets:** solo `/embed/*` omite `X-Frame-Options` y tiene CSP propia (`frame-ancestors *`, sin
  scripts ni formularios). El resto del sitio sigue con `DENY`.
- **Telegram:**
  - El token de vínculo es aleatorio, se guarda solo su hash, vence en 15 min y sirve una sola vez.
  - El chat lo identifica Telegram, nunca el navegador.
  - Si ya hay un incidente abierto al suscribirse, se informa como «en curso» y la persona recibe
    el cierre, sin una apertura duplicada.

## Lanzamiento por etapas (pendiente de autorización)

1. Radar y favoritos.
2. Widgets.
3. Documentación de la API.
4. Alertas: hacer primero `python -m pulso.cli telegram-ensayo --confirmo-chat-de-prueba` con un bot
   de prueba; después `PULSO_PUBLIC_ALERTS=true` y `PULSO_TELEGRAM_BOT_USERNAME`.
5. Revisar `/admin/metricas`.

**Rollback por pieza:** revertir el commit o, para las alertas, volver a `PULSO_PUBLIC_ALERTS=false`.
Las tablas nuevas (`telegram_links`, `telegram_chats` y `eventos_diarios`) solo agregan datos y se
pueden dejar como están.
