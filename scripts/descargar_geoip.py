"""Descarga la base gratuita DB-IP City Lite en data/dbip-city-lite.mmdb.

    python scripts/descargar_geoip.py

Licencia CC BY 4.0: uso gratuito, también comercial, mostrando "IP Geolocation by DB-IP" con
enlace a https://db-ip.com (Pulso lo hace). En el servidor, el programador la actualiza solo cada
mes cuando PULSO_GEO_SOURCE=dbip.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pulso.geoip import descargar  # noqa: E402

if __name__ == "__main__":
    p = descargar(Path(__file__).resolve().parents[1] / "data" / "dbip-city-lite.mmdb")
    print(f"Listo: {p} ({p.stat().st_size // 1_000_000} MB)")
