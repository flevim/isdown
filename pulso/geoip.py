"""Descarga y actualización mensual de DB-IP City Lite (CC BY 4.0, ver docs/fuentes.md)."""
from __future__ import annotations

import gzip
import logging
import shutil
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

from .config import get_settings

log = logging.getLogger(__name__)
MAX_EDAD = timedelta(days=35)


def descargar(dest: Path | None = None) -> Path:
    dest = Path(dest or get_settings().geoip_db_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    hoy = date.today()
    meses = [hoy.strftime("%Y-%m"), (hoy.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")]
    ultimo_error = None
    for m in meses:
        url = f"https://download.db-ip.com/free/dbip-city-lite-{m}.mmdb.gz"
        tmp_gz, tmp = dest.with_suffix(".mmdb.gz.tmp"), dest.with_suffix(".mmdb.tmp")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "isdownMonitor/1.0 (geoip download)"})
            with urllib.request.urlopen(req, timeout=180) as r, open(tmp_gz, "wb") as f:
                shutil.copyfileobj(r, f)
            with gzip.open(tmp_gz, "rb") as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            tmp.replace(dest)  # reemplazo atómico: la web nunca lee un archivo a medias
            log.info("base DB-IP actualizada (%s): %s", m, dest)
            return dest
        except Exception as exc:  # el archivo del mes puede no estar publicado aún
            ultimo_error = exc
        finally:
            tmp_gz.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
    raise RuntimeError(f"no se pudo descargar DB-IP: {ultimo_error}")


def necesita_actualizar(path: Path | None = None) -> bool:
    p = Path(path or get_settings().geoip_db_path)
    return not p.is_file() or (time.time() - p.stat().st_mtime) > MAX_EDAD.total_seconds()
