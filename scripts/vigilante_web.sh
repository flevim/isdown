#!/usr/bin/env bash
# Vigilante de la web de isdown (se instala en el VPS con cron, cada minuto):
#   * * * * * /opt/pulso/scripts/vigilante_web.sh
# Si Docker marca la web como "unhealthy" (su healthcheck no responde en ~90 s), la reinicia y lo
# anota. Motivo: el 23-11-2026 la web quedó congelada 15 h con el contenedor "Up".
set -u
cd /opt/pulso/deploy/central || exit 1
contenedor=$(docker compose ps -q web 2>/dev/null)
[ -n "$contenedor" ] || exit 0
estado=$(docker inspect -f '{{.State.Health.Status}}' "$contenedor" 2>/dev/null || echo "sin-dato")
if [ "$estado" = "unhealthy" ]; then
  echo "$(date '+%F %T') web sin responder (healthcheck): reinicio" >> /var/log/isdown-vigilante.log
  docker compose restart web >> /var/log/isdown-vigilante.log 2>&1
fi
