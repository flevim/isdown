#!/usr/bin/env bash
# Prueba de restauración en un PostgreSQL TEMPORAL y AISLADO (sin red ni puertos publicados).
# Nunca toca producción. Uso (en tu PC, con Docker):
#   bash scripts/respaldo/probar_restauracion.sh <archivo.sql.gz.cms> <privada.pem> [mínimo_de_servicios]
# Verifica: SHA-256 (si está el .sha256), descifrado, integridad gzip, restauración y contenido.
set -euo pipefail
archivo="$1"
llave="$2"
minimo="${3:-100}"
contenedor="isdown-restauracion-$$"
trabajo="$(mktemp -d)"
limpiar() {
  docker rm -f "$contenedor" >/dev/null 2>&1 || true
  rm -rf "$trabajo"
}
trap limpiar EXIT
if [ -f "$archivo.sha256" ]; then
  esperado=$(awk '{print $1}' "$archivo.sha256")
  real=$(sha256sum "$archivo" | awk '{print $1}')
  if [ "$esperado" != "$real" ]; then
    echo "FALLA: SHA-256 distinto" >&2
    exit 1
  fi
  echo "ok  SHA-256 verificado"
fi
openssl cms -decrypt -binary -inform DER -inkey "$llave" -in "$archivo" -out "$trabajo/volcado.sql.gz"
echo "ok  descifrado"
gzip -t "$trabajo/volcado.sql.gz"
echo "ok  gzip íntegro"
docker run -d --name "$contenedor" --network none -e POSTGRES_PASSWORD=solo-ensayo -e POSTGRES_USER=pulso \
  -e POSTGRES_DB=pulso postgres:18.1-alpine >/dev/null
for _ in $(seq 1 60); do
  if docker exec "$contenedor" pg_isready -U pulso -d pulso >/dev/null 2>&1; then break; fi
  sleep 1
done
sleep 2
gunzip -c "$trabajo/volcado.sql.gz" | docker exec -i "$contenedor" psql -q -v ON_ERROR_STOP=1 -U pulso -d pulso >/dev/null
echo "ok  restaurado en un contenedor aislado"
consulta() { docker exec "$contenedor" psql -At -U pulso -d pulso -c "$1"; }
servicios=$(consulta "select count(*) from services where active")
tablas=$(consulta "select count(*) from information_schema.tables where table_schema='public'")
revisiones=$(consulta "select count(*) from checks")
incidentes=$(consulta "select count(*) from incidents")
echo "    tablas=$tablas servicios_activos=$servicios revisiones=$revisiones incidentes=$incidentes"
if [ "$servicios" -lt "$minimo" ]; then
  echo "FALLA: menos de $minimo servicios activos" >&2
  exit 1
fi
echo "RESTAURACIÓN VERIFICADA"
