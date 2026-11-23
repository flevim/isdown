"""Señales externas de caídas de internet por país u operador (red / ASN).

Fuentes, ambas DESACTIVADAS por defecto (ver docs/fuentes.md):
* IODA (Georgia Tech): API pública sin clave, pero sus respuestas dicen "Copyright Georgia Tech
  Research Corporation. All Rights Reserved". Actívela (PULSO_IODA_ENABLED=true) solo con permiso
  de sus autores o para uso no comercial que ellos acepten.
* Cloudflare Radar (anotaciones de caídas): requiere un token gratuito de Cloudflare y sus datos
  son CC BY-NC 4.0, sin uso comercial. Se activa con PULSO_CLOUDFLARE_RADAR_TOKEN.

Cada señal se guarda en external_signals y se muestra con su fuente. Una señal de una red (ASN)
de un operador del catálogo pone a ese operador "con problemas" con el motivo; una señal de país
aparece en la franja de alerta global.
"""
from __future__ import annotations

from zoneinfo import ZoneInfo

import logging
from datetime import datetime, timedelta, timezone
from typing import Iterable

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import aware, utcnow
from .models import ExternalSignal, Service

log = logging.getLogger(__name__)
UA = {"User-Agent": "isdownMonitor/1.0 (outage signals)", "Accept": "application/json"}
IODA = "https://api.ioda.inetintel.cc.gatech.edu/v2"
RADAR = "https://api.cloudflare.com/client/v4/radar/annotations/outages"
SOURCE_NAME = {"ioda": "IODA (Georgia Tech)", "cloudflare_radar": "Cloudflare Radar"}
COUNTRY_ES = {"CL": "Chile", "AR": "Argentina", "MX": "México", "PE": "Perú", "CO": "Colombia", "BR": "Brasil"}
ACTIVE_GRACE = timedelta(minutes=30)  # una señal terminada hace poco sigue mostrándose


def enabled() -> bool:
    cfg = get_settings()
    return cfg.ioda_enabled or bool(cfg.cloudflare_radar_token)


def _ts(v) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(float(v), tz=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ------------------------------------------------------------------ IODA
def parse_ioda(data: dict, now: datetime) -> list[dict]:
    out = []
    for ev in data.get("data") or []:
        loc = str(ev.get("location") or "")
        if "/" not in loc:
            continue
        kind, code = loc.split("/", 1)
        scope = {"country": "pais", "asn": "asn", "region": "region"}.get(kind)
        if scope is None or not code.replace("-", "").isalnum():
            continue
        start = _ts(ev.get("start"))
        if start is None:
            continue
        dur = ev.get("duration")
        end = start + timedelta(seconds=float(dur)) if dur else None
        if end and now - end < timedelta(minutes=15):
            end = None  # IODA extiende el evento mientras dura: si "termina" ahora, sigue en curso
        out.append({"source": "ioda", "external_id": f"{loc}@{int(start.timestamp())}", "scope": scope,
                    "code": code.split("-")[0], "name": str(ev.get("location_name") or code)[:200],
                    "country": code if scope == "pais" else None, "started_at": start, "ended_at": end,
                    "detail": f"{ev.get('datasource', '')} {ev.get('method', '')}".strip()[:300],
                    "url": f"https://ioda.inetintel.cc.gatech.edu/{kind}/{code}"})
    return out


def fetch_ioda(countries: list[str], asns: list[int], now: datetime) -> list[dict]:
    frm, until = int((now - timedelta(hours=6)).timestamp()), int(now.timestamp())
    queries = [("country", c) for c in countries] + [("asn", str(a)) for a in asns]
    out = []
    with httpx.Client(timeout=30, headers=UA, trust_env=False) as c:
        for etype, code in queries:
            try:
                r = c.get(f"{IODA}/outages/events", params={"from": frm, "until": until, "entityType": etype,
                                                            "entityCode": code, "limit": 20})
                r.raise_for_status()
                out.extend(parse_ioda(r.json(), now))
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("IODA %s/%s: %s", etype, code, exc)
    return out


# ------------------------------------------------------------------ Cloudflare Radar
def parse_radar(data: dict, countries: set[str]) -> list[dict]:
    out = []
    for a in (data.get("result") or {}).get("annotations") or []:
        start = _ts(a.get("startDate") or a.get("startTime"))
        if start is None:
            continue
        end = _ts(a.get("endDate") or a.get("endTime"))
        locs = [l for l in (a.get("locations") or []) if isinstance(l, str)]
        asns = [x for x in (a.get("asns") or []) if isinstance(x, int)]
        names = {d.get("asn"): d.get("name") for d in a.get("asnsDetails") or [] if isinstance(d, dict)}
        cause = ((a.get("outage") or {}).get("outageCause") or "").replace("_", " ").lower()
        desc = (a.get("description") or cause or "Caída detectada")[:300]
        url = a.get("linkedUrl") or "https://radar.cloudflare.com/outage-center"
        rel = [l for l in locs if l in countries]
        if not rel:
            continue
        if asns:
            for asn in asns:
                out.append({"source": "cloudflare_radar", "external_id": f"{a.get('id')}:asn{asn}", "scope": "asn",
                            "code": str(asn), "name": str(names.get(asn) or f"AS{asn}")[:200], "country": rel[0],
                            "started_at": start, "ended_at": end, "detail": desc, "url": url})
        else:
            for loc in rel:
                out.append({"source": "cloudflare_radar", "external_id": f"{a.get('id')}:{loc}", "scope": "pais",
                            "code": loc, "name": COUNTRY_ES.get(loc, loc), "country": loc, "started_at": start,
                            "ended_at": end, "detail": desc, "url": url})
    return out


def fetch_radar(token: str, countries: list[str]) -> list[dict]:
    try:
        r = httpx.get(RADAR, params={"dateRange": "1d", "format": "json", "limit": 100},
                      headers={**UA, "Authorization": f"Bearer {token}"}, timeout=30, trust_env=False)
        r.raise_for_status()
        return parse_radar(r.json(), set(countries))
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Cloudflare Radar: %s", exc)
        return []


# ------------------------------------------------------------------ guardar y usar
def store(s: Session, items: list[dict], now: datetime) -> int:
    n = 0
    for it in items:
        row = s.scalar(select(ExternalSignal).where(ExternalSignal.source == it["source"],
                                                    ExternalSignal.external_id == it["external_id"]))
        if row is None:
            row = ExternalSignal(**it, fetched_at=now)
            s.add(row)
            n += 1
        else:
            row.ended_at, row.detail, row.fetched_at = it["ended_at"], it["detail"], now
    return n


def task(s: Session, now: datetime | None = None) -> dict:
    cfg = get_settings()
    now = now or utcnow()
    countries = [c.strip().upper() for c in cfg.signal_countries.split(",") if c.strip()]
    asns = sorted({a for (lst,) in s.execute(select(Service.asns).where(Service.active.is_(True))) for a in lst or []})
    items: list[dict] = []
    if cfg.ioda_enabled:
        items += fetch_ioda(countries, asns, now)
    if cfg.cloudflare_radar_token:
        items += fetch_radar(cfg.cloudflare_radar_token, countries)
    return {"senales": len(items), "nuevas": store(s, items, now)}


def active(s: Session, now: datetime) -> list[ExternalSignal]:
    return list(s.scalars(select(ExternalSignal).where(
        or_(ExternalSignal.ended_at.is_(None), ExternalSignal.ended_at >= now - ACTIVE_GRACE),
        ExternalSignal.started_at >= now - timedelta(days=2))))


def texts_by_service(s: Session, services: Iterable[Service], now: datetime) -> dict[int, list[str]]:
    """Motivos para los operadores cuyas redes (ASN) tienen una caída externa en curso."""
    by_asn: dict[str, list[ExternalSignal]] = {}
    for sig in active(s, now):
        if sig.scope == "asn":
            by_asn.setdefault(sig.code, []).append(sig)
    out: dict[int, list[str]] = {}
    for svc in services:
        for asn in svc.asns or []:
            for sig in by_asn.get(str(asn), []):
                when = aware(sig.started_at).astimezone(ZoneInfo("America/Santiago")).strftime("%H:%M (hora de Chile)")
                out.setdefault(svc.id, []).append(
                    f"{SOURCE_NAME.get(sig.source, sig.source)} detecta una caída en la red de {svc.name} "
                    f"(AS{asn}) desde las {when}.")
    return out


def country_alerts(s: Session, now: datetime) -> list[dict]:
    seen, out = set(), []
    for sig in active(s, now):
        if sig.scope == "pais" and sig.code not in seen:
            seen.add(sig.code)
            out.append({"pais": sig.code, "texto": f"Caída de internet detectada en {COUNTRY_ES.get(sig.code, sig.name)} "
                        f"({SOURCE_NAME.get(sig.source, sig.source)})", "url": "/incidentes"})
    return out
