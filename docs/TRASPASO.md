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
2. Corre las pruebas: .venv/Scripts/python -m pytest -q  (deben pasar 119).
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
  5. La lista completa de 407, con filtro por país y enlaces por categoría.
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
- **Pruebas:** 119 en `tests/` (`conftest.py` fuerza un entorno de pruebas sin secretos reales).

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
- Tras reiniciar `web`, el sitio da 502 durante unos 10 segundos.
- El reloj del PC del usuario va unos 3 min adelantado; el del servidor está bien.

### Cosas que ya se aprendieron (no repetir errores)

- **Falsas alarmas reales corregidas:**
  - Bucle de redirecciones (OVH).
  - Una sola ubicación con errores (Prime Video).
  - Lentitud por la CPU saturada de la sonda.
  - Página de paso con `meta refresh` (tcchile.cl → www1.tribunalconstitucional.cl).
  - 503 anti-robots de Amazon (Prime Video).
  - ISP (ispch.cl) corta la conexión a robots: se quitó del catálogo, y `/s/isp` explica por qué.
- **«Lento» y «Caído» exigen 2 ubicaciones de acuerdo** (o que haya una sola ubicación).
- **Las licencias de IODA y Cloudflare Radar no permiten uso comercial:** están desactivadas
  (`docs/fuentes.md`).
- **DB-IP Lite (CC BY 4.0):** la atribución se muestra junto a «Dónde reportan».

---

## 3. Backlog (en orden)

### P0 — Pendientes del usuario (requieren sus cuentas)

1. **Revocar el token de Telegram** (quedó expuesto en un chat): `/revoke` en @BotFather. Luego
   poner el nuevo en `/opt/pulso/deploy/central/.env` (`PULSO_TELEGRAM_BOT_TOKEN`) y en el `.env`
   local, sin pegarlo en el chat (por ejemplo, desde un archivo `telegram.txt` que se lee y se
   borra).
2. **Correo de contacto público** (`PULSO_CONTACT_EMAIL`) para `/terminos`.
3. **UptimeRobot** (gratis): monitor HTTP a `https://isdown.duckdns.org/api/salud` cada 5 min.
4. **Primer commit de git.** El repo `Pulso` existe, pero sin commits. Revisar `.gitignore`
   (`.env`, `deploy/*/.env`, `data/*.mmdb`, respaldos) antes del commit. Opcional: repositorio
   privado en GitHub.

### P1 — Confiabilidad (antes de difundir)

5. **Segunda sonda 24/7 fuera del PC**, por ejemplo una Vultr de US$5 en otra ciudad o país. Sin
   ella, cuando el PC se apaga solo queda una ubicación y no se puede marcar «Caído».
6. **Respaldo fuera del servidor:** copiar el `pg_dump` diario a otro lugar (otro VPS,
   almacenamiento S3 compatible o el PC).
7. **Observar 1 a 2 semanas** y anotar falsas alarmas.
   - Revisar a mano los servicios en «Sin datos» (Banco de Chile, Banorte, Getnet, Naranja X,
     Santander Argentina, Telecentro).
   - Revisar los que quedan «bloqueado» todo el tiempo.
8. **Validar con un incidente real:** línea de tiempo, efecto dominó, avisos de Telegram y la
   imagen al compartir en WhatsApp o X.
9. **Migraciones con Alembic.** Hoy `db.ensure_columns()` solo agrega columnas.
10. **Pruebas en CI** (GitHub Actions) y un chequeo de salud tras cada publicación.

### P2 — Producto (Paquete 3 y otros)

11. **Alertas gratis por Telegram para visitantes:** suscribirse a un servicio y recibir el aviso
    de caída y de vuelta. El bot ya existe.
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
21. **Actualizar README.md** (todavía dice «Pulso» y 343 servicios) y `docs/despliegue.md` al
    estado actual (Vultr, DuckDNS, isdown).
22. **Robustez ante saltos de reloj** y revisión de la carga de CPU si el catálogo crece. Hoy el
    ciclo toma unos 32 s con concurrencia 12 en 1 vCPU.
23. **Pruebas visuales** (capturas automáticas) para no romper el diseño al cambiar CSS.
