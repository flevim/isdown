# Cloudflare mide todos los servicios activos, cada minuto (Workers Paid)

Reemplaza a [sonda-cloudflare-50.md](sonda-cloudflare-50.md). La cuenta está en **Workers Paid**: 10.000
subsolicitudes por invocación y 250 crons por cuenta. La sonda `cloudflare` mide todo el catálogo activo
(unos 407 servicios) repartido en **10 Workers** de hasta 41 servicios, cada uno con su cron por minuto.
Los servicios nuevos entran solos: el alcance se calcula en cada petición, ordenado por `Service.id`.

## 1. Servidor central (`deploy/central/.env`)

```
PULSO_PROBE_SCOPES={"cloudflare":["*"]}
PULSO_PROBE_BATCH={"cloudflare":41}
PULSO_PROBE_EXCLUDE={"santiago-hogar":["servicio-vetado","servicio-vetado-2"]}
```

- `["*"]` = todos los servicios activos. `PULSO_PROBE_EXCLUDE` y `PULSO_PROBE_FALLBACK` siguen valiendo: lo
  vetado no se entrega ni se acepta al ingerir. El veto no corre los fragmentos (se trocea el catálogo
  completo y luego se quita lo vetado).
- `PULSO_PROBE_BATCH` admite hasta 50. 41 × 10 fragmentos = 410 plazas para ~407 servicios; si el catálogo
  supera 410, hay que subir a 42 o más (o crear otro Worker). Con más de 10 servicios por fragmento el central
  responde `limite_subsolicitudes = lote × 4 + 8` (172 para 41), `concurrencia = 6` y `plazo_ms = 50000`.
  Las demás sondas (VPS, PC, listas explícitas) siguen con 40, 4 y 25000.
- Las listas explícitas de slugs funcionan igual que antes.

## 2. Workers (desde `probe-cloudflare/`)

Los 10 comparten sonda (`cloudflare`) y secreto; cambia el nombre y el fragmento (0 a 9):

```bash
VARS="--var ISDOWN_LIMITE_PLAN:1000 --var ISDOWN_MAX_LOTE:50 --var ISDOWN_MAX_CONCURRENCIA:6"
npx wrangler@4 deploy --name isdown-sonda   --var ISDOWN_FRAGMENTO:0 $VARS
for n in 1 2 3 4 5 6 7 8 9; do
  npx wrangler@4 deploy --name isdown-sonda-$n --var ISDOWN_FRAGMENTO:$n $VARS
done
# secreto (el de `cloudflare` en PULSO_PROBE_SECRETS), una vez por Worker:
npx wrangler@4 secret put ISDOWN_PROBE_SECRET --name isdown-sonda
for n in 1 2 3 4 5 6 7 8 9; do npx wrangler@4 secret put ISDOWN_PROBE_SECRET --name isdown-sonda-$n; done
```

Variables del Worker (todas opcionales; sin ellas se limita a Workers Free: 50 / 10 / 4):

| Variable | Free | Paid |
|---|---|---|
| `ISDOWN_LIMITE_PLAN` | 50 | 1000 |
| `ISDOWN_MAX_LOTE` | 10 | 50 |
| `ISDOWN_MAX_CONCURRENCIA` | 4 | 6 (máximo práctico de conexiones simultáneas) |

El Worker usa `min(limite del central, ISDOWN_LIMITE_PLAN − 3)`, recorta el lote a `ISDOWN_MAX_LOTE` y la
concurrencia a `ISDOWN_MAX_CONCURRENCIA`. El orden recomendado: primero desplegar los Workers (con el central aún
en la lista antigua no cambia nada: el central sigue mandando lotes de 10) y después cambiar el `.env` y reiniciar.

El Worker también consulta `https://www.cloudflare.com/cdn-cgi/trace` (2 s de tope) para informar el `colo` en
el latido; si falla, el colo queda vacío y las mediciones no se ven afectadas.

Desde el 7-12-2026 el Worker lee hasta 8 KB del HTML de una respuesta 2xx para detectar un reto antibot con
200, una página de mantenimiento configurada y un `<meta refresh>`; también sigue el destino de la página de
paso. Los marcadores de `contenido` deben aparecer dentro de esos primeros 8 KB. Hay que redesplegar los 10
Workers para que usen el clasificador nuevo; hasta entonces siguen con el anterior.

No usar productos facturables: KV, D1, R2, Logpush ni Analytics Engine.

## 3. Cómo volver atrás

1. En el `.env`: restaurar la lista explícita (ver el documento anterior) y `PULSO_PROBE_BATCH={"cloudflare":10}`;
   reiniciar el central. Los fragmentos 5 a 9 quedan vacíos (el Worker no mide nada y no inventa caídas).
2. Opcional: poner `crons = []` y `npx wrangler@4 deploy --name isdown-sonda-N` en los Workers 5 a 9, o borrarlos
   desde el panel. Los Workers 0 a 4 con las variables nuevas siguen siendo válidos con lotes de 10.
3. Para dejar un Worker como en Free, desplegar sin las tres variables `ISDOWN_*`.

## 4. Qué comprobar después

- `pulso sondas-alcance cloudflare` solo cuenta slugs explícitos: con `["*"]` su resumen no es representativo.
  Mejor comprobar `/api/interno/v2/objetivos?fragmento=N` (firmado) o los latidos.
- `/api/salud/detalle`: la sonda `cloudflare` con latido reciente de los 10 Workers y `colo` informado.
- Cada Worker: `revisados` ≈ 41 (38 en el fragmento 9) y `estado` `ok`, `subsolicitudes` ≈ 43–50 sin redirecciones.
- Rechazos de la ingesta en `fuera_de_alcance` en 0; sin `plazo de la ejecución agotado` en las notas del latido.
- Con ~407 servicios por minuto, vigilar la carga del central y el tamaño de la tabla `checks`.
