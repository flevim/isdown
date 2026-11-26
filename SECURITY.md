# Seguridad

Si encuentras una vulnerabilidad en isdown, **no abras un issue público**. Avísanos de forma
privada desde la pestaña *Security* del repositorio («Report a vulnerability»), con los pasos para
reproducirla y su efecto. Respondemos en unos días hábiles.

## Qué nos interesa

- Acceso al panel `/admin` sin credenciales, o escalada de privilegios.
- Inyección (SQL, plantillas, cabeceras) o XSS en cualquier página o en la API.
- Forma de falsear estados, reportes o la ingesta de las sondas (`PULSO_CHECKER_TOKEN`).
- Filtración de datos personales: los reportes no guardan la IP, solo un hash con sal diaria.

## Qué no

- Pruebas de carga o denegación de servicio contra el sitio publicado.
- Hallazgos de escáneres automáticos sin una explicación de su efecto real.

## Secretos

Ningún secreto va en el repositorio: se configuran en `.env` (ver `.env.example`). Si crees haber
visto uno publicado, avísanos por el mismo canal para rotarlo.
