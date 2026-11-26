# isdown

Página pública que responde **"¿Está caído X?"** para bancos, apps, gobierno, telecomunicaciones y
proveedores de internet de Chile, Latinoamérica y el mundo. Además de la respuesta, explica el
**por qué**: si varios servicios que dependen del mismo proveedor (Cloudflare, AWS…) fallan a la
vez, lo muestra como posible causa común.

El sitio está publicado en [isdown.duckdns.org](https://isdown.duckdns.org). El paquete de Python
se llama `pulso` y la configuración usa el prefijo `PULSO_`.

## Cómo decide el estado

Combina cuatro fuentes:
1. **Sondas propias** en varias ubicaciones, que revisan cada servicio cada minuto.
2. **Páginas de estado oficiales**: tipo Statuspage (GitHub, Cloudflare, OpenAI, Discord, Zoom,
   Mercado Pago…), Google Cloud, AWS y Azure.
3. **Reportes anónimos** de las personas.
4. **Mapa de dependencias** de cada servicio: DNS, CDN y alojamiento (IP → proveedor vía Team Cymru).

Reglas conservadoras, porque la página es pública:
- "Caído" solo con al menos 2 ubicaciones de acuerdo, o si la empresa lo declara.
- Un "acceso denegado" a robots (403/429) **no** es una caída.
- Un sitio que nunca respondió bien a las sondas no se anuncia como caído.

Detalle en [docs/arquitectura.md](docs/arquitectura.md).

## Ejecutar localmente

```bash
cp .env.example .env
```

Complete `POSTGRES_PASSWORD`, `PULSO_CHECKER_TOKEN` y `PULSO_REPORT_IP_SALT` con valores aleatorios
(`python -c "import secrets; print(secrets.token_urlsafe(32))"`).

```bash
docker compose up -d --build
```

Sitio: http://localhost:8090 · API pública: http://localhost:8090/api/estado · Documentación de la
API: http://localhost:8090/api/docs

El Compose local levanta dos sondas de prueba (`local-a`, `local-b`). El servidor publicado usa
`deploy/central` y las sondas remotas usan `deploy/sonda`. La configuración actual está descrita en
el [traspaso](docs/TRASPASO.md).

## Pruebas

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt   # Windows
.venv/Scripts/python -m pytest -q
```

## Catálogo y panel de administración

407 servicios de Chile, Argentina, México, Perú, Colombia, Brasil y globales, definidos en los
archivos TOML de [catalog/](catalog/).

Para editar sin tocar archivos, active el panel en `/admin`:

```bash
python -m pulso.cli hash-clave
```

Copie el resultado a `PULSO_ADMIN_PASSWORD_HASH` en `.env`, defina `PULSO_SECRET_KEY` y reinicie
`web`. Desde el panel se agregan, editan y desactivan servicios. **Lo editado en el panel tiene
prioridad** sobre los archivos TOML; los servicios nuevos llegan a las sondas en menos de 5 minutos.

## Ubicación de los reportes y señales externas

- Reportes por ciudad o región (sin guardar la IP): `python scripts/descargar_geoip.py` y luego
  `PULSO_GEO_SOURCE=dbip`.
- Caídas por país u operador (IODA, Cloudflare Radar): desactivadas por sus licencias. Ver
  [docs/fuentes.md](docs/fuentes.md).

## Publicar y probar las alertas

- [Actualizar el sitio publicado](docs/TRASPASO.md#cómo-publicar-un-cambio).
- **Simulacro de caída real** (en tu computador, unos 12 a 15 minutos):

```bash
docker compose --profile simulacro up -d
```

```bash
docker compose exec web python -m pulso.simulacro --completo
```

## Documentación

- [Traspaso y pendientes](docs/TRASPASO.md)
- [Arquitectura](docs/arquitectura.md)
- [Guía original de publicación](docs/publicar.md)
- [Fuentes de datos y licencias](docs/fuentes.md)
- [Estado: terminado, pendiente y resultados](docs/estado.md)

## Contribuir, seguridad y licencia

- [Cómo contribuir](CONTRIBUTING.md), incluido cómo agregar un servicio al catálogo.
- [Política de seguridad](SECURITY.md): cómo avisar de una vulnerabilidad.
- Licencia [MIT](LICENSE).
