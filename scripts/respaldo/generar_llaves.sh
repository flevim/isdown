#!/usr/bin/env bash
# Genera el par de llaves del respaldo cifrado. Se ejecuta UNA vez, en tu PC.
#   bash scripts/respaldo/generar_llaves.sh "$HOME/.isdown-respaldo"
# - publica.pem va al servidor (sirve solo para cifrar).
# - privada.pem queda SOLO en tu PC, protegida con la frase que te pida OpenSSL. Sin ella no se
#   puede restaurar: guárdala también en tu gestor de contraseñas.
set -euo pipefail
dir="${1:-$HOME/.isdown-respaldo}"
mkdir -p "$dir"
# Git Bash en Windows: sin conversión automática, "/CN=..." no se toma como ruta, pero entonces
# la carpeta debe ir en formato Windows (C:/...), que entiende OpenSSL.
if command -v cygpath >/dev/null 2>&1; then
  export MSYS_NO_PATHCONV=1
  dir="$(cygpath -m "$dir")"
fi
chmod 700 "$dir" 2>/dev/null || true
if [ -e "$dir/privada.pem" ]; then
  echo "Ya existe $dir/privada.pem; no la sobrescribo." >&2
  exit 1
fi
openssl req -x509 -newkey rsa:4096 -sha256 -days 3650 -subj "/CN=isdown-respaldo" \
  -keyout "$dir/privada.pem" -out "$dir/publica.pem"
chmod 600 "$dir/privada.pem" 2>/dev/null || true
echo "Listo. Pública: $dir/publica.pem (cópiala al servidor). Privada: $dir/privada.pem (no la compartas)."
