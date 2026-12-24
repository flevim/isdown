"""Autodiagnóstico barato de una sonda Python.

Antes de culpar a un sitio, la sonda comprueba que su propia red y su disco funcionan. Si algo falla,
el latido lo informa y el motor no la deja votar: una sonda rota no debe producir caídas.

No hace peticiones HTTP a terceros: resuelve un nombre conocido y abre una conexión TCP a un puerto
estándar. Son dos operaciones de milisegundos, una vez por ciclo.
"""
from __future__ import annotations

import shutil
import socket
from datetime import datetime, timezone

from dns import exception as dns_error
from dns import resolver as dns_resolver

from .config import get_settings

MIN_DISCO_LIBRE = 50 * 1024 * 1024  # 50 MB: suficiente para logs y una actualización pequeña


def revisar(now: datetime | None = None) -> dict:
    """Devuelve {ok, problemas, ts}. `ok=False` significa: no votar hasta recuperarse."""
    cfg = get_settings()
    if cfg.env == "pruebas":  # las pruebas no dependen de la red del entorno
        return {"ok": True, "problemas": [], "omitido": "pruebas",
                "ts": (now or datetime.now(timezone.utc)).isoformat()}
    problemas: list[str] = []
    if cfg.probe_self_check:
        host = cfg.probe_self_check_host
        try:
            # dnspython permite poner un límite real; getaddrinfo puede quedarse minutos.
            dns_resolver.resolve(host, "A", lifetime=cfg.probe_self_check_timeout)
        except (dns_error.Timeout, dns_error.NXDOMAIN, dns_error.NoNameservers, dns_error.NoAnswer, OSError):
            problemas.append(f"DNS no resuelve {host}")
        try:
            # Se usa una IP conocida: así el chequeo de salida no depende de la resolución anterior.
            with socket.create_connection((cfg.probe_self_check_ip, cfg.probe_self_check_port),
                                          timeout=cfg.probe_self_check_timeout):
                pass
        except OSError:
            problemas.append(f"sin salida TCP a {cfg.probe_self_check_ip}:{cfg.probe_self_check_port}")
    try:
        libre = shutil.disk_usage(".").free
        if libre < MIN_DISCO_LIBRE:
            problemas.append(f"disco libre bajo: {libre // (1024 * 1024)} MB")
    except OSError:
        pass
    return {"ok": not problemas, "problemas": problemas,
            "ts": (now or datetime.now(timezone.utc)).isoformat()}
