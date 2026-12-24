> **Reemplazado** por [sonda-cloudflare-completa.md](sonda-cloudflare-completa.md) (Workers Paid, todos los servicios activos). Este documento describe la variante gratuita de 50 servicios.

# Cloudflare mide 50 servicios de Chile y globales, cada minuto

Plan **gratis** de Cloudflare. Un Worker puede hacer 50 subsolicitudes por ejecución y la sonda reserva
40 para revisar (10 servicios), así que 50 servicios necesitan **5 Workers**, cada uno con su cron por
minuto y su propio fragmento (0 a 4). Los 5 comparten el nombre de sonda `cloudflare` y el mismo secreto.

> El plan Free limita los crons por cuenta (creo que a 5; confirmar en el panel antes de desplegar).
> Hoy hay 1 en uso (`isdown-sonda`), que pasa a ser el fragmento 0.

## 1. Servidor central (`deploy/central/.env`)

```
PULSO_PROBE_SCOPES={"cloudflare":["tribunal-constitucional","tramitacion-tc","transbank","mercado-pago","khipu","bancoestado","claveunica","poder-judicial","sii","registro-civil","chileatiende","fonasa","servel","fiscalia","flow","servipag","tenpo","mach","klap","getnet-chile","banco-de-chile","santander-chile","bci","itau-chile","scotiabank-chile","banco-falabella","entel","movistar-chile","wom","claro-chile","vtr","metro-santiago","latam","enel-chile","cloudflare","aws","google-cloud","azure","github","whatsapp","instagram","facebook","google","gmail","microsoft-365","zoom","openai-api","chatgpt","youtube","netflix"]}
PULSO_PROBE_BATCH={"cloudflare":10}
PULSO_PROBE_EXCLUDE={"santiago-hogar":["servicio-vetado","servicio-vetado-2"]}
```

- `PULSO_PROBE_SCOPES` conserva los 5 servicios de pagos de la versión anterior y suma el resto. El
  Tribunal y esos 5 van en el fragmento 0, así que el Worker que ya existe los sigue midiendo.
- `PULSO_PROBE_BATCH` pasa de 8 a 10 servicios por fragmento (el máximo del protocolo).
- `PULSO_PROBE_EXCLUDE` es la lista de lo que una sonda **no debe medir**. La sonda de casa deja de
  recibir esos servicios, rechaza sus resultados y el motor de estado ya no la cuenta para ellos. El
  Tribunal queda medido por el VPS de Vultr y Cloudflare. Para revertir, quitar la línea y reiniciar.

Con `cloudflare` en modo `observacion` no vota; para que vote hay que ponerlo en `consenso`.

## 2. Workers (desde `probe-cloudflare/`)

```bash
for n in 0 1 2 3 4; do
  npx wrangler@4 deploy --name isdown-sonda-$n --var ISDOWN_FRAGMENTO:$n
  npx wrangler@4 secret put ISDOWN_PROBE_SECRET --name isdown-sonda-$n
done
```

El secreto es el mismo de `cloudflare` en `PULSO_PROBE_SECRETS`. Para volver atrás: `crons = []` y
`npx wrangler@4 deploy` en cada Worker, o borrarlos desde el panel.

## 3. Qué comprobar después

- `/api/salud/detalle`: la sonda `cloudflare` con latido reciente.
- La ficha de un servicio vetado: solo `santiago` y `cloudflare` como ubicaciones; nada de `santiago-hogar`.
- Rechazos de la ingesta en `fuera_de_alcance` (debe ser 0).

## Estado real tras el despliegue (26-11-2026)

- Workers `isdown-sonda` (fragmento 0) e `isdown-sonda-1` a `isdown-sonda-4`, cada uno con su cron por minuto: **50 servicios cada
  minuto**, en el plan gratis.
- El plan Free **rechazó el sexto cron** (`isdown-sonda-5`, que se borró): el límite es de 5 crons por cuenta. Por eso el
  alcance quedó en 50 servicios y `youtube` y `netflix` salieron de la lista de Cloudflare; las otras sondas los siguen midiendo.
- Para pasar de 50 a más servicios por minuto hace falta Workers Paid (más crons o 1.000 subsolicitudes por ejecución).
