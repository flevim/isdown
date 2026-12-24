# Guía de operación

Tareas de uso diario del proyecto: catálogo, panel de administración, ubicación de los reportes, señales externas y
simulacro de caída. Para publicar cambios en un servidor, ver [TRASPASO.md](TRASPASO.md#cómo-publicar-un-cambio).

## Catálogo y panel de administración

Más de 400 servicios de Chile, Argentina, México, Perú, Colombia, Brasil y globales, definidos en los archivos TOML
de [catalog/](../catalog/). El catálogo es la fuente de verdad: un servicio que se quita de los archivos queda
desactivado al recargarlo (`python -m pulso.cli cargar-catalogo`), salvo que se haya editado en el panel.

Para editar sin tocar archivos, active el panel en `/admin`:

```bash
python -m pulso.cli hash-clave
```

Copie el resultado a `PULSO_ADMIN_PASSWORD_HASH` en `.env`, defina `PULSO_SECRET_KEY` y reinicie `web`. Desde el panel
se agregan, editan y desactivan servicios. **Lo editado en el panel tiene prioridad** sobre los archivos TOML; los
servicios nuevos llegan a las sondas en menos de 5 minutos.

## Ubicación de los reportes y señales externas

- Reportes por ciudad o región (sin guardar la IP): `python scripts/descargar_geoip.py` y luego
  `PULSO_GEO_SOURCE=dbip`.
- Caídas por país u operador (IODA, Cloudflare Radar): desactivadas por sus licencias. Ver [fuentes.md](fuentes.md).

## Probar las alertas con un simulacro

Simulacro de caída real, en su computador (unos 12 a 15 minutos):

```bash
docker compose --profile simulacro up -d
```

```bash
docker compose exec web python -m pulso.simulacro --completo
```
