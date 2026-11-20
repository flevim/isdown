#!/usr/bin/env bash
# Instala una sonda de Pulso en Ubuntu/Debian.
#
#   ./instalar.sh https://pulso-cl.duckdns.org virginia TOKEN_DE_LAS_SONDAS [segundos_entre_revisiones]
#
# - Instala Docker desde los repositorios de Ubuntu si no está.
# - Escribe deploy/sonda/.env y levanta la sonda.
# En la máquina gratuita de Google Cloud use 120 segundos para no pasarse del tráfico gratuito.
set -euo pipefail

CENTRAL="${1:?Uso: ./instalar.sh URL_CENTRAL REGION TOKEN [SEGUNDOS]}"
REGION="${2:?Falta el nombre de la región (ej. virginia)}"
TOKEN="${3:?Falta el token de las sondas (PULSO_CHECKER_TOKEN del central)}"
INTERVALO="${4:-60}"

if [[ ! "$REGION" =~ ^[a-z0-9_-]{2,40}$ ]]; then
  echo "La región debe ser minúsculas, números o guiones (ej. virginia)"; exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Instalando Docker…"
  sudo apt-get update -y
  sudo apt-get install -y docker.io docker-compose-v2
  sudo systemctl enable --now docker
fi

cd "$(dirname "$0")"
umask 077
cat > .env <<EOF
PULSO_CENTRAL_URL=${CENTRAL}
PULSO_CHECKER_REGION=${REGION}
PULSO_CHECKER_TOKEN=${TOKEN}
PULSO_CHECK_INTERVAL_SECONDS=${INTERVALO}
PULSO_USER_AGENT=PulsoMonitor/1.0 (+${CENTRAL}/metodologia)
EOF

sudo docker compose up -d --build
echo "Sonda '${REGION}' corriendo. Ver registros: sudo docker compose logs -f"
