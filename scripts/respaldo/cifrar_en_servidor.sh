#!/usr/bin/env bash
# Cifra el volcado diario más reciente con la llave PÚBLICA del PC (el servidor no puede descifrarlo).
# Se instala en el VPS con cron, por ejemplo cada hora:
#   15 * * * * /opt/pulso/scripts/respaldo/cifrar_en_servidor.sh >> /var/log/isdown-cifrado.log 2>&1
# Variables (valores por omisión para el servidor de isdown):
#   ORIGEN=/opt/pulso/deploy/central/respaldos
#   DESTINO=/opt/pulso/deploy/central/respaldos-cifrados
#   LLAVE=/opt/pulso/deploy/central/respaldo-publica.pem
#   RETENCION=14
set -euo pipefail
ORIGEN="${ORIGEN:-/opt/pulso/deploy/central/respaldos}"
DESTINO="${DESTINO:-/opt/pulso/deploy/central/respaldos-cifrados}"
LLAVE="${LLAVE:-/opt/pulso/deploy/central/respaldo-publica.pem}"
RETENCION="${RETENCION:-14}"
mkdir -p "$DESTINO"
ultimo=$(ls -1t "$ORIGEN"/pulso-*.sql.gz 2>/dev/null | head -1 || true)
if [ -z "$ultimo" ]; then
  echo "$(date -u +%FT%TZ) sin volcados en $ORIGEN" >&2
  exit 1
fi
# Un volcado corrupto no se cifra (gzip -t verifica la integridad del archivo).
gzip -t "$ultimo"
nombre="$(basename "$ultimo").cms"
if [ -e "$DESTINO/$nombre" ]; then
  echo "$(date -u +%FT%TZ) ya cifrado: $nombre"
  exit 0
fi
openssl cms -encrypt -binary -aes256 -outform DER -in "$ultimo" -out "$DESTINO/$nombre.tmp" "$LLAVE"
mv "$DESTINO/$nombre.tmp" "$DESTINO/$nombre"
(cd "$DESTINO" && sha256sum "$nombre" > "$nombre.sha256")
chmod 640 "$DESTINO/$nombre" "$DESTINO/$nombre.sha256"
# Retención: conserva los últimos $RETENCION cifrados.
ls -1t "$DESTINO"/pulso-*.cms | tail -n +$((RETENCION + 1)) | while read -r viejo; do
  rm -f "$viejo" "$viejo.sha256"
done
echo "$(date -u +%FT%TZ) cifrado: $nombre ($(wc -c < "$DESTINO/$nombre") bytes)"
