# isdown

**¿Está caído X?** Estado en tiempo real de más de 400 servicios de Chile, Latinoamérica y el mundo: bancos, pagos,
gobierno, telecomunicaciones, apps y proveedores de internet. No solo responde sí o no: dice **desde dónde se
midió y con qué evidencia**.

Sitio publicado: [isdown.duckdns.org](https://isdown.duckdns.org) · [English summary](README.en.md)

![Portada de isdown con la red de monitoreo y el resumen de estados](docs/img/portada.png)

## Qué lo hace distinto

- **Medición activa desde varias redes independientes.** Cada servicio se revisa cada minuto desde un centro de datos
  en Santiago, una red residencial y la red de Cloudflare. Con varias redes midiendo, un servicio solo se declara
  caído si al menos dos coinciden, así una falla de una sola red no se confunde con una caída del sitio.
- **Evidencia explicable.** Cada estado cuenta qué se comprobó: respuesta HTTP, conexión, certificado, páginas
  oficiales de estado y reportes de personas. Hay una [taxonomía de 16 códigos de evidencia](docs/evidencias-y-consenso.md).
- **Un rechazo no es una caída.** Si un sitio protege su contenido y rechaza a las sondas (403, 429, retos
  anti-robots), se muestra como «Alcanzable» después de comprobar su conexión y su certificado, sin saltarse la
  protección. Una red que no alcanza un sitio que otras ven bien deja de contar, pero no se oculta.
- **Causas comunes.** Si varios servicios que dependen del mismo proveedor (Cloudflare, AWS…) fallan a la vez, lo
  muestra como posible causa compartida.
- **Pensado para Chile.** Pagos, SII, ClaveÚnica, bancos y organismos públicos, medidos desde Santiago.

## Cómo funciona

```mermaid
flowchart LR
    A["Sonda: centro de datos"] --> API
    B["Sonda: red residencial"] --> API
    C["Sonda: Cloudflare Workers"] --> API
    API["API interna firmada (HMAC)"] --> DB[("PostgreSQL")]
    O["Páginas de estado oficiales"] --> M
    R["Reportes anónimos"] --> M
    DB --> M["Motor de estado y consenso"]
    M --> W["Sitio y API pública"]
    M --> T["Avisos por Telegram"]
```

Las sondas piden al servidor central qué medir, miden y envían los resultados firmados. El motor combina esas
mediciones con las páginas de estado oficiales y los reportes, aplica reglas conservadoras (porque la página es
pública) y publica un estado por servicio. Detalle en [arquitectura](docs/arquitectura.md) y en
[evidencias y consenso](docs/evidencias-y-consenso.md).

## Probarlo en local

Requiere Docker. Cree la configuración y complete las claves con valores aleatorios
(`python -c "import secrets; print(secrets.token_urlsafe(32))"`):

```bash
cp .env.example .env
```

Complete `POSTGRES_PASSWORD`, `PULSO_CHECKER_TOKEN` y `PULSO_REPORT_IP_SALT` en `.env` y levante todo:

```bash
docker compose up -d --build
```

Sitio: http://localhost:8090. La API para desarrolladores aún no está disponible: viene apagada
(`PULSO_PUBLIC_API_ENABLED=false`) y las rutas `/api/*` son internas del sitio, con límite de uso.

El Compose local levanta dos sondas de prueba (`local-a`, `local-b`). Las guías para operar el proyecto (catálogo,
panel de administración, simulacro de caída) están en [docs/guia-operacion.md](docs/guia-operacion.md).

## Pruebas

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt   # Windows
.venv/Scripts/python -m pytest -q
```

La suite cubre el motor de estado, las sondas y su protocolo, el catálogo, la web y las alertas. Las sondas de
Cloudflare tienen sus propias pruebas (`cd probe-cloudflare && npm test`).

## Estructura del repositorio

| Carpeta | Contenido |
|---|---|
| `pulso/` | Aplicación: motor de estado, API, web (FastAPI y Jinja2), sondas, avisos |
| `catalog/` | Catálogo de servicios en archivos TOML |
| `probe-cloudflare/` | Sonda en TypeScript para Cloudflare Workers |
| `deploy/` | Configuración de despliegue del servidor central y de las sondas remotas |
| `docs/` | Documentación técnica; empiece por [docs/README.md](docs/README.md) |
| `tests/` | Pruebas automáticas |
| `scripts/` | Utilidades de operación |

Stack: Python 3.12, FastAPI, SQLAlchemy, PostgreSQL, Docker Compose y Caddy; JavaScript y CSS sin frameworks;
TypeScript para el Worker.

## Documentación, contribuir y seguridad

- [Índice de la documentación](docs/README.md) · [Traspaso y pendientes](docs/TRASPASO.md)
- [Cómo contribuir](CONTRIBUTING.md), incluido cómo agregar un servicio al catálogo.
- [Política de seguridad](SECURITY.md): cómo avisar de una vulnerabilidad.
- Licencia [MIT](LICENSE).
