"""Taxonomía central de evidencias de las sondas.

Una medición (`Check`) llega con un `kind` heredado (ok, bloqueado, http_4xx, http_5xx, dns, timeout,
conexion, tls, otro), un código HTTP y un detalle. Aquí se traduce a una evidencia que dice qué
SIGNIFICA para el servicio, separando tres mundos que antes se mezclaban:

* el servicio funciona        → HEALTHY
* el servicio falla de verdad → SERVER_ERROR, UPSTREAM_ERROR, TIMEOUT, DNS_ERROR, TLS_ERROR, CONNECTION_ERROR
* el servicio no deja medirlo → ACCESS_RESTRICTED, AUTH_REQUIRED, BOT_CHALLENGE, RATE_LIMITED
  (no prueba ni caída ni disponibilidad: es una limitación de la sonda, no del servicio)

PROBE_OFFLINE y UNKNOWN cierran la lista: una sonda desconectada nunca es un fallo del servicio.
No se cambia la base de datos: todo se deduce de lo que ya se guarda.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

HEALTHY = "HEALTHY"
ACCESS_RESTRICTED = "ACCESS_RESTRICTED"
AUTH_REQUIRED = "AUTH_REQUIRED"
BOT_CHALLENGE = "BOT_CHALLENGE"
RATE_LIMITED = "RATE_LIMITED"
ENDPOINT_NOT_FOUND = "ENDPOINT_NOT_FOUND"
SERVER_ERROR = "SERVER_ERROR"
UPSTREAM_ERROR = "UPSTREAM_ERROR"
TIMEOUT = "TIMEOUT"
DNS_ERROR = "DNS_ERROR"
TLS_ERROR = "TLS_ERROR"
CONNECTION_ERROR = "CONNECTION_ERROR"
CONTENIDO_INESPERADO = "CONTENIDO_INESPERADO"
MAINTENANCE = "MAINTENANCE"
PROBE_OFFLINE = "PROBE_OFFLINE"
UNKNOWN = "UNKNOWN"

TODAS = (HEALTHY, ACCESS_RESTRICTED, AUTH_REQUIRED, BOT_CHALLENGE, RATE_LIMITED, ENDPOINT_NOT_FOUND, SERVER_ERROR,
         UPSTREAM_ERROR, TIMEOUT, DNS_ERROR, TLS_ERROR, CONNECTION_ERROR, CONTENIDO_INESPERADO, MAINTENANCE,
         PROBE_OFFLINE, UNKNOWN)

RESTRINGIDAS = frozenset({ACCESS_RESTRICTED, AUTH_REQUIRED, BOT_CHALLENGE, RATE_LIMITED})
FALLAS_DEL_SERVICIO = frozenset({SERVER_ERROR, UPSTREAM_ERROR, TIMEOUT, DNS_ERROR, TLS_ERROR, CONNECTION_ERROR,
                                 CONTENIDO_INESPERADO})

# Texto para personas: qué pasó y por qué no prueba nada del servicio.
MOTIVO = {
    HEALTHY: "Respondió con normalidad",
    ACCESS_RESTRICTED: "El sitio rechaza el acceso de esta sonda",
    AUTH_REQUIRED: "La página exige iniciar sesión",
    BOT_CHALLENGE: "El sitio pidió comprobar que no es un robot",
    RATE_LIMITED: "El sitio limitó la frecuencia de consultas",
    ENDPOINT_NOT_FOUND: "La dirección revisada no existe",
    SERVER_ERROR: "Error del servidor",
    UPSTREAM_ERROR: "Error de un servicio intermedio",
    TIMEOUT: "No respondió a tiempo",
    DNS_ERROR: "El nombre no resuelve (DNS)",
    TLS_ERROR: "Error de certificado o TLS",
    CONNECTION_ERROR: "Rechazó la conexión",
    CONTENIDO_INESPERADO: "La página no tiene el contenido esperado",
    MAINTENANCE: "El sitio está en mantenimiento",
    PROBE_OFFLINE: "La sonda no está midiendo",
    UNKNOWN: "Resultado sin clasificar",
}

_RETRY_AFTER = re.compile(r"retry-after[: ]+(\d{1,6})", re.I)
_CHALLENGE = re.compile(r"anti-robots|challenge|captcha|cf-mitigated|en bucle|incapsula|reto", re.I)
_CLOUDFLARE = re.compile(r"cloudflare", re.I)


@dataclass(frozen=True)
class Evidencia:
    codigo: str
    motivo: str
    retry_after: int | None = None
    capa_red: bool | None = None   # conexión y certificado: True correcto, False falló, None no se comprobó

    @property
    def restringida(self) -> bool:
        return self.codigo in RESTRINGIDAS

    @property
    def falla_del_servicio(self) -> bool:
        return self.codigo in FALLAS_DEL_SERVICIO


def retry_after(detalle: str | None) -> int | None:
    """Segundos pedidos por el sitio con `Retry-After`, si la sonda lo anotó en el detalle."""
    m = _RETRY_AFTER.search(detalle or "")
    return int(m[1]) if m else None


def capa_red(detalle: str | None) -> bool | None:
    """Resultado de la comprobación de conexión y certificado que la sonda anota cuando el sitio rechaza HTTP."""
    d = detalle or ""
    return True if "red:ok" in d else False if "red:fallo" in d else None


def clasificar(kind: str, status_code: int | None = None, detalle: str | None = "") -> Evidencia:
    """Traduce una medición a su evidencia. No supone que todo 403 sea de Cloudflare: lo dicen el
    detalle (cabeceras que anotó la sonda) y el contenido; sin esas señales es una restricción genérica."""
    detalle = detalle or ""
    ra = retry_after(detalle)
    if kind == "ok":
        return Evidencia(HEALTHY, MOTIVO[HEALTHY])
    red = capa_red(detalle)
    if kind == "bloqueado":
        if status_code == 401:
            return Evidencia(AUTH_REQUIRED, MOTIVO[AUTH_REQUIRED], capa_red=red)
        if status_code == 429 or ra is not None:
            return Evidencia(RATE_LIMITED, MOTIVO[RATE_LIMITED], ra, red)
        if _CHALLENGE.search(detalle):
            return Evidencia(BOT_CHALLENGE, MOTIVO[BOT_CHALLENGE], capa_red=red)
        motivo = MOTIVO[ACCESS_RESTRICTED]
        if _CLOUDFLARE.search(detalle):
            motivo += " (protección de Cloudflare del sitio)"
        return Evidencia(ACCESS_RESTRICTED, motivo, capa_red=red)
    if kind == "http_4xx":
        if status_code in (404, 410):
            return Evidencia(ENDPOINT_NOT_FOUND, MOTIVO[ENDPOINT_NOT_FOUND])
        return Evidencia(ACCESS_RESTRICTED, MOTIVO[ACCESS_RESTRICTED], capa_red=red)
    if kind == "http_5xx":
        if status_code in (502, 503, 504):
            return Evidencia(UPSTREAM_ERROR, MOTIVO[UPSTREAM_ERROR])
        return Evidencia(SERVER_ERROR, MOTIVO[SERVER_ERROR])
    if kind == "contenido":
        return Evidencia(CONTENIDO_INESPERADO, MOTIVO[CONTENIDO_INESPERADO])
    if kind == "mantenimiento":
        return Evidencia(MAINTENANCE, MOTIVO[MAINTENANCE])
    return {"timeout": Evidencia(TIMEOUT, MOTIVO[TIMEOUT]), "dns": Evidencia(DNS_ERROR, MOTIVO[DNS_ERROR]),
            "tls": Evidencia(TLS_ERROR, MOTIVO[TLS_ERROR]),
            "conexion": Evidencia(CONNECTION_ERROR, MOTIVO[CONNECTION_ERROR])}.get(
        kind, Evidencia(UNKNOWN, MOTIVO[UNKNOWN]))


def de_medicion(check) -> Evidencia:
    return clasificar(check.kind, check.status_code, check.detail)


def esta_restringida(check) -> bool:
    return de_medicion(check).restringida


# --------------------------------------------------------------------------- resumen para la ficha y la API
NIVELES = {
    "confirmado": "Disponibilidad confirmada por varias redes",
    "parcial": "Disponibilidad parcial: una sola red lo confirma",
    "alcanzable": "Alcanzable: conexión y certificado verificados; el sitio protege su contenido",
    "restringido": "Monitoreo restringido: responde, pero el sitio no deja verificar su contenido",
    "insuficiente": "Evidencia insuficiente",
    "incidente": "Incidente confirmado por varias redes",
}


def resumen(regiones: dict, red) -> dict:
    """Nivel de confianza de la verificación a partir de `ServiceState.regions`.

    `red(region)` da la red de salida de cada sonda: dos sondas de una misma red cuentan como una."""
    redes: dict[str, str] = {}
    for reg, info in (regiones or {}).items():
        estado = info.get("estado")
        if estado in ("operativo", "degradado", "mantenimiento"):
            redes.setdefault(red(reg), "ok")
        elif estado in ("caido", "problemas"):
            redes[red(reg)] = "falla"
        elif estado == "restringido":
            r_ = red(reg)
            if info.get("capa_red"):
                redes[r_] = "ok" if redes.get(r_) == "ok" else "red"
            else:
                redes.setdefault(r_, "restringida")
    ok = sum(v == "ok" for v in redes.values())
    mal = sum(v == "falla" for v in redes.values())
    restringidas = sum(v == "restringida" for v in redes.values())
    en_red = sum(v == "red" for v in redes.values())
    if mal >= 2:
        nivel, confianza = "incidente", "alta"
    elif ok >= 2 and not mal:
        nivel, confianza = "confirmado", "alta"
    elif ok >= 1 or mal >= 1:
        nivel, confianza = ("parcial", "media" if ok >= 1 and mal == 0 else "baja")
    elif en_red:
        nivel, confianza = "alcanzable", "media" if en_red >= 2 else "baja"
    elif restringidas:
        nivel, confianza = "restringido", "limitada"
    else:
        nivel, confianza = "insuficiente", "ninguna"
    return {"nivel": nivel, "descripcion": NIVELES[nivel], "confianza": confianza, "redes_que_corroboran": max(ok, mal, en_red),
            "redes_ok": ok, "redes_con_falla": mal, "redes_restringidas": restringidas,
            "redes_alcanzables": en_red}
