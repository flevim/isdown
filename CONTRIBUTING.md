# Contribuir

Gracias por querer ayudar. isdown es un sitio de estado de servicios para Chile y Latinoamérica.

## Preparar el entorno

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt   # en Linux o macOS: .venv/bin/pip
.venv/Scripts/python -m pytest -q
```

Las pruebas usan SQLite y no necesitan Docker ni claves.

## Agregar o corregir un servicio

Los servicios viven en [catalog/](catalog/), en archivos TOML. Cada uno lleva `slug`, `nombre`,
`categoria`, `pais` (`CL`, `AR`, `MX`, `PE`, `CO`, `BR` o `global`) y `url`. Los alias (`alias = [...]`)
ayudan al buscador. No reutilices un `slug` para otro servicio: rompería enlaces e historial.

## Cambios de código

- Abre un issue antes de un cambio grande.
- Una idea por pull request, con su prueba.
- La suite completa debe pasar.
- La interfaz es sobria y sin frameworks: HTML con Jinja2, CSS por capas y JavaScript nativo. No
  agregues dependencias de front-end.
- Nada de acceso síncrono a la base dentro de rutas `async def`.

## Reportar un problema

Indica qué esperabas, qué pasó y, si es de un servicio concreto, su `slug`. Para vulnerabilidades,
ver [SECURITY.md](SECURITY.md).
